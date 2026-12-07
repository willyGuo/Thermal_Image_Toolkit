"""Application command vocabulary, legacy adapters and workflow metadata.

Binary framing and FILE/ACK transactions have their own unchanged protocols.
UI workflows may submit either spelling; pending requests use canonical text.
"""
from dataclasses import dataclass


CFG_PATHS = {
    "liveview": {
        "fps": "fps",
        "output_mode": "output_mode", "mirror": "liveview_mirror",
        "pseudo_color_mode": "pseudo_color_mode", "startup_skip_frames": "startup_skip_frames",
        "runtime_skip_frames": "runtime_skip_frames",
    },
    "weighted_mapping": {
        "enable": "agc_weighted_enable", "clip_limit": "agc_weighted_clip_limit",
        "gain_limit": "agc_weighted_gain_limit", "gain_limit_low": "agc_weighted_gain_limit_low",
        "gain_limit_high_span_dn": "agc_weighted_gain_limit_high_span_dn",
        "fast_optimize_enable": "agc_weighted_fast_optimize_enable",
        "fast_optimize_strength_percent": "agc_weighted_fast_optimize_strength_percent",
        "band_weight": "agc_weighted_band_weight",
        "band_low_percentile": "agc_weighted_band_low_percentile",
        "band_high_percentile": "agc_weighted_band_high_percentile",
    },
    "percentile_linear": {
        "enable": "agc_histogram_p1_p99_enable",
        "percentile_low": "agc_histogram_p1_p99_percentile_low",
        "percentile_high": "agc_histogram_p1_p99_percentile_high",
        "temporal_previous_percent": "agc_histogram_p1_p99_temporal_previous_percent",
        "minimum_span_dn": "agc_histogram_p1_p99_minimum_span_dn",
    },
    "spatial_mean": {"enable": "raw_temporal_denoise_spatial_enable",
                     "kernel_size": "raw_temporal_denoise_spatial_kernel_size"},
    "temporal_basic": {
        "enable": "raw_temporal_denoise_legacy_enable", "threshold_dn": "raw_temporal_denoise_threshold_dn",
        "history_shift": "raw_temporal_denoise_history_shift",
        "history_limit_dn": "raw_temporal_denoise_legacy_history_limit_dn",
    },
    "temporal_motion": {
        "enable": "raw_temporal_denoise_motion_protection_enable",
        "history_permille": "raw_temporal_denoise_motion_history_permille",
        "strong_threshold_dn": "raw_temporal_denoise_motion_strong_threshold_dn",
        "hysteresis_dn": "raw_temporal_denoise_motion_hysteresis_dn",
        "hold_frames": "raw_temporal_denoise_motion_hold_frames",
        "history_limit_dn": "raw_temporal_denoise_motion_history_limit_dn",
    },
    "bpr": {"enable": "bpr_correction", "threshold": "bpr_threshold"},
    "nuc": {"enable": "nuc_correction"},
    "ffc": {"enable": "ffc_correction", "startup_enable": "ffc_startup_enable",
            "shading_enable": "ffc_shading_enable", "interval_sec": "shutter_interval_sec",
            "close_wait_ms": "shutter_close_wait_ms"},
    "tdc": {"enable": "tdc_correction", "interval_sec": "tdc_interval_sec"},
}
CFG_KEYS = {key: (module, parameter) for module, parameters in CFG_PATHS.items()
            for parameter, key in parameters.items()}
GROUP_LABELS = {
    "weighted_mapping": "Weighted Mapping", "percentile_linear": "Percentile Linear",
    "spatial_mean": "Spatial Mean", "temporal_basic": "Temporal Basic",
    "temporal_motion": "Temporal Motion",
}
SENSOR_TEMPERATURE_COMMAND = "GET sensor temperature"
LENS_TEMPERATURE_COMMAND = "GET lens temperature"
TEMPERATURE_COMMANDS = (SENSOR_TEMPERATURE_COMMAND, LENS_TEMPERATURE_COMMAND)
SENSOR_COMMAND_LIST = "LIST sensor commands"
GSK_READ_COMMAND = "GET sensor gsk"
GSK_WRITE_COMMAND = "SET sensor gsk"

# External operation, internal workflow spelling, semantic kind, argument count.
EXEC_OPERATIONS = (
    ("raw SNAPSHOT", "SNAPSHOT", "snapshot", 0, 1),
    ("raw RECORD", "RECORD START", "record", 2, 3),
    ("raw STOP", "RECORD STOP", "stop", 0, 0),
    ("nuc START", "NUC START", "nuc_start", 0, 0),
    ("nuc CAPTURE", "NUC CAPTURE", "nuc_capture", 1, 1),
    ("nuc FINISH", "NUC FINISH", "nuc_finish", 1, 1),
    ("nuc CANCEL", "NUC CANCEL", "nuc_cancel", 0, 0),
    ("ffc RUN RAW", "FFC RUN RAW", "ffc_raw", 0, 0),
    ("ffc RUN", "FFC RUN", "ffc", 0, 0),
    ("ffc SHADING", "FFC SHADING", "ffc", 0, 0),
    ("liveview RESTART", "LIVEVIEW RESTART", "restart", 0, 0),
    ("firmware ENTER DFU", "FIRMWARE ENTER_DFU", "dfu", 0, 0),
)


@dataclass(frozen=True)
class Command:
    text: str
    legacy: str | None
    kind: str
    module: str = ""
    parameter: str = ""
    key: str = ""

    @property
    def timeout(self):
        if self.kind == "nuc_capture":
            return 20
        if self.kind.startswith("nuc_") or self.kind in ("ffc", "ffc_raw") or self.text.startswith("FILE END "):
            return 120
        return 10

    @property
    def blocks_controls(self):
        return self.kind in {"cfg_set", "gamma_set", "shutter_set", "gsk_get", "gsk_set", "sensor_temperature",
                             "lens_temperature", "ffc", "ffc_raw", "restart", "dfu", "file"} or self.kind.startswith("nuc_")


def setting_command(action, key, value=None):
    module, parameter = CFG_KEYS.get(key, {"gamma": ("gamma", "enable"),
                                          "shutter": ("shutter", "state")}.get(key, ("", "")))
    if not module:
        return f"{action} {key}" + (f" {value}" if value is not None else "")
    return f"{action} {module} {parameter}" + (f" {value}" if value is not None else "")


def decode_command(text):
    """Normalize accepted spellings once; classify by intent rather than wire prefix."""
    words = text.split()
    clean = " ".join(words)
    if not words:
        return Command(clean, None, "other")
    if words[0] == "HELLO":
        return Command(clean, clean, "hello")
    if words[0] == "FILE":
        return Command(clean, clean, "file", "file")
    if clean in ("LIST", "HELP", "STATUS"):
        return {"LIST": Command("LIST system settings", "LIST", "list_settings", "system"),
                "HELP": Command("LIST system commands", "HELP", "list_info", "system"),
                "STATUS": Command("GET system status", "STATUS", "status", "system")}[clean]
    if words[0] == "LIST" and len(words) == 3:
        return Command(clean, "LIST" if words[1:] == ["system", "settings"] else None,
                       "list_settings" if words[2] == "settings" else "list_info", words[1], words[2])
    if words[0] in ("GET", "SET"):
        action = words[0]
        # Legacy CFG forms are translated through the exact key registry.
        if len(words) == (2 if action == "GET" else 3) and words[1] in CFG_KEYS:
            return decode_command(setting_command(action, words[1], words[2] if action == "SET" else None))
        if len(words) == (3 if action == "GET" else 4):
            module, parameter = words[1:3]
            value = words[3] if action == "SET" else ""
            key = CFG_PATHS.get(module, {}).get(parameter)
            if key:
                legacy = f"{action} {key}" + (f" {value}" if action == "SET" else "")
                return Command(clean, legacy, "cfg_get" if action == "GET" else "cfg_set", module, parameter, key)
            if (module, parameter) in (("gamma", "enable"), ("shutter", "state")):
                legacy = "STATUS" if action == "GET" else f"{'GAMMA' if module == 'gamma' else 'SHUTTER'} {value}"
                return Command(clean, legacy, f"{module}_{action.lower()}", module, parameter, module)
            if action == "GET" and parameter == "status" and module in ("system", "liveview", "nuc", "ffc", "raw"):
                return Command(clean, "STATUS", "status", module, parameter)
            if action == "GET" and module in ("sensor", "lens") and parameter == "temperature":
                return Command(clean, None, f"{module}_temperature", module, parameter)
            if (module, parameter) == ("sensor", "gsk"):
                return Command(clean, None, f"gsk_{action.lower()}", module, parameter)
        # Preserve legacy validation/error replies for unknown CFG keys.
        if len(words) == (2 if action == "GET" else 3):
            return Command(clean, clean, "cfg_get" if action == "GET" else "cfg_set", key=words[1])
    if words[0] in ("GAMMA", "SHUTTER") and len(words) == 2:
        return decode_command(f"SET {'gamma enable' if words[0] == 'GAMMA' else 'shutter state'} {words[1]}")
    # Match the longest fixed operation first (FFC RUN RAW precedes FFC RUN).
    for external, legacy, kind, minimum, maximum in EXEC_OPERATIONS:
        for prefix in ("EXEC " + external, legacy):
            prefix_words = prefix.split()
            if words[:len(prefix_words)] == prefix_words:
                arguments = words[len(prefix_words):]
                if minimum <= len(arguments) <= maximum:
                    suffix = " " + " ".join(arguments) if arguments else ""
                    return Command("EXEC " + external + suffix, legacy + suffix, kind, external.split()[0])
    return Command(clean, None if words[0] == "EXEC" else clean, "other")


def wire_command(command, api_version):
    if api_version >= 2:
        return command.text
    if command.legacy is None:
        raise ValueError("This command requires firmware with Application Command API 2.")
    return command.legacy
