"""Receive complete device files and publish verified copies in the results folder."""

from datetime import datetime
from errno import EEXIST, ENOTEMPTY
from itertools import count
import os
from pathlib import Path
import re
from tempfile import mkdtemp
import zlib

from .tdc_calibration import TDC_FILENAMES, TDC_TABLE_BYTES, validate_tdc_table
from .cfg_upload import (
    CALIBRATION_RETRY_KINDS, CFG_KINDS, DPC_TABLE_BYTES, FFC_SHADING_BYTES, MAX_CFG_BYTES,
    NUC_TABLE_BYTES, validate_ffc_shading,
)


class FileDownloadClient:
    def __init__(self, send, changed, output_root, saved):
        self.send, self.changed = send, changed
        self.output_root, self.saved = output_root, saved
        self.active = False
        self.pending = ""
        self.download_id = None
        self.data = bytearray()
        self.retry_enabled = False

    def start(self, kind, device_path, maximum):
        if self.active:
            return False
        name = device_path.rsplit("/", 1)[-1]
        if kind in CFG_KINDS and re.fullmatch(r"[A-Za-z0-9_.-]+\.cfg", name, re.IGNORECASE):
            self.names, self.maximum, self.exact_size = (name,), min(maximum, MAX_CFG_BYTES), 0
        elif kind == "dpc":
            self.names, self.maximum, self.exact_size = ("dpc_table.bin",), DPC_TABLE_BYTES, DPC_TABLE_BYTES
        elif kind == "nuc_kb_x8":
            self.names = ("K_q7.bin", "B_x8.bin")
            self.maximum = self.exact_size = 2 * NUC_TABLE_BYTES
        elif kind in TDC_FILENAMES:
            self.names = (TDC_FILENAMES[kind],)
            self.maximum = self.exact_size = TDC_TABLE_BYTES
        elif kind == "ffc_shading":
            self.names = ("ffc_shading.bin",)
            self.maximum = self.exact_size = FFC_SHADING_BYTES
        else:
            self.changed("Unsupported device file.", 0, False, False)
            return False
        self.device_path = device_path
        self.kind = kind
        self.download_id = None
        self.size = self.sequence = 0
        self.cancelled, self.error = False, ""
        self._retried = self._restart_after_abort = False
        self.data.clear()
        self.active = True
        return self._request(f"FILE GET {kind}", "begin", "Opening device file…")

    def _request(self, command, phase, message):
        self.pending, self.phase = command, phase
        percent = min(99, len(self.data) * 100 // max(1, self.size))
        self.changed(message, percent, True, not self.cancelled and phase not in ("abort", "done"))
        if self.send(command):
            return True
        self.disconnected("Download command could not be queued. Reconnect before retrying.")
        return False

    def retry_interrupted(self, command):
        if command != self.pending or self.phase not in ("data", "done"):
            return False
        return self._retry_download()

    def _retry_download(self):
        if (not self.active or not self.retry_enabled or self.kind not in CALIBRATION_RETRY_KINDS
                or self.cancelled or self._retried or not self.download_id):
            return False
        self._retried = self._restart_after_abort = True
        self._abort()
        return True

    def accept(self, command, value):
        if not self.active or command != self.pending:
            return False
        if not value.get("ok"):
            if (self.phase in ("data", "done") and value.get("error") in
                    ("DOWNLOAD_SEQUENCE_OR_SIZE", "DOWNLOAD_LENGTH_MISMATCH") and self._retry_download()):
                return True
            self._fail(value.get("error", "Device rejected download."))
            return True
        try:
            if self.phase == "begin":
                token, size, chunk = value["download_id"], value["bytes"], value["chunk"]
                if type(token) is not int or token <= 0:
                    raise ValueError("Invalid device download ID.")
                self.download_id = token
                if (type(size) is not int or not 0 < size <= self.maximum or
                    (self.exact_size and size != self.exact_size) or
                    type(chunk) is not int or not 1 <= chunk <= 1024 or value["path"] != self.device_path):
                    raise ValueError("Invalid device download metadata.")
                self.size, self.chunk = size, chunk
                self._next()
            elif self.phase == "data":
                remaining = self.size - len(self.data)
                wanted = min(self.chunk, remaining)
                encoded = value["hex"]
                if (value.get("download_id") != self.download_id or value.get("sequence") != self.sequence or
                    value.get("received") != len(self.data) + wanted or not isinstance(encoded, str) or
                    len(encoded) != 2 * wanted):
                    raise ValueError("Device download byte count or sequence mismatch.")
                data = bytes.fromhex(encoded)
                if len(data) != wanted:
                    raise ValueError("Invalid device download data.")
                self.data.extend(data)
                self.sequence += 1
                self._next()
            elif self.phase == "done":
                if (value.get("download_id") != self.download_id or value.get("completed") != "file_download" or
                    value.get("bytes") != self.size or value.get("crc32") != zlib.crc32(self.data)):
                    if self._retry_download():
                        return True
                    raise ValueError("Downloaded file failed length or CRC verification.")
                if self.kind == "ffc_shading":
                    validate_ffc_shading(self.data)
                elif self.kind in TDC_FILENAMES:
                    validate_tdc_table(bytes(self.data))
                directory = self._save()
                self._reset()
                self.saved(str(directory))
                self.changed(f"Saved to PC: {directory}", 100, False, False)
            elif self.phase == "abort":
                if self._restart_after_abort:
                    self._restart_after_abort = False
                    self.download_id = None
                    self.size = self.sequence = 0
                    self.data.clear()
                    self._request(f"FILE GET {self.kind}", "begin", "Retrying calibration table download once…")
                else:
                    self.disconnected(self.error or "Download cancelled.")
        except (KeyError, ValueError, OSError) as exc:
            self._fail(str(exc))
        return True

    def _next(self):
        if self.cancelled:
            self._abort()
        elif len(self.data) == self.size:
            self._request(f"FILE DONE {self.download_id}", "done", "Verifying downloaded file…")
        else:
            self._request(f"FILE READ {self.download_id} {self.sequence}", "data",
                          f"Receiving {len(self.data):,} / {self.size:,} bytes")

    def cancel(self):
        if self.active and self.phase not in ("done", "abort"):
            self.cancelled = True
            self.changed("Cancelling after the pending device reply…",
                         len(self.data) * 100 // max(1, self.size), True, False)

    def _abort(self):
        message = "Resetting download for retry…" if self._restart_after_abort else "Cancelling download…"
        self._request(f"FILE ABORT {self.download_id}", "abort", message)

    def _fail(self, message):
        hints = {
            "DOWNLOAD_FILE_MISSING_OR_UNREADABLE": "The selected file is missing or unreadable on the device.",
            "DOWNLOAD_SIZE_REJECTED": "The device file has an unexpected size.",
            "DOWNLOAD_OR_CAPTURE_BUSY": "Wait for the current transfer, capture or calibration to finish.",
        }
        self.error = hints.get(str(message), str(message))
        if self.download_id and self.phase not in ("done", "abort"):
            self._abort()
        else:
            self.disconnected(self.error)

    def _save(self):
        root = Path(self.output_root()) / "virtual_com"
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        basename = f"download_{stamp}_{self.kind}"
        stage = Path(mkdtemp(prefix=f".{basename}_", dir=root))
        try:
            for index, name in enumerate(self.names):
                start = index * NUC_TABLE_BYTES if len(self.names) == 2 else 0
                end = start + NUC_TABLE_BYTES if len(self.names) == 2 else self.size
                with (stage / name).open("xb") as file:
                    if file.write(memoryview(self.data)[start:end]) != end - start:
                        raise OSError("Incomplete PC file write.")
                    file.flush()
                    os.fsync(file.fileno())
            for suffix in count():
                name = f"{basename}_{suffix:02d}" if suffix else basename
                directory = root / name
                if directory.exists() or directory.is_symlink():
                    continue
                try:
                    stage.rename(directory)
                except OSError as exc:
                    if exc.errno not in (EEXIST, ENOTEMPTY):
                        raise
                else:
                    return directory
        except OSError:
            for name in self.names:
                (stage / name).unlink(missing_ok=True)
            stage.rmdir()
            raise

    def _reset(self):
        self.active = False
        self.pending = ""
        self.download_id = None
        self.data.clear()

    def disconnected(self, message="Download interrupted. Reconnect before retrying."):
        if self.active:
            self._reset()
            self.changed(message, 0, False, False)
