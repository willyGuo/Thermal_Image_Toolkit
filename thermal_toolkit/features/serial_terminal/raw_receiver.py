"""Bounded background RAW file writer; ACK follows CRC verification and disk commit."""
import json
import os
from pathlib import Path
import queue
import re
import threading
import zlib
from dataclasses import dataclass

from PyQt5.QtCore import QObject, pyqtSignal
from thermal_toolkit.core.paths import unique_result_dir
from .commands import RAW_STAGES
from .protocol import RAW_BEGIN, RAW_DATA, RAW_END


@dataclass(frozen=True)
class _RetryRaw:
    transfer_id: int


class RawTransfer:
    """Verify one framed RAW payload before acknowledging it to the device."""

    def __init__(self, frame, metadata, max_bytes):
        size, width, height = metadata.get("bytes"), metadata.get("width"), metadata.get("height")
        if (any(type(v) is not int or v <= 0 for v in (size, width, height))
            or size != width * height * 2 or size > max_bytes or metadata.get("format") != "u16le"):
            raise ValueError("Invalid RAW format or dimensions")
        if (frame.kind != RAW_BEGIN or frame.sequence != 0 or frame.transfer_id == 0
            or any(type(metadata.get(k)) is not int or metadata[k] <= 0 for k in ("link_session", "session_id"))):
            raise ValueError("Invalid RAW session metadata")
        self.transfer_id = frame.transfer_id
        self.metadata = metadata
        self.request_id = frame.request_id
        self.size = size
        self.sequence = 1
        self.received = self.crc = 0

    def accept(self, frame):
        if (frame.transfer_id != self.transfer_id or frame.request_id != self.request_id
            or frame.sequence != self.sequence):
            raise ValueError("RAW transfer ID or sequence mismatch")
        if frame.kind == RAW_DATA:
            self.received += len(frame.payload)
            if self.received > self.size:
                raise ValueError("RAW exceeds advertised size")
            self.crc = zlib.crc32(frame.payload, self.crc)
            self.sequence += 1
        elif frame.kind == RAW_END:
            end = frame.json()
            if self.received != self.size or end.get("bytes") != self.received or end.get("crc32") != self.crc:
                raise ValueError("Incomplete RAW or whole-file CRC mismatch")


class RawReceiver:
    """Single-writer state machine, also usable without Qt for deterministic tests."""
    MAX_FILE_BYTES = 64 * 1024 * 1024

    def __init__(self, ack, saved, progress):
        self.ack, self.saved, self.progress = ack, saved, progress
        self.current = None
        self.sessions = {}

    @staticmethod
    def _json(path, value):
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)

    def abort(self, reason=None):
        current, self.current = self.current, None
        if current:
            try:
                current["file"].close()
            except OSError:
                pass
            try:
                current["partial"].unlink(missing_ok=True)
            except OSError:
                pass
            session = current["session"]
            session["manifest"]["state"] = "interrupted"
            if reason:
                session["manifest"]["interrupted_reason"] = reason
            try:
                self._json(session["directory"] / "manifest.json", session["manifest"])
            except OSError:
                pass

    def retry(self, transfer_id):
        """Discard the partial image and keep the session's saved RAW files."""
        current = self.current
        if not current or current["transfer"].transfer_id != transfer_id:
            raise ValueError("RAW retry no longer matches the partial image")
        current["file"].close()
        current["partial"].unlink()
        self.current = None

    def accept(self, frame, root=None, settings=None):
        try:
            if frame.kind == RAW_BEGIN:
                self._begin(frame, root, settings)
            elif frame.kind == RAW_DATA:
                current = self._match(frame)
                written = current["file"].write(frame.payload)
                if written != len(frame.payload):
                    raise OSError("Incomplete PC file write")
                transfer = current["transfer"]
                self.progress(transfer.received, transfer.size, current["metadata"]["filename"])
            elif frame.kind == RAW_END:
                current = self._match(frame)
                current["file"].flush()
                os.fsync(current["file"].fileno())
                current["file"].close()
                session = current["session"]
                # Preserve metadata for every file without repeatedly rewriting an ever-growing list.
                metadata = dict(current["metadata"], crc32=current["transfer"].crc, request_id=frame.request_id)
                with (session["directory"] / "frames.jsonl").open("a", encoding="utf-8") as index:
                    current["index_size"] = index.tell()
                    index.write(json.dumps(metadata, ensure_ascii=False) + "\n")
                    index.flush()
                    os.fsync(index.fileno())
                current["partial"].replace(current["destination"])
                current["renamed"] = True
                current["old_manifest"] = dict(session["manifest"])
                session["manifest"]["files_saved"] += 1
                session["manifest"]["last_file"] = current["destination"].name
                self._json(session["directory"] / "manifest.json", session["manifest"])
                self.current = None
                self.saved(str(session["directory"]), str(current["destination"]))
                self.ack(frame.transfer_id, True)
        except Exception as exc:
            # A failed final manifest/index commit must not leave an unacknowledged
            # RAW masquerading as a successful capture.
            if self.current and self.current.get("renamed"):
                try:
                    self.current["destination"].unlink(missing_ok=True)
                except OSError:
                    pass
                self.current["session"]["manifest"] = self.current["old_manifest"]
            if self.current and "index_size" in self.current:
                try:
                    with (self.current["session"]["directory"] / "frames.jsonl").open("r+b") as index:
                        index.truncate(self.current["index_size"])
                except OSError:
                    pass
            self.abort(str(exc))
            self.ack(frame.transfer_id, False)
            raise

    def _begin(self, frame, root, settings):
        if self.current:
            raise ValueError("Unexpected RAW BEGIN while a file is incomplete")
        metadata = frame.json()
        name = metadata.get("filename")
        if not isinstance(name, str) or not re.fullmatch(r"(?:snapshot|frame)_[A-Za-z0-9_.-]{1,120}\.raw", name):
            raise ValueError("Invalid RAW filename")
        transfer = RawTransfer(frame, metadata, self.MAX_FILE_BYTES)
        kind = metadata.get("kind")
        stage = metadata.get("stage")
        normal_raw = kind in ("snapshot", "recording") and stage in RAW_STAGES
        ffc_raw = kind == "snapshot" and stage in ("ffc_original", "ffc_input")
        if not (normal_raw or ffc_raw):
            raise ValueError("Invalid RAW session metadata")
        key = (metadata.get("link_session"), metadata["kind"], metadata.get("session_id"))
        if key not in self.sessions:
            directory = unique_result_dir(root, "virtual_com")
            manifest = {"source": "NT533 Virtual COM v1", "kind": metadata["kind"],
                        "session_id": metadata.get("session_id"), "link_session": metadata.get("link_session"),
                        "state": "receiving", "files_saved": 0,
                        "settings_origin": "last_read_pending_cfg", "settings": settings or {}}
            self._json(directory / "manifest.json", manifest)
            self.sessions[key] = {"directory": directory, "manifest": manifest}
        session = self.sessions[key]
        destination = session["directory"] / name
        partial = destination.with_suffix(".raw.part")
        if destination.exists() or partial.exists():
            raise ValueError("Duplicate RAW filename; existing file preserved")
        stream = partial.open("xb")
        self.current = {"transfer": transfer, "file": stream, "partial": partial,
                        "destination": destination, "metadata": metadata, "session": session}

    def _match(self, frame):
        current = self.current
        if not current:
            raise ValueError("RAW transfer ID or sequence mismatch")
        current["transfer"].accept(frame)
        return current

    def event(self, value):
        session_id = value.get("session_id")
        kind = "recording" if value.get("event") == "recording" else "snapshot"
        key = (value.get("link_session"), kind, session_id)
        session = self.sessions.get(key)
        if session is None:
            return
        finished = kind == "snapshot" or not value.get("active")
        partial = finished and self.current and self.current["session"] is session
        if partial:
            self.abort(value.get("reason") or "Device ended transfer before RAW_END")
        if kind == "snapshot":
            session["manifest"]["state"] = "complete" if value.get("ok") and not partial else "failed"
        elif finished and session["manifest"]["state"] != "interrupted":
            session["manifest"]["state"] = "complete" if value.get("saved") == value.get("target") else "stopped"
        session["manifest"]["device_status"] = value
        self._json(session["directory"] / "manifest.json", session["manifest"])
        return str(session["directory"]) if finished else None


class RawWriter(QObject):
    acknowledged = pyqtSignal(int, int, bool)
    file_saved = pyqtSignal(str, str)
    recording_finished = pyqtSignal(int, object, dict, object)
    progress = pyqtSignal(int, int, int, str)
    failed = pyqtSignal(int, str)
    retry_ready = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.queue = queue.Queue(maxsize=64)
        self.generation = 0
        self.abort_reason = None
        self.stopping = threading.Event()
        self.thread = None

    def _start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="VirtualCOM RAW writer", daemon=True)
            self.thread.start()

    def submit(self, frame, root=None, settings=None):
        self._start()
        try:
            self.queue.put_nowait((self.generation, frame, root, settings))
            return True
        except queue.Full:
            return False

    def event(self, value, request_id=None):
        if not self.thread:
            return False
        try:
            self.queue.put_nowait((self.generation, value, request_id, None))
        except queue.Full:
            self.abort()
            return False
        return True

    def retry(self, transfer_id):
        """FIFO barrier: remove the partial before the GUI requests retransmission."""
        self._start()
        try:
            self.queue.put_nowait((self.generation, _RetryRaw(transfer_id), None, None))
            return True
        except queue.Full:
            return False

    def abort(self, reason=None):
        self.abort_reason = reason
        self.generation += 1
        while True:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break

    def shutdown(self):
        self.abort()
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=0.1)
        return not self.thread or not self.thread.is_alive()

    def _run(self):
        generation = self.generation
        receiver = RawReceiver(lambda transfer, ok: self.acknowledged.emit(generation, transfer, ok), self.file_saved.emit,
                               lambda received, total, filename: self.progress.emit(generation, received, total, filename))
        try:
            while not self.stopping.is_set():
                if generation != self.generation:
                    receiver.abort(self.abort_reason)
                    generation = self.generation
                    receiver.sessions.clear()
                try:
                    token, frame, root, settings = self.queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if token != self.generation:
                    continue
                try:
                    if isinstance(frame, _RetryRaw):
                        receiver.retry(frame.transfer_id)
                        self.retry_ready.emit(generation, frame.transfer_id)
                    elif isinstance(frame, dict):
                        directory = receiver.event(frame)
                        if root is not None and frame.get("event") == "recording" and not frame.get("active"):
                            self.recording_finished.emit(generation, root, frame, directory)
                    else:
                        receiver.accept(frame, root, settings)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    self.failed.emit(generation, str(exc))
        finally:
            receiver.abort(self.abort_reason)
