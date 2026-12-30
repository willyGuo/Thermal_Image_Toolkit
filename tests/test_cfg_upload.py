"""File validation and Qt upload handshake/progress/cancel/commit behavior with fake COM."""
from datetime import datetime
import json
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from thermal_toolkit.core.qt import QApplication
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.protocol import encode_frame, RESPONSE
from thermal_toolkit.features.serial_terminal.cfg_upload import NUC_TABLE_BYTES, read_cfg, read_tdc_table
from thermal_toolkit.features.serial_terminal.tdc_calibration import TDC_TABLE_BYTES
from test_serial_terminal import FakePort, PortInfo

TARGETS = {"app_cfg": "/mnt/userdata/tiffany_thermal.cfg", "isp_cfg": "/mnt/userdata/isp_atto640_0.cfg"}
DPC_TARGET = "/mnt/userdata/thermal_op/dpc_table.bin"
NUC_TARGET = "/mnt/userdata/thermal_op"
SHADING_TARGET = f"{NUC_TARGET}/ffc_shading.bin"
TDC_FILES = {"tdc_sensor": "DCC_value.bin", "tdc_lens": "LC_value.bin"}
TDC_DEVICE_PATHS = {kind: f"{NUC_TARGET}/{name}" for kind, name in TDC_FILES.items()}
SHADING_CHECKSUM = (2166136261 * pow(16777619, NUC_TABLE_BYTES, 2**32)) & 0xFFFFFFFF
SHADING_DATA = struct.pack("<8I", 0x53434646, 1, 0x05330003, 640, 480, 7, 1,
                           SHADING_CHECKSUM ^ 1) + bytes(NUC_TABLE_BYTES)
SCHEMA = [dict(key="fps", group="Liveview", value="30", min=1, max=30, step=1, apply="restart"),
          dict(key="agc_weighted_clip_limit", group="Weighted", value="2.0", min=0, max=100, step=0.1, apply="frame")]
APP_DATA = b"fps=25\nagc_weighted_clip_limit=2.3\n"


class CfgFileTests(unittest.TestCase):
    def test_cfg_type_uses_content_even_if_renamed(self):
        with tempfile.TemporaryDirectory() as name:
            for kind, other, data in (
                ("app_cfg", "isp_cfg", b"# [INFO]\n# sensor=atto640\n tdc_sensor_enable = 0\n"),
                ("app_cfg", "isp_cfg", b"temporal_nr_strength=3\n"),
                ("app_cfg", "isp_cfg", b"spatial_nr_strength=2\n"),
                ("app_cfg", "isp_cfg", b"mesh_filter_strength=1\n"),
                ("app_cfg", "isp_cfg", b"sensor_gsk=off\n"),
                ("app_cfg", "isp_cfg", b"sensor_gfid=0xAE\n"),
                ("app_cfg", "isp_cfg", b"sensor_tint=0x0273\n"),
                ("app_cfg", "isp_cfg", b"sensor_cint=0x0000\n"),
                ("isp_cfg", "app_cfg", b"\xef\xbb\xbf[INFO]\r\nsensor=os04c10\r\n; fps=30\r\n"),
                ("isp_cfg", "app_cfg", b"[INFO]\nisp_version=0x01000200\n[NR]\nenable=1\n"),
            ):
                with self.subTest(kind=kind, data=data):
                    path = Path(name) / Path(TARGETS[other]).name
                    path.write_bytes(data)
                    self.assertEqual(read_cfg(path, kind), data)
                    with self.assertRaises(ValueError):
                        read_cfg(path, other)

    def test_unknown_or_mixed_cfg_cannot_be_sent_as_either_type(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "settings.cfg"
            for data in (b"# fps=60\nunknown=1\n", b"[INFO]\nother=1\n", b"fps=60\0",
                         b"fps=30\n[INFO]\nsensor=atto640\n", b"[INFO]\nsensor=atto640\nfps=30\n"):
                path.write_bytes(data)
                for kind in TARGETS:
                    with self.subTest(kind=kind, data=data), self.assertRaises(ValueError):
                        read_cfg(path, kind)

    def test_file_bounds_and_byte_preservation_without_schema(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "settings.CFG"
            payload = b"\xef\xbb\xbf" + APP_DATA.replace(b"\n", b"\r\n")
            path.write_bytes(payload)
            self.assertEqual(read_cfg(path, "app_cfg"), payload)
            legacy = b"fps=25\r\nunknown_setting=1\r\n"
            path.write_bytes(legacy)
            self.assertEqual(read_cfg(path, "app_cfg"), legacy)
            path.write_bytes(b"")
            with self.assertRaises(ValueError):
                read_cfg(path, "app_cfg")
            path.write_bytes(b"[INFO]\r\nsensor=atto640\r\n# \xa4\xa4\xa4\xe5\r\n")
            self.assertEqual(read_cfg(path, "isp_cfg"), path.read_bytes())
            with self.assertRaises(ValueError):
                read_cfg(path, "isp_cfg", maximum=8)


    def test_tdc_table_size_finite_values_and_upload_limit(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "calibration.bin"
            payload = struct.pack("<f", -12.5) * (TDC_TABLE_BYTES // 4)
            path.write_bytes(payload)
            self.assertEqual(read_tdc_table(path), payload)
            with self.assertRaisesRegex(ValueError, "upload limit"):
                read_tdc_table(path, TDC_TABLE_BYTES - 1)
            for invalid in (payload[:-1], payload + b"\0", struct.pack("<f", float("nan")) + payload[4:],
                            struct.pack("<f", 655351) + payload[4:]):
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    read_tdc_table(path)


class CfgQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ports = patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[PortInfo()])
        self.driver = patch.object(terminal, "QSerialPort", FakePort)
        self.ports.start()
        self.driver.start()
        self.page = terminal.SerialTerminalPage(output_root_provider=lambda: self.tmp.name)
        self.page.toggle_connection()

    def tearDown(self):
        self.page.shutdown()
        self.page.console_widget.deleteLater()
        self.page.deleteLater()
        self.app.processEvents()
        self.driver.stop()
        self.ports.stop()
        self.tmp.cleanup()

    def response(self, request, value):
        self.page.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(value).encode()))

    def handshake(self, supported=True, dpc_supported=False, nuc_supported=False, download_supported=False,
                  shading_supported=False, calibration_file_retry=False, tdc_supported=False):
        tables = dict(TDC_DEVICE_PATHS) if tdc_supported else {}
        if dpc_supported:
            tables["dpc"] = DPC_TARGET
        if nuc_supported:
            tables["nuc_kb_x8"] = NUC_TARGET
        if shading_supported:
            tables["ffc_shading"] = SHADING_TARGET
        self.response(1, dict(ok=True, protocol=1, raw_ack=True, link_session=5, device="NT533", cfg_upload=supported,
                              cfg_chunk=256, cfg_max_bytes=2097152, cfg_targets=TARGETS,
                              table_upload=bool(tables), table_targets=tables, file_download=download_supported,
                              calibration_file_retry=calibration_file_retry))
        self.response(2, dict(ok=True, settings=[dict(x) for x in SCHEMA]))
        self.response(3, dict(ok=True, recording=False, capture_busy=False))
        self.response(4, dict(ok=True, commands=[]))

    def select(self, kind="app_cfg", data=APP_DATA):
        panel = self.page.file_transfer
        panel.type_combo.setCurrentIndex(panel.type_combo.findData(kind))
        name = {"dpc": "dpc_table.bin", "ffc_shading": "ffc_shading.bin", **TDC_FILES}.get(kind, "selected.cfg")
        path = Path(self.tmp.name) / name
        path.write_bytes(data)
        panel.select_file(str(path))
        return panel, path

    def pending_file(self):
        values = [(rid, value[0]) for rid, value in self.page._pending.items() if value[0].startswith("FILE ")]
        self.assertEqual(len(values), 1)
        return values[0]

    def begin(self, kind, payload):
        rid, command = self.pending_file()
        self.assertEqual(command, f"FILE BEGIN {kind} {len(payload)} {zlib.crc32(payload)}")
        target = {**TARGETS, "dpc": DPC_TARGET, "nuc_kb_x8": NUC_TARGET, "ffc_shading": SHADING_TARGET,
                  **TDC_DEVICE_PATHS}[kind]
        self.response(rid, dict(ok=True, upload_id=89, chunk=256, path=target))

    def transfer_until_end(self, payload):
        received = bytearray()
        sequence = 0
        while True:
            rid, command = self.pending_file()
            if command.startswith("FILE END "):
                self.assertEqual(command, "FILE END 89")
                self.assertEqual(bytes(received), payload)
                return rid
            _, _, token, seq, hex_data = command.split()
            self.assertEqual((token, int(seq)), ("89", sequence))
            chunk = bytes.fromhex(hex_data)
            self.assertLessEqual(len(chunk), 256)
            received.extend(chunk)
            sequence += 1
            self.response(rid, dict(ok=True, upload_id=89, received=len(received), next_sequence=sequence))

    def test_swapped_cfg_blocks_send_but_allows_receive_and_type_correction(self):
        self.handshake(download_supported=True)
        writes = list(self.page.port.writes)
        for selected, correct, label, data in (
            ("app_cfg", "isp_cfg", "ISP CFG", b"[INFO]\nsensor=atto640\n"),
            ("isp_cfg", "app_cfg", "Application CFG", APP_DATA),
        ):
            with self.subTest(selected=selected):
                panel, _ = self.select(selected, data)
                self.assertFalse(panel.send_btn.isEnabled())
                self.assertIn(label, panel.validation_label.text())
                self.assertTrue(panel.receive_btn.isEnabled())
                panel.send_btn.click()
                self.assertEqual(self.page.port.writes, writes)
                panel.type_combo.setCurrentIndex(panel.type_combo.findData(correct))
                self.assertTrue(panel.send_btn.isEnabled())

    def test_replaced_cfg_is_rechecked_before_file_begin(self):
        self.handshake()
        panel, path = self.select()
        writes = list(self.page.port.writes)
        path.write_bytes(b"[INFO]\nsensor=atto640\n")
        panel.send_btn.click()
        self.assertFalse(self.page.uploader.active)
        self.assertEqual(self.page.port.writes, writes)
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertIn("ISP CFG", panel.validation_label.text())

    def test_application_commit_leaves_settings_to_normal_reload(self):
        self.handshake()
        panel, path = self.select()
        self.assertTrue(panel.send_btn.isEnabled())
        panel.send_btn.click()
        self.assertFalse(self.page.device.snapshot.isEnabled())
        self.assertFalse(panel.type_combo.isEnabled())
        self.begin("app_cfg", APP_DATA)
        rid = self.transfer_until_end(APP_DATA)
        self.assertLess(panel.progress.value(), 100)
        self.assertFalse(panel.cancel_btn.isEnabled())
        self.response(rid, dict(ok=True, completed="cfg_upload", upload_id=89, path=TARGETS["app_cfg"], bytes=len(APP_DATA), crc32=zlib.crc32(APP_DATA), apply="restart"))
        self.assertEqual(panel.progress.value(), 100)
        self.assertFalse(self.page.uploader.active)
        self.assertIn("Restart Liveview", panel.transfer_status.text())
        self.assertTrue(self.page.device.snapshot.isEnabled())
        self.assertFalse(self.page._pending)
        self.assertEqual(self.page.device.schema["fps"]["value"], "30")
        self.assertEqual(path.read_bytes(), APP_DATA)
        self.assertFalse(any(b"EXEC liveview RESTART" in write for write in self.page.port.writes))
        self.assertFalse((Path(self.tmp.name) / "virtual_com").exists())

    def test_invalid_application_settings_preserve_saved_cfg(self):
        self.handshake()
        payload = b"fps=60\nnuc_correction=2\n"
        panel, _ = self.select("app_cfg", payload)
        panel.send_btn.click()
        self.begin("app_cfg", payload)
        rid = self.transfer_until_end(payload)
        self.response(rid, dict(ok=False, error="CFG_INVALID_SETTING"))
        rid, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 89")
        self.response(rid, dict(ok=True, completed="upload_abort"))
        self.assertIn("saved CFG was preserved", panel.transfer_status.text())
        self.assertFalse(self.page.uploader.active)
        self.assertEqual(self.page.device.schema["fps"]["value"], "30")

    def test_isp_multichunk_uses_isp_target_and_keeps_console_free_of_hex(self):
        self.handshake()
        payload = b"\xef\xbb\xbf[INFO]\r\nsensor=atto640\r\n[GAMMA]\r\nenable=0\r\n#" + b"x" * 900 + b"\r\n"
        panel, _ = self.select("isp_cfg", payload)
        panel.send_btn.click()
        self.begin("isp_cfg", payload)
        rid = self.transfer_until_end(payload)
        self.response(rid, dict(ok=True, completed="cfg_upload", upload_id=89, path=TARGETS["isp_cfg"], bytes=len(payload), crc32=zlib.crc32(payload), apply="restart"))
        self.assertIn(TARGETS["isp_cfg"], panel.transfer_status.text())
        self.assertEqual(panel.progress.value(), 100)
        self.assertNotIn(payload[:20].hex(), self.page.console.toPlainText())
        self.assertFalse(self.page._pending)

    def test_cancel_waits_for_begin_then_aborts_without_data(self):
        self.handshake()
        panel, _ = self.select()
        panel.send_btn.click()
        panel.cancel_btn.click()
        self.begin("app_cfg", APP_DATA)
        rid, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 89")
        self.response(rid, dict(ok=True, completed="upload_abort"))
        self.assertFalse(self.page.uploader.active)
        self.assertEqual(panel.progress.value(), 0)
        self.assertFalse(any(b"FILE DATA" in write for write in self.page.port.writes))

    def test_independent_tdc_uploads_preserve_payload_and_show_apply_state(self):
        self.handshake(tdc_supported=True, download_supported=True)
        panel = self.page.file_transfer
        for kind, slope, apply, report in (
            ("tdc_sensor", 2.0, "loaded", "Loaded into Liveview"),
            ("tdc_lens", -0.75, "loaded", "Loaded into Liveview"),
        ):
            with self.subTest(kind=kind):
                panel.type_combo.setCurrentIndex(panel.type_combo.findData(kind))
                self.assertIsNone(panel.upload_source())
                self.assertFalse(panel.send_btn.isEnabled())
                payload = struct.pack("<f", slope) * (TDC_TABLE_BYTES // 4)
                self.select(kind, payload[:-1])
                self.assertFalse(panel.send_btn.isEnabled())
                panel, path = self.select(kind, payload)
                self.assertTrue(panel.send_btn.isEnabled())
                self.assertEqual(panel.destination_label.text(), TDC_DEVICE_PATHS[kind])
                self.assertEqual(panel.upload_source(), path)
                panel.send_btn.click()
                self.begin(kind, payload)
                rid = self.transfer_until_end(payload)
                self.response(rid, dict(ok=True, completed="tdc_table_upload", upload_id=89,
                                        path=TDC_DEVICE_PATHS[kind], bytes=len(payload),
                                        crc32=zlib.crc32(payload), apply=apply))
                self.assertEqual(panel.progress.value(), 100)
                self.assertIn(report, panel.transfer_status.text())
        panel.type_combo.setCurrentIndex(panel.type_combo.findData("tdc_sensor"))
        self.assertEqual(panel.upload_source().name, "DCC_value.bin")

    def test_tdc_receive_requires_download_support(self):
        self.handshake(tdc_supported=True, download_supported=False)
        panel = self.page.file_transfer
        for kind in TDC_FILES:
            panel.type_combo.setCurrentIndex(panel.type_combo.findData(kind))
            self.assertFalse(panel.receive_btn.isEnabled())

    def test_tdc_transfer_requires_an_advertised_target(self):
        self.handshake(dpc_supported=True, download_supported=True)
        panel, _ = self.select("tdc_sensor", bytes(TDC_TABLE_BYTES))
        self.assertFalse(panel.receive_btn.isEnabled())
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertIn("unavailable", panel.destination_label.text())

    def test_dpc_upload_reloads_liveview(self):
        self.handshake(dpc_supported=True)
        payload = bytes.fromhex("04800700ffff0000").ljust(16384, b"\0")
        panel, _ = self.select("dpc", payload[:-1])
        self.assertFalse(panel.send_btn.isEnabled())
        panel, path = self.select("dpc", payload)
        self.assertTrue(panel.send_btn.isEnabled())
        self.assertEqual(panel.destination_label.text(), DPC_TARGET)
        panel.send_btn.click()
        self.begin("dpc", payload)
        rid = self.transfer_until_end(payload)
        self.response(rid, dict(ok=True, completed="dpc_upload", upload_id=89, path=DPC_TARGET,
                                bytes=len(payload), crc32=zlib.crc32(payload), apply="loaded"))
        self.assertEqual(panel.progress.value(), 100)
        self.assertIn("Loaded into Liveview", panel.transfer_status.text())
        self.assertTrue(self.page.device.snapshot.isEnabled())
        self.assertEqual(path.read_bytes(), payload)

    def test_dpc_upload_reports_saved_with_reload_status(self):
        self.handshake(dpc_supported=True)
        payload = bytes.fromhex("04800700ffff0000").ljust(16384, b"\0")
        for apply, expected in (
            ("reload_failed", "Could not confirm Liveview reload"),
            ("next_liveview", "Will load when Liveview starts"),
        ):
            with self.subTest(apply=apply):
                panel, _ = self.select("dpc", payload)
                panel.send_btn.click()
                self.begin("dpc", payload)
                rid = self.transfer_until_end(payload)
                self.response(rid, dict(ok=True, completed="dpc_upload", upload_id=89, path=DPC_TARGET,
                                        bytes=len(payload), crc32=zlib.crc32(payload), apply=apply))
                self.assertIn(f"Saved: {DPC_TARGET}", panel.transfer_status.text())
                self.assertIn(expected, panel.transfer_status.text())

    def test_table_upload_rejects_unsupported_apply_confirmation(self):
        self.handshake(dpc_supported=True)
        payload = bytes.fromhex("04800700ffff0000").ljust(16384, b"\0")
        panel, _ = self.select("dpc", payload)
        panel.send_btn.click()
        self.begin("dpc", payload)
        rid = self.transfer_until_end(payload)
        self.response(rid, dict(ok=True, completed="dpc_upload", upload_id=89, path=DPC_TARGET,
                                bytes=len(payload), crc32=zlib.crc32(payload), apply="next_nuc_or_restart"))
        self.assertFalse(self.page.uploader.active)
        self.assertIn("Invalid device file apply confirmation", panel.transfer_status.text())
        self.assertNotIn("Saved:", panel.transfer_status.text())

    def test_missing_dpc_upload_target_keeps_controls_unavailable(self):
        self.handshake()
        panel, _ = self.select("dpc", b"\0" * 16384)
        self.assertTrue(panel.size_valid)
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertFalse(panel.receive_btn.isEnabled())

    def test_ffc_shading_upload_verifies_format_then_sends_exact_bytes(self):
        self.handshake(download_supported=True, shading_supported=True)
        panel, _ = self.select("ffc_shading", SHADING_DATA[:-1] + b"\1")
        self.assertEqual(panel.destination_label.text(), SHADING_TARGET)
        self.assertTrue(panel.receive_btn.isEnabled())
        panel.send_btn.click()
        self.assertFalse(self.page.uploader.active)
        self.assertIn("checksum mismatch", panel.transfer_status.text())
        panel, _ = self.select("ffc_shading", SHADING_DATA)
        panel.send_btn.click()
        self.begin("ffc_shading", SHADING_DATA)
        request = self.transfer_until_end(SHADING_DATA)
        self.response(request, dict(ok=True, completed="ffc_shading_upload", upload_id=89,
                                    path=SHADING_TARGET, bytes=len(SHADING_DATA),
                                    crc32=zlib.crc32(SHADING_DATA), apply="loaded"))
        self.assertEqual(panel.progress.value(), 100)
        self.assertIn("Loaded into Liveview", panel.transfer_status.text())

    def test_nuc_sends_k_then_b_as_one_transaction(self):
        self.handshake(nuc_supported=True)
        panel = self.page.file_transfer
        panel.type_combo.setCurrentIndex(panel.type_combo.findData("nuc_kb_x8"))
        k_path = Path(self.tmp.name) / "K_q7.bin"
        b_path = Path(self.tmp.name) / "B_x8.bin"
        k = b"\x80\0" * (NUC_TABLE_BYTES // 2)
        b = b"\xff\xff" * (NUC_TABLE_BYTES // 2)
        k_path.write_bytes(k)
        b_path.write_bytes(b)
        panel.select_file(k_path)
        self.assertFalse(panel.send_btn.isEnabled())
        panel.select_b_file(k_path)
        self.assertFalse(panel.send_btn.isEnabled())
        legacy = b_path.with_name("B.bin")
        legacy.write_bytes(b)
        panel.select_b_file(legacy)
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertIn("B_x8.bin", panel.validation_label.text())
        panel.select_b_file(b_path)
        self.assertTrue(panel.send_btn.isEnabled())
        k_path.write_bytes(b"\x00\x40" + k[2:])
        panel.send_btn.click()
        self.assertFalse(self.page._pending)
        self.assertIn("NT533 Q7", panel.transfer_status.text())
        k_path.write_bytes(k)
        panel.send_btn.click()
        self.begin("nuc_kb_x8", k + b)
        rid = self.transfer_until_end(k + b)
        self.response(rid, dict(ok=True, completed="nuc_kb_upload", upload_id=89, path=NUC_TARGET,
                                bytes=len(k + b), crc32=zlib.crc32(k + b), apply="loaded"))
        self.assertEqual(panel.progress.value(), 100)
        self.assertIn("K_q7.bin and B_x8.bin", panel.transfer_status.text())
        self.assertIn("Loaded into Liveview", panel.transfer_status.text())
        self.assertFalse(self.page._pending)

    def receive_until_done(self, kind, target, data, *, retry=False):
        panel = self.page.file_transfer
        if not retry:
            panel.type_combo.setCurrentIndex(panel.type_combo.findData(kind))
            self.assertTrue(panel.receive_btn.isEnabled())
            panel.receive_btn.click()
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertFalse(self.page.device.snapshot.isEnabled())
        rid, command = self.pending_file()
        self.assertEqual(command, f"FILE GET {kind}")
        self.response(rid, dict(ok=True, download_id=67, path=target, bytes=len(data), chunk=1024))
        for sequence, offset in enumerate(range(0, len(data), 1024)):
            rid, command = self.pending_file()
            self.assertEqual(command, f"FILE READ 67 {sequence}")
            block = data[offset:offset + 1024]
            self.response(rid, dict(ok=True, download_id=67, sequence=sequence,
                                    received=offset + len(block), hex=block.hex()))
        rid, command = self.pending_file()
        self.assertEqual(command, "FILE DONE 67")
        return rid

    @patch("thermal_toolkit.features.serial_terminal.file_download.datetime")
    def test_download_saves_device_files_and_publishes_result_folder(self, clock):
        clock.now.return_value = datetime(2026, 11, 27, 16, 55, 56)
        self.handshake(dpc_supported=True, nuc_supported=True, download_supported=True,
                       shading_supported=True, tdc_supported=True)
        panel = self.page.file_transfer
        directories = []
        self.page.result_saved.connect(directories.append)
        k = b"\x80\0" * (NUC_TABLE_BYTES // 2)
        b = b"\xff\xff" * (NUC_TABLE_BYTES // 2)
        samples = (
            ("app_cfg", TARGETS["app_cfg"], {"tiffany_thermal.cfg": b"\xef\xbb\xbffps=25\r\n"}),
            ("isp_cfg", TARGETS["isp_cfg"], {"isp_atto640_0.cfg": b"[INFO]\r\nsensor=atto640\r\n"}),
            ("dpc", DPC_TARGET, {"dpc_table.bin": bytes(range(256)) * 64}),
            ("nuc_kb_x8", NUC_TARGET, {"K_q7.bin": k, "B_x8.bin": b}),
            ("ffc_shading", SHADING_TARGET, {"ffc_shading.bin": SHADING_DATA}),
            ("tdc_sensor", TDC_DEVICE_PATHS["tdc_sensor"],
             {"DCC_value.bin": struct.pack("<f", 2.5) * (TDC_TABLE_BYTES // 4)}),
            ("tdc_lens", TDC_DEVICE_PATHS["tdc_lens"],
             {"LC_value.bin": struct.pack("<f", -0.75) * (TDC_TABLE_BYTES // 4)}),
        )
        for kind, target, files in samples:
            with self.subTest(kind=kind):
                data = b"".join(files.values())
                rid = self.receive_until_done(kind, target, data)
                count = len(directories)
                self.response(rid, dict(ok=True, completed="file_download", download_id=67,
                                        bytes=len(data), crc32=zlib.crc32(data)))
                self.assertEqual(len(directories), count + 1)
                directory = Path(directories[-1])
                self.assertEqual(directory.parent, Path(self.tmp.name) / "virtual_com")
                self.assertEqual(directory.name, f"download_20261127_165556_{kind}")
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, files)
                self.assertEqual(panel.progress.value(), 100)
                self.assertTrue(panel.receive_btn.isEnabled())
                self.assertTrue(self.page.device.snapshot.isEnabled())
        self.assertEqual(len(set(directories)), len(samples))
        new_cfg = b"fps=30\n"
        rid = self.receive_until_done("app_cfg", TARGETS["app_cfg"], new_cfg)
        self.response(rid, dict(ok=True, completed="file_download", download_id=67,
                                bytes=len(new_cfg), crc32=zlib.crc32(new_cfg)))
        self.assertEqual(Path(directories[-1]).name, "download_20261127_165556_app_cfg_01")
        self.assertEqual((Path(directories[-1]) / "tiffany_thermal.cfg").read_bytes(), new_cfg)
        self.assertEqual((Path(directories[0]) / "tiffany_thermal.cfg").read_bytes(),
                         samples[0][2]["tiffany_thermal.cfg"])
        self.assertNotIn("FILE READ ", self.page.console.toPlainText())

    def test_bad_download_crc_and_cancel_do_not_publish_files(self):
        self.handshake(download_supported=True)
        panel = self.page.file_transfer
        directories = []
        self.page.result_saved.connect(directories.append)
        rid = self.receive_until_done("app_cfg", TARGETS["app_cfg"], APP_DATA)
        self.response(rid, dict(ok=True, completed="file_download", download_id=67,
                                bytes=len(APP_DATA), crc32=zlib.crc32(APP_DATA) ^ 1))
        self.assertIn("CRC verification", panel.transfer_status.text())
        panel.receive_btn.click()
        panel.cancel_btn.click()
        rid, _ = self.pending_file()
        self.response(rid, dict(ok=True, download_id=68, path=TARGETS["app_cfg"], bytes=len(APP_DATA), chunk=1024))
        rid, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 68")
        self.response(rid, dict(ok=True, completed="download_abort"))
        self.assertFalse(self.page.downloader.active)
        self.assertEqual(directories, [])
        self.assertFalse((Path(self.tmp.name) / "virtual_com").exists())

    def test_tdc_receive_rejects_invalid_coefficients_even_with_valid_crc(self):
        self.handshake(tdc_supported=True, download_supported=True)
        data = struct.pack("<f", float("nan")) + bytes(TDC_TABLE_BYTES - 4)
        rid = self.receive_until_done("tdc_lens", TDC_DEVICE_PATHS["tdc_lens"], data)
        self.response(rid, dict(ok=True, completed="file_download", download_id=67,
                                bytes=len(data), crc32=zlib.crc32(data)))
        self.assertIn("finite", self.page.file_transfer.transfer_status.text())
        self.assertFalse(self.page.downloader.active)
        self.assertFalse((Path(self.tmp.name) / "virtual_com").exists())

    def test_failed_second_pc_write_removes_both_download_files(self):
        self.handshake(nuc_supported=True, download_supported=True)
        directories = []
        self.page.result_saved.connect(directories.append)
        data = b"\x80\0" * NUC_TABLE_BYTES
        rid = self.receive_until_done("nuc_kb_x8", NUC_TARGET, data)
        with patch("thermal_toolkit.features.serial_terminal.file_download.os.fsync",
                   side_effect=(None, OSError("disk full"))):
            self.response(rid, dict(ok=True, completed="file_download", download_id=67,
                                    bytes=len(data), crc32=zlib.crc32(data)))
        self.assertIn("disk full", self.page.file_transfer.transfer_status.text())
        self.assertEqual(directories, [])
        self.assertEqual(list((Path(self.tmp.name) / "virtual_com").iterdir()), [])

    def test_device_rejection_aborts_and_disconnect_clears_inflight_data(self):
        self.handshake()
        panel, _ = self.select()
        panel.send_btn.click()
        self.begin("app_cfg", APP_DATA)
        rid, _ = self.pending_file()
        self.response(rid, dict(ok=False, error="UPLOAD_WRITE_FAILED"))
        rid, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 89")
        self.response(rid, dict(ok=True, completed="upload_abort"))
        self.assertIn("UPLOAD_WRITE_FAILED", panel.transfer_status.text())
        self.assertEqual(panel.progress.value(), 0)
        panel.send_btn.click()
        self.begin("app_cfg", APP_DATA)
        self.page.disconnect_port()
        self.assertFalse(self.page.uploader.active)
        self.assertEqual(self.page.uploader.data, b"")
        self.assertFalse(panel.send_btn.isEnabled())

    def test_legacy_capability_and_capture_busy_block_sending(self):
        self.handshake(supported=False)
        panel, _ = self.select()
        self.assertTrue(panel.size_valid)
        self.assertFalse(panel.send_btn.isEnabled())
        panel.configure(dict(cfg_upload=True, cfg_targets=TARGETS))
        self.page.device.set_capture_active(True)
        self.page._sync_control_pending()
        self.assertFalse(panel.send_btn.isEnabled())

    def test_upload_timeout_disconnects_instead_of_replaying_mutation(self):
        self.handshake()
        panel, _ = self.select()
        panel.send_btn.click()
        rid, command = self.pending_file()
        self.page._pending[rid] = (command, time.monotonic() - 20, False)
        before = len(self.page.port.writes)
        self.page._check_timeouts()
        self.assertFalse(self.page._connected)
        self.assertFalse(self.page.uploader.active)
        self.assertEqual(before, len(self.page.port.writes))
        self.assertIn("timed out", panel.transfer_status.text())

    def test_dpc_upload_lost_chunk_reply_restarts_before_commit(self):
        self.handshake(dpc_supported=True, calibration_file_retry=True)
        data = bytes(16384)
        panel, _ = self.select("dpc", data)
        panel.send_btn.click()
        self.begin("dpc", data)
        request, command = self.pending_file()
        self.assertTrue(command.startswith("FILE DATA 89 0 "))
        self.page._pending[request] = (command, time.monotonic() - 20, False)
        self.page._check_timeouts()
        abort_request, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 89")
        self.response(request, dict(ok=True, upload_id=89, received=256, next_sequence=1))
        self.response(abort_request, dict(ok=True, completed="upload_abort"))
        self.begin("dpc", data)
        final_request = self.transfer_until_end(data)
        self.response(final_request, dict(ok=True, upload_id=89, path=DPC_TARGET, completed="dpc_upload",
                                          bytes=len(data), crc32=zlib.crc32(data), apply="loaded"))
        self.assertIn("Saved:", panel.transfer_status.text())
        self.assertEqual(sum(b" FILE END " in command for command in self.page.port.writes), 1)

    def test_dpc_download_crc_mismatch_restarts_once_without_publishing_partial_file(self):
        self.handshake(dpc_supported=True, download_supported=True, calibration_file_retry=True)
        data = bytes(16384)
        directories = []
        self.page.result_saved.connect(directories.append)
        request = self.receive_until_done("dpc", DPC_TARGET, data)
        self.response(request, dict(ok=True, completed="file_download", download_id=67,
                                    bytes=len(data), crc32=zlib.crc32(data) ^ 1))
        abort_request, command = self.pending_file()
        self.assertEqual(command, "FILE ABORT 67")
        self.assertEqual(directories, [])
        self.response(abort_request, dict(ok=True, completed="upload_abort"))
        request = self.receive_until_done("dpc", DPC_TARGET, data, retry=True)
        self.response(request, dict(ok=True, completed="file_download", download_id=67,
                                    bytes=len(data), crc32=zlib.crc32(data)))
        self.assertEqual(len(directories), 1)
        self.assertEqual((Path(directories[0]) / "dpc_table.bin").read_bytes(), data)

    def test_dpc_upload_commit_timeout_does_not_reinstall_table(self):
        self.handshake(dpc_supported=True, calibration_file_retry=True)
        data = bytes(16384)
        panel, _ = self.select("dpc", data)
        panel.send_btn.click()
        self.begin("dpc", data)
        request = self.transfer_until_end(data)
        command, _, quiet = self.page._pending[request]
        self.page._pending[request] = (command, time.monotonic() - 130, quiet)
        port = self.page.port
        before = len(port.writes)
        self.page._check_timeouts()
        self.assertFalse(self.page._connected)
        self.assertEqual(len(port.writes), before)


if __name__ == "__main__":
    unittest.main()
