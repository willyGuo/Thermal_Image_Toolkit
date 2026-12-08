"""Application commands and workflow metadata for the fixed module-based API.

Binary framing and FILE/ACK transactions have their own protocols.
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
    "tdc": {"sensor_enable": "tdc_sensor_enable", "lens_enable": "tdc_lens_enable",
            "interval_sec": "tdc_interval_sec",
            "sensor_reference_temperature_c": "tdc_sensor_reference_temperature_c",
            "lens_reference_temperature_c": "tdc_lens_reference_temperature_c"},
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

# Module operation, semantic kind, argument count.
EXEC_OPERATIONS = (
    ("raw SNAPSHOT", "snapshot", 0, 1),
    ("raw RECORD", "record", 2, 3),
    ("raw STOP", "stop", 0, 0),
    ("nuc START", "nuc_start", 0, 0),
    ("nuc CAPTURE", "nuc_capture", 1, 1),
    ("nuc FINISH", "nuc_finish", 1, 1),
    ("nuc CANCEL", "nuc_cancel", 0, 0),
    ("tdc CAPTURE", "tdc_capture", 0, 0),
    ("tdc RELOAD", "tdc_reload", 0, 0),
    ("ffc RUN RAW", "ffc_raw", 0, 0),
    ("ffc RUN", "ffc", 0, 0),
    ("ffc SHADING", "ffc", 0, 0),
    ("liveview RESTART", "restart", 0, 0),
    ("firmware ENTER DFU", "dfu", 0, 0),
)


@dataclass(frozen=True)
class Command:
    text: str
    kind: str
    module: str = ""
    parameter: str = ""
    key: str = ""

    @property
    def timeout(self):
        if self.kind == "tdc_capture":
            return 45
        if self.kind == "nuc_capture":
            return 20
        if self.kind.startswith("nuc_") or self.kind in ("ffc", "ffc_raw") or self.text.startswith("FILE END "):
            return 120
        return 10

    @property
    def blocks_controls(self):
        return self.kind in {"cfg_set", "gamma_set", "shutter_set", "gsk_get", "gsk_set", "sensor_temperature",
                             "lens_temperature", "ffc", "ffc_raw", "restart", "dfu", "file", "tdc_capture", "tdc_reload"} or self.kind.startswith("nuc_")


def setting_command(action, key, value=None):
    path = CFG_KEYS.get(key, {"gamma": ("gamma", "enable"), "shutter": ("shutter", "state")}.get(key))
    if path is None:
        raise ValueError(f"Unknown device setting: {key}")
    module, parameter = path
    return f"{action} {module} {parameter}" + (f" {value}" if value is not None else "")


def decode_command(text):
    """Normalize whitespace and classify the supported command format."""
    words = text.split()
    clean = " ".join(words)
    if clean == "HELLO":
        return Command(clean, "hello")
    if len(words) >= 2 and words[0] == "FILE":
        return Command(clean, "file", "file")
    if len(words) == 3 and words[0] == "LIST" and words[2] in ("settings", "commands", "modules"):
        return Command(clean, "list_settings" if words[2] == "settings" else "list_info", words[1], words[2])
    if words and words[0] in ("GET", "SET"):
        action = words[0]
        if len(words) == (3 if action == "GET" else 4):
            module, parameter = words[1:3]
            key = CFG_PATHS.get(module, {}).get(parameter)
            if key:
                return Command(clean, "cfg_get" if action == "GET" else "cfg_set", module, parameter, key)
            if (module, parameter) in (("gamma", "enable"), ("shutter", "state")):
                return Command(clean, f"{module}_{action.lower()}", module, parameter, module)
            if action == "GET" and (module, parameter) == ("tdc", "diagnostic"):
                return Command(clean, "tdc_diagnostic", module, parameter)
            if action == "GET" and parameter == "status" and module in ("system", "liveview", "nuc", "tdc", "ffc", "raw"):
                return Command(clean, "status", module, parameter)
            if action == "GET" and module in ("sensor", "lens") and parameter == "temperature":
                return Command(clean, f"{module}_temperature", module, parameter)
            if (module, parameter) == ("sensor", "gsk"):
                return Command(clean, f"gsk_{action.lower()}", module, parameter)
    if words and words[0] == "EXEC":
        for operation, kind, minimum, maximum in EXEC_OPERATIONS:
            prefix = ["EXEC", *operation.split()]
            if words[:len(prefix)] == prefix and minimum <= len(words) - len(prefix) <= maximum:
                return Command(clean, kind, prefix[1])
    return Command(clean, "other")
