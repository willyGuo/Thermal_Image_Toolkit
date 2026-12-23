"""core / settings."""

import json
import numpy as np
from thermal_toolkit.core.constants import (
    ACTIVE_SPATIAL_QUALITY_WEIGHTS,
    ACTIVE_UVC_TEMPORAL_WEIGHTS,
    BIT_DEPTH_OPTIONS,
    BPR_BLACKBODY_TEMPERATURE_RANGE,
    BPR_AVERAGE_FRAME_RANGE,
    DEFAULT_BPR_AVERAGE_FRAMES,
    STATIC_BPR_DEFAULTS,
    DEFAULT_BIT_DEPTH,
    DEFAULT_BPR_BLACKBODY_TEMPERATURES,
    DEFAULT_HEIGHT,
    DEFAULT_NUC_AVERAGE_FRAMES,
    DEFAULT_SPATIAL_QUALITY_WEIGHTS,
    DEFAULT_UVC_TEMPORAL_WEIGHTS,
    DEFAULT_WIDTH,
    NUC_AVERAGE_FRAME_RANGE,
    QUALITY_TIMELINE_METRICS,
    RESOLUTION_OPTIONS,
)
from thermal_toolkit.core.paths import default_output_root, toolkit_settings_path
from thermal_toolkit.algorithms.weighted_aci import default_weighted_aci_settings, validate_weighted_aci_settings


_BAD_PIXEL_DEFAULTS = {"dc_sigma": 5., "response_percent": 5., "netd_sigma": 5., "window": 9}
_BPR_TEMPERATURE_DEFAULTS = dict(zip(("temperature_a", "temperature_b"), DEFAULT_BPR_BLACKBODY_TEMPERATURES))


def default_toolkit_settings():
    return {
        "bad_pixel_calibration": dict(_BAD_PIXEL_DEFAULTS),
        "static_bad_pixel_calibration": dict(STATIC_BPR_DEFAULTS),
        "terminal_bpr_calibration": dict(_BAD_PIXEL_DEFAULTS, **_BPR_TEMPERATURE_DEFAULTS,
                                         **STATIC_BPR_DEFAULTS, average_frames=DEFAULT_BPR_AVERAGE_FRAMES),
        "terminal_nuc_calibration": {"average_frames": DEFAULT_NUC_AVERAGE_FRAMES},
        "terminal_firmware_folder": "",
        "weighted_mapping": default_weighted_aci_settings(),
        "log_font_size": 17,
        "raw_input": {
            "resolution": [DEFAULT_WIDTH, DEFAULT_HEIGHT],
            "bit_depth": DEFAULT_BIT_DEPTH,
            "output_root": default_output_root(),
        },
        "timeline": {
            "metric": "overall_score",
            "history_seconds": 60,
            "raw_histogram_show_cdf": False,
        },
        "camera_mirror": {
            "camera_a": True,
            "camera_b": False,
            "camera_c": False,
            "camera_d": False,
        },
        "quality_weights": {
            "spatial": dict(DEFAULT_SPATIAL_QUALITY_WEIGHTS),
            "uvc_temporal": dict(DEFAULT_UVC_TEMPORAL_WEIGHTS),
        },
    }


def _validated_bad_pixel_calibration(bad_pixel):
    if not isinstance(bad_pixel, dict):
        bad_pixel = {}
    result = {}
    for key, default in _BAD_PIXEL_DEFAULTS.items():
        try:
            value = float(bad_pixel.get(key, default))
            if not np.isfinite(value):
                raise ValueError()
            if key == 'window':
                value = int(np.clip(value, 3, 31))
                if value % 2 == 0:
                    value += 1
            else:
                value = float(np.clip(value, .01, 1000 if key == 'response_percent' else 100))
        except (TypeError, ValueError, OverflowError):
            value = default
        result[key] = value
    return result


def _validated_static_bpr(parameters):
    if not isinstance(parameters, dict):
        parameters = {}
    result = dict(STATIC_BPR_DEFAULTS)
    for key, (low, high) in {
        "dead_dn": (0, 4094), "saturated_dn": (1, 4095),
        "response_low_percent": (0.01, 100), "response_high_percent": (100, 1000),
        "noise_factor": (0.01, 100),
    }.items():
        value = parameters.get(key)
        if type(value) in (int, float) and low <= value <= high:
            result[key] = int(value) if key.endswith("_dn") else round(value, 2)
    if result["dead_dn"] >= result["saturated_dn"]:
        for key in ("dead_dn", "saturated_dn"):
            result[key] = STATIC_BPR_DEFAULTS[key]
    return result


def validated_terminal_bpr_calibration(parameters):
    if not isinstance(parameters, dict):
        parameters = {}
    # Old local detector thresholds only affect the comparison in the report.
    result = _validated_bad_pixel_calibration(parameters)
    result.update(_validated_static_bpr(parameters))
    frames = parameters.get("average_frames")
    result["average_frames"] = (
        frames if type(frames) is int and BPR_AVERAGE_FRAME_RANGE[0] <= frames <= BPR_AVERAGE_FRAME_RANGE[1]
        else DEFAULT_BPR_AVERAGE_FRAMES
    )
    for key, default in _BPR_TEMPERATURE_DEFAULTS.items():
        try:
            value = float(parameters.get(key, default))
            if not np.isfinite(value):
                raise ValueError()
            result[key] = round(float(np.clip(value, *BPR_BLACKBODY_TEMPERATURE_RANGE)), 2)
        except (TypeError, ValueError, OverflowError):
            result[key] = default
    if result["temperature_a"] >= result["temperature_b"]:
        result.update(_BPR_TEMPERATURE_DEFAULTS)
    return result


def validated_toolkit_settings(settings):
    defaults = default_toolkit_settings()
    if not isinstance(settings, dict):
        return defaults
    result = default_toolkit_settings()
    bad_pixel = _validated_bad_pixel_calibration(settings.get("bad_pixel_calibration"))
    result["bad_pixel_calibration"] = bad_pixel
    result["static_bad_pixel_calibration"] = _validated_static_bpr(settings.get("static_bad_pixel_calibration"))
    result["terminal_bpr_calibration"] = validated_terminal_bpr_calibration(
        settings.get("terminal_bpr_calibration", bad_pixel)
    )
    nuc = settings.get("terminal_nuc_calibration")
    if isinstance(nuc, dict):
        frames = nuc.get("average_frames")
        minimum, maximum = NUC_AVERAGE_FRAME_RANGE
        if type(frames) is int and minimum <= frames <= maximum:
            result["terminal_nuc_calibration"]["average_frames"] = frames
    folder = settings.get("terminal_firmware_folder")
    if isinstance(folder, str) and folder.strip() and "\0" not in folder:
        result["terminal_firmware_folder"] = folder
    result["weighted_mapping"] = validate_weighted_aci_settings(settings.get("weighted_mapping", {}))
    result["log_font_size"] = int(
        np.clip(settings.get("log_font_size", 17), 10, 28)
    )
    raw_input = settings.get("raw_input", {})
    try:
        resolution = tuple(
            int(value)
            for value in raw_input.get(
                "resolution", (DEFAULT_WIDTH, DEFAULT_HEIGHT)
            )
        )
    except (TypeError, ValueError):
        resolution = (DEFAULT_WIDTH, DEFAULT_HEIGHT)
    if resolution not in RESOLUTION_OPTIONS:
        resolution = (DEFAULT_WIDTH, DEFAULT_HEIGHT)
    try:
        bit_depth = int(raw_input.get("bit_depth", DEFAULT_BIT_DEPTH))
    except (TypeError, ValueError):
        bit_depth = DEFAULT_BIT_DEPTH
    if bit_depth not in BIT_DEPTH_OPTIONS:
        bit_depth = DEFAULT_BIT_DEPTH
    output_root = str(raw_input.get("output_root", "")).strip()
    if not output_root:
        output_root = default_output_root()
    result["raw_input"] = {
        "resolution": list(resolution),
        "bit_depth": bit_depth,
        "output_root": output_root,
    }
    timeline = settings.get("timeline", {})
    valid_metrics = {metric for _label, metric in QUALITY_TIMELINE_METRICS}
    metric = timeline.get("metric", "overall_score")
    result["timeline"]["metric"] = (
        metric if metric in valid_metrics else "overall_score"
    )
    result["timeline"]["history_seconds"] = int(
        np.clip(timeline.get("history_seconds", 60), 10, 600)
    )
    result["timeline"]["raw_histogram_show_cdf"] = bool(timeline.get("raw_histogram_show_cdf", False))
    camera_mirror = settings.get("camera_mirror", {})
    if not isinstance(camera_mirror, dict):
        camera_mirror = {}
    result["camera_mirror"] = {
        "camera_a": bool(camera_mirror.get("camera_a", True)),
        "camera_b": bool(camera_mirror.get("camera_b", False)),
        "camera_c": bool(camera_mirror.get("camera_c", False)),
        "camera_d": bool(camera_mirror.get("camera_d", False)),
    }
    source_weights = settings.get("quality_weights", {})
    for section, defaults_for_section in (
        ("spatial", DEFAULT_SPATIAL_QUALITY_WEIGHTS),
        ("uvc_temporal", DEFAULT_UVC_TEMPORAL_WEIGHTS),
    ):
        candidate = source_weights.get(section, {})
        values = {
            key: int(np.clip(candidate.get(key, value), 0, 100))
            for key, value in defaults_for_section.items()
        }
        if sum(values.values()) != 100:
            values = dict(defaults_for_section)
        result["quality_weights"][section] = values
    return result


def load_toolkit_settings():
    path = toolkit_settings_path()
    if not path.is_file():
        return default_toolkit_settings()
    try:
        return validated_toolkit_settings(
            json.loads(path.read_text(encoding="utf-8"))
        )
    except (OSError, ValueError, TypeError):
        return default_toolkit_settings()


def save_toolkit_settings(settings):
    path = toolkit_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".new")
    temporary_path.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def apply_quality_weights(settings):
    weights = settings["quality_weights"]
    ACTIVE_SPATIAL_QUALITY_WEIGHTS.clear()
    ACTIVE_SPATIAL_QUALITY_WEIGHTS.update(weights["spatial"])
    ACTIVE_UVC_TEMPORAL_WEIGHTS.clear()
    ACTIVE_UVC_TEMPORAL_WEIGHTS.update(weights["uvc_temporal"])
