"""Verify NT533 DFU package mapping and Virtual COM handoff without flashing."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from thermal_toolkit.core.qt import QApplication
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.firmware_update import (
    DFU_ENTER_COMMAND, flash_bundle, parse_dfu_devices, read_bundle,
)
from thermal_toolkit.features.serial_terminal.protocol import EVENT, RESPONSE, encode_frame
from test_serial_terminal import FakePort, PortInfo

DEVICE = {"1-2.3": {3: "linux", 5: "app", 8: "update_done"}}


def create_fixture(root):
    folder = Path(root) / "dfu_image"
    folder.mkdir(parents=True)
    (folder / "uImage.bin").write_bytes(b"kernel")
    (folder / "appfs.jffs2.nor.bin.raw").write_bytes(b"appfs")
    (folder.parent / "dfu-util-static.exe").touch()
    (folder.parent / "dfu.cfg").write_text('FW "6.7.8"\nkernel 1\nappfs 1\nuenv 0\n', encoding="ascii")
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
        self.assertEqual([(image.key, image.alt) for image in bundle.images], [("kernel", 3), ("appfs", 5)])
        (self.folder / "uImage.bin").unlink()
        with self.assertRaisesRegex(ValueError, "uImage.bin"):
            read_bundle(self.folder)
        (self.folder.parent / "dfu.cfg").write_text('FW 6.7.8\nuenv 1\n', encoding="ascii")
        with self.assertRaisesRegex(ValueError, "uenv"):
            read_bundle(self.folder)

    def test_dfu_device_detection_groups_partition_lines_by_usb_path(self):
        output = """
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=8, name="update_done", serial="000"
Found DFU: [07b4:0109] ver=0200, devnum=11, cfg=1, intf=0, path="1-2.3", alt=5, name="app", serial="000"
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
        self.assertEqual([args[3] for args in calls], ["3", "5", "update_done"])
        self.assertTrue(all(args[:2] == ["-p", "1-2.3"] for args in calls))
        self.assertEqual(Path(calls[0][-1]).parts, ("dfu_image", "uImage.bin"))
        self.assertEqual(calls[-1][-1], "-R")
        self.assertEqual(updates[-1][:2], (3, 3))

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
                              device="NT533", firmware_dfu=supported,
                              command_api=getattr(self, "command_api", 1)))
        self.response(2, dict(ok=True, settings=[]))
        self.response(3, dict(ok=True, recording=False, capture_busy=False))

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
        self.assertIn("uImage.bin", self.dialog.plan.toPlainText())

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

    def test_handoff_flashes_only_after_ack_and_runtime_usb_disappears(self):
        self.handshake(True)
        self.open_update()
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.scan_dfu",
                   side_effect=[{}, DEVICE, DEVICE]) as scan, patch(
                       "thermal_toolkit.features.serial_terminal.firmware_dialog.flash_bundle"
                   ) as flash:
            self.dialog.start_button.click()
            command = "EXEC firmware ENTER DFU" if self.page._command_api == 2 else DFU_ENTER_COMMAND
            self.pump_until(lambda: self.page.port.writes[-1] == f"@4 {command}\r\n".encode())
            flash.assert_not_called()
            self.assertEqual(scan.call_count, 1)
            self.assertTrue(self.dialog.result_banner.isHidden())
            self.response(4, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
            self.pump_until(lambda: scan.call_count >= 2)
            flash.assert_not_called()
            self.assertTrue(self.dialog.result_banner.isHidden())
            self.ports.return_value = []
            self.pump_until(lambda: not self.dialog.active)
            flash.assert_called_once()
            self.assertFalse(self.page._connected)
            self.assertIn("Firmware written", self.dialog.status.text())
            self.assertTrue(self.dialog.result_banner.isVisible())
            self.assertEqual(self.dialog.result_banner.title.text(), "Firmware Update Successful")
        with patch("thermal_toolkit.features.serial_terminal.firmware_dialog.QFileDialog.getExistingDirectory",
                   return_value=str(self.folder)):
            self.dialog.browse_button.click()
        self.assertTrue(self.dialog.result_banner.isHidden())

    def test_command_api2_dfu_handoff(self):
        self.command_api = 2
        self.test_handoff_flashes_only_after_ack_and_runtime_usb_disappears()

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
            self.response(4, dict(ok=True, accepted="firmware_dfu", reconnect_required=True))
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
            self.response(4, dict(ok=True, accepted="firmware_dfu"))
            event = dict(event="firmware_dfu_failed", link_session=5, reason="FW_DFU_REBOOT_FAILED")
            self.page.port.feed(encode_frame(EVENT, 4, 0, 0, json.dumps(event).encode()))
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


if __name__ == "__main__":
    unittest.main()
