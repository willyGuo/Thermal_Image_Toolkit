"""Preview frame-rate measurement with a short rolling time window."""

from collections import deque
import math
import operator


class PreviewFpsCounter:
    """Average frame intervals over two seconds; publish every half second.

    Keep one timestamp at or before the window boundary so that both the
    interval count and elapsed time describe the same observed frames.
    Camera opening time is excluded by starting at the first preview frame.
    """

    WINDOW_SECONDS = 2.0
    UPDATE_SECONDS = 0.5

    def __init__(self):
        self.reset()

    def reset(self):
        self._timestamps = deque()
        self._last_update = None
        self.value = 0.0

    def frame(self, timestamp):
        now = float(timestamp)
        if self._timestamps and now <= self._timestamps[-1]:
            return self.value
        self._timestamps.append(now)
        cutoff = now - self.WINDOW_SECONDS
        while len(self._timestamps) > 1 and self._timestamps[1] <= cutoff:
            self._timestamps.popleft()
        if self._last_update is None:
            self._last_update = now
        elif now - self._last_update >= self.UPDATE_SECONDS:
            elapsed = now - self._timestamps[0]
            self.value = (len(self._timestamps) - 1) / elapsed
            self._last_update = now
        return self.value


class UvcPreviewFlowCounter:
    """Measure capture deliveries and GUI mailbox skips over a rolling window.

    A sequence increments for every decoded frame submitted by capture. Gaps
    between consumed sequences count GUI skips, not camera or USB frame loss.
    Keep one sample at or before the two-second boundary, and divide sequence
    differences and skipped counts by that same observed interval. The first
    consumed frame establishes a baseline; camera startup is excluded.
    """

    WINDOW_SECONDS = 2.0

    def __init__(self):
        self.reset()

    def reset(self):
        self._samples = deque()
        self._total_skipped = 0
        self.received_fps = 0.0
        self.gui_skipped_frames = 0
        self.gui_skipped_fps = 0.0
        self.window_seconds = 0.0

    def frame(self, sequence, timestamp):
        try:
            if isinstance(sequence, bool):
                return False
            sequence = operator.index(sequence)
            now = float(timestamp)
        except (TypeError, ValueError, OverflowError):
            return False
        if sequence <= 0 or not math.isfinite(now):
            return False
        if self._samples:
            previous_sequence, previous_time, _ = self._samples[-1]
            if sequence <= previous_sequence or now <= previous_time:
                return False
            self._total_skipped += max(0, sequence - previous_sequence - 1)
        self._samples.append((sequence, now, self._total_skipped))
        cutoff = now - self.WINDOW_SECONDS
        while len(self._samples) > 1 and self._samples[1][1] <= cutoff:
            self._samples.popleft()
        first_sequence, first_time, first_skipped = self._samples[0]
        elapsed = now - first_time
        if elapsed > 0:
            self.window_seconds = elapsed
            self.received_fps = (sequence - first_sequence) / elapsed
            self.gui_skipped_frames = self._total_skipped - first_skipped
            self.gui_skipped_fps = self.gui_skipped_frames / elapsed
        return True
