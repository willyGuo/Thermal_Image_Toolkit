"""Application vocabulary and new/legacy wire adapters; no hardware IO."""
from pathlib import Path
import re
import unittest

from thermal_toolkit.features.serial_terminal.commands import (
    CFG_KEYS, CFG_PATHS, EXEC_OPERATIONS, decode_command, setting_command, wire_command,
)


class CommandVocabularyTests(unittest.TestCase):
    def test_cfg_parameters_round_trip_with_both_wire_versions(self):
        self.assertEqual(len(CFG_KEYS), 43)
        self.assertEqual(sum(len(parameters) for parameters in CFG_PATHS.values()), 43)
        for key, (module, parameter) in CFG_KEYS.items():
            for action in ("GET", "SET"):
                suffix = " 1" if action == "SET" else ""
                canonical = f"{action} {module} {parameter}{suffix}"
                legacy = f"{action} {key}{suffix}"
                self.assertEqual(decode_command(canonical), decode_command(legacy))
                self.assertEqual(wire_command(decode_command(canonical), 2), canonical)
                self.assertEqual(wire_command(decode_command(canonical), 1), legacy)
                self.assertEqual(setting_command(action, key, "1" if suffix else None), canonical)

    def test_operation_kinds_and_timeouts_are_independent_of_wire_spelling(self):
        examples = (
            ("EXEC nuc CAPTURE LOW", "NUC CAPTURE LOW", "nuc_capture", 20),
            ("EXEC nuc FINISH HIGH", "NUC FINISH HIGH", "nuc_finish", 120),
            ("EXEC raw RECORD original 12 BPR", "RECORD START original 12 BPR", "record", 10),
            ("EXEC raw STOP", "RECORD STOP", "stop", 10),
            ("EXEC ffc RUN RAW", "FFC RUN RAW", "ffc_raw", 120),
            ("EXEC ffc SHADING", "FFC SHADING", "ffc", 120),
            ("EXEC firmware ENTER DFU", "FIRMWARE ENTER_DFU", "dfu", 10),
        )
        for canonical, legacy, kind, timeout in examples:
            command = decode_command(canonical)
            self.assertEqual(command, decode_command(legacy))
            self.assertEqual(command.kind, kind)
            self.assertEqual(command.timeout, timeout)
        self.assertEqual(len(EXEC_OPERATIONS), 12)

    def test_direct_modules_runtime_and_individual_temperature_contract(self):
        self.assertEqual(decode_command("SET GAMMA").kind, "other")
        self.assertEqual(decode_command("SET spatial_mean kernel_size 5").legacy,
                         "SET raw_temporal_denoise_spatial_kernel_size 5")
        self.assertEqual(decode_command("SET weighted_mapping clip_limit 2.3").legacy,
                         "SET agc_weighted_clip_limit 2.3")
        self.assertEqual(decode_command("GET temporal_basic history_shift").legacy,
                         "GET raw_temporal_denoise_history_shift")
        self.assertEqual(wire_command(decode_command("GET gamma enable"), 1), "STATUS")
        self.assertEqual(wire_command(decode_command("SET shutter state OPEN"), 1), "SHUTTER OPEN")
        for module in ("sensor", "lens"):
            command = decode_command(f"GET {module} temperature")
            self.assertTrue(command.blocks_controls)
            self.assertEqual(command.module, module)
            with self.assertRaises(ValueError):
                wire_command(command, 1)
        self.assertEqual(decode_command("GET tdc temperatures").kind, "other")

    def test_gsk_commands_use_runtime_api(self):
        for text, kind in (("GET sensor gsk", "gsk_get"),
                           ("SET sensor gsk 0x016D", "gsk_set")):
            command = decode_command(text)
            self.assertEqual(command.kind, kind)
            self.assertEqual(wire_command(command, 2), text)
            self.assertTrue(command.blocks_controls)
            with self.assertRaises(ValueError):
                wire_command(command, 1)

    def test_toolkit_and_firmware_cfg_registries_match_when_checkout_is_available(self):
        workspace = Path(__file__).resolve().parents[1]
        source = (workspace.parents[1] / "03_Novatek/04_Develop/03_VM/ShareFolder/Novatek_533/Novatek_533_POC"
                  / "Pipeline/command/application_command.c")
        if not source.is_file():
            self.skipTest("Matching NT533 checkout is not available.")
        block = source.read_text(encoding="utf-8").split("vcom_app_settings[] = {", 1)[1].split("};", 1)[0]
        rows = re.findall(r'\{"([^"{}]+)", "([^"{}]+)", "([^"{}]+)"\}', block)
        self.assertEqual({key: (module, parameter) for module, parameter, key in rows}, CFG_KEYS)


if __name__ == "__main__":
    unittest.main()
