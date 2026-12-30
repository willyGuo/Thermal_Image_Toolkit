"""Framed RAW reception, disk failures and end-to-end Qt fake-port integration."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtTest import QTest
from thermal_toolkit.features.serial_terminal.protocol import (
    Frame, FrameParser, ProtocolFault, encode_frame, RESPONSE, EVENT, RAW_BEGIN, RAW_DATA, RAW_END,
)
from thermal_toolkit.features.serial_terminal.raw_receiver import RawReceiver
from thermal_toolkit.core.qt import QApplication, Qt
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.commands import decode_command
from test_serial_terminal import FakePort, PortInfo


def js(value):
    return json.dumps(value).encode()


def raw_frames(transfer=7, name="snapshot_0001_corrected_raw16_2x2.raw", session=1, link=5, request=5):
    # Includes values above the nominal RAW12 range; transport must preserve all bits.
    data = b"\0\0\xff\x0f\x60\xea\xff\xff"
    metadata = {"kind": "snapshot", "stage": "corrected", "filename": name,
                "session_id": session, "link_session": link, "width": 2, "height": 2,
                "bytes": len(data), "format": "u16le", "container_bits": 16, "sensor_bits": 12,
                "timestamp_us": 1234, "frame_index": 1}
    return data, [Frame(RAW_BEGIN, request, transfer, 0, js(metadata)),
                  Frame(RAW_DATA, request, transfer, 1, data[:3]),
                  Frame(RAW_DATA, request, transfer, 2, data[3:]),
                  Frame(RAW_END, request, transfer, 3, js({"bytes": len(data), "crc32": zlib.crc32(data)}))]


def runtime_settings(gamma="0", shutter="unknown"):
    return [dict(key=key, group=group, value=value, min=0, max=1, step=1,
                 apply="runtime_only", persistent=False)
            for key, group, value in (("gamma", "Display", gamma), ("shutter", "Shutter", shutter))]


class ProtocolTests(unittest.TestCase):
    def test_every_byte_boundary_and_binary_magic(self):
        payload = bytes(range(256)) + b"NVC1\r\n\0"
        wire = encode_frame(RAW_DATA, 4, 9, 2, payload)
        for split in range(len(wire) + 1):
            parser = FrameParser()
            result = parser.feed(wire[:split]) + parser.feed(wire[split:])
            self.assertEqual(result, [Frame(RAW_DATA, 4, 9, 2, payload)])
        parser = FrameParser()
        parts = []
        for byte in b"[CDC Echo] hello\r\n" + wire + wire:
            parts.extend(parser.feed(bytes([byte])))
        self.assertEqual(b"".join(x for x in parts if isinstance(x, bytes)), b"[CDC Echo] hello\r\n")
        self.assertEqual([x.payload for x in parts if isinstance(x, Frame)], [payload, payload])

    def test_crc_resynchronization_and_bounded_length(self):
        wire = bytearray(encode_frame(RAW_DATA, 1, 2, 1, b"abc"))
        wire[-1] ^= 1
        good = encode_frame(RESPONSE, 3, 0, 0, b'{"ok":true}')
        result = FrameParser().feed(wire + good)
        self.assertIsInstance(result[0], ProtocolFault)
        self.assertEqual(result[0].transfer_id, 2)
        self.assertEqual(result[0].kind, RAW_DATA)
        self.assertEqual(result[0].request_id, 1)
        self.assertTrue(result[0].payload_crc)
        self.assertEqual(result[-1].request_id, 3)
        wire[20:24] = b"\xff" * 4
        parser = FrameParser()
        result = parser.feed(wire + good)
        self.assertTrue(any(isinstance(x, ProtocolFault) for x in result))
        self.assertEqual(result[-1].request_id, 3)
        self.assertEqual(parser.buffer, b"")

    def test_short_raw_payload_does_not_swallow_next_status_frame(self):
        incomplete = encode_frame(RAW_DATA, 4, 9, 25, bytes(range(256)))[:-16]
        status = encode_frame(RESPONSE, 6, 0, 0, b'{"ok":true,"recording":false}')
        parser = FrameParser()
        self.assertEqual(parser.feed(incomplete), [])
        result = parser.feed(status)
        self.assertEqual(result[0].transfer_id, 9)
        self.assertIn("packet 25", result[0].message)
        self.assertEqual(result[1], Frame(RESPONSE, 6, 0, 0, b'{"ok":true,"recording":false}'))


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Thermal_RAW_Results"
        self.acks, self.saved = [], []
        self.receiver = RawReceiver(lambda *args: self.acks.append(args), lambda *args: self.saved.append(args), lambda *args: None)

    def tearDown(self):
        self.receiver.abort()
        self.tmp.cleanup()

    def feed(self, frames):
        for frame in frames:
            self.receiver.accept(frame, str(self.root), {"agc_weighted_clip_limit": "2.0"})

    def test_recording_stop_cleans_partial_and_preserves_reason(self):
        _, frames = raw_frames(name="frame_000029_original.raw")
        metadata = dict(frames[0].json(), kind="recording")
        self.feed([Frame(RAW_BEGIN, frames[0].request_id, 7, 0, js(metadata)), frames[1]])
        self.assertEqual(len(list(self.root.rglob("*.part"))), 1)
        self.receiver.event({"event": "recording", "session_id": 1, "link_session": 5,
                             "active": False, "saved": 29, "target": 30, "reason": "USB CDC write failed"})
        self.assertFalse(list(self.root.rglob("*.part")))
        manifest = json.loads(next(self.root.rglob("manifest.json")).read_text())
        self.assertEqual(manifest["interrupted_reason"], "USB CDC write failed")

    def test_full_file_ack_after_commit_and_session_metadata(self):
        data, frames = raw_frames()
        self.feed(frames[:-1])
        self.assertEqual(self.acks, [])
        self.assertEqual(list(self.root.rglob("*.raw")), [])
        self.feed(frames[-1:])
        self.assertEqual(self.acks, [(7, True)])
        directory, filename = map(Path, self.saved[0])
        self.assertEqual(filename.read_bytes(), data)
        self.assertEqual(directory.parent, (self.root / "virtual_com").resolve())
        self.assertEqual(list(directory.glob("*.part")), [])
        manifest = json.loads((directory / "manifest.json").read_text())
        self.assertEqual(manifest["files_saved"], 1)
        self.assertEqual(manifest["settings"]["agc_weighted_clip_limit"], "2.0")
        metadata = json.loads((directory / "frames.jsonl").read_text())
        self.assertEqual(metadata["crc32"], zlib.crc32(data))
        self.receiver.event({"event": "snapshot_complete", "session_id": 1, "link_session": 5, "ok": True})
        self.assertEqual(json.loads((directory / "manifest.json").read_text())["state"], "complete")
        _, next_frames = raw_frames(transfer=8, name="snapshot_0001_input_raw16_2x2.raw")
        self.feed(next_frames)
        self.assertEqual(len(list((self.root / "virtual_com").iterdir())), 1)
        self.assertEqual(len(list(directory.glob("*.raw"))), 2)

    def test_retired_capture_stage_is_rejected_before_creating_files(self):
        for transfer, kind in enumerate(("snapshot", "recording"), start=7):
            with self.subTest(kind=kind):
                _, frames = raw_frames(transfer=transfer)
                metadata = dict(frames[0].json(), kind=kind, stage="dns")
                begin = Frame(RAW_BEGIN, frames[0].request_id, transfer, 0, js(metadata))
                with self.assertRaisesRegex(ValueError, "Invalid RAW session metadata"):
                    self.feed([begin])
                self.assertEqual(self.acks[-1], (transfer, False))
                self.assertIsNone(self.receiver.current)
                self.assertFalse(self.root.exists())

    def test_sequence_crc_size_filename_errors_and_disconnect_remove_partial(self):
        _, frames = raw_frames()
        self.feed(frames[:1])
        bad = Frame(RAW_DATA, 4, 7, 9, b"abc")
        with self.assertRaises(ValueError):
            self.feed([bad])
        self.assertEqual(self.acks[-1], (7, False))
        self.assertEqual(list(self.root.rglob("*.part")), [])
        self.feed(frames[:2])
        self.receiver.abort()
        self.assertEqual(list(self.root.rglob("*.part")), [])
        self.assertEqual(list(self.root.rglob("*.raw")), [])
        for name in ("../outside.raw", "C:\\outside.raw", "CON.raw", "snapshot_bad.raw:ads", "snapshot_a.raw."):
            _, bad_frames = raw_frames(name=name)
            with self.assertRaises(ValueError):
                self.feed(bad_frames[:1])
        self.feed(frames[:-1])
        with self.assertRaises(ValueError):
            self.feed([Frame(RAW_END, 4, 7, 3, js({"bytes": 8, "crc32": 0}))])
        self.assertEqual(list(self.root.rglob("*.raw")), [])

    def test_disk_sync_failure_nacks_and_preserves_existing_file(self):
        data, frames = raw_frames()
        self.feed(frames)
        filename = Path(self.saved[0][1])
        with self.assertRaises(ValueError):
            self.feed(frames[:1])
        self.assertEqual(filename.read_bytes(), data)
        _, more = raw_frames(transfer=8, name="snapshot_0002_input_raw16_2x2.raw")
        self.feed(more[:-1])
        with patch("thermal_toolkit.features.serial_terminal.raw_receiver.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.feed(more[-1:])
        self.assertEqual(self.acks[-1], (8, False))
        self.assertEqual(len(list(self.root.rglob("*.raw"))), 1)
        self.assertEqual(list(self.root.rglob("*.part")), [])

    def test_recording_retry_discards_partial_without_interrupting_manifest(self):
        data, frames = raw_frames(name="frame_000001_corrected.raw")
        metadata = dict(frames[0].json(), kind="recording")
        frames[0] = Frame(RAW_BEGIN, frames[0].request_id, 7, 0, js(metadata))
        self.feed(frames[:2])
        manifest_path = next(self.root.rglob("manifest.json"))
        before = manifest_path.read_bytes()
        self.receiver.retry(7)
        self.assertEqual(manifest_path.read_bytes(), before)
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertEqual(self.acks, [])
        self.feed([Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in frames])
        self.assertEqual(self.acks, [(8, True)])
        self.assertEqual(next(self.root.rglob("*.raw")).read_bytes(), data)
        self.assertEqual(len(list(self.root.rglob("manifest.json"))), 1)
        self.assertEqual(json.loads(manifest_path.read_text())["files_saved"], 1)


class QtProtocolTests(unittest.TestCase):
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
        until = time.monotonic() + 3
        while not self.page.shutdown() and time.monotonic() < until:
            self.app.processEvents()
        self.page.console_widget.deleteLater()
        self.page.deleteLater()
        self.app.processEvents()
        self.driver.stop()
        self.ports.stop()
        self.tmp.cleanup()

    def response(self, request, value):
        self.page.port.feed(encode_frame(RESPONSE, request, 0, 0, js(value)))

    def handshake(self, *, nuc_calibration=False, bpr_capture=False, firmware=None, initial_status=None,
                  record_crc_retry=False, ffc_raw_capture=False, snapshot_crc_retry=False, tdc_temperature=False, sensor_vtemp=False,
                  bpr_crc_retry=False, nuc_crc_retry=False, sensor_commands=(), nuc_unpatched=True, joint=False):
        hello = {"ok": True, "protocol": 1, "raw_ack": True, "link_session": 5, "device": "NT533"}
        if tdc_temperature:
            hello.update(sensor_temperature=True, lens_temperature=True)
        if sensor_vtemp:
            hello["sensor_vtemp"] = True
        if record_crc_retry:
            hello["record_crc_retry"] = True
        if ffc_raw_capture:
            hello["ffc_raw_capture"] = True
        if snapshot_crc_retry:
            hello["snapshot_crc_retry"] = True
        if bpr_crc_retry:
            hello["bpr_crc_retry"] = True
        if nuc_crc_retry:
            hello["nuc_crc_retry"] = True
        if firmware is not None:
            hello["firmware"] = firmware
        if bpr_capture:
            hello.update(bpr_capture=True, width=640, height=480, sensor_bits=12,
                         table_upload=True, table_targets={"dpc": "/mnt/userdata/thermal_op/dpc_table.bin"})
        if nuc_calibration:
            hello.update(nuc_raw_calibration=True, width=640, height=480, container_bits=16, table_upload=True)
            if nuc_unpatched:
                hello["nuc_unpatched_raw"] = True
            if joint:
                hello["nuc_bpr_calibration"] = True
            hello.setdefault("table_targets", {})["nuc_kb_x8"] = "/mnt/userdata/thermal_op"
        self.response(1, hello)
        schema = [{"key": "agc_weighted_clip_limit", "group": "Weighted", "value": "2.0",
                   "min": 0, "max": 100, "step": 0.1, "apply": "frame"}]
        schema += runtime_settings()
        self.response(2, {"ok": True, "settings": schema})
        self.response(3, {"ok": True, "liveview": True, "recording": False, "capture_busy": False,
                          **(initial_status or {})})
        self.assertEqual(self.page.port.writes[-1], b"@4 LIST sensor commands\r\n")
        self.response(4, {"ok": True, "commands": list(sensor_commands)})
        self.assertTrue(self.page.device.snapshot.isEnabled())

    def pump_until(self, predicate, timeout=3):
        until = time.monotonic() + timeout
        while not predicate() and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(predicate())

    def test_fixed_commands_connect_without_version_negotiation_and_reject_retired_forms(self):
        self.handshake(tdc_temperature=True)
        p = self.page
        self.assertEqual(p.port.writes[:4], [
            b"@1 HELLO\r\n", b"@2 LIST system settings\r\n",
            b"@3 GET system status\r\n", b"@4 LIST sensor commands\r\n",
        ])
        writes = list(p.port.writes)
        for command in ("STATUS", "LIST", "HELP", "GET fps", "SET fps 60", "NUC START",
                        "RECORD STOP", "GAMMA 1", "SHUTTER OPEN", "FIRMWARE ENTER_DFU"):
            self.assertFalse(p.send_command(command))
            self.assertEqual(p.port.writes, writes)
        self.assertTrue(p.send_command("GET nuc status"))
        self.assertEqual(p.port.writes[-1], b"@5 GET nuc status\r\n")

    def test_gui_schema_settings_raw_file_and_saved_signal(self):
        self.handshake()
        p = self.page
        p.device.value.setValue(2.3)
        p.device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@5 SET weighted_mapping clip_limit 2.3\r\n")
        self.response(5, {"ok": True, "key": "agc_weighted_clip_limit", "value": "2.3", "apply": "frame"})
        self.assertFalse(self.page._pending)
        p.device.snapshot.click()
        self.assertEqual(p.port.writes[-1], b"@6 EXEC raw SNAPSHOT all\r\n")
        self.response(6, {"ok": True, "accepted": "snapshot"})
        directories = []
        p.result_saved.connect(directories.append)
        data, frames = raw_frames(request=6)
        for frame in frames:
            wire = encode_frame(frame.kind, frame.request_id, frame.transfer_id, frame.sequence, frame.payload)
            for offset in range(0, len(wire), 11):
                p.port.feed(wire[offset:offset + 11])
        self.pump_until(lambda: b"@0 ACK 7 OK\r\n" in p.port.writes)
        self.assertEqual(len(directories), 1)
        files = list(Path(directories[0]).glob("*.raw"))
        self.assertEqual(files[0].read_bytes(), data)
        self.assertNotIn("\ufffd", p.console.toPlainText())
        p.port.feed(encode_frame(EVENT, 6, 0, 0, js({"event": "snapshot_complete", "session_id": 1, "link_session": 5, "ok": True})))
        self.assertFalse(p.device.capture_active)
        self.assertIn("Snapshot saved", p.device.capture_status.text())

    def finish_snapshot(self, **status):
        # Windows can lock manifest.json while the writer atomically replaces it.
        # Wait for the real completion handler to finish before opening the file.
        finished = threading.Event()
        handle = RawReceiver.event

        def complete(receiver, event):
            directory = handle(receiver, event)
            if event.get("event") == "snapshot_complete":
                finished.set()
            return directory

        event = dict(event="snapshot_complete", session_id=1, link_session=5, **status)
        with patch.object(RawReceiver, "event", complete):
            self.page.port.feed(encode_frame(EVENT, 5, 0, 0, js(event)))
            self.pump_until(finished.is_set)
        manifest = next(Path(self.tmp.name).rglob("manifest.json"))
        self.assertEqual(json.loads(manifest.read_text())["state"], "complete" if status["ok"] else "failed")
        return manifest

    def test_ffc_reference_button_saves_four_pairs_in_one_snapshot(self):
        p = self.page
        button = p.device.action_buttons["EXEC ffc RUN RAW"]
        self.assertFalse(button.isEnabled())
        self.handshake(ffc_raw_capture=True)
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertEqual(p.port.writes[-1], b"@5 EXEC ffc RUN RAW\r\n")
        self.assertFalse(button.isEnabled())
        self.response(5, {"ok": True, "accepted": "ffc_raw"})
        self.assertTrue(p.device.capture_active)
        self.assertFalse(p.device.stop.isEnabled())
        expected = {}
        transfer = 10
        for sample in range(1, 5):
            for stage in ("ffc_original", "ffc_input"):
                name = f"snapshot_0001_{stage}_{sample:02d}_raw16_2x2.raw"
                data, frames = raw_frames(transfer=transfer, name=name)
                frames[0] = Frame(RAW_BEGIN, 5, transfer, 0, js(dict(
                    frames[0].json(), stage=stage, frame_index=sample, timestamp_us=sample * 33_333)))
                for frame in frames:
                    p.port.feed(encode_frame(frame.kind, 5, transfer, frame.sequence, frame.payload))
                self.pump_until(lambda: f"@0 ACK {transfer} OK\r\n".encode() in p.port.writes)
                expected[name] = data
                transfer += 1
        manifest = self.finish_snapshot(ok=True, ffc_calibration_ok=False, saved=8, target=8)
        self.assertFalse(p.device.capture_active)
        self.assertTrue(button.isEnabled())
        self.assertIn("FFC calibration reported a failure", p.device.capture_status.text())
        self.assertEqual({f.name: f.read_bytes() for f in manifest.parent.glob("*.raw")}, expected)

    def test_ffc_reference_crc_failure_cleans_partial_and_reports_failure(self):
        self.handshake(ffc_raw_capture=True, snapshot_crc_retry=True)
        p = self.page
        p.device.action_buttons["EXEC ffc RUN RAW"].click()
        self.response(5, {"ok": True, "accepted": "ffc_raw"})
        _, frames = raw_frames(name="snapshot_0001_ffc_original_01_raw16_2x2.raw")
        frames[0] = Frame(RAW_BEGIN, 5, 7, 0, js(dict(frames[0].json(), stage="ffc_original")))
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertFalse(any(b"EXEC raw STOP" in command for command in p.port.writes))
        self.finish_snapshot(ok=False, ffc_calibration_ok=True, saved=0, target=8)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.part")))
        self.assertIn("CRC mismatch", p.device.capture_status.text())
        self.assertTrue(p.device.action_buttons["EXEC ffc RUN RAW"].isEnabled())

    def test_device_settings_group_sections_keep_selectable_names_and_restore_selection(self):
        self.handshake()
        device = self.page.device
        descriptors = runtime_settings() + [
            dict(key=key, group=group, value=value, min=minimum, max=maximum, step=1, apply="frame")
            for key, group, value, minimum, maximum in (
                ("fps", "Liveview", "30", 1, 60),
                ("pseudo_color_mode", "Display", "0", 0, 3),
                ("temporal_nr_strength", "Display", "2", 0, 3),
                ("spatial_nr_strength", "Display", "1", 0, 3),
                ("agc_weighted_clip_limit", "Weighted", "2", 0, 100),
                ("agc_histogram_p1_p99_enable", "AGC", "0", 0, 1),
                ("bpr_correction", "BPR", "1", 0, 1),
                ("tdc_sensor_enable", "TDC", "1", 0, 1),
                ("nuc_correction", "NUC", "1", 0, 1),
                ("ffc_correction", "FFC", "1", 0, 1),
            )
        ]
        device.load_schema(descriptors)
        combo = device.group
        self.assertEqual([combo.itemText(i) for i in range(combo.count())], [
            "Liveview & Display", "Liveview", "Display", "Gamma",
            "Contrast (AGC)", "Weighted Mapping", "Percentile Linear",
            "Noise", "Temporal_NR", "Spatial NR",
            "Correction & Shutter", "BPR", "TDC", "NUC", "FFC", "Shutter",
        ])
        for row in (0, 4, 7, 10):
            self.assertFalse(combo.model().flags(combo.model().index(row, 0)) & Qt.ItemIsSelectable)
            self.assertIsNone(combo.itemData(row))
        combo.setCurrentText("Gamma")
        QTest.keyClick(combo, Qt.Key_Down)
        self.assertEqual(combo.currentText(), "Weighted Mapping")
        self.assertEqual(device.key.currentData(), "agc_weighted_clip_limit")
        device.load_schema(reversed(descriptors))
        self.assertEqual(combo.currentText(), "Weighted Mapping")
        self.assertEqual(device.key.currentData(), "agc_weighted_clip_limit")

    def test_device_settings_list_switches_before_other_settings(self):
        self.handshake()
        device = self.page.device
        settings = [
            {"key": key, "group": group, "value": str(minimum), "min": minimum,
             "max": maximum, "step": 1, "apply": "frame"}
            for key, group, minimum, maximum in (
                ("shutter_interval_sec", "FFC", 0, 600),
                ("ffc_correction", "FFC", 0, 1),
                ("shutter_close_wait_ms", "FFC", 1, 1000),
                ("ffc_startup_enable", "FFC", 0, 1),
                ("ffc_shading_enable", "FFC", 0, 1),
                ("fps", "Liveview", 1, 30),
                ("runtime_skip_frames", "Liveview", 0, 10),
            )
        ]
        settings.append(dict(key="output_mode", group="Liveview", value="1", min=0, max=1,
                             step=1, apply="restart_disconnect"))
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        device.group.setCurrentText("FFC")
        self.assertEqual(device.key.currentData(), "ffc_correction")
        self.assertEqual([device.key.itemData(i) for i in range(device.key.count())],
                         ["ffc_correction", "ffc_startup_enable", "ffc_shading_enable",
                          "shutter_interval_sec", "shutter_close_wait_ms"])
        self.assertEqual(device.choice.currentText(), "Off")
        device.group.setCurrentText("Liveview")
        self.assertEqual([device.key.itemData(i) for i in range(device.key.count())],
                         ["fps"])
        self.assertNotIn("output_mode", device.saved_cfg_settings())
        self.assertNotIn("runtime_skip_frames", device.saved_cfg_settings())

    def test_output_route_live_switch_status_and_failed_setup(self):
        self.handshake()
        device = self.page.device
        self.assertNotIn("output_route", device.schema)
        route = dict(key="output_route", group="Liveview", value="0", min=0, max=2, step=1, apply="frame")
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [route]})
        self.assertEqual(device.group.currentText(), "Liveview")
        self.assertEqual(device.key.currentText(), "Video Output")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())],
                         ["UVC Only", "MIPI DSI Only", "UVC + MIPI DSI"])
        device.choice.setCurrentText("UVC + MIPI DSI")
        device.apply.click()
        self.assert_last_command(6, "SET liveview output_route 2")
        self.assertFalse(device.apply.isEnabled())
        self.response(6, {"ok": True, "key": "output_route", "value": "2", "apply": "frame"})
        self.assert_last_command(7, "GET liveview status")
        self.response(7, {"ok": True, "liveview": True, "output_route_active": 2, "dsi_error": 0,
                          "dsi_submitted": 60, "dsi_dropped": 1})
        self.assertIn("DSI submitted 60, dropped 1", device.apply_hint.text())
        self.assertNotIn("full queue", device.apply_hint.text())
        device.update_output_status(dict(liveview=True, output_route_active=2, dsi_submitted=65,
                                         dsi_dropped=4, dsi_overruns=3, dsi_restarts=1, dsi_error=-55))
        self.assertIn("DSI submitted 65, dropped 4 (3 due to a full queue)", device.apply_hint.text())
        self.assertIn("DSI restarts: 1", device.apply_hint.text())
        self.assertIn("submitted keeps increasing", device.apply_hint.text())
        self.assertNotIn("Check the panel", device.apply_hint.text())
        self.assertIn("Active output: UVC + MIPI DSI", device.apply_hint.text())
        device.choice.setCurrentText("MIPI DSI Only")
        device.apply.click()
        self.assert_last_command(8, "SET liveview output_route 1")
        self.response(8, {"ok": False, "error": "SETTING_REJECTED"})
        self.assert_last_command(9, "GET liveview output_route")
        self.response(9, {"ok": True, "key": "output_route", "value": "2"})
        self.assert_last_command(10, "GET liveview status")
        self.response(10, {"ok": True, "liveview": True, "output_route_active": 0, "dsi_error": -12})
        self.assertIn("Active output: UVC Only", device.apply_hint.text())
        self.assertIn("DSI error -12", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "UVC + MIPI DSI")
        self.assertEqual(device.saved_cfg_settings(), {"output_route": "2"})
        device.choice.setCurrentText("UVC Only")
        device.apply.click()
        self.assert_last_command(11, "SET liveview output_route 0")

    def test_mipi_raw_settings_status_with_normal_uvc_and_rejection(self):
        self.handshake(initial_status={"output_route_active": 2, "mipi_source_active": 0, "test_pattern": 0})
        device = self.page.device
        self.assertNotIn("mipi_source", device.schema)
        source = dict(key="mipi_source", group="Liveview", value="0", min=0, max=5, step=1, apply="frame")
        fps = dict(source, key="mipi_raw_fps", min=30, max=60, step=30, value="30")
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [source, fps]})
        self.assert_last_command(6, "GET liveview status")
        self.response(6, dict(ok=True, liveview=True, output_route_active=2, mipi_source_active=0, test_pattern=0))
        device.group.setCurrentText("Liveview")
        self.assertNotIn("mipi_raw_fps", device.schema)  # Ignore the retired descriptor from older devices.
        self.assertEqual(device.key.findText("MIPI RAW FPS Limit"), -1)
        self.assertEqual([device.key.itemText(i) for i in range(device.key.count())], ["Image Source"])
        self.assertEqual(device.key.findText("MIPI Source"), -1)
        self.assertEqual(device.key.findText("Test Pattern"), -1)
        device.key.setCurrentText("Image Source")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())],
                         ["Normal Video", "", "Sensor RAW", "TDC RAW", "NUC RAW", "FFC RAW", "BPR RAW", "",
                          *(f"Test Pattern {i}" for i in range(1, 11))])
        for index in (1, 7):
            self.assertFalse(device.choice.model().item(index).isSelectable())
            device.choice.setCurrentIndex(index)
            self.assertFalse(device.apply.isEnabled())
        device.choice.setCurrentText("NUC RAW")
        device.apply.click()
        self.assert_last_command(7, "SET liveview mipi_source 3")
        self.response(7, {"ok": True, "key": "mipi_source", "value": "3", "apply": "frame"})
        self.assert_last_command(8, "GET liveview status")
        self.response(8, {"ok": True, "liveview": True, "output_route_active": 2,
                          "mipi_source_active": 3, "mipi_raw_skipped": 7, "test_pattern": 0})
        self.assertIn("MIPI: NUC RAW", device.apply_hint.text())
        self.assertIn("RAW skipped: 7", device.apply_hint.text())
        self.assertNotIn("0 P1 0 P2", device.apply_hint.text())
        for label in ("Test Pattern 5", "Normal Video"):
            device.choice.setCurrentText(label)
            self.assertIn("1280×480", device.apply_hint.text())
            self.assertIn("0 P1 0 P2", device.apply_hint.text())
            self.assertIn("second pixel", device.apply_hint.text())
        device.apply.click()
        self.assert_last_command(9, "SET liveview mipi_source 0")
        self.response(9, {"ok": False, "error": "SETTING_REJECTED"})
        self.assert_last_command(10, "GET liveview mipi_source")
        self.response(10, {"ok": True, "key": "mipi_source", "value": "3"})
        self.response(11, {"ok": True, "liveview": True, "output_route_active": 2,
                           "mipi_source_active": 3, "test_pattern": 0})
        self.assertEqual(device.choice.currentText(), "NUC RAW")
        self.assertTrue(device.apply.isEnabled())
        device.update_output_status({"output_route_active": 2, "mipi_source_active": 0, "test_pattern": 0})
        self.assertEqual(device.choice.currentText(), "Normal Video")
        self.assertTrue(device.choice.isEnabled())

    def test_mipi_source_rejection_survives_cfg_and_liveview_readbacks(self):
        self.handshake(initial_status={"output_route_active": 2, "mipi_source_active": 0, "test_pattern": 0})
        device = self.page.device
        source = dict(key="mipi_source", group="Liveview", value="0", min=0, max=5, step=1, apply="frame")
        status = dict(ok=True, liveview=True, fps=60, output_route_active=2,
                      dsi_submitted=19253, dsi_dropped=121, dsi_error=0, test_pattern=0,
                      mipi_source_active=0, mipi_raw_skipped=0)
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [source]})
        self.assert_last_command(6, "GET liveview status")
        self.response(6, status)
        device.group.setCurrentText("Liveview")
        device.key.setCurrentText("Image Source")
        for request, error, expected in (
            (7, dict(error="SETTING_REJECTED"), "did not report the cause"),
            (10, dict(error="MIPI_FULL_RANGE_REQUIRED", result=-1), "full_range=Y"),
            (13, dict(error="MIPI_OUTPUT_SIZE_MISMATCH", result=-1, width=640, height=480), "640×480"),
            (16, dict(error="OUTPUT_CFG_RESTART_REQUIRED", result=0), "Restart Liveview"),
            (19, dict(error="MIPI_CAPS_FAILED", result=-24), "panel size. (result -24)"),
            (22, dict(error="MIPI_OSD_DISABLE_FAILED", result=-40), "disable the FB0 mask for RAW"),
            (25, dict(error="MIPI_VIDEO_RELEASE_FAILED", result=-9), "Retry the source change. (result -9)"),
        ):
            device.choice.setCurrentText("BPR RAW")
            device.apply.click()
            self.assert_last_command(request, "SET liveview mipi_source 5")
            self.response(request, dict(ok=False, **error))
            self.assert_last_command(request + 1, "GET liveview mipi_source")
            self.response(request + 1, {"ok": True, "key": "mipi_source", "value": "0"})
            self.assert_last_command(request + 2, "GET liveview status")
            self.response(request + 2, status)
            self.assertEqual(device.choice.currentText(), "Normal Video")
            self.assertIn("BPR RAW rejected", device.apply_hint.text())
            self.assertIn(expected, device.apply_hint.text())
            if error["error"] == "MIPI_OUTPUT_SIZE_MISMATCH":
                self.assertIn("All MIPI sources require 1280×480", device.apply_hint.text())
            self.assertIn("MIPI: Normal Video", device.apply_hint.text())
        device.choice.setCurrentText("BPR RAW")
        device.apply.click()
        self.assert_last_command(28, "SET liveview mipi_source 5")
        self.response(28, dict(ok=True, key="mipi_source", value="5"))
        self.response(29, dict(ok=True, settings=[dict(source, value="5")]))
        self.response(30, dict(status, mipi_source_active=5))
        self.assertEqual(device.choice.currentText(), "BPR RAW")
        self.assertIn("MIPI: BPR RAW", device.apply_hint.text())
        self.assertNotIn("rejected", device.apply_hint.text())
        device.update_output_status(dict(status, output_route_active=0))
        self.assertIn("MIPI inactive", device.apply_hint.text())
        self.assertNotIn("0 P1 0 P2", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "Normal Video")
        self.assertEqual(device.choice.findText("BPR RAW"), -1)
        self.assertEqual(device.saved_cfg_settings()["mipi_source"], "5")

    def test_liveview_test_pattern_uses_runtime_read_and_write(self):
        self.handshake(initial_status={"output_route_active": 0, "test_pattern": 0})
        device = self.page.device
        device.group.setCurrentText("Liveview")
        device.key.setCurrentText("Image Source")
        self.assertEqual(device.choice.currentText(), "Normal Video")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())],
                         ["Normal Video", "", *(f"Test Pattern {i}" for i in range(1, 11))])
        self.assertNotIn("test_pattern", device.saved_cfg_settings())

        device.choice.setCurrentText("Test Pattern 7")
        device.apply.click()
        self.assert_last_command(5, "EXEC liveview TEST PATTERN 7")
        self.assertFalse(device.apply.isEnabled())
        self.response(5, {"ok": True, "test_pattern": 7, "persistent": False})
        self.assert_last_command(6, "GET liveview status")
        status = dict(ok=True, liveview=True, output_route_active=0, test_pattern=7)
        self.response(6, status)
        self.assertIn("Active source: Test Pattern 7", device.apply_hint.text())
        self.assertNotIn("0 P1 0 P2", device.apply_hint.text())

        device.refresh.click()
        self.response(7, {"ok": True, "settings": runtime_settings()})
        self.assert_last_command(8, "GET liveview status")
        self.response(8, status)
        self.assertEqual(device.key.currentText(), "Image Source")
        self.assertEqual(device.choice.currentText(), "Test Pattern 7")

        device.choice.setCurrentText("Test Pattern 10")
        device.read.click()
        self.assert_last_command(9, "GET liveview status")
        self.response(9, dict(status, output_route_active=2))
        self.assertEqual(device.choice.currentText(), "Test Pattern 7")

        device.choice.setCurrentText("Normal Video")
        device.apply.click()
        self.assert_last_command(10, "EXEC liveview TEST PATTERN 0")
        self.response(10, {"ok": False, "error": "TEST_PATTERN_FAILED"})
        self.response(11, status)
        self.assertEqual(device.choice.currentText(), "Test Pattern 7")
        self.assertIn("Normal Video rejected", device.apply_hint.text())

    def test_image_source_raw_and_pattern_switches_and_failed_writes(self):
        status = dict(ok=True, liveview=True, output_route_active=2, mipi_source_active=3, test_pattern=0)
        self.handshake(initial_status=status)
        device = self.page.device
        source = dict(key="mipi_source", group="Liveview", value="3", min=0, max=5, step=1, apply="frame")
        route = dict(source, key="output_route", max=2, value="2")
        fps = dict(source, key="fps", min=30, max=60, step=30, value="60")
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [route, fps, source]})
        self.assert_last_command(6, "GET liveview status")
        self.response(6, status)
        device.group.setCurrentText("Liveview")
        self.assertEqual([device.key.itemText(i) for i in range(device.key.count())],
                         ["FPS", "Video Output", "Image Source"])
        device.key.setCurrentText("Image Source")
        self.assertEqual(device.choice.currentText(), "NUC RAW")
        device.choice.setCurrentText("Test Pattern 10")
        device.update_output_status(dict(status, dsi_submitted=7))
        self.assertEqual(device.choice.currentText(), "Test Pattern 10")
        device.apply.click()
        self.assert_last_command(7, "EXEC liveview TEST PATTERN 10")
        self.response(7, {"ok": False, "error": "OUTPUT_CFG_SAVE_FAILED"})
        self.assert_last_command(8, "GET liveview status")
        self.response(8, status)
        self.assertIn("Test Pattern 10 rejected", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "NUC RAW")
        self.assertEqual(device.saved_cfg_settings()["mipi_source"], "3")

        device.choice.setCurrentText("Test Pattern 10")
        device.apply.click()
        self.assert_last_command(9, "EXEC liveview TEST PATTERN 10")
        self.response(9, dict(ok=True, test_pattern=10, persistent=False))
        pattern = dict(status, mipi_source_active=0, test_pattern=10)
        self.response(10, pattern)
        self.assertEqual(device.choice.currentText(), "Test Pattern 10")
        self.assertNotIn("rejected", device.apply_hint.text())
        self.assertNotIn("test_pattern", device.saved_cfg_settings())
        self.assertEqual(device.saved_cfg_settings()["mipi_source"], "0")

        device.choice.setCurrentText("BPR RAW")
        device.apply.click()
        self.assert_last_command(11, "SET liveview mipi_source 5")
        self.response(11, dict(ok=False, error="MIPI_FULL_RANGE_REQUIRED"))
        self.response(12, dict(ok=True, key="mipi_source", value="0"))
        self.response(13, pattern)
        self.assertEqual(device.choice.currentText(), "Test Pattern 10")
        self.assertIn("BPR RAW rejected", device.apply_hint.text())
        self.assertIn("full_range=Y", device.apply_hint.text())

        device.choice.setCurrentText("BPR RAW")
        device.apply.click()
        self.assert_last_command(14, "SET liveview mipi_source 5")
        self.response(14, dict(ok=True, key="mipi_source", value="5"))
        self.assert_last_command(15, "GET liveview status")
        self.response(15, dict(status, mipi_source_active=5))
        self.assertEqual(device.choice.currentText(), "BPR RAW")
        device.choice.setCurrentText("Normal Video")
        device.apply.click()
        self.assert_last_command(16, "SET liveview mipi_source 0")
        self.response(16, dict(ok=True, key="mipi_source", value="0"))
        self.assert_last_command(17, "GET liveview status")
        self.response(17, dict(status, mipi_source_active=0))
        self.assertEqual(device.choice.currentText(), "Normal Video")
        for mode, count in ((0, 12), (1, 18), (2, 18)):
            device.update_output_status(dict(status, output_route_active=mode, mipi_source_active=0))
            self.assertEqual(device.choice.count(), count)
            self.assertEqual("0 P1 0 P2" in device.apply_hint.text(), mode != 0)
            self.assertEqual(device.choice.findText("Sensor RAW") >= 0, mode != 0)
            self.assertTrue(device.choice.findText("Test Pattern 10") >= 0)

    def test_liveview_fps_offers_and_writes_only_30_or_60(self):
        self.handshake()
        p = self.page
        device = p.device
        fps = {"key": "fps", "group": "Liveview", "value": "30",
               "min": 1, "max": 60, "step": 1, "apply": "restart"}
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [fps]})
        device.group.setCurrentText("Liveview")
        self.assertEqual(device.key.currentData(), "fps")
        self.assertEqual([device.choice.itemData(i) for i in range(device.choice.count())], ["30", "60"])
        self.assertEqual(device.choice.currentData(), "30")
        self.assertTrue(device.value.isHidden())

        device.choice.setCurrentIndex(device.choice.findData("60"))
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@6 SET liveview fps 60\r\n")
        self.response(6, {"ok": True, "key": "fps", "value": "60", "apply": "restart"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.choice.currentData(), "60")

        self.assertEqual(device.key.findData("sensor_fps"), -1)
        device.key.setCurrentIndex(device.key.findData("fps"))
        device.choice.setCurrentIndex(device.choice.findData("30"))
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@7 SET liveview fps 30\r\n")

    def test_liveview_fps_preserves_legacy_value_and_respects_firmware_limit(self):
        self.handshake()
        p = self.page
        device = p.device
        fps = {"key": "fps", "group": "Liveview", "value": "15",
               "min": 1, "max": 30, "step": 1, "apply": "restart"}
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [fps]})
        self.assertEqual([device.choice.itemData(i) for i in range(device.choice.count())], ["30"])
        self.assertEqual(device.choice.currentIndex(), -1)
        self.assertEqual(device.saved_cfg_settings()["fps"], "15")
        self.assertIn("15 FPS", device.apply_hint.text())
        self.assertFalse(device.apply.isEnabled())

        device.choice.setCurrentIndex(device.choice.findData("30"))
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@6 SET liveview fps 30\r\n")

    def gamma_controls(self, level=0.7):
        self.handshake()
        device = self.page.device
        info = dict(value=level, enabled=1, saved_value=level, saved_enabled=1, restart_required=False)
        settings = runtime_settings(gamma="1")
        settings[0]["curve"] = info.copy()
        device.refresh.click()
        self.response(5, dict(ok=True, settings=settings))
        device.group.setCurrentText("Gamma")
        self.assertTrue(device.choice.isHidden())
        self.assertFalse(device.gamma.isHidden())
        self.assertTrue(device.key.isHidden())
        self.assertNotIn("gamma", device.saved_cfg_settings())
        return device, info

    def wait_gamma_preview(self, request, expected):
        # Full-suite Qt cleanup can delay the event loop beyond a single timer tick.
        deadline = time.monotonic() + 2
        while not self.page.port.writes[-1].startswith(f"@{request} ".encode()) and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assert_last_command(request, expected)

    def test_gamma_live_preview_coalesces_then_saves_and_reads(self):
        device, curve = self.gamma_controls()
        editor = device.gamma
        self.assertEqual(editor.value.value(), 0.7)
        self.assertEqual(editor.slider.value(), 14)
        for tick in (20, 23, 27, 30):
            editor.slider.setValue(tick)
        self.wait_gamma_preview(6, "SET gamma preview 1.50 1")
        self.assertTrue(editor.slider.isEnabled())
        editor.slider.setValue(36)
        QTest.qWait(120)
        self.assert_last_command(6, "SET gamma preview 1.50 1")
        self.response(6, dict(ok=True, curve=dict(curve, value=1.5), persistent=False))
        self.assertEqual(editor.value.value(), 1.8)
        self.wait_gamma_preview(7, "SET gamma preview 1.80 1")
        self.response(7, dict(ok=True, curve=dict(curve, value=1.8), persistent=False))
        self.assertIn("Saved: 0.70", editor.status.text())
        device.read.click()
        self.assert_last_command(8, "GET gamma value")
        self.response(8, dict(ok=True, curve=dict(curve, value=1.8)))
        self.assert_last_command(9, "SET gamma preview keep 1")
        self.assertEqual(editor.value.value(), 1.8)
        self.assertIn("Active: 1.80", editor.status.text())
        self.assertFalse(device.apply.isEnabled())
        self.assertFalse(editor.slider.isEnabled())
        self.response(9, dict(ok=True, curve=curve, persistent=False))
        self.assertEqual(editor.value.value(), 0.7)
        self.assertEqual(editor.slider.value(), 14)
        self.assertIn("Active: 0.70", editor.status.text())
        self.assertIn("Saved: 0.70", editor.status.text())
        editor.value.setValue(1.5)
        device.apply.click()
        self.assert_last_command(10, "SET gamma value 1.50 1")
        self.assertFalse(device.apply.isEnabled())
        self.response(10, dict(ok=True, persistent=True, curve=dict(curve, value=1.5, saved_value=1.5)))
        self.assertIn("Saved: 1.50", editor.status.text())
        QTest.qWait(120)
        self.assert_last_command(10, "SET gamma value 1.50 1")
        editor.enable.setCurrentIndex(0)
        device.apply.click()
        self.assert_last_command(11, "SET gamma value 1.50 0")
        self.response(11, dict(ok=False, error="GAMMA_CFG_SAVE_FAILED"))
        self.assertIn("GAMMA_CFG_SAVE_FAILED", editor.status.text())

    def test_gamma_read_restores_saved_custom_curve_and_enable_from_fresh_reply(self):
        device, curve = self.gamma_controls()
        device.gamma.slider.setValue(34)
        device.read.click()
        self.assertFalse(device.gamma.timer.isActive())
        self.assert_last_command(6, "GET gamma value")
        active = dict(curve, value=1.5, saved_value=None, saved_enabled=0)
        self.response(6, dict(ok=True, curve=active))
        self.assert_last_command(7, "SET gamma preview keep 0")
        self.assertFalse(device.read.isEnabled())
        self.response(7, dict(ok=True, curve=dict(active, value=None, enabled=0), persistent=False))
        self.assertEqual(device.gamma.enable.currentIndex(), 0)
        self.assertEqual(device.gamma.value.text(), "Custom")
        self.assertIn("Active: Off (Custom)", device.gamma.status.text())
        self.assertFalse(device.gamma.timer.isActive())
        self.assert_last_command(7, "SET gamma preview keep 0")

    def test_gamma_read_enable_only_and_failed_restore_keeps_active_controls(self):
        device, curve = self.gamma_controls()
        device.read.click()
        self.response(6, dict(ok=True, curve=dict(curve, enabled=0)))
        self.assert_last_command(7, "SET gamma preview keep 1")
        self.response(7, dict(ok=False, error="GAMMA_APPLY_FAILED"))
        self.assertEqual(device.gamma.enable.currentIndex(), 0)
        self.assertIn("GAMMA_APPLY_FAILED", device.gamma.status.text())
        self.assertTrue(device.read.isEnabled())
        self.assert_last_command(7, "SET gamma preview keep 1")

    def test_gamma_read_skips_matching_curve_and_console_get_never_applies(self):
        device, curve = self.gamma_controls()
        device.gamma.slider.setValue(28)
        device.read.click()
        self.response(6, dict(ok=True, curve=curve))
        self.assertEqual(device.gamma.slider.value(), 14)
        self.assert_last_command(6, "GET gamma value")
        self.page.send_command("GET gamma value")
        self.response(7, dict(ok=True, curve=dict(curve, value=1.8)))
        self.assertIn("Active: 1.80", device.gamma.status.text())
        self.assert_last_command(7, "GET gamma value")

    def test_gamma_read_ignores_late_slider_reply(self):
        device, curve = self.gamma_controls()
        device.gamma.slider.setValue(30)
        self.wait_gamma_preview(6, "SET gamma preview 1.50 1")
        device.gamma.slider.setValue(35)
        device.read.click()
        self.assert_last_command(7, "GET gamma value")
        self.response(7, dict(ok=True, curve=dict(curve, value=1.5)))
        self.assert_last_command(8, "SET gamma preview keep 1")
        self.response(8, dict(ok=True, curve=curve))
        self.response(6, dict(ok=True, curve=dict(curve, value=1.5)))
        self.assertIn("Active: 0.70", device.gamma.status.text())
        self.assertEqual(device.schema["gamma"]["curve"], curve)
        self.assertFalse(device.gamma.timer.isActive())
        self.assert_last_command(8, "SET gamma preview keep 1")

    def test_gamma_read_timeout_and_late_ack_do_not_claim_success(self):
        device, curve = self.gamma_controls()
        device.read.click()
        self.response(6, dict(ok=True, curve=dict(curve, value=1.5)))
        self.assert_last_command(7, "SET gamma preview keep 1")
        command, sent, quiet = self.page._pending[7]
        self.page._pending[7] = (command, sent - 11, quiet)
        self.page._check_timeouts()
        self.response(7, dict(ok=True, curve=curve))
        self.assertTrue(device.read.isEnabled())
        self.assertIn("timed out", device.gamma.status.text())
        self.assertEqual(device.gamma.value.value(), 1.5)
        self.assert_last_command(7, "SET gamma preview keep 1")

    def test_gamma_custom_lut_kept_for_enable_and_restart_guard(self):
        device, curve = self.gamma_controls(None)
        editor = device.gamma
        self.assertEqual(editor.value.text(), "Custom")
        editor.enable.setCurrentIndex(0)
        device.apply.click()
        self.assert_last_command(6, "SET gamma value keep 0")
        self.response(6, dict(ok=True, persistent=True, curve=dict(curve, enabled=0, saved_enabled=0)))
        self.assertIn("Off (Custom)", editor.status.text())
        editor.enable.setCurrentIndex(1)
        editor.slider.setValue(60)
        self.assertTrue(editor.timer.isActive())
        self.wait_gamma_preview(7, "SET gamma preview 3.00 1")
        self.response(7, dict(ok=False, error="GAMMA_RESTART_REQUIRED"))
        self.assertFalse(device.apply.isEnabled())
        self.assertFalse(editor.isEnabled())
        self.assertIn("Restart Liveview", editor.status.text())

    def test_gamma_pending_preview_cancelled_on_leave_or_disconnect(self):
        device, _curve = self.gamma_controls()
        device.gamma.slider.setValue(19)
        device.group.setCurrentText("Shutter")
        self.assertFalse(device.key.isHidden())
        QTest.qWait(125)
        self.assert_last_command(5, "LIST system settings")
        device.group.setCurrentText("Gamma")
        device.gamma.slider.setValue(17)
        device.set_ready(False)
        self.assertFalse(device.gamma.timer.isActive())

    def test_gamma_settings_reads_and_applies_runtime_state(self):
        self.handshake()
        p = self.page
        device = p.device
        self.assertNotIn("SET gamma enable 1", device.action_buttons)
        self.assertNotIn("SET gamma enable 0", device.action_buttons)
        p.send_command("GET system status")
        self.response(5, {"ok": True, "gamma": False})
        device.group.setCurrentText("Gamma")
        self.assertEqual(device.key.currentData(), "gamma")
        self.assertEqual(device.choice.currentText(), "Off")
        self.assertIn("ISP CFG", device.apply_hint.text())
        self.assertNotIn("gamma", device.saved_cfg_settings())

        device.read.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET gamma enable\r\n")
        self.response(6, {"ok": True, "value": "1"})
        self.assertEqual(device.choice.currentText(), "On")
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@7 SET gamma enable 0\r\n")
        self.response(7, {"ok": False, "error": "GAMMA_FAILED_OR_UNAVAILABLE"})
        self.assertEqual(p.port.writes[-1], b"@8 GET system status\r\n")
        self.response(8, {"ok": True, "gamma": True})
        self.assertEqual(device.choice.currentText(), "On")

        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.response(9, {"ok": True, "key": "gamma", "value": "0", "apply": "runtime_only", "persistent": False})
        self.assertEqual(p.port.writes[-1], b"@10 GET system status\r\n")
        self.response(10, {"ok": True, "gamma": False})
        device.refresh.click()
        self.response(11, {"ok": True, "settings": runtime_settings()})
        self.assertEqual(device.key.currentData(), "gamma")
        self.assertEqual(device.choice.currentText(), "Off")

    def test_cpld_runtime_control_and_status_with_dsi_stopped(self):
        self.handshake(initial_status={"liveview": False, "output_route_active": 0})
        p, device = self.page, self.page.device
        self.assertNotIn("cpld_reset", device.schema)
        reset = dict(key="cpld_reset", module="cpld", parameter="reset", value="AUTO", mode="AUTO",
                     level="LOW", pending=False, delay_ms=100, apply="runtime_only", persistent=False)
        descriptor = dict(reset, group="Liveview", min=0, max=2, step=1)
        device.load_schema([*runtime_settings(), descriptor])
        device.group.setCurrentText("Liveview")
        device.key.setCurrentIndex(device.key.findData("cpld_reset"))
        self.assertEqual(device.key.currentText(), "CPLD Reset")
        self.assertEqual([device.choice.itemText(i) for i in range(3)], ["Auto", "Force LOW", "Force HIGH"])
        self.assertIn("L_GPIO(3) LOW", device.apply_hint.text())
        self.assertNotIn("cpld_reset", device.saved_cfg_settings())
        device.choice.setCurrentText("Force HIGH")
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@5 SET cpld reset HIGH\r\n")
        self.assertFalse(device.apply.isEnabled())
        self.assertEqual(device.schema["cpld_reset"]["value"], "AUTO")
        self.response(5, dict(reset, ok=True, value="HIGH", mode="HIGH", level="HIGH"))
        self.assertIn("L_GPIO(3) HIGH", device.apply_hint.text())
        self.assertTrue(device.apply.isEnabled())

        # A UART command has changed the mode. Refresh from the board.
        device.read.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET cpld reset\r\n")
        self.response(6, dict(reset, ok=True, value="LOW", mode="LOW"))
        self.assertEqual(device.choice.currentText(), "Force LOW")
        device.choice.setCurrentText("Auto")
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@7 SET cpld reset AUTO\r\n")
        self.response(7, dict(reset, ok=True, pending=True))
        self.assertIn("Release pending", device.apply_hint.text())
        device.choice.setCurrentText("Force LOW")
        p.send_command("GET liveview status")
        self.response(8, dict(ok=True, cpld_mode="AUTO", cpld_level="HIGH", cpld_pending=False))
        self.assertEqual(device.choice.currentText(), "Force LOW")  # preserve an edit
        self.assertIn("L_GPIO(3) HIGH", device.apply_hint.text())
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@9 SET cpld reset LOW\r\n")
        self.response(9, dict(ok=False, error="CPLD_GPIO_FAILED"))
        self.assertEqual(device.choice.currentText(), "Auto")
        self.assertIn("CPLD_GPIO_FAILED", device.apply_hint.text())
        device.read.click()
        self.response(10, dict(reset, ok=True, value="HIGH", mode="HIGH", level="HIGH"))
        self.assertNotIn("CPLD_GPIO_FAILED", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "Force HIGH")
        device.choice.setCurrentText("Force LOW")
        device.apply.click()
        command, sent, quiet = p._pending[11]
        p._pending[11] = (command, sent - 11, quiet)
        p._check_timeouts()
        self.assertEqual(device.choice.currentText(), "Force HIGH")
        self.assertIn("timed out", device.apply_hint.text())
        self.assertNotIn("cpld_reset", device.saved_cfg_settings())
        device.load_schema(runtime_settings())
        self.assertNotIn("cpld_reset", device.schema)

    def test_shutter_position_moves_into_runtime_settings(self):
        self.handshake()
        p = self.page
        device = p.device
        self.assertNotIn("SET shutter state OPEN", device.action_buttons)
        self.assertNotIn("SET shutter state CLOSE", device.action_buttons)
        device.group.setCurrentText("Shutter")
        self.assertEqual(device.key.currentText(), "Position")
        self.assertEqual(device.choice.currentText(), "Unknown")
        self.assertFalse(device.apply.isEnabled())
        self.assertNotIn("shutter", device.saved_cfg_settings())

        device.choice.setCurrentIndex(device.choice.findData("closed"))
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@5 SET shutter state CLOSE\r\n")
        self.response(5, {"ok": True, "key": "shutter", "value": "closed", "apply": "runtime_only", "persistent": False})
        self.assertEqual(p.port.writes[-1], b"@6 GET system status\r\n")
        self.response(6, {"ok": True})
        self.assertEqual(device.choice.currentText(), "Closed")

        device.read.click()
        self.assertEqual(p.port.writes[-1], b"@7 GET shutter state\r\n")
        self.response(7, {"ok": True, "value": "open"})
        self.assertEqual(device.choice.currentText(), "Open")
        device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@8 SET shutter state OPEN\r\n")
        self.response(8, {"ok": False, "error": "SHUTTER_FAILED_OR_BUSY"})
        self.assertEqual(p.port.writes[-1], b"@9 GET system status\r\n")
        self.response(9, {"ok": True, "shutter": "unknown"})
        self.assertEqual(device.choice.currentText(), "Unknown")
        self.assertFalse(device.apply.isEnabled())

    def test_legacy_bpr_threshold_is_ignored_and_unknown_schema_keys_are_rejected(self):
        self.handshake()
        device = self.page.device
        settings = [
            {"key": key, "group": "BPR", "value": str(value), "min": 0, "max": maximum,
             "step": 1, "apply": apply}
            for key, value, maximum, apply in (
                ("bpr_correction", 1, 1, "immediate"),
                ("bpr_threshold", 15, 100, "restart"),
            )
        ]
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        device.group.setCurrentText("BPR")
        self.assertEqual(device.saved_cfg_settings(), {"bpr_correction": "1"})
        self.assertEqual(device.key.currentText(), "BPR Correction")
        self.assertEqual(device.key.findData("bpr_threshold"), -1)
        self.assertEqual(device.key.findData("runtime_bpr_enable"), -1)
        for key in ("sensor_fps", "runtime_bpr_threshold", "unknown_parameter",
                    "raw_temporal_denoise_spatial_enable", "raw_temporal_denoise_legacy_enable",
                    "raw_temporal_denoise_motion_protection_enable"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Unknown device setting"):
                device.load_schema([*settings, {**settings[0], "key": key}])
            self.assertEqual(list(device.schema), ["bpr_correction"])
        device.read.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 GET bpr enable\r\n")

    def test_rejected_correction_writes_refresh_saved_values(self):
        self.handshake()
        device = self.page.device
        nuc = dict(key="nuc_correction", group="NUC", value="0", min=0, max=1, step=1, apply="immediate")
        bpr = dict(nuc, key="bpr_correction", group="BPR", scope="static")
        device.refresh.click()
        self.response(5, dict(ok=True, settings=[nuc, bpr]))
        for request, item, error, reason in (
                (6, nuc, "NUC_APPLY_FAILED", "NUC table"),
                (8, bpr, "BPR_APPLY_FAILED", "RAW capture")):
            device.group.setCurrentText(item["group"])
            device.choice.setCurrentText("On")
            device.apply.click()
            module = item["group"].lower()
            self.assert_last_command(request, f"SET {module} enable 1")
            self.response(request, dict(ok=False, error=error))
            self.assert_last_command(request + 1, f"GET {module} enable")
            self.assertEqual(device.choice.currentText(), "Off")
            self.response(request + 1, dict(ok=True, key=item["key"], value="0"))
            self.assertIn(reason, device.apply_hint.text())
            self.assertNotIn("applied immediately", device.apply_hint.text())
        device.group.setCurrentText("NUC")
        self.assertIn("NUC table", device.apply_hint.text())
        device.choice.setCurrentText("On")
        device.apply.click()
        self.response(10, dict(ok=True, key=nuc["key"], value="1"))
        self.assertFalse(self.page._pending)
        self.assertNotIn("NUC table", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "On")

    def test_correction_timeout_reads_back_actual_saved_value(self):
        self.handshake()
        device = self.page.device
        nuc = dict(key="nuc_correction", group="NUC", value="0", min=0, max=1, step=1, apply="immediate")
        device.refresh.click()
        self.response(5, dict(ok=True, settings=[nuc]))
        device.group.setCurrentText("NUC")
        device.choice.setCurrentText("On")
        device.apply.click()
        command, sent, quiet = self.page._pending[6]
        self.page._pending[6] = (command, sent - 11, quiet)
        self.page._check_timeouts()
        self.assert_last_command(7, "GET nuc enable")
        self.response(7, dict(ok=True, key=nuc["key"], value="1"))
        self.assertEqual(device.choice.currentText(), "On")
        self.assertIn("timed out", device.apply_hint.text())
        self.assertIn("CFG value is On", device.apply_hint.text())

    def test_independent_static_bpr_off_preserves_runtime_and_refreshes(self):
        self.handshake()
        device = self.page.device
        static = dict(key="bpr_correction", group="BPR", value="1", min=0, max=1,
                      step=1, apply="immediate", scope="static")
        dynamic = dict(key="runtime_bpr_enable", group="BPR", value="1", min=0, max=1,
                       step=1, apply="immediate")
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [static, dynamic]})
        device.group.setCurrentText("BPR")
        self.assertEqual(device.key.currentText(), "Static BPR")
        self.assertIn("dpc_table.bin", device.apply_hint.text())
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assert_last_command(6, "SET bpr enable 0")
        self.response(6, {"ok": True, "key": "bpr_correction", "value": "0", "apply": "immediate"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.saved_cfg_settings(), {"bpr_correction": "0", "runtime_bpr_enable": "1"})
        device.key.setCurrentIndex(device.key.findData("runtime_bpr_enable"))
        self.assertEqual(device.choice.currentText(), "On")
        self.assertIn("repairs dynamic points", device.apply_hint.text())
        self.assertNotIn("Enable BPR Correction", device.apply_hint.text())
        self.assertTrue(device.apply.isEnabled())
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assert_last_command(7, "SET bpr runtime_enable 0")
        self.response(7, {"ok": True, "key": "runtime_bpr_enable", "value": "0", "apply": "immediate"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.saved_cfg_settings(), {"bpr_correction": "0", "runtime_bpr_enable": "0"})

    def test_temporal_nr_switch_and_presets_share_one_frame_setting(self):
        self.handshake()
        device = self.page.device
        key = "temporal_nr_strength"
        self.assertNotIn(key, device.schema)
        self.assertEqual(device.group.findText("Noise"), -1)
        nr = dict(key=key, group="Display", value="3", min=0, max=3, step=1, apply="frame")
        color = dict(nr, key="pseudo_color_mode", value="1")
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [color, nr]})
        device.group.setCurrentText("Display")
        self.assertEqual(device.key.count(), 1)
        self.assertEqual(device.key.currentData(), "pseudo_color_mode")
        device.group.setCurrentText("Temporal_NR")
        self.assertEqual([device.key.itemText(i) for i in range(device.key.count())],
                         ["Enable", "Strength"])
        self.assertEqual(device.key.currentText(), "Enable")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())], ["Off", "On"])
        self.assertTrue(device.value.isHidden())
        self.assertEqual(device.choice.currentText(), "On")
        device.key.setCurrentText("Strength")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())],
                         ["Low", "Medium", "High"])
        self.assertEqual(device.choice.currentText(), "High")
        device.choice.setCurrentText("Low")
        device.key.setCurrentText("Enable")
        self.assertEqual(device.choice.currentText(), "On")
        self.assertIn("Low", device.apply_hint.text())
        device.choice.setCurrentText("Off")
        self.assertEqual(device.saved_cfg_settings(), {key: "3", "pseudo_color_mode": "1"})
        device.apply.click()
        self.assert_last_command(6, "SET liveview temporal_nr_strength 0")
        self.assertFalse(device.key.isEnabled())
        self.assertFalse(device.choice.isEnabled())
        self.response(6, {"ok": True, "key": key, "value": "0", "apply": "frame"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.key.currentText(), "Enable")
        self.assertEqual(device.choice.currentText(), "Off")
        self.assertEqual(device.saved_cfg_settings()[key], "0")
        device.choice.setCurrentText("On")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "Low")
        device.choice.setCurrentText("Medium")
        device.apply.click()
        self.assert_last_command(7, "SET liveview temporal_nr_strength 2")
        self.response(7, {"ok": True, "key": key, "value": "2", "apply": "frame"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.key.currentText(), "Strength")
        self.assertEqual(device.choice.currentText(), "Medium")
        device.read.click()
        self.assert_last_command(8, "GET liveview temporal_nr_strength")
        self.response(8, {"ok": True, "key": key, "value": "1", "apply": "frame"})
        self.assertEqual(device.choice.currentText(), "Low")
        device.key.setCurrentText("Enable")
        self.assertEqual(device.choice.currentText(), "On")
        device.choice.setCurrentText("Off")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "Low")
        self.assertFalse(device.choice.isEnabled())
        self.assertFalse(device.apply.isEnabled())
        device.key.setCurrentText("Enable")
        self.assertEqual(device.choice.currentText(), "Off")
        device.read.click()
        self.assert_last_command(9, "GET liveview temporal_nr_strength")
        self.response(9, {"ok": True, "key": key, "value": "3", "apply": "frame"})
        self.assertEqual(device.choice.currentText(), "On")
        self.assertIn("High", device.apply_hint.text())
        device.set_capture_active(True)
        self.assertFalse(device.choice.isEnabled())
        self.assertFalse(device.apply.isEnabled())
        device.set_capture_active(False)
        device.settings_section.set_expanded(False)
        device.group.setCurrentText("Display")
        device.settings_section.set_expanded(True)
        self.assertEqual(device.choice_label.text(), "Choice")
        self.assertEqual(device.choice.currentText(), "Reverse")
        device.load_schema([color])
        self.assertEqual(device.group.findText("Noise"), -1)
        self.assertEqual(device.group.findText("Temporal_NR"), -1)

    def test_spatial_nr_uses_the_parameter_advertised_by_the_board(self):
        self.handshake()
        device = self.page.device
        old = dict(key="mesh_filter_strength", value="1", group="Display",
                   min=0, max=3, step=1, apply="frame")
        current = dict(old, key="spatial_nr_strength", value="3")
        device.load_schema([old])
        self.assertEqual(device.group.currentText(), "Spatial NR")
        device.key.setCurrentText("Strength")
        device.read.click()
        self.assert_last_command(5, "GET liveview mesh_filter_strength")
        self.response(5, {"ok": True, "key": old["key"], "value": "2", "apply": "frame"})
        self.assertEqual(device.choice.currentText(), "Medium")
        device.choice.setCurrentText("High")
        device.apply.click()
        self.assert_last_command(6, "SET liveview mesh_filter_strength 3")
        self.response(6, {"ok": True, "key": old["key"], "value": "3", "apply": "frame"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.saved_cfg_settings(), {"spatial_nr_strength": "3"})
        device.load_schema([current, old])
        self.assertEqual(device.saved_cfg_settings(), {"spatial_nr_strength": "3"})
        self.assertEqual(device.key.count(), 2)
        device.read.click()
        self.assert_last_command(7, "GET liveview spatial_nr_strength")
        self.response(7, {"ok": True, "key": current["key"], "value": "3", "apply": "frame"})

    def test_spatial_nr_levels_are_independent_and_only_shown_when_supported(self):
        self.handshake()
        device = self.page.device
        key = "spatial_nr_strength"
        temporal = dict(key="temporal_nr_strength", group="Display", value="0",
                        min=0, max=3, step=1, apply="frame")
        spatial = dict(temporal, key=key)
        device.load_schema([temporal])
        self.assertEqual(device.group.findText("Spatial NR"), -1)
        device.refresh.click()
        self.response(5, {"ok": True, "settings": [temporal, spatial]})
        device.group.setCurrentText("Spatial NR")
        self.assertEqual([device.key.itemText(i) for i in range(device.key.count())],
                         ["Enable", "Strength"])
        self.assertEqual(device.choice.currentText(), "Off")
        device.choice.setCurrentText("On")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "Low")
        self.assertEqual([device.choice.itemText(i) for i in range(device.choice.count())],
                         ["Low", "Medium", "High"])
        device.choice.setCurrentText("Medium")
        device.apply.click()
        self.assert_last_command(6, "SET liveview spatial_nr_strength 2")
        self.assertFalse(device.choice.isEnabled())
        self.response(6, {"ok": True, "key": key, "value": "2", "apply": "frame"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.group.currentText(), "Spatial NR")
        self.assertEqual(device.key.currentText(), "Strength")
        self.assertEqual(device.choice.currentText(), "Medium")
        self.assertEqual(device.saved_cfg_settings(), {key: "2", "temporal_nr_strength": "0"})
        device.read.click()
        self.assert_last_command(7, "GET liveview spatial_nr_strength")
        self.response(7, {"ok": True, "key": key, "value": "2", "apply": "frame"})
        device.key.setCurrentText("Enable")
        device.choice.setCurrentText("Off")
        device.apply.click()
        self.assert_last_command(8, "SET liveview spatial_nr_strength 0")
        self.response(8, {"ok": True, "key": key, "value": "0", "apply": "frame"})
        self.assertFalse(self.page._pending)
        device.group.setCurrentText("Temporal_NR")
        device.choice.setCurrentText("On")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "High")
        device.group.setCurrentText("Spatial NR")
        device.choice.setCurrentText("On")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "Medium")
        device.set_capture_active(True)
        self.assertFalse(device.apply.isEnabled())
        device.set_capture_active(False)
        device.load_schema([temporal])
        self.assertEqual(device.group.findText("Spatial NR"), -1)

    def test_noise_strength_never_enables_a_disabled_filter(self):
        self.handshake()
        device = self.page.device
        for key, default in (("temporal_nr_strength", "High"), ("spatial_nr_strength", "Low")):
            with self.subTest(key=key):
                nr = dict(key=key, group="Display", value="0", min=0, max=3, step=1, apply="frame")
                device.load_schema([nr])
                device.key.setCurrentText("Strength")
                self.assertEqual([device.choice.itemData(i) for i in range(device.choice.count())],
                                 ["1", "2", "3"])
                self.assertEqual(device.choice.currentText(), default)
                self.assertFalse(device.choice.isEnabled())
                self.assertFalse(device.apply.isEnabled())
                self.assertTrue(device.read.isEnabled())
                self.assertIn("Enable", device.apply_hint.text())
                device.set_control_pending(True)
                device.set_control_pending(False)
                self.assertFalse(device.apply.isEnabled())
                self.assertFalse(device.choice.isEnabled())
                device.key.setCurrentText("Enable")
                self.assertEqual(device.choice.currentText(), "Off")
                self.assertTrue(device.choice.isEnabled())
                device.choice.setCurrentText("On")
                device.key.setCurrentText("Strength")
                self.assertTrue(device.choice.isEnabled())
                device.choice.setCurrentText("Medium")
                device.key.setCurrentText("Enable")
                self.assertEqual(device.choice.currentData(), "2")
                device.choice.setCurrentText("Off")
                device.key.setCurrentText("Strength")
                self.assertFalse(device.apply.isEnabled())
                self.assertEqual(device.choice.currentText(), "Medium")
                device.update_value(key, "1")
                self.assertEqual(device.choice.currentText(), "Low")
                self.assertTrue(device.apply.isEnabled())
                device.update_value(key, "0")
                self.assertFalse(device.apply.isEnabled())
                device.load_schema([nr])
                self.assertEqual(device.key.currentText(), "Strength")
                self.assertEqual(device.choice.currentText(), "Low")
                self.assertFalse(device.choice.isEnabled())
                self.assertEqual(device.saved_cfg_settings(), {key: "0"})

    def test_noise_enable_restores_strength_without_sending_a_boolean_as_low(self):
        self.handshake()
        device = self.page.device
        key = "temporal_nr_strength"
        nr = dict(key=key, group="Display", value="0", min=0, max=3, step=1, apply="frame")
        device.load_schema([nr])
        self.assertEqual(device.group.currentText(), "Temporal_NR")
        self.assertEqual(device.choice.currentText(), "Off")
        device.choice.setCurrentText("On")
        device.apply.click()
        self.assert_last_command(5, "SET liveview temporal_nr_strength 3")
        self.response(5, {"ok": True, "key": key, "value": "3", "apply": "frame"})
        self.assertFalse(self.page._pending)
        device.key.setCurrentText("Strength")
        device.choice.setCurrentText("Medium")
        device.key.setCurrentText("Enable")
        device.choice.setCurrentText("Off")
        device.choice.setCurrentText("On")
        device.apply.click()
        self.assert_last_command(6, "SET liveview temporal_nr_strength 2")
        self.response(6, {"ok": True, "key": key, "value": "2", "apply": "frame"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.saved_cfg_settings()[key], "2")
        device.set_ready(False)
        device.set_ready(True)
        device.load_schema([dict(nr, value="0")])
        self.assertEqual(device.choice.currentText(), "Off")
        device.choice.setCurrentText("On")
        device.key.setCurrentText("Strength")
        self.assertEqual(device.choice.currentText(), "High")

    def test_runtime_bpr_toggle_read_save_and_refresh(self):
        self.handshake()
        device = self.page.device
        key = "runtime_bpr_enable"
        settings = [dict(key=k, group="BPR", value="1", min=0, max=1, step=1, apply="immediate")
                    for k in ("bpr_correction", key)]
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        device.group.setCurrentText("BPR")
        self.assertEqual(device.key.currentText(), "BPR Correction")  # Legacy master switch.
        device.key.setCurrentIndex(device.key.findData(key))
        self.assertEqual(device.key.currentText(), "Runtime BPR")
        self.assertIn("next FFC", device.apply_hint.text())
        self.assertEqual(device.choice.currentText(), "On")
        device.read.click()
        self.assert_last_command(6, "GET bpr runtime_enable")
        self.response(6, {"ok": True, "key": key, "value": "1", "apply": "immediate"})
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assert_last_command(7, "SET bpr runtime_enable 0")
        self.response(7, {"ok": True, "key": key, "value": "0", "apply": "immediate"})
        self.assertFalse(self.page._pending)
        self.assertEqual(device.choice.currentText(), "Off")
        self.assertEqual(device.saved_cfg_settings(), {"bpr_correction": "1", key: "0"})
        device.choice.setCurrentIndex(device.choice.findData("1"))
        device.apply.click()
        self.assert_last_command(8, "SET bpr runtime_enable 1")

    def test_schema_refresh_does_not_recreate_omitted_runtime_settings(self):
        self.handshake()
        device = self.page.device
        self.assertIn("gamma", device.schema)
        self.assertIn("shutter", device.schema)
        device.load_schema([device.schema["agc_weighted_clip_limit"]])
        device.update_gamma(True)
        device.update_shutter("open")
        self.assertEqual(list(device.schema), ["agc_weighted_clip_limit"])

    def test_enabling_one_agc_mode_refreshes_the_other_mode(self):
        self.handshake()
        page = self.page
        weighted = dict(key="agc_weighted_enable", group="Weighted", value="0",
                        min=0, max=1, step=1, apply="frame")
        percentile = dict(weighted, key="agc_histogram_p1_p99_enable", group="Histogram", value="1")
        page.device.load_schema([weighted, percentile])
        for request, module, enabled, disabled in (
                (5, "weighted_mapping", weighted, percentile),
                (7, "percentile_linear", percentile, weighted)):
            page.send_command(f"SET {module} enable 1")
            self.response(request, dict(ok=True, key=enabled["key"], value="1"))
            self.assert_last_command(request + 1, "LIST system settings")
            self.response(request + 1, dict(ok=True, settings=[dict(enabled, value="1"), dict(disabled, value="0")]))
            self.assertEqual(page.device.saved_cfg_settings(), {enabled["key"]: "1", disabled["key"]: "0"})
        page.send_command("SET percentile_linear enable 0")
        self.response(9, dict(ok=True, key=percentile["key"], value="0"))
        self.assertFalse(page._pending)
        self.assertEqual(page.device.saved_cfg_settings(), {weighted["key"]: "0", percentile["key"]: "0"})

    def test_legacy_agc_schema_skips_retired_options(self):
        self.handshake()
        device = self.page.device
        clip = dict(key="agc_weighted_clip_limit", group="Weighted", value="2.0",
                    min=0, max=100, step=0.1, apply="frame")
        retired = ("agc_weighted_histogram_power", "agc_weighted_linear_blend_percent",
                    "agc_weighted_lut_apply_mode", "agc_histogram_p1_p99_lut_apply_mode",
                   "agc_weighted_cdf_mode", "agc_weighted_lut_redistribution_enable")
        settings = [dict(clip, key=key) for key in retired] + [clip]
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        self.assertEqual(list(device.schema), [clip["key"]])
        self.assertEqual(list(device.saved_cfg_settings()), [clip["key"]])
        self.assertEqual(device.key.currentData(), clip["key"])
        with self.assertRaisesRegex(ValueError, "Unknown device setting"):
            device.load_schema(settings + [dict(clip, key="agc_weighted_unknown")])
        self.assertEqual(list(device.schema), [clip["key"]])

    def test_hot_memory_switch(self):
        self.handshake()
        device = self.page.device
        key = "agc_weighted_hot_memory_enable"
        item = dict(key=key, group="Weighted", value="1", min=0, max=1,
                    step=1, apply="frame", persistent=True)
        device.refresh.click()
        self.response(5, dict(ok=True, settings=[item]))
        self.assertEqual(device.group.currentText(), "Weighted Mapping")
        self.assertEqual(device.key.currentText(), "Hot Memory")
        self.assertEqual(device.choice.currentData(), "1")
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 SET weighted_mapping hot_memory_enable 0\r\n")
        self.response(6, dict(ok=True, key=key, value="0", apply="frame"))
        self.assertFalse(self.page._pending)
        device.read.click()
        self.assertEqual(self.page.port.writes[-1], b"@7 GET weighted_mapping hot_memory_enable\r\n")
        self.response(7, dict(ok=True, key=key, value="0", apply="frame"))
        self.assertEqual(device.saved_cfg_settings()[key], "0")

    def test_adaptive_gain_target_span(self):
        self.handshake()
        device = self.page.device
        key = "agc_weighted_adaptive_gain_target_span"
        self.assertEqual(device.key.findData(key), -1)
        item = dict(key=key, group="Weighted", value="160", min=1, max=255, step=1, apply="frame")
        device.refresh.click()
        self.response(5, dict(ok=True, settings=[item]))
        self.assertEqual(device.group.currentText(), "Weighted Mapping")
        self.assertEqual(device.key.currentText(), "Adaptive Gain Target Span (Gray)")
        self.assertEqual(device.value.value(), 160)
        self.assertEqual(device.value.decimals(), 0)
        device.value.setValue(140)
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 SET weighted_mapping adaptive_gain_target_span 140\r\n")
        self.response(6, dict(ok=True, key=key, value="140", apply="frame"))
        self.assertFalse(self.page._pending)
        device.read.click()
        self.assertEqual(self.page.port.writes[-1], b"@7 GET weighted_mapping adaptive_gain_target_span\r\n")
        self.response(7, dict(ok=True, key=key, value="140", apply="frame"))
        self.assertEqual(device.saved_cfg_settings()[key], "140")

    def test_adaptive_gain_controls(self):
        self.handshake()
        device = self.page.device
        entries = (("adaptive_gain_enable", "1"), ("adaptive_gain_min", "1.4"),
                   ("adaptive_gain_max", "5.0"))
        settings = [dict(key="agc_weighted_" + name, group="Weighted", value=value,
                         min=0, max=1 if name.endswith("enable") else 255,
                         step=1 if name.endswith("enable") else 0.1, apply="frame")
                    for name, value in entries]
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        self.assertEqual(device.group.currentText(), "Weighted Mapping")
        for item in settings:
            device.key.setCurrentIndex(device.key.findData(item["key"]))
            self.assertEqual(device.key.currentData(), item["key"])
            if item["step"] == 1:
                self.assertEqual(device.choice.currentData(), "1")
        device.key.setCurrentIndex(device.key.findData("agc_weighted_adaptive_gain_enable"))
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 SET weighted_mapping adaptive_gain_enable 0\r\n")

    def test_tdc_reference_temperature_settings_send_independent_values(self):
        self.handshake()
        device = self.page.device
        device.refresh.click()
        sensor_key = "tdc_sensor_reference_temperature_c"
        lens_key = "tdc_lens_reference_temperature_c"
        settings = [
            {"key": key, "group": "TDC", "value": value,
             "min": -40.0, "max": 125.0, "step": 0.1, "apply": "immediate"}
            for key, value in ((sensor_key, "25.0"), (lens_key, "32.5"))
        ]
        self.response(5, {"ok": True, "settings": settings})
        self.assertEqual(device.group.currentText(), "TDC")
        self.assertEqual(device.key.currentText(), "Sensor Reference Temperature (°C)")
        self.assertIn("background TDC update", device.apply_hint.text())
        self.assertEqual(device.value.value(), 25.0)
        self.assertEqual(device.value.decimals(), 1)
        device.value.setValue(-10.5)
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 SET tdc sensor_reference_temperature_c -10.5\r\n")
        self.response(6, {"ok": True, "key": sensor_key, "value": "-10.5", "apply": "immediate", "persistent": True})
        self.assertFalse(self.page._pending)
        device.key.setCurrentIndex(device.key.findData(lens_key))
        self.assertEqual(device.key.currentText(), "Lens Reference Temperature (°C)")
        self.assertEqual(device.value.value(), 32.5)
        device.value.setValue(30.5)
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@7 SET tdc lens_reference_temperature_c 30.5\r\n")
        self.response(7, {"ok": True, "key": lens_key, "value": "30.5", "apply": "immediate", "persistent": True})
        self.assertEqual(device.saved_cfg_settings(), {sensor_key: "-10.5", lens_key: "30.5"})

    def test_tdc_component_switches_send_independent_commands(self):
        self.handshake()
        device = self.page.device
        sensor_key, lens_key = "tdc_sensor_enable", "tdc_lens_enable"
        settings = [dict(key=key, group="TDC", value="1", min=0, max=1, step=1, apply="immediate")
                    for key in (sensor_key, lens_key)]
        device.refresh.click()
        self.response(5, {"ok": True, "settings": settings})
        self.assertEqual(device.key.currentText(), "Sensor TDC")
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@6 SET tdc sensor_enable 0\r\n")
        self.response(6, dict(ok=True, key=sensor_key, value="0", apply="immediate"))
        self.assertFalse(self.page._pending)
        device.key.setCurrentIndex(device.key.findData(lens_key))
        self.assertEqual(device.key.currentText(), "Lens TDC")
        self.assertEqual(device.choice.currentData(), "1")
        device.choice.setCurrentIndex(device.choice.findData("0"))
        device.apply.click()
        self.assertEqual(self.page.port.writes[-1], b"@7 SET tdc lens_enable 0\r\n")

    def test_bad_crc_nacks_and_stale_worker_ack_after_disconnect_ignored(self):
        self.handshake()
        p = self.page
        _, frames = raw_frames()
        p.port.feed(encode_frame(RAW_BEGIN, 5, 7, 0, frames[0].payload))
        corrupt = bytearray(encode_frame(RAW_DATA, 5, 7, 1, frames[1].payload))
        corrupt[-1] ^= 1
        p.port.feed(corrupt)
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 OK\r\n", p.port.writes)
        p.port.feed(encode_frame(EVENT, 5, 0, 0, js({"event": "recording", "session_id": 1, "link_session": 5,
                    "active": False, "saved": 29, "target": 30, "reason": "user requested stop"})))
        self.assertIn("CRC mismatch", p.device.capture_status.text())
        self.assertNotIn("user requested stop", p.device.capture_status.text())
        self.assertEqual(p.device.progress.value(), 0)
        token = p.writer.generation
        p.disconnect_port()
        count = len(p.port.writes)
        p._writer_acknowledged(token, 7, True)
        p._writer_failed(token, "old connection disk error")
        self.assertEqual(count, len(p.port.writes))
        self.assertEqual(list(Path(self.tmp.name).rglob("*.raw")), [])

    def _retry_recording_frames(self, *, count=1, capability=True):
        self.handshake(record_crc_retry=capability)
        self.assertTrue(self.page.send_command(f"EXEC raw RECORD corrected {count}"))
        self.response(5, {"ok": True, "accepted": "recording"})
        data, frames = raw_frames(name="frame_000031_corrected.raw")
        metadata = dict(frames[0].json(), kind="recording", frame_index=31)
        frames[0] = Frame(RAW_BEGIN, 5, 7, 0, js(metadata))
        return data, frames

    @staticmethod
    def _wire(frame, corrupt=False):
        wire = bytearray(encode_frame(frame.kind, frame.request_id, frame.transfer_id,
                                      frame.sequence, frame.payload))
        if corrupt:
            wire[-1] ^= 1
        return bytes(wire)

    def _record_crc_retry_success(self, failed_kind):
        data, frames = self._retry_recording_frames()
        p = self.page
        fault_index = 1 if failed_kind == RAW_DATA else 3
        packets = [self._wire(frame) for frame in frames]
        if failed_kind == RAW_DATA:
            # Match the board's short CDC write: the next valid header lands
            # inside the advertised payload range of this truncated record.
            packets[fault_index] = packets[fault_index][:-2]
        else:
            packets[fault_index] = self._wire(frames[fault_index], True)
        p.port.feed(b"".join(packets))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        self.assertNotIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 OK\r\n", p.port.writes)
        self.assertTrue(p._recording)
        self.assertEqual(p._capture_error, "")
        self.assertFalse(list(Path(self.tmp.name).rglob("*.part")))
        manifest_path = next(Path(self.tmp.name).rglob("manifest.json"))
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual((manifest["state"], manifest["files_saved"]), ("receiving", 0))
        # Old-ID valid packets and repeated CRC faults stay rejected, including after retry begins.
        p.port.feed(self._wire(frames[1]) + self._wire(frames[1], True))
        retried = [Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in frames]
        p.port.feed(self._wire(retried[0]) + self._wire(frames[2])
                    + self._wire(frames[2], True) + b"".join(map(self._wire, retried[1:])))
        self.pump_until(lambda: b"@0 ACK 8 OK\r\n" in p.port.writes)
        self.assertEqual(p.port.writes.count(b"@0 ACK 7 RETRY\r\n"), 1)
        self.assertNotIn(b"@0 ACK 8 RETRY\r\n", p.port.writes)
        p.port.feed(encode_frame(EVENT, 5, 0, 0, js(dict(
            event="recording", link_session=5, session_id=1, active=False,
            saved=1, target=1, reason="requested image count reached"))))
        self.pump_until(lambda: json.loads(manifest_path.read_text())["state"] == "complete")
        self.assertEqual(next(Path(self.tmp.name).rglob("*.raw")).read_bytes(), data)
        self.assertEqual(len(list(Path(self.tmp.name).rglob("manifest.json"))), 1)
        index = json.loads(manifest_path.with_name("frames.jsonl").read_text())
        self.assertEqual((index["frame_index"], index["filename"]), (31, "frame_000031_corrected.raw"))
        self.assertFalse(any(b"EXEC raw STOP" in write for write in p.port.writes))

    def test_short_recording_data_retries_same_image_after_partial_cleanup(self):
        self._record_crc_retry_success(RAW_DATA)

    def test_recording_end_packet_crc_retries_same_image(self):
        self._record_crc_retry_success(RAW_END)

    def test_snapshot_crc_retry_preserves_completed_stages(self):
        self.handshake(snapshot_crc_retry=True)
        p = self.page
        p.device.snapshot.click()
        self.assertIn(b"@5 EXEC raw SNAPSHOT all\r\n", p.port.writes)

        data, original = raw_frames(transfer=6, name="snapshot_0001_input_raw16_2x2.raw")
        original[0] = Frame(RAW_BEGIN, 5, 6, 0, js(dict(original[0].json(), stage="original")))
        p.port.feed(b"".join(map(self._wire, original)))
        self.pump_until(lambda: b"@0 ACK 6 OK\r\n" in p.port.writes)

        _, corrected = raw_frames()
        p.port.feed(self._wire(corrected[0]) + self._wire(corrected[1])[:-2]
                    + self._wire(corrected[2]))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.part")))
        self.response(5, {"ok": True, "accepted": "snapshot"})

        resent = [Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in corrected]
        p.port.feed(b"".join(map(self._wire, resent)))
        self.pump_until(lambda: b"@0 ACK 8 OK\r\n" in p.port.writes)

        _, agc = raw_frames(transfer=9, name="snapshot_0001_agc_raw16_2x2.raw")
        agc[0] = Frame(RAW_BEGIN, 5, 9, 0, js(dict(agc[0].json(), stage="agc")))
        p.port.feed(b"".join(map(self._wire, agc)))
        self.pump_until(lambda: b"@0 ACK 9 OK\r\n" in p.port.writes)
        manifest = self.finish_snapshot(ok=True)
        self.assertEqual({f.name: f.read_bytes() for f in manifest.parent.glob("*.raw")},
                         {frames[0].json()["filename"]: data for frames in (original, corrected, agc)})
        rows = [json.loads(line) for line in manifest.with_name("frames.jsonl").read_text().splitlines()]
        self.assertEqual([row["stage"] for row in rows], ["original", "corrected", "agc"])
        self.assertFalse(any(b"EXEC raw STOP" in write for write in p.port.writes))

    def test_snapshot_second_crc_failure_stops_without_second_retry(self):
        self.handshake(snapshot_crc_retry=True)
        p = self.page
        p.device.snapshot.click()
        self.response(5, {"ok": True, "accepted": "snapshot"})
        _, frames = raw_frames()
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        resent = [Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in frames]
        p.port.feed(self._wire(resent[0]) + self._wire(resent[1], True))
        self.assertIn(b"@0 ACK 8 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 8 RETRY\r\n", p.port.writes)
        self.pump_until(lambda: not list(Path(self.tmp.name).rglob("*.part")))
        self.assertFalse(list(Path(self.tmp.name).rglob("*.raw")))

    def test_recording_second_crc_failure_stops_without_second_retry(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        retried = [Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in frames]
        p.port.feed(self._wire(retried[0]) + self._wire(retried[1], True))
        self.assertIn(b"@0 ACK 8 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 8 RETRY\r\n", p.port.writes)
        self.assertTrue(any(b"EXEC raw STOP" in write for write in p.port.writes))
        self.pump_until(lambda: not list(Path(self.tmp.name).rglob("*.part")))
        self.assertFalse(list(Path(self.tmp.name).rglob("*.raw")))

    def test_recording_crc_retry_requires_negotiated_current_normal_recording(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(self._wire(frames[0]))
        for capability, stop, kind, request, transfer, payload_crc, bpr, raw_kind in (
            (False, False, RAW_DATA, 4, 7, True, None, "recording"),
            (True, True, RAW_DATA, 4, 7, True, None, "recording"),
            (True, False, RESPONSE, 4, 7, True, None, "recording"),
            (True, False, EVENT, 4, 7, True, None, "recording"),
            (True, False, RAW_BEGIN, 4, 7, True, None, "recording"),
            (True, False, RAW_DATA, 4, 7, False, None, "recording"),
            (True, False, RAW_DATA, 8, 7, True, None, "recording"),
            (True, False, RAW_DATA, 4, 9, True, None, "recording"),
            (True, False, RAW_DATA, 4, 7, True, 4, "recording"),
            (True, False, RAW_DATA, 4, 7, True, None, "snapshot"),
        ):
            with self.subTest(kind=kind, capability=capability, stop=stop, bpr=bpr, raw_kind=raw_kind):
                p._record_crc_retry, p._record_stop_requested = capability, stop
                p.bpr_dialog.capture_request = bpr
                p._active_raw_metadata["kind"] = raw_kind
                self.assertFalse(p._retry_capture_crc(ProtocolFault("CRC", transfer, kind, request, payload_crc)))
        p.bpr_dialog.capture_request = None
        p.disconnect_port()
        self.assertFalse(p._record_crc_retry)
        self.assertIsNone(p._retry_expected)
        self.assertFalse(p._rejected_transfers)

    def test_control_payload_crc_never_retries_recording(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(self._wire(frames[0]))
        p.port.feed(self._wire(Frame(RESPONSE, 5, 7, 0, js({"ok": True})), True))
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)

    def test_manual_stop_before_worker_retry_barrier_suppresses_retry(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        entered, release = threading.Event(), threading.Event()
        retry = RawReceiver.retry

        def blocked(receiver, transfer):
            entered.set()
            release.wait(3)
            retry(receiver, transfer)

        with patch.object(RawReceiver, "retry", blocked):
            try:
                p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
                self.pump_until(entered.is_set)
                self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)
                p.message_edit.setText("EXEC raw STOP")
                p.send_message()
                self.assertTrue(p._record_stop_requested)
            finally:
                release.set()
            self.pump_until(lambda: b"@0 ACK 7 ERROR\r\n" in p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)

    def test_retry_begin_must_keep_recording_image_identity(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        metadata = dict(frames[0].json(), frame_index=32, filename="frame_000032_corrected.raw")
        p.port.feed(self._wire(Frame(RAW_BEGIN, 5, 8, 0, js(metadata))))
        self.assertIn(b"@0 ACK 8 ERROR\r\n", p.port.writes)
        self.assertIn("changed the image identity", p._capture_error)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.raw")))

    def test_bpr_without_its_own_capability_does_not_retry(self):
        self.handshake(record_crc_retry=True)
        p = self.page
        self.assertTrue(p.send_command("EXEC raw RECORD original 12 BPR"))
        self.response(5, {"ok": True, "accepted": "recording"})
        _, frames = raw_frames(name="frame_000000_original.raw")
        metadata = dict(frames[0].json(), kind="recording", stage="original")
        p.port.feed(self._wire(Frame(RAW_BEGIN, 5, 7, 0, js(metadata))) + self._wire(frames[1], True))
        self.assertIsNone(p.bpr_dialog.capture_request)
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)

    def test_bpr_missing_packet_retries_the_same_frame_once(self):
        self.handshake(bpr_capture=True, bpr_crc_retry=True)
        p = self.page
        self.assertTrue(p.send_command("EXEC raw RECORD original 12 BPR"))
        self.response(5, {"ok": True, "accepted": "recording"})
        data, frames = raw_frames(name="frame_000000_original.raw")
        metadata = dict(frames[0].json(), kind="recording", stage="original")
        frames[0] = Frame(RAW_BEGIN, 5, 7, 0, js(metadata))
        p.port.feed(self._wire(frames[0]) + self._wire(frames[2]))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        p.port.feed(self._wire(frames[1]))  # Ignore any remaining packets from attempt 1.
        p.port.feed(b"".join(self._wire(Frame(frame.kind, 5, 8, frame.sequence, frame.payload)) for frame in frames))
        self.pump_until(lambda: b"@0 ACK 8 OK\r\n" in p.port.writes)
        self.assertEqual(p.port.writes.count(b"@0 ACK 7 RETRY\r\n"), 1)
        self.assertEqual([path.read_bytes() for path in Path(self.tmp.name).rglob("*.raw")], [data])

    def test_rejected_or_delayed_start_response_does_not_rearm_after_stop(self):
        self.handshake(record_crc_retry=True)
        p = self.page
        self.assertTrue(p.send_command("EXEC raw RECORD corrected 1"))  # 4
        self.assertTrue(p.send_command("EXEC raw STOP"))  # 5, before START acknowledgement
        self.response(5, {"ok": True, "accepted": "recording"})
        self.assertTrue(p._record_stop_requested)
        self.assertTrue(p.send_command("EXEC raw RECORD corrected 1"))  # 6, rejected
        self.response(7, {"ok": False, "error": "RAW_CAPTURE_BUSY"})
        self.assertTrue(p._record_stop_requested)
        self.assertTrue(p.send_command("EXEC raw RECORD corrected 1"))  # 7, accepted after STOP
        self.response(8, {"ok": True, "accepted": "recording"})
        self.assertFalse(p._record_stop_requested)

    def test_whole_file_crc_failure_never_requests_retry(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(b"".join(map(self._wire, frames[:-1])))
        bad_end = Frame(RAW_END, 5, 7, 3, js({"bytes": 8, "crc32": 0}))
        p.port.feed(self._wire(bad_end))  # Frame payload CRC is valid; whole-file CRC is wrong.
        self.pump_until(lambda: b"@0 ACK 7 ERROR\r\n" in p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.raw")))

    def test_older_recording_peer_keeps_error_ack_and_stop_behavior(self):
        _, frames = self._retry_recording_frames(capability=False)
        p = self.page
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)
        self.assertTrue(any(b"EXEC raw STOP" in write for write in p.port.writes))

    def test_retry_budget_resets_for_the_next_recording_image(self):
        _, frames = self._retry_recording_frames(count=2)
        p = self.page
        p.port.feed(self._wire(frames[0]) + self._wire(frames[1], True))
        self.pump_until(lambda: b"@0 ACK 7 RETRY\r\n" in p.port.writes)
        retried = [Frame(f.kind, f.request_id, 8, f.sequence, f.payload) for f in frames]
        p.port.feed(b"".join(map(self._wire, retried)))
        self.pump_until(lambda: b"@0 ACK 8 OK\r\n" in p.port.writes)
        metadata = dict(frames[0].json(), frame_index=32, filename="frame_000032_corrected.raw")
        p.port.feed(self._wire(Frame(RAW_BEGIN, 5, 9, 0, js(metadata)))
                    + self._wire(Frame(RAW_DATA, 5, 9, 1, frames[1].payload), True))
        self.pump_until(lambda: b"@0 ACK 9 RETRY\r\n" in p.port.writes)
        self.assertNotIn(b"@0 ACK 9 ERROR\r\n", p.port.writes)

    def test_recording_disk_sync_failure_never_requests_retry(self):
        _, frames = self._retry_recording_frames()
        p = self.page
        p.port.feed(b"".join(map(self._wire, frames[:-1])))
        self.pump_until(lambda: bool(list(Path(self.tmp.name).rglob("*.part"))))
        with patch("thermal_toolkit.features.serial_terminal.raw_receiver.os.fsync", side_effect=OSError("disk full")):
            p.port.feed(self._wire(frames[-1]))
            self.pump_until(lambda: bool(p._capture_error))
        self.assertIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)
        self.assertNotIn(b"@0 ACK 7 RETRY\r\n", p.port.writes)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.raw")))

    def test_read_all_shows_cfg_values_in_console(self):
        self.handshake()
        p = self.page
        self.assertNotIn("@2 LIST", p.console.toPlainText())
        p.device.refresh.click()
        self.assertEqual(p.port.writes[-1], b"@5 LIST system settings\r\n")
        settings = [
            {"key": "agc_weighted_clip_limit", "group": "Weighted", "value": "2.3",
             "min": 0, "max": 100, "step": 0.1, "apply": "frame"},
            {"key": "fps", "group": "Liveview", "value": "25",
             "min": 1, "max": 30, "step": 1, "apply": "restart"},
        ]
        self.response(5, {"ok": True, "settings": settings})
        console = p.console.toPlainText()
        self.assertIn("RX  @5 LIST system settings (2 device settings)", console)
        self.assertIn("agc_weighted_clip_limit = 2.3", console)
        self.assertIn("fps = 25", console)
        self.assertNotIn("shutter =", console)
        self.assertEqual(p.device.value.value(), 2.3)

    def test_manual_status_displays_reply_in_console(self):
        self.handshake(firmware="v3.5.0")
        p = self.page
        self.assertFalse(p.device.action_buttons["NUC"].isEnabled())
        self.assertFalse(p.device.action_buttons["BPR"].isEnabled())
        self.assertIn("NT533 / v3.5.0", p.status_label.text())
        self.assertNotIn("@3 GET system status", p.console.toPlainText())
        p.device.read_status.click()
        self.assertEqual(p.port.writes[-1], b"@5 GET system status\r\n")
        self.response(5, {"ok": True, "liveview": True, "agc": "off"})
        self.assertIn('RX  @5 GET system status {"firmware": "v3.5.0", "ok": true, "liveview": true, "agc": "off"}',
                      p.console.toPlainText())

        p.message_edit.setText("GET system status")
        p.send_btn.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET system status\r\n")
        self.response(6, {"ok": True, "liveview": True, "firmware": "v3.5.1"})
        self.assertIn('RX  @6 GET system status {"firmware": "v3.5.1", "ok": true, "liveview": true}', p.console.toPlainText())
        p.disconnect_port()
        self.assertIsNone(p._firmware_version)
        self.assertNotIn("v3.5.0", p.status_label.text())
        self.assertFalse(p.device.read_status.isEnabled())

    def test_vtemp_d_has_its_own_readout_and_rejects_stale_samples(self):
        self.handshake(tdc_temperature=True, sensor_vtemp=True)
        p = self.page
        adc = p.device.action_buttons["GET sensor temperature"]
        digital = p.device.action_buttons["GET sensor vtemp"]
        label = p.device.vtemp_temperature
        grid = p.device.sensors_section.layout()
        self.assertIs(grid.itemAtPosition(1, 1).widget(), label)
        self.assertIs(grid.itemAtPosition(1, 2).widget(), digital)
        self.assertIs(grid.itemAtPosition(3, 0).widget(), p.device.sensor_divider)
        adc.click()
        self.response(5, dict(ok=True, value=42.25))
        digital.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET sensor vtemp\r\n")
        self.assertEqual(label.text(), "Reading...")
        self.assertFalse(digital.isEnabled())
        sample = dict(ok=True, module="sensor", parameter="vtemp", unit="C",
                      frames=30, age_ms=12, value=49.218)
        self.response(6, sample)
        self.assertEqual(label.text(), "49.2180")
        self.assertIn("12 ms", label.toolTip())
        for i, bad in enumerate((dict(age_ms=1000), dict(frames=3), dict(value=True),
                                 dict(value=float("nan")), dict(parameter="temperature")), 7):
            digital.click()
            self.response(i, {**sample, **bad})
            self.assertEqual(label.text(), "Read failed")
        digital.click()
        self.response(12, dict(ok=False, error="VTEMP_UNAVAILABLE"))
        self.assertEqual(label.text(), "Unavailable")
        self.assertEqual(label.toolTip(), "")
        digital.click()
        command, sent, quiet = p._pending[13]
        p._pending[13] = (command, sent - 11, quiet)
        p._check_timeouts()
        self.assertEqual(label.text(), "Read timed out")
        self.assertEqual(p.device.sensor_temperature.text(), "42.2500")
        self.assertEqual(p.device.lens_temperature.text(), "Not read")
        p.disconnect_port()
        self.assertFalse(digital.isEnabled())
        self.assertEqual(label.text(), "Not read")

    def test_individual_temperature_reads_keep_other_channel_and_clear_on_disconnect(self):
        self.handshake(tdc_temperature=True)
        p = self.page
        self.assertFalse(p.device.action_buttons["GET sensor vtemp"].isEnabled())
        sensor = p.device.action_buttons["GET sensor temperature"]
        lens = p.device.action_buttons["GET lens temperature"]
        sensor.click()
        self.assertEqual(p.port.writes[-1], b"@5 GET sensor temperature\r\n")
        self.assertEqual(p.device.sensor_temperature.text(), "Reading...")
        self.assertEqual(p.device.lens_temperature.text(), "Not read")
        self.assertFalse(sensor.isEnabled())
        self.response(5, dict(ok=True, module="sensor", parameter="temperature", value=31.125, unit="C"))
        self.assertEqual(p.device.sensor_temperature.text(), "31.1250")
        lens.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET lens temperature\r\n")
        self.response(6, dict(ok=True, module="lens", parameter="temperature", value=-5.0625, unit="C"))
        self.assertEqual(p.device.lens_temperature.text(), "-5.0625")
        sensor.click()
        self.response(7, dict(ok=False, error="SENSOR_TEMPERATURE_READ_FAILED"))
        self.assertEqual(p.device.sensor_temperature.text(), "Read failed")
        self.assertEqual(p.device.lens_temperature.text(), "-5.0625")
        p.disconnect_port()
        self.assertEqual(p.device.lens_temperature.text(), "Not read")
        self.assertFalse(sensor.isEnabled())
        self.assertFalse(lens.isEnabled())

    def test_temperature_timeout_and_invalid_values_are_per_channel(self):
        self.handshake(tdc_temperature=True)
        p = self.page
        button = p.device.action_buttons["GET sensor temperature"]
        button.click()
        self.response(5, dict(ok=True, value=True))
        self.assertEqual(p.device.sensor_temperature.text(), "Read failed")
        button.click()
        self.response(6, dict(ok=True, value=float("nan")))
        self.assertEqual(p.device.sensor_temperature.text(), "Read failed")
        button.click()
        command, sent, quiet = p._pending[7]
        p._pending[7] = (command, sent - 11, quiet)
        p._check_timeouts()
        self.assertEqual(p.device.sensor_temperature.text(), "Read timed out")
        self.assertEqual(p.device.lens_temperature.text(), "Not read")
        self.assertTrue(button.isEnabled())

    def test_temperature_buttons_disabled_without_individual_firmware_capabilities(self):
        self.handshake()
        for command in ("GET sensor temperature", "GET lens temperature"):
            self.assertFalse(self.page.device.action_buttons[command].isEnabled())
        self.assertTrue(self.page.device.sensor_rows["gsk"].input.isHidden())

    def test_gsk_row_reads_writes_and_preserves_input_on_failure(self):
        self.handshake(sensor_commands=("GET sensor gsk", "SET sensor gsk <0x0000-0x03FF>"))
        p = self.page
        device = p.device
        self.assertIn("Sensor & Lens", device.sensors_section.title().replace("&&", "&"))
        row = device.sensor_rows["gsk"]
        self.assertTrue(all(device.sensor_rows[name].input.isHidden() for name in ("gfid", "tint", "cint")))
        self.assertFalse(row.input.isHidden())
        self.assertFalse(row.write.isEnabled())

        row.read.click()
        self.assertEqual(p.port.writes[-1], b"@5 GET sensor gsk\r\n")
        self.assertFalse(row.input.isEnabled())
        self.response(5, dict(ok=True, value="0x016d"))
        self.assertEqual(row.input.text(), "016D")

        row.input.setText("0400")
        self.assertFalse(row.write.isEnabled())
        self.assertIn("03FF", row.status.text())
        row.input.setText("2ab")
        row.write.click()
        self.assertEqual(p.port.writes[-1], b"@6 SET sensor gsk 0x02AB\r\n")
        self.response(6, dict(ok=False, error="SENSOR_GSK_WRITE_FAILED"))
        self.assertEqual(row.input.text(), "2ab")
        self.assertIn("write failed", row.status.text())

        row.write.click()
        self.response(7, dict(ok=False, error="SENSOR_GSK_CFG_SAVE_FAILED"))
        self.assertEqual(row.input.text(), "2ab")
        self.assertIn("Previous GSK restored", row.status.text())

        row.write.click()
        self.response(8, dict(ok=True, value="0x02AB", apply="immediate", persistent=True))
        self.assertEqual(row.input.text(), "02AB")
        self.assertIn("saved to CFG", row.status.text())

        row.write.click()
        self.response(9, dict(ok=True, value="0x02AB", apply="runtime_only", persistent=False))
        self.assertIn("CFG save was not confirmed", row.status.text())

        row.read.click()
        command, sent, quiet = p._pending[10]
        p._pending[10] = (command, sent - 11, quiet)
        p._check_timeouts()
        self.assertIn("timed out", row.status.text())
        self.assertTrue(row.read.isEnabled())

        device.sensors_section.set_expanded(False)
        p.disconnect_port()
        device.sensors_section.set_expanded(True)
        self.assertTrue(row.input.isHidden())
        self.assertEqual(row.input.text(), "")

    def test_atto_registers_use_independent_values_and_report_persistence(self):
        fields = (("gfid", "0018", "00DD", "00AE", "00DE"),
                  ("tint", "000A", "02D6", "0273", "02D7"),
                  ("cint", "0000", "0005", "0005", "0006"))
        commands = [command for name, low, high, *_ in fields
                    for command in (f"GET sensor {name}", f"SET sensor {name} <0x{low}-0x{high}>")]
        self.handshake(sensor_commands=commands)
        device = self.page.device
        rows = device.sensor_rows
        self.assertTrue(rows["gsk"].input.isHidden())
        request = 5
        for name, low, high, hardware, invalid in fields:
            row = rows[name]
            self.assertFalse(row.input.isHidden())
            row.read.click()
            self.assertTrue(all(not item.read.isEnabled() for item in rows.values()))
            self.assertEqual(self.page.port.writes[-1], f"@{request} GET sensor {name}\r\n".encode())
            self.response(request, dict(ok=True, value="0x" + hardware, persistent=False))
            request += 1
            self.assertEqual(row.input.text(), hardware)
            row.input.setText(invalid)
            self.assertFalse(row.write.isEnabled())
            self.assertIn(high, row.status.text())
            row.input.setText(low)
            self.assertTrue(row.write.isEnabled())
            row.write.click()
            self.assertEqual(self.page.port.writes[-1], f"@{request} SET sensor {name} 0x{low}\r\n".encode())
            self.response(request, dict(ok=False, error=f"SENSOR_{name.upper()}_CFG_SAVE_FAILED"))
            request += 1
            self.assertIn(f"Previous {name.upper()} restored", row.status.text())
            self.assertEqual(row.input.text(), low)
            row.write.click()
            self.response(request, dict(ok=True, value="0x" + low, persistent=True))
            self.assertIn("saved to CFG", row.status.text())
            request += 1
        self.assertEqual(rows["cint"].label.text(), "CINT (1 pF)")
        self.assertEqual([rows[name].input.text() for name, *_ in fields], ["0018", "000A", "0000"])
        device.set_capture_active(True)
        self.assertTrue(all(not row.write.isEnabled() for row in rows.values()))
        device.set_capture_active(False)
        device.set_sensor_commands(["GET sensor tint", "SET sensor tint <0x000A-0x05D6>", "GET sensor cint"])
        self.assertTrue(rows["cint"].input.isHidden())
        rows["tint"].input.setText("05D6")
        self.assertTrue(rows["tint"].write.isEnabled())
        rows["tint"].input.setText("0009")
        self.assertFalse(rows["tint"].write.isEnabled())
        self.page.disconnect_port()
        self.assertTrue(all(row.input.isHidden() and not row.input.text() for row in rows.values()))

    def test_console_settings_runtime_reads_and_filtered_lists(self):
        self.handshake(initial_status={"gamma": False, "shutter": "open"})
        p = self.page
        self.assertTrue(p.device.sensor_rows["gsk"].input.isHidden())
        self.assertEqual(p.port.writes[:3], [b"@1 HELLO\r\n", b"@2 LIST system settings\r\n", b"@3 GET system status\r\n"])
        p.message_edit.setText("GET weighted_mapping clip_limit")
        p.send_message()
        self.assertEqual(p.port.writes[-1], b"@5 GET weighted_mapping clip_limit\r\n")
        self.response(5, dict(ok=True, key="agc_weighted_clip_limit", value="2.3"))
        p.message_edit.setText("SET weighted_mapping clip_limit 3.0")
        p.send_message()
        self.assertEqual(p.port.writes[-1], b"@6 SET weighted_mapping clip_limit 3.0\r\n")
        self.response(6, dict(ok=True, key="agc_weighted_clip_limit", value="3.0", apply="frame"))
        self.assertFalse(self.page._pending)
        p.device.refresh.click()
        self.assertEqual(p.port.writes[-1], b"@7 LIST system settings\r\n")
        descriptors = [dict(item) for item in p.device.schema.values()]
        for item in descriptors:
            if item["key"] == "gamma":
                item["group"] = "Display"  # Firmware schema is normalized to Toolkit's Gamma group.
                item["value"] = "1"
            elif item["key"] == "shutter":
                item["value"] = "closed"
        self.response(7, dict(ok=True, settings=descriptors))
        self.assertGreaterEqual(p.device.group.findText("Gamma"), 0)
        self.assertEqual(p.device.schema["gamma"]["value"], "1")
        self.assertEqual(p.device.schema["shutter"]["value"], "closed")
        p.send_command("GET gamma enable")
        self.assertEqual(p.port.writes[-1], b"@8 GET gamma enable\r\n")
        self.response(8, dict(ok=True, key="gamma", value="1", persistent=False))
        self.assertEqual(p.device.schema["gamma"]["value"], "1")
        p.send_command("GET shutter state")
        self.response(9, dict(ok=True, key="shutter", value="closed", persistent=False))
        self.assertEqual(p.device.schema["shutter"]["value"], "closed")
        keys = set(p.device.schema)
        p.send_command("LIST weighted_mapping settings")
        self.response(10, dict(ok=True, settings=[p.device.schema["agc_weighted_clip_limit"]]))
        self.assertEqual(set(p.device.schema), keys)

    def assert_last_command(self, request, command):
        cmd = decode_command(command)
        expected = cmd.text
        self.assertEqual(self.page.port.writes[-1], f"@{request} {expected}\r\n".encode())

    def feed_bpr_frames(self, request, session, dn):
        p = self.page
        self.response(request, {"ok": True, "accepted": "recording"})
        for index in range(12):
            transfer = session * 100 + index
            image = np.full((480, 640), dn + index, dtype="<u2")
            image[13, 11] += 100  # stable DC offset, comparison only
            if dn == 2000:
                image[14, 12] -= 450  # low response, included in DPC
            data = image.tobytes()
            metadata = {"kind": "recording", "stage": "original", "frame_index": index,
                        "filename": f"frame_{index:06}_original.raw", "session_id": session,
                        "link_session": 5, "width": 640, "height": 480, "bytes": len(data),
                        "format": "u16le", "container_bits": 16, "sensor_bits": 12}
            frames = [encode_frame(RAW_BEGIN, request, transfer, 0, js(metadata))]
            for seq, offset in enumerate(range(0, len(data), 32768), 1):
                frames.append(encode_frame(RAW_DATA, request, transfer, seq, data[offset:offset + 32768]))
            frames.append(encode_frame(RAW_END, request, transfer, len(frames),
                          js({"bytes": len(data), "crc32": zlib.crc32(data)})))
            p.port.feed(b"".join(frames))
            self.pump_until(lambda: p.port.writes[-1] == f"@0 ACK {transfer} OK\r\n".encode())
        self.bpr_recording_end(request, session, 12, "requested image count reached")

    def bpr_recording_end(self, request, session, saved, reason):
        self.page.port.feed(encode_frame(EVENT, request, 0, 0, js(dict(
            event="recording", link_session=5, session_id=session, active=False,
            saved=saved, target=12, reason=reason,
        ))))

    def test_bpr_calibration_from_raw_to_automatic_dpc_upload(self):
        self.handshake(nuc_calibration=True, bpr_capture=True)
        p = self.page
        device = p.device
        device.action_buttons["BPR"].click()
        dialog = p.bpr_dialog
        self.assertTrue(dialog.parameters.isVisible())
        self.assertTrue(dialog.result_banner.isHidden())
        fields = dialog.parameters.fields
        self.assertEqual(fields["average_frames"].value(), 32)
        parameters = {"dead_dn": 24, "saturated_dn": 4072, "noise_factor": 4.25,
                      "response_low_percent": 68., "response_high_percent": 135.,
                      "average_frames": 12, "temperature_a": 28.25, "temperature_b": 53.5}
        for key, value in parameters.items():
            fields[key].setValue(value)
        self.assertEqual(dialog.capture_button.text(), "Start Calibration")
        writes = list(p.port.writes)
        dialog.capture_button.click()
        self.assertEqual(p.port.writes, writes)
        self.assertFalse(dialog.parameters.isEnabled())
        self.assertEqual(fields["noise_factor"].value(), parameters["noise_factor"])
        self.assertEqual(dialog.capture_button.text(), "Capture Low")
        self.assertIn("28.25 °C", dialog.instruction.text())
        dialog.capture_button.click()
        request = 5
        self.assert_last_command(request, "EXEC raw RECORD original 12 BPR")
        self.feed_bpr_frames(request, 1, 1000)
        self.pump_until(lambda: dialog.phase == "high")
        self.assertIn("53.5 °C", dialog.instruction.text())
        self.assertTrue(dialog.result_banner.isHidden())
        dialog.capture_button.click()
        request += 1
        self.assert_last_command(request, "EXEC raw RECORD original 12 BPR")
        self.feed_bpr_frames(request, 2, 2000)
        self.pump_until(lambda: p.uploader.phase == "begin", timeout=15)
        self.assertTrue(dialog.result_banner.isHidden())

        out, = (Path(self.tmp.name) / "bad_pixel_calibration").iterdir()
        table = (out / "dpc_table.bin").read_bytes()
        report = json.loads((out / "calibration_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(report["temporal_count"], 12)
        self.assertEqual(report["source_a"], report["temporal_sources"][0])
        self.assertEqual(Path(report["source_a"]).name, "frame_000000_original.raw")
        self.assertEqual(Path(report["source_b"]).name, "frame_000000_original.raw")
        self.assertEqual(np.fromfile(out / "temperature_a.raw", dtype="<u2")[0], 1006)
        self.assertEqual(np.fromfile(out / "temperature_b.raw", dtype="<u2")[0], 2006)
        self.assertEqual(len(report["high_sources"]), 12)
        self.assertEqual(report["method_counts"], {"Dead / Saturated": 0, "Responsivity": 1, "Temporal Noise": 0})
        self.assertEqual(report["legacy_comparison"]["method_counts"]["DC Level"], 1)
        np.testing.assert_array_equal(np.frombuffer(table, "<u2")[:4], [0x8000 | 14, 12, 0xffff, 0])
        self.assertEqual({key: report["parameters"][key] for key in parameters}, parameters)
        self.assertEqual(report["union_count"], 1)
        self.assertEqual(len(table), 16384)
        self.assertEqual(len(list((Path(self.tmp.name) / "virtual_com").rglob("*.raw"))), 24)
        request += 1
        self.assertEqual(p.port.writes[-1], f"@{request} FILE BEGIN dpc 16384 {zlib.crc32(table)}\r\n".encode())
        device_path = "/mnt/userdata/thermal_op/dpc_table.bin"
        self.response(request, dict(ok=True, upload_id=7, chunk=256, path=device_path))
        for seq in range(64):
            request += 1
            data = table[seq * 256:(seq + 1) * 256]
            self.assertEqual(p.port.writes[-1], f"@{request} FILE DATA 7 {seq} {data.hex()}\r\n".encode())
            self.response(request, dict(ok=True, upload_id=7, received=(seq + 1) * 256, next_sequence=seq + 1))
        request += 1
        self.assertEqual(p.port.writes[-1], f"@{request} FILE END 7\r\n".encode())
        self.assertTrue(dialog.result_banner.isHidden())
        self.response(request, dict(ok=True, upload_id=7, completed="dpc_upload", bytes=len(table),
                                    crc32=zlib.crc32(table), path=device_path, apply="loaded"))
        self.assertIn(device_path, dialog.notice.text())
        self.assertFalse(dialog.phase)
        self.assertTrue(dialog.result_banner.isVisible())
        self.assertEqual(dialog.result_banner.title.text(), "BPR Calibration Successful")
        dialog.cancel_button.click()
        p.open_bpr_calibration()
        self.assertTrue(dialog.isVisible())
        self.assertTrue(dialog.result_banner.isHidden())

    def test_bpr_incomplete_capture_can_retry_and_cancel_without_upload(self):
        self.handshake(bpr_capture=True)
        p = self.page
        p.open_bpr_calibration()
        dialog = p.bpr_dialog
        writes = list(p.port.writes)
        dialog.capture_button.click()
        dialog.cancel_button.click()
        self.assertEqual(p.port.writes, writes)
        p.open_bpr_calibration()
        self.assertEqual(dialog.capture_button.text(), "Start Calibration")
        dialog.capture_button.click()
        dialog.capture_button.click()
        self.response(5, {"ok": True, "accepted": "recording"})
        self.bpr_recording_end(99, 7, 4, "Unrelated recording")
        self.assertEqual(dialog.capture_request, 5)
        self.bpr_recording_end(5, 1, 11, "PC save acknowledgement timed out")
        self.assertEqual(dialog.phase, "low")
        self.assertIn("timed out", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        dialog.capture_button.click()
        self.assert_last_command(6, "EXEC raw RECORD original 32 BPR")
        self.response(6, {"ok": True, "accepted": "recording"})
        dialog.cancel_button.click()
        self.assertEqual(p.port.writes[-1], b"@7 EXEC raw STOP\r\n")
        self.response(7, {"ok": True, "accepted": "record_stop"})
        self.bpr_recording_end(6, 2, 0, "user requested stop")
        self.assertFalse(dialog.phase)
        self.assertIn("cancelled", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertFalse(any(b"FILE BEGIN" in line for line in p.port.writes))

    def _nuc_command(self, command):
        rid, sent = self.page.port.writes[-1].decode().strip().split(" ", 1)
        self.assertEqual(sent, decode_command(command).text)
        return int(rid[1:])

    def _begin_nuc_raw(self, request, point, transfer):
        metadata = dict(kind="nuc", stage=f"nuc_{point.lower()}", link_session=5, session_id=transfer,
                        width=640, height=480, container_bits=16, format="u16le", bytes=640 * 480 * 2)
        self.page.port.feed(encode_frame(RAW_BEGIN, request, transfer, 0, js(metadata)))

    def _send_nuc_raw(self, point, transfer, pixel_values, *, corrupt=False):
        request = self._nuc_command(f"EXEC nuc CAPTURE {point}")
        data = np.resize(np.array(pixel_values, dtype="<u2"), 640 * 480).tobytes()
        self._begin_nuc_raw(request, point, transfer)
        chunk = 16 * 1024
        for sequence, offset in enumerate(range(0, len(data), chunk), 1):
            self.page.port.feed(encode_frame(RAW_DATA, request, transfer, sequence, data[offset:offset + chunk]))
        crc = zlib.crc32(data) ^ int(corrupt)
        self.page.port.feed(encode_frame(RAW_END, request, transfer, sequence + 1,
                                        js(dict(bytes=len(data), crc32=crc))))
        status = "ERROR" if corrupt else "OK"
        self.assertEqual(self.page.port.writes[-1], f"@0 ACK {transfer} {status}\r\n".encode())
        return request

    def test_two_point_nuc_dialog_averages_raw_calculates_and_uploads_pair(self):
        self._exercise_nuc_upload(joint=False)

    def test_joint_nuc_bpr_uses_one_capture_one_mask_and_one_commit(self):
        self._exercise_nuc_upload(joint=True)

    def _exercise_nuc_upload(self, joint):
        self.handshake(nuc_calibration=True, joint=joint)
        p = self.page
        self.assertEqual(p.device.action_buttons["NUC_BPR"].isEnabled(), joint)
        p.device.action_buttons["NUC_BPR" if joint else "NUC"].click()
        self.assertEqual(p.nuc_dialog.include_bpr, joint)
        if joint:
            self.assertIn("NUC + BPR", p.nuc_dialog.windowTitle())
            self.assertIn("replace K/B", p.nuc_dialog.instruction.text())
        dialog = p.nuc_dialog
        self.assertTrue(dialog.isVisible())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertTrue(dialog.start.isEnabled())
        self.assertFalse(dialog.high.isEnabled())
        self.assertTrue(dialog.parameters.isVisible())
        field = dialog.parameters.fields["average_frames"]
        self.assertEqual((field.minimum(), field.value(), field.maximum()), (1, 32, 64))
        if joint:
            field.lineEdit().setText("1")
            dialog.start.click()
            self.assertIn("at least 2 frames", dialog.parameters.status.text())
            self.assertTrue(dialog.start.isEnabled())
        field.lineEdit().setText("2")
        dialog.start.click()
        request = self._nuc_command("EXEC nuc START")
        self.assertEqual(field.value(), 2)
        self.assertFalse(dialog.parameters.isEnabled())
        self.response(request, {"ok": True, "nuc_phase": 1, "nuc_active": False, "nuc_table_loaded": False})
        self.assertTrue(dialog.low.isEnabled())
        self.assertFalse(p.device.start.isEnabled())
        dialog.low.click()
        # Pixel 0 has normal average but excessive temporal noise. Pixel 1 has zero response.
        pixels = 640 * 480
        low_a = np.resize([2998, 3001], pixels)
        low_b = np.resize([3001, 3000], pixels)
        low_a[0], low_b[0] = 2950, 3050
        request = self._send_nuc_raw("LOW", 45, low_a)
        self.response(request, {"ok": True, "nuc_phase": 1})
        self.assertFalse(dialog.high.isEnabled())
        self.assertIn("2 / 2", dialog.notice.text())
        request = self._send_nuc_raw("LOW", 46, low_b)
        self.response(request, {"ok": True, "nuc_phase": 1})
        request = self._nuc_command("EXEC nuc FINISH LOW")
        self.response(request, {"ok": True, "nuc_phase": 2})
        np.testing.assert_array_equal(dialog._low_std[:4], [50, .5, 1.5, .5])
        expected = np.resize([2999.5, 3000.5], pixels)
        expected[0] = 3000
        np.testing.assert_array_equal(dialog.low_raw, expected)
        self.assertIn("Toolkit averaged 2 low-temperature RAW frames", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertTrue(dialog.high.isEnabled())
        self.assertFalse(field.isEnabled())
        dialog.high.click()
        high_a = np.resize([3126, 3132], pixels)
        high_b = np.resize([3129, 3125], pixels)
        high_a[1] = high_b[1] = 3001
        request = self._send_nuc_raw("HIGH", 47, high_a)
        self.response(request, {"ok": True, "nuc_phase": 2})
        request = self._send_nuc_raw("HIGH", 48, high_b)
        self.response(request, {"ok": True, "nuc_phase": 2})
        request = self._nuc_command("EXEC nuc FINISH HIGH")
        self.response(request, {"ok": True, "nuc_phase": 3})
        self.pump_until(lambda: dialog.uploader.active or dialog.pending, timeout=20)
        pair = b"\x80\0" * pixels + bytes(4) + b"\x04\0\xfc\xff" * (pixels // 2 - 1)
        if joint:
            # Same coordinates as the two neutralized B entries. Row zero, x=0 and x=1.
            pair += b"\0\x80\0\0\1\0\xff\xff" + bytes(16384 - 8)
        kind = "nuc_kb_bpr" if joint else "nuc_kb_x8"
        crc = zlib.crc32(pair)
        request = self._nuc_command(f"FILE BEGIN {kind} {len(pair)} {crc}")
        path = "/mnt/userdata/thermal_op"
        self.response(request, dict(ok=True, upload_id=89, chunk=256, path=path))
        for sequence, offset in enumerate(range(0, len(pair), 256)):
            block = pair[offset:offset + 256]
            request = self._nuc_command(f"FILE DATA 89 {sequence} {block.hex()}")
            self.response(request, dict(ok=True, upload_id=89, received=offset + len(block),
                                        next_sequence=sequence + 1))
        request = self._nuc_command("FILE END 89")
        self.assertFalse(dialog.cancel.isEnabled())
        self.assertTrue(dialog.result_banner.isHidden())
        completed = "nuc_kb_bpr_upload" if joint else "nuc_kb_upload"
        self.response(request, dict(ok=True, completed=completed, upload_id=89, path=path,
                                    bytes=len(pair), crc32=crc, apply="loaded"))
        self.assert_last_command(request + 2, "LIST system settings")
        self.assertIn("K/B saved and NUC active", dialog.notice.text())
        self.assertIn("Masked 2 pixels (K=128, B=0).", dialog.notice.text())
        self.assertIn("BPR table updated" if joint else "BPR table unchanged", dialog.notice.text())
        self.assertEqual(sum(b"FILE BEGIN" in command for command in p.port.writes), 1)
        self.assertFalse(any(b"FILE BEGIN dpc" in command for command in p.port.writes))
        self.assertTrue(dialog.result_banner.isVisible())
        self.assertEqual(dialog.result_banner.title.text(),
                         "NUC + BPR Calibration Successful" if joint else "NUC Calibration Successful")
        self.response(request + 1, {"ok": True, "nuc_phase": 0, "nuc_active": True, "nuc_table_loaded": True})
        self.response(request + 2, {"ok": True, "settings": []})
        self.assertIn("NUC: On", dialog.table_status.text())
        self.assertTrue(p.device.start.isEnabled())
        self.assertTrue(dialog.parameters.isEnabled())
        self.assertFalse(Path(self.tmp.name, "virtual_com").exists())
        dialog.cancel.click()
        self.assertFalse(dialog.isVisible())
        p.device.action_buttons["NUC"].click()
        self.assertFalse(dialog.include_bpr)
        self.assertIn("only K/B", dialog.instruction.text())
        dialog.start.click()
        self.assertTrue(dialog.result_banner.isHidden())
        request = self._nuc_command("EXEC nuc START")
        self.response(request, {"ok": False, "error": "NUC_LIVEVIEW_REQUIRED"})
        self.assertTrue(dialog.result_banner.isHidden())

    def test_two_point_nuc_dialog_reports_missing_liveview_and_cancels(self):
        self.handshake(nuc_calibration=True)
        p = self.page
        dialog = p.nuc_dialog
        dialog.start.click()
        self.response(5, {"ok": False, "error": "NUC_LIVEVIEW_REQUIRED"})
        self.assertIn("Start Liveview", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertEqual(p.port.writes[-1], b"@6 GET system status\r\n")
        self.response(6, {"ok": True, "nuc_phase": 0, "nuc_active": False, "nuc_table_loaded": False})
        dialog.start.click()
        self.response(7, {"ok": True, "nuc_phase": 1, "nuc_active": False, "nuc_table_loaded": True})
        dialog.cancel.click()
        self.assertEqual(p.port.writes[-1], b"@8 EXEC nuc CANCEL\r\n")
        self.response(8, {"ok": True, "nuc_phase": 0, "nuc_active": True, "nuc_table_loaded": True})
        self.assertIn("Calibration cancelled", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertIn("NUC: On", dialog.table_status.text())
        self.assertTrue(p.device.snapshot.isEnabled())

    def test_nuc_requires_unpatched_raw_capability(self):
        self.handshake(nuc_calibration=True, nuc_unpatched=False)
        self.assertFalse(self.page.nuc_supported)
        self.assertFalse(self.page.nuc_dialog.available)
        self.assertIn("unpatched RAW", self.page.console.toPlainText())

    def test_nuc_cancel_ignores_late_mask_result(self):
        self.handshake(nuc_calibration=True)
        dialog = self.page.nuc_dialog
        self.page.bpr_dialog.parameters.saved["response_high_percent"] = 138.
        dialog.parameters.fields["average_frames"].setValue(1)
        self.assertIn("Noise skipped", dialog.mask_info.text())
        self.assertIn("138%", dialog.mask_info.text())
        dialog.start.click()
        self.response(5, dict(ok=True, nuc_phase=1))
        self.page.bpr_dialog.parameters.saved["response_high_percent"] = 150.
        dialog.low.click()
        request = self._send_nuc_raw("LOW", 51, [1000])
        self.response(request, dict(ok=True, nuc_phase=1))
        self.response(self._nuc_command("EXEC nuc FINISH LOW"), dict(ok=True, nuc_phase=2))
        dialog.high.click()
        request = self._send_nuc_raw("HIGH", 52, [1100])
        self.response(request, dict(ok=True, nuc_phase=2))
        with patch("thermal_toolkit.features.serial_terminal.nuc_dialog.build_masked_nt533_nuc_pair",
                   return_value=(b"invalid late result", 0)) as build:
            self.response(self._nuc_command("EXEC nuc FINISH HIGH"), dict(ok=True, nuc_phase=3))
            dialog.worker.join(2)
            self.assertIsNone(build.call_args.args[2])
            self.assertEqual(build.call_args.args[3]["response_high_percent"], 138.)
            dialog.cancel.click()
            self.app.processEvents()
            self.response(self._nuc_command("EXEC nuc CANCEL"), dict(ok=True, nuc_phase=0))
        self.assertFalse(any(b"FILE BEGIN" in command for command in self.page.port.writes))

    def test_nuc_rejects_out_of_range_frame_before_averaging(self):
        self.handshake(nuc_calibration=True)
        dialog = self.page.nuc_dialog
        dialog.start.click()
        self.response(self._nuc_command("EXEC nuc START"), dict(ok=True, nuc_phase=1))
        dialog.low.click()
        request = self._send_nuc_raw("LOW", 45, [1000, 4096])
        self.response(request, dict(ok=True, nuc_phase=1))
        self.response(self._nuc_command("EXEC nuc CANCEL"), dict(ok=True, nuc_phase=0))
        self.assertIn("sensor bit depth", dialog.notice.text())
        self.assertFalse(dialog.active)
        self.assertFalse(any(b"FILE BEGIN" in command for command in self.page.port.writes))

    def test_nuc_bad_frame_crc_cancels_without_uploading_pair(self):
        self.handshake(nuc_calibration=True)
        dialog = self.page.nuc_dialog
        dialog.start.click()
        self.response(5, dict(ok=True, nuc_phase=1))
        dialog.low.click()
        request = self._send_nuc_raw("LOW", 45, [1000, 1001], corrupt=True)
        self.response(request, dict(ok=False, error="NUC_RAW_TRANSFER_FAILED"))
        request = self._nuc_command("EXEC nuc CANCEL")
        self.response(request, dict(ok=True, nuc_phase=0))
        self.assertIn("CRC mismatch", dialog.notice.text())
        self.assertTrue(dialog.result_banner.isHidden())
        self.assertFalse(dialog.active)

    def test_nuc_corrupt_packet_retries_same_sample_before_averaging(self):
        self.handshake(nuc_calibration=True, nuc_crc_retry=True)
        p = self.page
        dialog = p.nuc_dialog
        dialog.start.click()
        self.response(5, dict(ok=True, nuc_phase=1))
        dialog.low.click()
        request = self._nuc_command("EXEC nuc CAPTURE LOW")
        data = b"\xe8\x03" * (640 * 480)
        metadata = dict(kind="nuc", stage="nuc_low", link_session=5, session_id=61,
                        width=640, height=480, container_bits=16, format="u16le", bytes=len(data))
        p.port.feed(self._wire(Frame(RAW_BEGIN, request, 45, 0, js(metadata))))
        p.port.feed(self._wire(Frame(RAW_DATA, request, 45, 1, data[:16384]), corrupt=True))
        self.assertEqual(p.port.writes[-1], b"@0 ACK 45 RETRY\r\n")
        self.assertEqual(dialog._collected, 0)
        p.port.feed(self._wire(Frame(RAW_BEGIN, request, 46, 0, js(metadata))))
        for sequence, offset in enumerate(range(0, len(data), 16384), 1):
            p.port.feed(self._wire(Frame(RAW_DATA, request, 46, sequence, data[offset:offset + 16384])))
        p.port.feed(self._wire(Frame(RAW_END, request, 46, sequence + 1,
                                    js(dict(bytes=len(data), crc32=zlib.crc32(data))))))
        self.assertEqual(p.port.writes[-1], b"@0 ACK 46 OK\r\n")
        self.response(request, dict(ok=True, nuc_phase=1))
        self.assertEqual(dialog._collected, 1)
        self.assertTrue(np.all(dialog._sum == 1000))
        self.assertNotEqual(self._nuc_command("EXEC nuc CAPTURE LOW"), request)
        self.assertFalse(any(b"FILE BEGIN" in command for command in self.page.port.writes))

    def test_nuc_cancel_rejects_in_progress_raw(self):
        self.handshake(nuc_calibration=True)
        dialog = self.page.nuc_dialog
        dialog.start.click()
        self.response(5, dict(ok=True, nuc_phase=1))
        dialog.low.click()
        request = self._nuc_command("EXEC nuc CAPTURE LOW")
        self._begin_nuc_raw(request, "LOW", 45)
        dialog.cancel.click()
        self.assertEqual(self.page.port.writes[-1], b"@0 ACK 45 ERROR\r\n")
        self.response(request, dict(ok=False, error="NUC_RAW_TRANSFER_FAILED"))
        request = self._nuc_command("EXEC nuc CANCEL")
        self.response(request, dict(ok=True, nuc_phase=0))
        self.assertIn("Calibration cancelled", dialog.notice.text())
        self.assertFalse(dialog.active)
        self.assertFalse(any(b"EXEC nuc FINISH" in command for command in self.page.port.writes))

    def test_manual_disconnect_cancels_pending_nuc(self):
        self.handshake(nuc_calibration=True)
        p = self.page
        p.nuc_dialog.start.click()
        self.assert_last_command(5, "EXEC nuc START")
        p.connect_btn.click()
        self.assertEqual(p.port.writes[-1], b"@6 EXEC nuc CANCEL\r\n")
        self.assertTrue(p.port.isOpen())
        self.response(5, {"ok": True, "nuc_phase": 1})
        self.assertEqual(p.port.writes[-1], b"@6 EXEC nuc CANCEL\r\n")
        self.response(6, {"ok": True, "nuc_phase": 0})
        self.assertFalse(p.port.isOpen())
        self.assertTrue(p.nuc_dialog.result_banner.isHidden())

    def test_recording_progress_ignores_old_counters_on_connect_and_reconnect(self):
        previous = {"ok": True, "recording": False, "capture_busy": False, "saved": 30, "target": 30,
                    "skipped": 51, "reason": "requested image count reached"}
        self.handshake(initial_status=previous)
        p = self.page
        device = p.device
        self.assertEqual(device.progress.value(), 0)
        self.assertTrue(device.capture_status.text().startswith("Ready."))
        device.read_status.click()
        self.response(5, previous)
        self.assertEqual(device.progress.value(), 0)
        self.assertTrue(device.capture_status.text().startswith("Ready."))

        device.read_status.click()
        device.record_count.setValue(2)
        device.start.click()
        self.response(6, previous)
        self.assertEqual(device.progress.value(), 0)
        self.assertTrue(device.capture_active)
        self.response(7, {"ok": True, "accepted": "recording"})
        p.send_command("GET system status", quiet=True)
        self.response(8, {**previous, "saved": 2, "target": 2, "skipped": 0})
        self.assertEqual(device.progress.value(), 100)
        self.assertIn("2 / 2 images", device.capture_status.text())

        p.disconnect_port()
        p.toggle_connection()
        self.response(9, {"ok": True, "protocol": 1, "raw_ack": True, "link_session": 6, "device": "NT533"})
        self.response(10, {"ok": True, "settings": []})
        self.response(11, {**previous, "saved": 2, "target": 2, "skipped": 0})
        self.assertEqual(device.progress.value(), 0)
        self.assertTrue(device.capture_status.text().startswith("Ready."))

    def test_shutter_calibration_heartbeat_keeps_recording_active(self):
        self.handshake()
        p = self.page
        p.send_command("EXEC raw RECORD original 30")
        self.response(5, {"ok": True, "accepted": "recording"})
        console_before_poll = p.console.toPlainText()
        p._last_status_sent = time.monotonic() - 3
        p._check_timeouts()
        self.assertEqual(p.port.writes[-1], b"@6 GET system status\r\n")
        p._last_capture_rx = time.monotonic() - 21
        self.response(6, {"ok": True, "recording": True, "shutter_calibrating": True, "saved": 29, "target": 30})
        p._check_timeouts()
        self.assertTrue(p._connected and p.device.capture_active)
        self.assertIn("Paused for shutter calibration", p.device.capture_status.text())
        self.assertEqual(p.console.toPlainText(), console_before_poll)
        p.port.feed(encode_frame(EVENT, 5, 0, 0, js({"event": "recording", "session_id": 1, "link_session": 5,
                    "active": False, "saved": 30, "target": 30, "reason": "requested image count reached"})))
        self.assertFalse(p.device.capture_active)
        self.assertEqual(p.device.progress.value(), 100)

    def test_collapsed_sections_keep_updating_until_reopened(self):
        p = self.page
        device = p.device
        settings = device.settings_section
        files = p.file_transfer
        settings.set_expanded(False)
        files.set_expanded(False)
        self.handshake()
        device.load_schema([{
            "key": "pseudo_color_mode", "group": "Display", "value": "0",
            "min": 0, "max": 3, "step": 1, "apply": "frame",
        }])
        files.type_combo.setCurrentIndex(files.type_combo.findData("nuc_kb_x8"))
        files.transfer_state("Receiving tables", 40, True, True)
        self.assertTrue(device.choice.isHidden())
        self.assertTrue(device.choice_label.isHidden())
        self.assertTrue(files.b_row.isHidden())
        self.assertTrue(files.transfer_status.isHidden())

        settings.set_expanded(True)
        files.set_expanded(True)
        self.assertFalse(device.choice.isHidden())
        self.assertFalse(device.choice_label.isHidden())
        self.assertTrue(device.value.isHidden())
        self.assertFalse(files.b_row.isHidden())
        self.assertFalse(files.transfer_status.isHidden())
        self.assertEqual(files.progress.value(), 40)
        self.assertTrue(files.cancel_btn.isEnabled())

    def test_visible_sections_lock_conflicting_controls_during_recording(self):
        self.handshake(nuc_calibration=True)
        p = self.page
        device = p.device
        p.resize(350, 600)
        p.show()
        self.addCleanup(p.hide)
        self.app.processEvents()
        sections = device.layout()
        self.assertEqual([sections.itemAt(i).widget().title() for i in range(sections.count() - 1)],
                         ["-  Connection", "-  Device Settings", "-  Sensor && Lens", "-  RAW Capture to PC",
                          "-  Calibration", "-  Maintenance", "-  File Transfer"])
        for control in (device.start, device.apply, device.action_buttons["NUC"], p.file_transfer):
            self.assertTrue(control.isVisible())
        device.record_count.setValue(12)
        device.start.click()
        self.assertEqual(p.port.writes[-1], b"@5 EXEC raw RECORD corrected 12\r\n")
        self.response(5, {"ok": True, "accepted": "recording"})
        self.assertFalse(device.apply.isEnabled())
        self.assertFalse(device.action_buttons["NUC"].isEnabled())
        self.assertFalse(device.read_status.isEnabled())
        self.assertTrue(p.file_transfer.blocked)
        self.assertTrue(device.stop.isEnabled())
        self.assertEqual(device.record_count.value(), 12)
        p.port.feed(encode_frame(EVENT, 5, 0, 0, js({
            "event": "recording", "link_session": 5, "session_id": 1, "active": False,
            "saved": 12, "target": 12, "reason": "requested image count reached",
        })))
        self.assertEqual(device.progress.value(), 100)
        self.assertTrue(device.apply.isEnabled())
        self.assertTrue(device.action_buttons["NUC"].isEnabled())
        self.assertTrue(device.read_status.isEnabled())
        self.assertFalse(p.file_transfer.blocked)

    def test_snapshot_and_recording_offer_only_supported_raw_stages(self):
        self.handshake()
        device = self.page.device
        stages = [("Original RAW", "original"), ("Corrected RAW", "corrected"), ("AGC Output RAW", "agc")]
        for combo, expected in (
            (device.snapshot_stage, [("All available stages", "all"), *stages]),
            (device.record_stage, stages),
        ):
            self.assertEqual([(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())], expected)
        self.assertEqual(device.snapshot_stage.currentData(), "all")
        self.assertEqual(device.record_stage.currentData(), "corrected")

    def test_recording_reports_disabled_agc(self):
        self.handshake()
        p = self.page
        p.device.record_stage.setCurrentIndex(p.device.record_stage.findData("agc"))
        p.device.start.click()
        self.assertEqual(p.port.writes[-1], b"@5 EXEC raw RECORD agc 30\r\n")
        self.response(5, {"ok": False, "error": "RAW_AGC_DISABLED"})
        self.assertFalse(p.device.capture_active)
        self.assertTrue(p.device.start.isEnabled())
        self.assertIn("Enable Percentile Linear or Weighted Mapping", p.device.capture_status.text())

    def test_full_640x480_raw_in_one_receive_burst(self):
        self.handshake()
        p = self.page
        data = bytes(range(256)) * 2400
        _, tiny = raw_frames()
        metadata = tiny[0].json()
        metadata.update(width=640, height=480, bytes=len(data), filename="snapshot_0001_corrected_raw16_640x480.raw")
        wire = encode_frame(RAW_BEGIN, 5, 7, 0, js(metadata))
        sequence = 1
        for offset in range(0, len(data), 16384):
            wire += encode_frame(RAW_DATA, 5, 7, sequence, data[offset:offset + 16384])
            sequence += 1
        wire += encode_frame(RAW_END, 5, 7, sequence, js({"bytes": len(data), "crc32": zlib.crc32(data)}))
        p.port.feed(wire)
        self.pump_until(lambda: b"@0 ACK 7 OK\r\n" in p.port.writes)
        self.assertEqual(next(Path(self.tmp.name).rglob("*.raw")).read_bytes(), data)
        self.assertNotIn(b"@0 ACK 7 ERROR\r\n", p.port.writes)


if __name__ == "__main__":
    unittest.main()
