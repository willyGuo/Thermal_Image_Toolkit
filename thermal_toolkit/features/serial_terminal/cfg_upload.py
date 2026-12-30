"""Stop-and-wait upload for CFG files and correction tables."""
from pathlib import Path
from struct import iter_unpack, unpack_from
import zlib

from thermal_toolkit.features.bpr.calibration import DPC_TABLE_BYTES
from thermal_toolkit.features.nuc.calibration import validate_nt533_names

from .commands import CFG_KEYS, LEGACY_SPATIAL_NR_KEY, SENSOR_REGISTERS
from .tdc_calibration import TDC_TABLE_BYTES, TDC_UPLOAD_KINDS, validate_tdc_table

CFG_KINDS = {"app_cfg": "Application CFG", "isp_cfg": "ISP CFG"}
# Include file-only settings and legacy keys still read by the firmware.
APP_CFG_KEYS = {key.encode("ascii") for key in CFG_KEYS} | {
    *(f"sensor_{name}".encode("ascii") for name in SENSOR_REGISTERS),
    LEGACY_SPATIAL_NR_KEY.encode("ascii"), b"ffc_interval_sec", b"tdc_correction", b"tdc_reference_temperature_c",
}
NUC_UPLOAD_KINDS = {"nuc_kb_x8", "nuc_kb_bpr"}
CALIBRATION_RETRY_KINDS = {"dpc", *NUC_UPLOAD_KINDS, *TDC_UPLOAD_KINDS}
MAX_CFG_BYTES = 2 * 1024 * 1024
NUC_TABLE_BYTES = 640 * 480 * 2
NUC_BPR_BYTES = 2 * NUC_TABLE_BYTES + DPC_TABLE_BYTES
FFC_SHADING_HEADER_BYTES = 32
FFC_SHADING_BYTES = FFC_SHADING_HEADER_BYTES + NUC_TABLE_BYTES


def _detect_cfg_kind(data):
    """Inspect ASCII markers only. The original bytes are used for CRC and upload."""
    if b"\0" in data:
        raise ValueError("Expected a text CFG file.")
    section = None
    has_app = has_isp = False
    for line in data.removeprefix(b"\xef\xbb\xbf").splitlines():
        line = line.partition(b"#")[0].partition(b";")[0].strip()
        if line.startswith(b"[") and line.endswith(b"]"):
            section = line.upper()
            continue
        key, _, value = line.partition(b"=")
        if not value.strip():
            continue
        key = key.strip()
        if key in APP_CFG_KEYS:
            has_app = True
        elif section == b"[INFO]" and key in (b"sensor", b"isp_version", b"iq_version"):
            has_isp = True

    if has_app and section is not None:
        raise ValueError("Application CFG settings and section headers are mixed. Check the file.")
    if has_app:
        return "app_cfg"
    if has_isp:
        return "isp_cfg"
    raise ValueError("Cannot identify this file as an Application CFG or ISP CFG.")


def read_cfg(path, kind, maximum=MAX_CFG_BYTES):
    path = Path(path)
    if kind not in CFG_KINDS or path.suffix.lower() != ".cfg":
        raise ValueError("Select a .cfg file for the selected CFG type.")
    if not path.is_file():
        raise ValueError("File not found or not a regular file.")
    if not 0 < path.stat().st_size <= maximum:
        raise ValueError(f"CFG size must be 1..{maximum:,} bytes.")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if not 0 < len(data) <= maximum:
        raise ValueError(f"CFG size must be 1..{maximum:,} bytes.")
    detected = _detect_cfg_kind(data)
    if detected != kind:
        raise ValueError(f"Detected {CFG_KINDS[detected]}. Change File Type or choose an {CFG_KINDS[kind]} file.")
    return data


def read_dpc(path):
    path = Path(path)
    if path.suffix.lower() != ".bin" or not path.is_file():
        raise ValueError("Select a DPC .bin file.")
    with path.open("rb") as stream:
        data = stream.read(DPC_TABLE_BYTES + 1)
    if len(data) != DPC_TABLE_BYTES:
        raise ValueError(f"DPC size must be {DPC_TABLE_BYTES:,} bytes.")
    return data


def validate_ffc_shading(data):
    if len(data) != FFC_SHADING_BYTES:
        raise ValueError(f"FFC Shading must be {FFC_SHADING_BYTES:,} bytes.")
    header = unpack_from("<8I", data)
    if header[:6] != (0x53434646, 1, 0x05330003, 640, 480, 7) or header[6] not in (0, 1):
        raise ValueError("Invalid NT533 FFC Shading header.")
    checksum = 2166136261
    for value in memoryview(data)[FFC_SHADING_HEADER_BYTES:]:
        checksum = ((checksum ^ value) * 16777619) & 0xFFFFFFFF
    if header[7] != checksum ^ header[6]:
        raise ValueError("FFC Shading checksum mismatch.")


def read_ffc_shading(path):
    path = Path(path)
    if path.suffix.lower() != ".bin" or not path.is_file():
        raise ValueError("Select an FFC Shading .bin file.")
    with path.open("rb") as stream:
        data = stream.read(FFC_SHADING_BYTES + 1)
    validate_ffc_shading(data)
    return data


def read_tdc_table(path, maximum=MAX_CFG_BYTES):
    path = Path(path)
    if path.suffix.lower() != ".bin" or not path.is_file():
        raise ValueError("Select a TDC .bin file.")
    if maximum < TDC_TABLE_BYTES:
        raise ValueError("The device upload limit is smaller than a TDC table.")
    with path.open("rb") as stream:
        data = stream.read(TDC_TABLE_BYTES + 1)
    validate_tdc_table(data)
    return data


def read_nuc_pair(paths):
    if len(paths) != 2 or not all(paths):
        raise ValueError("Select both K and B tables.")
    k_path, b_path = map(Path, paths)
    if k_path.resolve() == b_path.resolve():
        raise ValueError("Select separate files for K and B.")
    validate_nt533_names(k_path, b_path)
    payload = bytearray()
    for label, path in (("K", k_path), ("B", b_path)):
        if path.suffix.lower() != ".bin" or not path.is_file():
            raise ValueError(f"Select a .bin file for {label}.")
        with path.open("rb") as stream:
            data = stream.read(NUC_TABLE_BYTES + 1)
        if len(data) != NUC_TABLE_BYTES:
            raise ValueError(f"{label} must be {NUC_TABLE_BYTES:,} bytes.")
        if label == "K" and any(not 1 <= gain <= 255 for (gain,) in iter_unpack("<H", data)):
            raise ValueError("K must contain NT533 Q7 gains from 1 to 255.")
        payload.extend(data)
    return bytes(payload)


class FileUploadClient:
    def __init__(self, send, changed):
        self.send, self.changed = send, changed
        self.active = False
        self.phase = ""
        self.data = b""
        self.pending = ""
        self.upload_id = None
        self.retry_enabled = False

    def _status(self, text):
        percent = min(99, self.offset * 100 // max(len(self.data), 1)) if self.active else 0
        self.changed(text, percent, self.active, self.active and not self.cancelled and self.phase not in ("end", "abort"))

    def _send(self, command, phase):
        self.pending, self.phase = command, phase
        if not self.send(command):
            self.disconnected("Upload command could not be queued. Reconnect before retrying.")
            return False
        return True

    def start(self, path, kind, maximum, chunk):
        if self.active:
            return False
        try:
            if kind == "nuc_kb_x8":
                payload = read_nuc_pair(path)
            elif kind == "dpc":
                payload = read_dpc(path)
            elif kind == "ffc_shading":
                payload = read_ffc_shading(path)
            elif kind in TDC_UPLOAD_KINDS:
                payload = read_tdc_table(path, maximum)
            else:
                payload = read_cfg(path, kind, maximum)
        except (OSError, ValueError) as exc:
            self.changed(str(exc), 0, False, False)
            return False
        return self.start_payload(payload, kind, chunk)

    def start_payload(self, payload, kind, chunk, *, require_loaded=False):
        if self.active:
            return False
        if not 1 <= chunk <= 256:
            self.changed("Unsupported device upload chunk size.", 0, False, False)
            return False
        self.data, self.chunk = payload, chunk
        self.kind = kind
        self.require_loaded = require_loaded
        self.crc = zlib.crc32(payload)
        self.offset = self.sequence = 0
        self.upload_id, self.destination = None, ""
        self.cancelled, self.failure = False, ""
        self._retried = self._restart_after_abort = False
        self.active = True
        self._status("Requesting file upload…")
        return self._send(f"FILE BEGIN {kind} {len(payload)} {self.crc}", "begin")

    def retry_interrupted(self, command):
        # A missing FILE END response could mean the table was already installed.
        if command != self.pending or self.phase != "data":
            return False
        return self._retry_upload()

    def _retry_upload(self):
        if (not self.active or not self.retry_enabled or self.kind not in CALIBRATION_RETRY_KINDS
                or self.cancelled or self._retried or not self.upload_id):
            return False
        self._retried = self._restart_after_abort = True
        self._abort()
        return True

    def accept(self, command, value):
        if not self.active or command != self.pending:
            return False
        if not value.get("ok"):
            self.failure = str(value.get("error", "Device rejected file upload"))
            if self.failure == "CFG_INVALID_SENSOR":
                self.failure = "Check the sensor register values against the ranges reported by the device."
            elif self.failure == "CFG_INVALID_SETTING":
                self.failure = ("Invalid Application CFG. Check the file format, setting values and low/high limits. "
                                "The saved CFG was preserved.")
            if ((self.phase == "end" and self.failure == "UPLOAD_LENGTH_OR_CRC"
                    or self.phase == "data" and self.failure in ("UPLOAD_SEQUENCE_OR_SIZE", "UPLOAD_BAD_HEX"))
                    and self._retry_upload()):
                return True
            if self.failure == "DPC_FORMAT_REJECTED":
                self.failure = "Invalid Novatek SIE DPC format. The saved table was preserved."
            elif self.failure == "NUC_GAIN_OUT_OF_RANGE" and self.kind in NUC_UPLOAD_KINDS:
                self.failure = "K must contain NT533 Q7 gains from 1 to 255. The saved K/B pair was preserved."
            elif self.failure == "NUC_DPC_MISMATCH":
                self.failure = "DPC coordinates do not match the neutral K/B entries. No tables changed."
            elif self.failure == "NUC_ENABLE_FAILED" and self.kind in NUC_UPLOAD_KINDS:
                self.failure = "Tables were saved and loaded. The device could not enable NUC."
            elif self.failure == "FFC_SHADING_FORMAT_REJECTED":
                self.failure = "Invalid NT533 FFC Shading file. The saved table was preserved."
            if self.upload_id and self.phase != "abort":
                self._abort()
            else:
                self.disconnected("Upload failed: " + self.failure)
            return True
        try:
            if self.phase == "begin":
                token, chunk = value["upload_id"], value["chunk"]
                if type(token) is not int or token <= 0 or type(chunk) is not int or not 1 <= chunk <= self.chunk:
                    raise ValueError("Invalid device upload acknowledgement")
                self.upload_id, self.chunk = token, chunk
                self.destination = str(value["path"])
                if self.cancelled:
                    self._abort()
                else:
                    self._next()
            elif self.phase == "data":
                if value.get("upload_id") != self.upload_id or value.get("received") != self.sent_offset or value.get("next_sequence") != self.sequence + 1:
                    raise ValueError("Device upload byte count or sequence mismatch")
                self.offset = self.sent_offset
                self.sequence += 1
                self._status(f"Sending file to {self.destination}\n{self.offset:,} / {len(self.data):,} bytes")
                self._abort() if self.cancelled else self._next()
            elif self.phase == "end":
                completed = {"dpc": "dpc_upload", "nuc_kb_x8": "nuc_kb_upload",
                             "nuc_kb_bpr": "nuc_kb_bpr_upload",
                             "ffc_shading": "ffc_shading_upload",
                             "tdc_sensor": "tdc_table_upload", "tdc_lens": "tdc_table_upload"}.get(self.kind, "cfg_upload")
                if (value.get("completed") != completed
                    or value.get("upload_id") != self.upload_id or value.get("bytes") != len(self.data)
                    or value.get("crc32") != self.crc or value.get("path") != self.destination):
                    raise ValueError("Invalid device file commit confirmation")
                apply = value.get("apply")
                if self.require_loaded and apply != "loaded":
                    raise ValueError("The device did not confirm that the new NUC is active.")
                if self.kind in CFG_KINDS:
                    if apply != "restart":
                        raise ValueError("Invalid device file apply confirmation")
                    next_step = "Restart Liveview to apply, then reconnect COM."
                else:
                    next_steps = {
                        "loaded": "Loaded into Liveview.",
                        "next_liveview": "Will load when Liveview starts.",
                        "reload_failed": "Could not confirm Liveview reload. Restart Liveview to retry.",
                    }
                    if apply not in next_steps:
                        raise ValueError("Invalid device file apply confirmation")
                    next_step = next_steps[apply]
                self.active = False
                self.data, self.pending, self.phase = b"", "", ""
                saved = f"K_q7.bin and B_x8.bin in {self.destination}" if self.kind == "nuc_kb_x8" else self.destination
                self.changed(f"Saved: {saved}\n{next_step}", 100, False, False)
            elif self.phase == "abort":
                if self._restart_after_abort:
                    self._restart_after_abort = False
                    self.offset = self.sequence = 0
                    self.upload_id, self.destination, self.failure = None, "", ""
                    self._status("Retrying calibration table upload once…")
                    self._send(f"FILE BEGIN {self.kind} {len(self.data)} {self.crc}", "begin")
                else:
                    self.disconnected("Upload failed: " + self.failure if self.failure else "Upload cancelled. Previous device file preserved.")
        except (KeyError, TypeError, ValueError) as exc:
            self.failure = str(exc)
            if self.upload_id and self.phase not in ("end", "abort"):
                self._abort()
            else:
                self.disconnected("Upload confirmation failed: " + self.failure)
        return True

    def _next(self):
        if self.offset == len(self.data):
            # Finalization cannot be cancelled once the device may have committed it.
            if self._send(f"FILE END {self.upload_id}", "end"):
                self._status("Verifying and saving the table. Waiting for Liveview reload…"
                             if self.kind not in CFG_KINDS else "Verifying and saving file on device…")
        else:
            chunk = self.data[self.offset:self.offset + self.chunk]
            self.sent_offset = self.offset + len(chunk)
            self._send(f"FILE DATA {self.upload_id} {self.sequence} {chunk.hex()}", "data")

    def cancel(self):
        if self.active and self.phase not in ("end", "abort"):
            self.cancelled = True
            self._status("Cancelling after the pending device reply…")

    def _abort(self):
        if self._send(f"FILE ABORT {self.upload_id}", "abort"):
            self._status("Resetting file upload for retry…" if self._restart_after_abort else "Cancelling file upload…")

    def disconnected(self, message="Upload interrupted. Reconnect before retrying."):
        if self.active:
            self.active = False
            self.data, self.pending, self.phase = b"", "", ""
            self.changed(message, 0, False, False)
