"""uvc / buffer."""

import threading
import time


class LatestFrameBuffer:
    """Thread-safe single-frame mailbox; newer frames replace pending old ones."""

    def __init__(self, notify=None):
        self._lock = threading.Lock()
        self._notify = notify
        self._frame = None
        self._frame_time = 0.0
        self._sequence = 0

    def submit(self, frame):
        if frame is None or not getattr(frame, "size", 0):
            return
        snapshot = frame.copy()
        snapshot.setflags(write=False)
        with self._lock:
            self._frame = snapshot
            self._frame_time = time.perf_counter()
            self._sequence += 1
        if self._notify is not None:
            self._notify()

    def take_latest(self, previous_sequence, *, copy=True):
        """Return a private copy by default, or share the read-only snapshot."""
        with self._lock:
            if self._frame is None or self._sequence == previous_sequence:
                return None, previous_sequence, 0.0
            frame, sequence, timestamp = self._frame, self._sequence, self._frame_time
        return (frame.copy() if copy else frame), sequence, timestamp

    def clear(self):
        with self._lock:
            self._frame = None
            self._frame_time = 0.0
            self._sequence = 0
