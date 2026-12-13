"""Interval measurements from two NT533 Liveview performance snapshots."""

_STAGES = (("VCAP", "captured"), ("RAW", "submitted"), ("ISP", "processed"),
           ("JPEG", "jpeg_completed"), ("USB", "usb_done"))
_TIMINGS = (("RAW", "raw"), ("Correction", "correction"), ("AGC", "agc"),
            ("ISP wait", "isp_wait"), ("ISP", "isp"), ("JPEG", "jpeg"), ("USB", "usb"))
_COUNTERS = tuple(key for _, key in _STAGES) + ("queue_full", "usb_errors")


def _uint64(value):
    return type(value) is int and 0 <= value < 2**64


def _timing_delta(previous, current, stage, field):
    def read(sample):
        timings = sample.get("timing_us")
        entry = timings.get(stage) if isinstance(timings, dict) else None
        return entry.get(field) if isinstance(entry, dict) else None

    old, new = read(previous), read(current)
    if _uint64(old) and _uint64(new) and new >= old:
        return new - old
    return None


class LiveviewPerformance:
    """Use device elapsed time, excluding serial latency and PC clock changes."""

    def __init__(self):
        self.reset()

    def reset(self):
        self._previous = None

    def update(self, sample):
        previous = self._previous
        self._previous = None
        if (sample.get("ok") is not True or sample.get("liveview") is not True
                or sample.get("module") != "liveview" or sample.get("parameter") != "performance"
                or not all(_uint64(sample.get(key)) for key in ("started_us", "elapsed_ms", *_COUNTERS))
                or not sample["started_us"]):
            return None
        if previous is None or previous["started_us"] != sample["started_us"]:
            self._previous = sample
            return None

        elapsed = sample["elapsed_ms"] - previous["elapsed_ms"]
        delta = {key: sample[key] - previous[key] for key in _COUNTERS}
        if elapsed <= 0 or min(delta.values()) < 0:
            return None
        self._previous = sample
        seconds = elapsed / 1000
        rates = " / ".join(f"{label} {delta[key] / seconds:.2f}" for label, key in _STAGES)
        calibrations = _timing_delta(previous, sample, "calibration", "count")
        averages = []
        for label, stage in _TIMINGS:
            count = _timing_delta(previous, sample, stage, "count")
            total = _timing_delta(previous, sample, stage, "total")
            mean_ms = f"{total / count / 1000:.2f}" if count and total is not None else "--"
            averages.append(f"{label} {mean_ms}")
        return (f"{seconds:.3f} s | FPS {rates} | Queue full {delta['queue_full']} / "
                f"USB errors {delta['usb_errors']} / Calibrations {calibrations if calibrations is not None else '--'}"
                f" | Avg ms {' / '.join(averages)}")
