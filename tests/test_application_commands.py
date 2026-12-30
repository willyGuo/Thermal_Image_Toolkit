"""Fixed application vocabulary and workflow metadata; no hardware IO."""
from pathlib import Path
import re
import unittest

from thermal_toolkit.features.serial_terminal.commands import (
    CFG_KEYS, CFG_PATHS, EXEC_OPERATIONS, MODULES, decode_command, setting_command,
)


class CommandVocabularyTests(unittest.TestCase):
    def test_cfg_parameters_use_only_module_paths(self):
        self.assertEqual(len(CFG_KEYS), 36)
        self.assertNotIn("mipi_raw_fps", CFG_KEYS)
        self.assertEqual({key for key in CFG_KEYS if key.startswith("mipi_")}, {"mipi_source"})
        self.assertEqual(CFG_KEYS["mipi_source"], ("liveview", "mipi_source"))
        self.assertEqual(CFG_KEYS["output_route"], ("liveview", "output_route"))
        self.assertEqual(CFG_KEYS["temporal_nr_strength"], ("liveview", "temporal_nr_strength"))
        self.assertEqual(CFG_KEYS["spatial_nr_strength"], ("liveview", "spatial_nr_strength"))
        self.assertEqual(CFG_PATHS["bpr"], {"enable": "bpr_correction", "runtime_enable": "runtime_bpr_enable"})
        self.assertEqual(decode_command("GET bpr threshold").kind, "other")
        self.assertEqual(decode_command("SET bpr threshold 15").kind, "other")
        with self.assertRaises(ValueError):
            setting_command("GET", "bpr_threshold")
        self.assertEqual(CFG_KEYS["runtime_bpr_enable"], ("bpr", "runtime_enable"))
        self.assertNotIn("runtime_skip_frames", CFG_KEYS)
        self.assertEqual(sum(map(len, CFG_PATHS.values())), len(CFG_KEYS))
        for key, (module, parameter) in CFG_KEYS.items():
            for action in ("GET", "SET"):
                value = "1" if action == "SET" else None
                text = f"{action} {module} {parameter}" + (f" {value}" if value else "")
                command = decode_command(text)
                self.assertEqual(command.text, text)
                self.assertEqual(command.kind, "cfg_set" if value else "cfg_get")
                self.assertEqual(command.key, key)
                self.assertEqual(setting_command(action, key, value), text)
                self.assertEqual(decode_command(f"{action} {key}" + (f" {value}" if value else "")).kind, "other")
        with self.assertRaises(ValueError):
            setting_command("GET", "unknown_key")

    def test_operation_kinds_and_timeouts(self):
        for operation, kind, minimum, maximum in EXEC_OPERATIONS:
            arguments = {"snapshot": [], "record": ["original", "12"],
                         "nuc_capture": ["LOW"], "nuc_finish": ["HIGH"],
                         "test_pattern": ["7"]}.get(kind, [])
            self.assertLessEqual(minimum, len(arguments))
            self.assertLessEqual(len(arguments), maximum)
            text = " ".join(["EXEC", operation, *arguments])
            command = decode_command(text)
            self.assertEqual(command.text, text)
            self.assertEqual(command.kind, kind)
            default_timeout = 120 if kind.startswith("nuc_") or kind in ("ffc", "ffc_raw") else 10
            self.assertEqual(command.timeout, {"nuc_capture": 20, "tdc_capture": 45}.get(kind, default_timeout))
            self.assertEqual(decode_command(text + " extra" * (maximum - len(arguments) + 1)).kind, "other")
        self.assertEqual(len(EXEC_OPERATIONS), 15)

    def test_retired_commands_are_not_decoded_as_operations(self):
        for text in ("LIST", "HELP", "STATUS", "GET fps", "SET fps 60", "GAMMA 1", "SHUTTER OPEN",
                     "NUC START", "NUC CAPTURE LOW", "NUC FINISH HIGH", "NUC CANCEL", "SNAPSHOT all",
                     "RECORD START original 12 BPR", "RECORD STOP", "FFC RUN", "FFC RUN RAW", "FFC SHADING",
                     "LIVEVIEW RESTART", "FIRMWARE ENTER_DFU", "HELLO extra",
                     "GET liveview output_mode", "SET liveview output_mode 1",
                     "GET weighted_mapping fast_optimize_enable",
                     "SET weighted_mapping fast_optimize_strength_percent 100"):
            with self.subTest(text=text):
                self.assertEqual(decode_command(text).kind, "other")

    def test_retired_device_modules_are_rejected(self):
        for module in ("spatial_mean", "temporal_basic", "temporal_motion"):
            for text in (f"GET {module} enable", f"SET {module} enable 1",
                         f"LIST {module} settings", f"LIST {module} commands"):
                with self.subTest(text=text):
                    self.assertEqual(decode_command(text).kind, "other")
        self.assertEqual(decode_command("LIST system modules").kind, "list_info")
        for module in MODULES:
            self.assertEqual(decode_command(f"LIST {module} settings").kind, "list_settings")
            self.assertEqual(decode_command(f"LIST {module} commands").kind, "list_info")

    def test_raw_capture_stages_match_device(self):
        for stage in ("original", "corrected", "agc"):
            self.assertEqual(decode_command(f"EXEC raw SNAPSHOT {stage}").kind, "snapshot")
            self.assertEqual(decode_command(f"EXEC raw RECORD {stage} 12").kind, "record")
        self.assertEqual(decode_command("EXEC raw SNAPSHOT").kind, "snapshot")
        self.assertEqual(decode_command("EXEC raw SNAPSHOT all").kind, "snapshot")
        self.assertEqual(decode_command("EXEC raw RECORD original 12 BPR").kind, "record")
        for text in ("EXEC raw SNAPSHOT dns", "EXEC raw RECORD dns 12", "EXEC raw RECORD all 12",
                     "EXEC raw SNAPSHOT unknown", "EXEC raw RECORD unknown 12"):
            with self.subTest(text=text):
                self.assertEqual(decode_command(text).kind, "other")

    def test_runtime_and_individual_temperature_commands(self):
        for text, kind in (("GET gamma enable", "gamma_get"), ("SET gamma enable 1", "gamma_set"),
                           ("GET shutter state", "shutter_get"), ("SET shutter state OPEN", "shutter_set"),
                           ("GET sensor gsk", "gsk_get"), ("SET sensor gsk 0x016D", "gsk_set")):
            self.assertEqual(decode_command(text).kind, kind)
        for module in ("sensor", "lens"):
            command = decode_command(f"GET {module} temperature")
            self.assertTrue(command.blocks_controls)
            self.assertEqual(command.module, module)
        self.assertEqual(decode_command("GET tdc temperatures").kind, "other")
        self.assertEqual(decode_command("HELLO").kind, "hello")
        self.assertEqual(decode_command("FILE BEGIN nuc_kb_x8 1228800 1").kind, "file")
        self.assertEqual(decode_command("  EXEC   nuc  START ").text, "EXEC nuc START")

    def test_runtime_cpld_reset_commands(self):
        self.assertNotIn("cpld_reset", CFG_KEYS)
        self.assertEqual(setting_command("GET", "cpld_reset"), "GET cpld reset")
        self.assertEqual(decode_command("GET cpld reset").kind, "cpld_get")
        for mode in ("AUTO", "LOW", "HIGH"):
            text = setting_command("SET", "cpld_reset", mode)
            self.assertEqual(text, f"SET cpld reset {mode}")
            cmd = decode_command(text)
            self.assertEqual((cmd.kind, cmd.key), ("cpld_set", "cpld_reset"))
            self.assertTrue(cmd.blocks_controls)
        for text in ("GET cpld reset LOW", "SET cpld reset", "SET cpld reset 1", "SET cpld reset high",
                     "SET cpld reset HIGH extra", "SET liveview cpld_reset LOW", "GET cpld state"):
            self.assertEqual(decode_command(text).kind, "other")

    def test_atto_registers_block_controls(self):
        for field in ("gsk", "gfid", "tint", "cint"):
            for operation, argument in (("GET", ""), ("SET", " 0x0001")):
                command = decode_command(f"{operation} sensor {field}{argument}")
                self.assertEqual(command.parameter, field)
                self.assertTrue(command.is_sensor_register and command.blocks_controls)
        for text in ("GET sensor gain", "GET sensor tint 1", "SET sensor gfid", "GET lens cint"):
            self.assertFalse(decode_command(text).is_sensor_register)

    def test_liveview_tone_curve_is_read_only(self):
        command = decode_command("GET liveview tone_curve")
        self.assertEqual(command.kind, "tone_curve")
        self.assertEqual(command.module, "liveview")
        self.assertFalse(command.blocks_controls)
        for text in ("GET liveview tone_curve extra", "SET liveview tone_curve 1",
                     "GET system tone_curve", "GET liveview performance"):
            self.assertEqual(decode_command(text).kind, "other")

    def test_toolkit_and_firmware_cfg_registries_match_when_checkout_is_available(self):
        workspace = Path(__file__).resolve().parents[1]
        checkout = (workspace.parents[1] /
                    "03_Novatek/04_Develop/03_VM/ShareFolder/Novatek_533/Novatek_533_POC")
        if not checkout.is_dir():
            self.skipTest("Matching NT533 checkout is not available.")
        firmware = (checkout / "Control/API/application_command.c").read_text(encoding="utf-8")
        modules = firmware.split("vcom_app_modules[] = {", 1)[1].split("};", 1)[0]
        self.assertEqual(set(re.findall(r'"([^"]+)"', modules)), MODULES)
        settings = (checkout / "Config/config_settings.def").read_text(encoding="utf-8")
        rows = re.findall(r"^CFG_SETTING\(\d+,\s*(\w+),\s*(\w+),\s*(\w+),", settings, re.M)
        self.assertEqual(len(rows), len(CFG_KEYS))
        self.assertEqual({key: (module, parameter) for module, parameter, key in rows}, CFG_KEYS)


if __name__ == "__main__":
    unittest.main()
