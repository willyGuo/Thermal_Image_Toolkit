"""Application commands and workflow metadata for the fixed module-based API.

Binary framing and FILE/ACK transactions have their own protocols.
"""
from dataclasses import dataclass


# Earlier boards advertise a different parameter for the same Spatial NR setting.
LEGACY_SPATIAL_NR_KEY = "mesh_filter_strength"
OUTPUT_SETTINGS = {"output_route", "mipi_source"}
CORRECTION_SETTINGS = {"nuc_correction", "bpr_correction"}
CFG_PATHS = {
    "liveview": {
        "fps": "fps",
        "mirror": "liveview_mirror",
        "output_route": "output_route",
        "mipi_source": "mipi_source",
        "temporal_nr_strength": "temporal_nr_strength",
        "spatial_nr_strength": "spatial_nr_strength",
        "pseudo_color_mode": "pseudo_color_mode", "startup_skip_frames": "startup_skip_frames",
    },
    "weighted_mapping": {
        "enable": "agc_weighted_enable", "clip_limit": "agc_weighted_clip_limit",
        "gain_limit": "agc_weighted_gain_limit", "gain_limit_low": "agc_weighted_gain_limit_low",
        "gain_limit_high_span_dn": "agc_weighted_gain_limit_high_span_dn",
        "hot_memory_enable": "agc_weighted_hot_memory_enable",
        "adaptive_gain_enable": "agc_weighted_adaptive_gain_enable",
        "adaptive_gain_min": "agc_weighted_adaptive_gain_min",
        "adaptive_gain_max": "agc_weighted_adaptive_gain_max",
        "adaptive_gain_target_span": "agc_weighted_adaptive_gain_target_span",
    },
    "percentile_linear": {
        "enable": "agc_histogram_p1_p99_enable",
        "percentile_low": "agc_histogram_p1_p99_percentile_low",
        "percentile_high": "agc_histogram_p1_p99_percentile_high",
        "temporal_previous_percent": "agc_histogram_p1_p99_temporal_previous_percent",
        "minimum_span_dn": "agc_histogram_p1_p99_minimum_span_dn",
    },
    "bpr": {"enable": "bpr_correction", "runtime_enable": "runtime_bpr_enable"},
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
MODULES = frozenset(CFG_PATHS) | {"system", "gamma", "shutter", "cpld", "sensor", "lens", "raw", "firmware", "file"}
CPLD_MODES = ("AUTO", "LOW", "HIGH")
GROUP_LABELS = {
    "weighted_mapping": "Weighted Mapping", "percentile_linear": "Percentile Linear",
}
RAW_STAGE_LABELS = {
    "original": "Original RAW",
    "corrected": "Corrected RAW",
    "agc": "AGC Output RAW",
}
RAW_STAGES = tuple(RAW_STAGE_LABELS)
RAW_POINTS_COMMAND = "GET raw points"
SENSOR_TEMPERATURE_COMMAND = "GET sensor temperature"
LENS_TEMPERATURE_COMMAND = "GET lens temperature"
VTEMP_COMMAND = "GET sensor vtemp"
TEMPERATURE_COMMANDS = {
    SENSOR_TEMPERATURE_COMMAND: "sensor_temperature",
    VTEMP_COMMAND: "sensor_vtemp",
    LENS_TEMPERATURE_COMMAND: "lens_temperature",
}
SENSOR_COMMAND_LIST = "LIST sensor commands"
# Writable limits for ATTO640D-04. LIST sensor commands narrows TINT by mode.
SENSOR_REGISTERS = {
    "gsk": (0, 0x03FF),
    "gfid": (0x18, 0xDD),
    "tint": (10, 0x05D6),
    "cint": (0, 5),
}

TEST_PATTERN_OPERATION = "liveview TEST PATTERN"

# Module operation, semantic kind, argument count.
EXEC_OPERATIONS = (
    ("raw SNAPSHOT", "snapshot", 0, 1),
    ("raw RECORD", "record", 2, 3),
    ("raw STOP", "stop", 0, 0),
    ("nuc START", "nuc_start", 0, 0),
    ("nuc CAPTURE", "nuc_capture", 1, 1),
    ("nuc FINISH", "nuc_finish", 1, 1),
    ("nuc CANCEL", "nuc_cancel", 0, 0),
    ("tdc CAPTURE", "tdc_capture", 0, 1),
    ("tdc RELOAD", "tdc_reload", 0, 0),
    ("ffc RUN RAW", "ffc_raw", 0, 0),
    ("ffc RUN", "ffc", 0, 0),
    ("ffc SHADING", "ffc", 0, 0),
    ("liveview RESTART", "restart", 0, 0),
    (TEST_PATTERN_OPERATION, "test_pattern", 1, 1),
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
        if self.kind == "raw_points":
            return 1
        if self.kind == "tdc_capture":
            return 45
        if self.kind == "nuc_capture":
            return 20
        if self.kind.startswith("nuc_") or self.kind in ("ffc", "ffc_raw") or self.text.startswith("FILE END "):
            return 120
        return 10

    @property
    def is_sensor_register(self):
        return self.module == "sensor" and self.parameter in SENSOR_REGISTERS

    @property
    def blocks_controls(self):
        return self.is_sensor_register or self.text in TEMPERATURE_COMMANDS or self.kind in {
            "cfg_set", "gamma_set", "gamma_read", "gamma_write", "shutter_set", "ffc", "ffc_raw", "restart",
            "dfu", "file", "tdc_capture", "tdc_reload", "test_pattern", "cpld_set", "cpld_get",
        } or self.kind.startswith("nuc_")


def setting_command(action, key, value=None):
    path = CFG_KEYS.get(key, {
        "gamma": ("gamma", "enable"), "shutter": ("shutter", "state"),
        "cpld_reset": ("cpld", "reset"),
        LEGACY_SPATIAL_NR_KEY: ("liveview", LEGACY_SPATIAL_NR_KEY),
    }.get(key))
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
    if (len(words) == 3 and words[0] == "LIST" and words[1] in MODULES
            and (words[2] in ("settings", "commands") or clean == "LIST system modules")):
        return Command(clean, "list_settings" if words[2] == "settings" else "list_info", words[1], words[2])
    if words and words[0] in ("GET", "SET"):
        action = words[0]
        if clean == "GET gamma value":
            return Command(clean, "gamma_read", "gamma", "value")
        if (action == "SET" and len(words) in (4, 5) and words[1] == "gamma"
                and words[2] in ("value", "preview")):
            kind = "gamma_write" if words[2] == "value" else "gamma_preview"
            return Command(clean, kind, "gamma", words[2])
        if len(words) == (3 if action == "GET" else 4):
            module, parameter = words[1:3]
            key = CFG_PATHS.get(module, {}).get(parameter)
            if module == "liveview" and parameter == LEGACY_SPATIAL_NR_KEY:
                key = "spatial_nr_strength"
            if key:
                return Command(clean, "cfg_get" if action == "GET" else "cfg_set", module, parameter, key)
            if (module, parameter) in (("gamma", "enable"), ("shutter", "state")):
                return Command(clean, f"{module}_{action.lower()}", module, parameter, module)
            if (module, parameter) == ("cpld", "reset") and (action == "GET" or words[3] in CPLD_MODES):
                return Command(clean, f"cpld_{action.lower()}", module, parameter, "cpld_reset")
            if action == "GET" and (module, parameter) == ("tdc", "diagnostic"):
                return Command(clean, "tdc_diagnostic", module, parameter)
            if action == "GET" and (module, parameter) == ("liveview", "tone_curve"):
                return Command(clean, "tone_curve", module, parameter)
            if clean == RAW_POINTS_COMMAND:
                return Command(clean, "raw_points", module, parameter)
            if action == "GET" and parameter == "status" and module in ("system", "liveview", "nuc", "tdc", "ffc", "raw"):
                return Command(clean, "status", module, parameter)
            if clean in TEMPERATURE_COMMANDS:
                return Command(clean, TEMPERATURE_COMMANDS[clean], module, parameter)
            if module == "sensor" and parameter in SENSOR_REGISTERS:
                return Command(clean, f"{parameter}_{action.lower()}", module, parameter)
    if words and words[0] == "EXEC":
        for operation, kind, minimum, maximum in EXEC_OPERATIONS:
            prefix = ["EXEC", *operation.split()]
            if words[:len(prefix)] == prefix and minimum <= len(words) - len(prefix) <= maximum:
                if kind in ("snapshot", "record") and len(words) > len(prefix):
                    stage = words[len(prefix)]
                    if stage not in RAW_STAGES and not (kind == "snapshot" and stage == "all"):
                        break
                return Command(clean, kind, prefix[1])
    return Command(clean, "other")
