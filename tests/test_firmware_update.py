"""Verify NT533 DFU package mapping and Virtual COM handoff without flashing."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from thermal_toolkit.core.qt import QApplication
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.firmware_update import (
    DFU_COMPLETION_TIMEOUT, DFU_ENTER_COMMAND, DFU_IMAGE_TIMEOUT, _run_dfu, flash_bundle, parse_dfu_devices, read_bundle,
)
from thermal_toolkit.features.serial_terminal.protocol import EVENT, RESPONSE, encode_frame
from test_serial_terminal import FakePort, PortInfo

DEVICE = {"1-2.3": {3: "linux", 4: "rootfs", 5: "app", 8: "update_done"}}


def create_fixture(root):
    folder = Path(root) / "dfu_image"
    folder.mkdir(parents=True)
    (folder / "uImage.bin").write_bytes(b"kernel")
    (folder / "rootfs.squash.bin.raw").write_bytes(b"rootfs")
    (folder / "appfs.jffs2.nor.bin.raw").write_bytes(b"appfs")
    (folder.parent / "dfu-util-static.exe").touch()
    (folder.parent / "dfu.cfg").write_text(
        'FW "6.7.8"\nkernel 1\nrootfs 1\nappfs 1\nuenv 0\n', encoding="ascii")
    return folder


class FirmwareBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = create_fixture(self.temp.name)

    def test_bundle_reads_enabled_partitions_and_rejects_missing_or_uenv(self):
        bundle = read_bundle(self.folder)
        self.assertEqual(bundle, read_bundle(self.folder.parent))
        self.assertEqual(bundle.version, "6.7.8")
        self.assertEqual([(image.key, image.alt) for image in bundle.images],
                         [("kernel", 3), ("rootfs", 4), ("appfs", 5)])
        (self.folder / "uImage.bin").unlink()
        with self.assertRaisesRegex(ValueError, "uImage.bin"):
            read_bundle(self.folder)
        (self.folder.parent / "dfu.cfg").write_text('FW 6.7.8\nuenv 1\n', encoding="ascii")
        with self.assertRaisesRegex(ValueError, "uenv"):
            read_bundle(self.folder)

    def test_app_only_selects_rootfs_despite_cfg_and_missing_other_images(self):
        config = self.folder.parent / "dfu.cfg"
        config.write_text('FW 6.7.8\nbootloader 1\nkernel 1\nrootfs 0\nappfs 1\nuenv 1\n',
                          encoding="ascii")
        before = config.read_bytes()
        (self.folder / "uImage.bin").unlink()
        (self.folder / "appfs.jffs2.nor.bin.raw").unlink()
        bundle = read_bundle(self.folder, app_only=True)
        self.assertEqual([(image.key, image.alt) for image in bundle.images], [("rootfs", 4)])
        self.assertEqual(bundle, read_bundle(self.folder.parent, app_only=True))
        self.assertEqual(config.read_bytes(), before)

    def test_app_only_requires_nonempty_rootfs(self):
        image = self.folder / "rootfs.squash.bin.raw"
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    image.unlink()
                else:
                    image.write_bytes(b"")
                with self.assertRaisesRegex(ValueError, "rootfs.squash.bin.raw"):
                    read_bundle(self.folder, app_only=True)

    def test_full_update_preserves_disabled_partitions(self):
        config = self.folder.parent / "dfu.cfg"
        config.write_text('FW 6.7.8\nkernel 0\nrootfs 0\nappfs 1\nuenv 0\n', encoding="ascii")
        self.assertEqual([image.key for image in read_bundle(self.folder).images], ["appfs"])

    def test_dfu_device_detection_groups_partition_lines_by_usb_path(self):
        output = """
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=8, name="update_done", serial="000"
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=5, name="app", serial="000"
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=4, name="rootfs", serial="000"
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=3, name="linux", serial="000"
Found Runtime: [07b4:0109] ver=0200, devnum=12, cfg=1, intf=0, path="1-1", alt=0, name="app", serial="000"
"""
        self.assertEqual(parse_dfu_devices(output), DEVICE)

    def test_flash_sequence_pins_usb_path_and_marks_completion(self):
        bundle = read_bundle(self.folder)
        calls, updates = [], []

        def run(_, args, **kwargs):
            calls.append(args)
            if args[3] == "update_done":
                self.assertEqual((kwargs["cwd"] / args[-2]).read_bytes(), b"UPDATE_DONE:6.7.8")
            return 0, ""

        with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu", run):
            flash_bundle(bundle, DEVICE, lambda *update: updates.append(update))
        self.assertEqual([args[3] for args in calls], ["3", "4", "5", "update_done"])
        self.assertTrue(all(args[:2] == ["-p", "1-2.3"] for args in calls))
        self.assertEqual(Path(calls[0][-1]).parts, ("dfu_image", "uImage.bin"))
        self.assertEqual(calls[-1][-1], "-R")
        total = sum(image.size for image in bundle.images)
        self.assertEqual(updates[-1][:2], (total, total))

    def test_app_only_flash_writes_rootfs_and_completion_marker_only(self):
        bundle = read_bundle(self.folder, app_only=True)
        updates = []
        with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu",
                   return_value=(0, "")) as run:
            flash_bundle(bundle, {"1-2.3": {4: "rootfs", 8: "update_done"}},
                         lambda *update: updates.append(update))
        calls = [call.args[1] for call in run.call_args_list]
        self.assertEqual([args[3] for args in calls], ["4", "update_done"])
        self.assertEqual(Path(calls[0][-1]).parts, ("dfu_image", "rootfs.squash.bin.raw"))
        self.assertTrue(all(args[:2] == ["-p", "1-2.3"] for args in calls))
        self.assertEqual(calls[-1][-1], "-R")
        self.assertEqual(updates[-1][:2], (6, 6))

    def test_streaming_timeout_kills_a_silent_subprocess(self):
        bundle = read_bundle(self.folder, app_only=True)
        real_popen = subprocess.Popen
        processes = []

        def launch(_argv, **options):
            process = real_popen([sys.executable, "-c", "import time; time.sleep(20)"], **options)
            processes.append(process)
            return process

        with patch("thermal_toolkit.features.serial_terminal.firmware_update.subprocess.Popen", launch):
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_dfu(bundle, ["-D", "rootfs"], timeout=0.3, download_progress=lambda _: None)
        self.assertIsNotNone(processes[0].returncode)

    def test_flash_timeout_prevents_success_and_leaves_failed_image_unfinalized(self):
        bundle = read_bundle(self.folder, app_only=True)
        for failed_alt in ("4", "update_done"):
            with self.subTest(alt=failed_alt):
                progress = []
                calls = []

                def run(_bundle, args, *, timeout, **_):
                    alt = args[3]
                    calls.append((alt, timeout))
                    if alt == failed_alt:
                        raise subprocess.TimeoutExpired(args, timeout)
                    return 0, ""

                with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu", run):
                    with self.assertRaisesRegex(RuntimeError, "timed out writing rootfs|completion was not confirmed"):
                        flash_bundle(bundle, DEVICE, lambda *update: progress.append(update))
                expected = [("4", DFU_IMAGE_TIMEOUT)]
                if failed_alt == "update_done":
                    expected.append(("update_done", DFU_COMPLETION_TIMEOUT))
                self.assertEqual(calls, expected)
                self.assertTrue(all(current < total for current, total, _ in progress))

    def test_streaming_progress_handles_split_carriage_return_records(self):
        bundle = read_bundle(self.folder, app_only=True)
        written = []
        with patch("thermal_toolkit.features.serial_terminal.firmware_update.subprocess.Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.stdout.read1.side_effect = [
                b"dfu-util 0.9\n\rDown", b"load\t[     ]   0%     0 bytes\rDownload\t[==",
                b"   ]  50%     3 by", b"tes\rDownload\t[==   ]  50%     3 bytes\r",
                b"Other operation 100% 999 bytes\n\rDownload\t[=====] 100% 6 bytes", b"",
            ]
            process.wait.return_value = 0

            def progress(count):
                process.wait.assert_not_called()
                written.append(count)

            code, output = _run_dfu(bundle, ["-a", "4", "-D", "dfu_image/rootfs.squash.bin.raw"],
                                    download_progress=progress)
        self.assertEqual(written, [0, 3, 6])
        self.assertEqual(code, 0)
        self.assertIn("100% 6 bytes", output)
        self.assertIn("Other operation", output)
        self.assertEqual(popen.call_args.args[0][:3], [str(bundle.utility), "-d", "07b4:0109"])

    def test_real_subprocess_progress_arrives_before_download_finishes(self):
        bundle = read_bundle(self.folder, app_only=True)
        release = self.folder / "release_download"
        script = """
import os, pathlib, sys, time
release = pathlib.Path(sys.argv[1])
os.write(1, b'\\rDownload\\t[=====     ] 50% 3 bytes')
deadline = time.monotonic() + 3
while not release.exists() and time.monotonic() < deadline:
    time.sleep(.01)
if not release.exists():
    sys.exit(9)
os.write(1, b'\\rDownload\\t[==========] 100% 6 bytes\\nDownload done.\\n')
"""
        real_popen = subprocess.Popen
        running, written = [], []

        def launch(_argv, **options):
            process = real_popen([sys.executable, "-u", "-c", script, str(release)], **options)
            running.append(process)
            return process

        def progress(count):
            written.append(count)
            if count == 3:
                self.assertIsNone(running[0].poll())
                release.touch()

        with patch("thermal_toolkit.features.serial_terminal.firmware_update.subprocess.Popen", launch):
            code, output = _run_dfu(bundle, ["-a", "4", "-D", "dfu_image/rootfs.squash.bin.raw"],
                                    download_progress=progress)
        self.assertEqual(code, 0, output)
        self.assertEqual(written, [3, 6])

    def test_transfer_progress_is_weighted_by_bytes_and_reaches_100_after_completion(self):
        bundle = read_bundle(self.folder)
        updates = []
        total = sum(image.size for image in bundle.images)
        image_updates = []

        def run(_bundle, args, **kwargs):
            if args[3] == "update_done":
                self.assertEqual(updates[-1][:2], (total - 1, total))
                self.assertTrue(all(current < maximum for current, maximum, _ in updates))
            else:
                image = next(image for image in bundle.images if str(image.alt) == args[3])
                kwargs["download_progress"](image.size // 2)
                image_updates.append(updates[-1][0])
                kwargs["download_progress"](image.size)
            return 0, ""

        with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu", run):
            flash_bundle(bundle, DEVICE, lambda *update: updates.append(update))
        self.assertEqual(image_updates, [3, 9, 14])
        self.assertEqual([current for current, _, _ in updates],
                         sorted(current for current, _, _ in updates))
        self.assertEqual(updates[-1][:2], (total, total))

    def test_failure_after_transfer_never_reports_overall_completion(self):
        bundle = read_bundle(self.folder, app_only=True)
        for fail_at in ("4", "update_done"):
            with self.subTest(fail_at=fail_at):
                updates, calls = [], []

                def run(_bundle, args, **kwargs):
                    calls.append(args[3])
                    if "download_progress" in kwargs:
                        kwargs["download_progress"](bundle.images[0].size)
                    return (1, "write failed") if args[3] == fail_at else (0, "")

                with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu", run):
                    with self.assertRaises(RuntimeError):
                        flash_bundle(bundle, DEVICE, lambda *update: updates.append(update))
                self.assertTrue(all(current < total for current, total, _ in updates))
                self.assertEqual(calls, ["4"] if fail_at == "4" else ["4", "update_done"])

    def test_wrong_device_or_failed_write_never_marks_completion(self):
        bundle = read_bundle(self.folder)
        with patch("thermal_toolkit.features.serial_terminal.firmware_update._run_dfu", return_value=(3, "write failed")) as run:
            with self.assertRaisesRegex(ValueError, "exactly one"):
                flash_bundle(bundle, dict(DEVICE, extra={}), lambda *_: None)
            with self.assertRaisesRegex(ValueError, "partition map"):
                flash_bundle(bundle, {"1-2": {3: "other"}}, lambda *_: None)
            run.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "kernel"):
                flash_bundle(bundle, DEVICE, lambda *_: None)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[1][3], "3")


class FirmwareHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = create_fixture(Path(self.temp.name) / "dfu_nt98533")
        self.ports = patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[PortInfo()]).start()
        self.addCleanup(patch.stopall)
        patch.object(terminal, "QSerialPort", FakePort).start()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.toolkit_root_path",
                   return_value=Path(self.temp.name)):
            self.page = terminal.SerialTerminalPage()
        self.page.toggle_connection()
        self.dialog = self.page.firmware_dialog

    def tearDown(self):
        if self.dialog.active:
            self.dialog.finish("Test finished.")
        self.pump_until(self.page.shutdown)
        self.page.console_widget.deleteLater()
        self.page.deleteLater()
        self.app.processEvents()

    def response(self, request, data):
        self.page.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(data).encode()))

    def handshake(self, supported):
        self.response(1, dict(ok=True, protocol=1, raw_ack=True, link_session=5,
                              device="NT533", firmware_dfu=supported))
        self.response(2, dict(ok=True, settings=[]))
        self.response(3, dict(ok=True, recording=False, capture_busy=False))
        self.response(4, dict(ok=True, commands=[]))

    def pump_until(self, predicate):
        timeout = time.monotonic() + 4
        while not predicate() and time.monotonic() < timeout:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(predicate())

    def open_update(self):
        self.page.device.action_buttons["FIRMWARE"].click()
        self.assertTrue(self.dialog.isVisible())
        self.assertTrue(self.dialog.result_banner.isHidden())
        self.assertEqual(self.dialog.bundle.folder, self.folder.resolve())
        self.assertEqual(Path(self.dialog.folder_path.text()), self.folder.resolve())
        self.assertIn("rootfs.squash.bin.raw", self.dialog.plan.toPlainText())

    def test_update_mode_switches_the_plan_without_changing_cfg(self):
        self.handshake(True)
        self.open_update()
        config = self.folder.parent / "dfu.cfg"
        before = config.read_bytes()
        self.assertIs(self.dialog.mode_combo.currentData(), True)
        self.assertEqual([image.key for image in self.dialog.bundle.images], ["rootfs"])
        self.assertNotIn("uImage.bin", self.dialog.plan.toPlainText())
        self.assertNotIn("appfs.jffs2.nor.bin.raw", self.dialog.plan.toPlainText())
        self.dialog.mode_combo.setCurrentIndex(self.dialog.mode_combo.findData(False))
        self.assertEqual([image.key for image in self.dialog.bundle.images], ["kernel", "rootfs", "appfs"])
        self.assertIn("uImage.bin", self.dialog.plan.toPlainText())
        self.assertIn("appfs.jffs2.nor.bin.raw", self.dialog.plan.toPlainText())
        self.assertIn("dfu.cfg", self.dialog.mode_description.text())
        self.dialog.mode_combo.setCurrentIndex(self.dialog.mode_combo.findData(True))
        self.assertEqual([image.key for image in self.dialog.bundle.images], ["rootfs"])
        self.assertTrue(self.dialog.start_button.isEnabled())
        self.assertEqual(config.read_bytes(), before)

    def test_missing_images_disable_only_the_mode_that_needs_them(self):
        self.handshake(True)
        self.open_update()
        (self.folder / "uImage.bin").unlink()
        self.dialog.mode_combo.setCurrentIndex(self.dialog.mode_combo.findData(False))
        self.assertIsNone(self.dialog.bundle)
        self.assertFalse(self.dialog.start_button.isEnabled())
        self.assertIn("uImage.bin", self.dialog.status.text())
        self.dialog.mode_combo.setCurrentIndex(self.dialog.mode_combo.findData(True))
        self.assertTrue(self.dialog.start_button.isEnabled())
        (self.folder / "rootfs.squash.bin.raw").unlink()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu") as scan:
            self.dialog.start_button.click()
        scan.assert_not_called()
        self.assertIsNone(self.dialog.bundle)
        self.assertFalse(self.dialog.start_button.isEnabled())
        self.assertTrue(self.dialog.mode_combo.isEnabled())
        self.assertIn("rootfs.squash.bin.raw", self.dialog.status.text())

    def test_missing_default_keeps_browse_available(self):
        self.handshake(True)
        alternate = self.folder.parent.rename(Path(self.temp.name) / "other") / "dfu_image"
        self.page.device.action_buttons["FIRMWARE"].click()
        self.assertEqual(Path(self.dialog.folder_path.text()), self.folder)
        self.assertIsNone(self.dialog.bundle)
        self.assertFalse(self.dialog.start_button.isEnabled())
        self.assertTrue(self.dialog.browse_button.isEnabled())
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.QFileDialog.getExistingDirectory",
                   return_value=str(alternate)):
            self.dialog.browse_button.click()
        self.assertEqual(self.dialog.bundle.folder, alternate.resolve())
        self.assertTrue(self.dialog.start_button.isEnabled())

    def test_browse_remembers_the_folder_across_toolkit_restart(self):
        from thermal_toolkit.core.settings import load_toolkit_settings
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from thermal_toolkit.ui.settings_dialog import ToolkitSettingsDialog

        root = Path(self.temp.name)
        settings_path = root / "toolkit_settings.json"
        alternate = create_fixture(root / "Selected DFU Package").resolve()
        browse_path = "thermal_toolkit.features.serial_terminal.firmware_dialog.QFileDialog.getExistingDirectory"
        with patch("thermal_toolkit.core.settings.toolkit_settings_path", return_value=settings_path), patch(
            "thermal_toolkit.features.serial_terminal.firmware_dialog.toolkit_root_path", return_value=root
        ), patch.object(ThermalRawToolkit, "refresh_camera_devices"):
            first = ThermalRawToolkit()
            try:
                first.camera_refresh_timer.stop()
                general_settings = ToolkitSettingsDialog(first.app_settings, first)
                dialog = first.serial_terminal.firmware_dialog
                dialog.open_update("COM7")
                with patch(browse_path, return_value=str(alternate.parent)):
                    dialog.browse_button.click()
                self.assertEqual(dialog.bundle.folder, alternate)
                first.apply_toolkit_settings(general_settings.current_settings(), announce=False)
                self.assertEqual(load_toolkit_settings()["terminal_firmware_folder"], str(alternate))
            finally:
                first.close()

            restarted = ThermalRawToolkit()
            try:
                restarted.camera_refresh_timer.stop()
                dialog = restarted.serial_terminal.firmware_dialog
                dialog.available = True
                dialog.open_update("COM7")
                self.assertEqual(Path(dialog.folder_path.text()), alternate)
                self.assertEqual(dialog.bundle.folder, alternate)
                self.assertIn("6.7.8", dialog.plan.toPlainText())
                self.assertTrue(dialog.start_button.isEnabled())
                before = settings_path.read_bytes()
                with patch(browse_path, return_value="") as browse:
                    dialog.browse_button.click()
                self.assertEqual(Path(browse.call_args.args[-1]), alternate)
                self.assertEqual(settings_path.read_bytes(), before)

                (alternate.parent / "dfu.cfg").unlink()
                dialog.close()
                dialog.open_update("COM7")
                self.assertEqual(Path(dialog.folder_path.text()), alternate)
                self.assertIsNone(dialog.bundle)
                self.assertTrue(dialog.browse_button.isEnabled())
                self.assertFalse(dialog.start_button.isEnabled())
            finally:
                restarted.close()

    def test_handoff_from_old_settings_flashes_only_after_ack_and_usb_disconnect(self):
        device = self.page.device
        self.response(1, dict(ok=True, protocol=1, raw_ack=True, link_session=5,
                              device="NT533", firmware="v4.1.5", firmware_dfu=True))
        old_tdc = dict(key="tdc_correction", group="TDC", value="0", min=0, max=1, step=1, apply="frame")
        self.response(2, dict(ok=True, settings=[old_tdc]))
        self.assertIn("Unknown device setting", self.page.console.toPlainText())
        self.assertFalse(device.firmware_update.isEnabled())
        self.response(3, dict(ok=True, recording=False, capture_busy=True))
        self.response(4, dict(ok=True, commands=[]))
        self.assertFalse(device.firmware_update.isEnabled())
        self.assertTrue(self.page.send_command("GET system status", quiet=True))
        self.response(5, dict(ok=True, recording=False, capture_busy=False))
        self.assertFalse(device.ready)
        self.assertFalse(device.snapshot.isEnabled())
        self.open_update()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   side_effect=[{}, DEVICE, DEVICE]) as scan, patch(
                       "thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle"
                   ) as flash:
            self.dialog.start_button.click()
            self.assertFalse(self.dialog.mode_combo.isEnabled())
            command = DFU_ENTER_COMMAND
            request = 6
            self.pump_until(lambda: self.page.port.writes[-1] == f"@{request} {command}\r\n".encode())
            flash.assert_not_called()
            self.assertEqual(scan.call_count, 1)
            self.assertTrue(self.dialog.result_banner.isHidden())
            self.response(request, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
            self.pump_until(lambda: scan.call_count >= 2)
            flash.assert_not_called()
            self.assertTrue(self.dialog.result_banner.isHidden())
            self.ports.return_value = []
            self.pump_until(lambda: not self.dialog.active)
            flash.assert_called_once()
            self.assertEqual([image.key for image in flash.call_args.args[0].images], ["rootfs"])
            self.assertTrue(self.dialog.mode_combo.isEnabled())
            self.assertFalse(self.page._connected)
            self.assertFalse(device.firmware_update.isEnabled())
            self.assertIn("Firmware written", self.dialog.status.text())
            self.assertTrue(self.dialog.result_banner.isVisible())
            self.assertEqual(self.dialog.result_banner.title.text(), "Firmware Update Successful")
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.QFileDialog.getExistingDirectory",
                   return_value=str(self.folder)):
            self.dialog.browse_button.click()
        self.assertTrue(self.dialog.result_banner.isHidden())

    def test_app_only_progress_moves_before_flash_worker_finishes(self):
        self.handshake(True)
        self.open_update()
        release = Event()

        def flash(bundle, _devices, progress):
            image = bundle.images[0]
            total = image.size
            progress(image.size // 2, total, "Writing rootfs (50%)")
            if not release.wait(3):
                raise RuntimeError("Test did not release the writer.")
            progress(total, total, "Firmware written.")

        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   side_effect=[{}, DEVICE]), patch.object(
                       self.dialog, "runtime_port_gone", return_value=True
                   ), patch("thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle", flash):
            try:
                self.dialog.start_button.click()
                self.pump_until(lambda: self.dialog.request_id is not None)
                self.response(5, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
                self.pump_until(lambda: self.dialog.progress.value() > 0)
                self.assertEqual(self.dialog.progress.value(), 3)
                self.assertEqual(self.dialog.progress.maximum(), 6)
                self.assertIn("50%", self.dialog.status.text())
                self.assertTrue(self.dialog.active)
                self.assertTrue(self.dialog.result_banner.isHidden())
            finally:
                release.set()
                self.pump_until(lambda: not self.dialog.active)
        self.assertEqual(self.dialog.progress.value(), self.dialog.progress.maximum())
        self.assertTrue(self.dialog.result_banner.isVisible())

    def test_full_update_handoff_uses_the_displayed_partition_selection(self):
        self.handshake(True)
        self.open_update()
        self.dialog.mode_combo.setCurrentIndex(self.dialog.mode_combo.findData(False))
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   side_effect=[{}, DEVICE]), patch.object(
                       self.dialog, "runtime_port_gone", return_value=True
                   ), patch("thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle") as flash:
            self.dialog.start_button.click()
            self.pump_until(lambda: self.dialog.request_id is not None)
            self.response(5, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
            self.pump_until(lambda: not self.dialog.active)
            flash.assert_called_once()
            self.assertEqual([image.key for image in flash.call_args.args[0].images],
                             ["kernel", "rootfs", "appfs"])

    def test_failed_flash_keeps_success_banner_hidden(self):
        self.handshake(True)
        self.open_update()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   side_effect=[{}, DEVICE]), patch.object(
                       self.dialog, "runtime_port_gone", return_value=True
                   ), patch("thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle",
                            side_effect=RuntimeError("Firmware write failed.")) as flash:
            self.dialog.start_button.click()
            self.pump_until(lambda: self.dialog.request_id is not None)
            self.response(5, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
            self.pump_until(lambda: not self.dialog.active)
            flash.assert_called_once()
            self.assertIn("Firmware write failed", self.dialog.status.text())
            self.assertTrue(self.dialog.result_banner.isHidden())

    def test_existing_dfu_device_blocks_reboot_and_flash(self):
        self.handshake(True)
        self.open_update()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   return_value=DEVICE), patch(
                       "thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle"
                   ) as flash:
            self.dialog.start_button.click()
            self.pump_until(lambda: not self.dialog.active)
            self.assertIn("already connected", self.dialog.status.text())
            self.assertTrue(self.dialog.result_banner.isHidden())
            self.assertFalse(any(DFU_ENTER_COMMAND.encode() in write for write in self.page.port.writes))
            flash.assert_not_called()

    def test_reboot_failure_event_stops_update(self):
        self.handshake(True)
        self.open_update()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   return_value={}), patch(
                       "thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle"
                   ) as flash:
            self.dialog.start_button.click()
            self.pump_until(lambda: self.dialog.request_id is not None)
            self.response(5, dict(ok=True, accepted="firmware_dfu"))
            event = dict(event="firmware_dfu_failed", link_session=5, reason="FW_DFU_REBOOT_FAILED")
            self.page.port.feed(encode_frame(EVENT, 5, 0, 0, json.dumps(event).encode()))
            self.assertFalse(self.dialog.active)
            self.assertIn("could not set the DFU reboot request", self.dialog.status.text())
            self.assertTrue(self.dialog.result_banner.isHidden())
            flash.assert_not_called()

    def test_handoff_timeout_reports_last_usb_state(self):
        self.handshake(True)
        self.open_update()
        with patch.object(self.dialog, "runtime_port_gone") as gone:
            for port_gone, previously_gone, detail in (
                (False, False, "stayed connected"),
                (True, True, "did not detect USB DFU"),
                (False, True, "disappeared and returned"),
            ):
                with self.subTest(detail=detail):
                    gone.return_value = port_gone
                    self.dialog.run = object()
                    self.dialog.phase = "waiting"
                    self.dialog.deadline = time.monotonic() - 1
                    self.dialog.runtime_disconnected = previously_gone
                    self.dialog.scan_finished(self.dialog.run, {}, "")
                    self.assertIn(detail, self.dialog.status.text())
                    self.assertIn("No firmware was sent.", self.dialog.status.text())
                    self.assertFalse(self.dialog.active)
                    self.assertTrue(self.dialog.result_banner.isHidden())

    def test_legacy_firmware_disables_the_update_button(self):
        self.handshake(False)
        self.assertFalse(self.page.device.action_buttons["FIRMWARE"].isEnabled())

    def test_firmware_requiring_legacy_commands_disables_the_update_button(self):
        self.response(1, dict(ok=True, protocol=1, raw_ack=True, link_session=5,
                              device="NT533", firmware="v4.0.6", firmware_dfu=True))
        self.response(2, dict(ok=True, settings=[]))
        self.response(3, dict(ok=False, error="UNKNOWN_SETTING"))
        self.assertFalse(self.page.device.firmware_update.isEnabled())


if __name__ == "__main__":
    unittest.main()
