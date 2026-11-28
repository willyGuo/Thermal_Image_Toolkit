"""NT533 Virtual COM v1 framing. Pure Python; never decode RAW as console text."""
from dataclasses import dataclass
import json
import struct
import zlib

MAGIC = b"NVC1"
HEADER = struct.Struct("<4sBBH6I")
MAX_PAYLOAD = 32768
RESPONSE, EVENT, RAW_BEGIN, RAW_DATA, RAW_END = range(1, 6)


@dataclass(frozen=True)
class Frame:
    kind: int
    request_id: int
    transfer_id: int
    sequence: int
    payload: bytes

    def json(self):
        value = json.loads(self.payload.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Protocol response must be an object")
        return value


@dataclass(frozen=True)
class ProtocolFault:
    message: str
    transfer_id: int = 0
    kind: int = 0
    request_id: int = 0
    payload_crc: bool = False


def encode_frame(kind, request_id, transfer_id, sequence, payload):
    """Reference encoder used for firmware/PC interoperability tests."""
    payload = bytes(payload)
    if len(payload) > MAX_PAYLOAD or kind not in range(1, 6):
        raise ValueError("Invalid frame")
    header = HEADER.pack(MAGIC, 1, kind, 0, request_id, transfer_id, sequence,
                         len(payload), zlib.crc32(payload), 0)
    return header[:28] + struct.pack("<I", zlib.crc32(header[:28])) + payload


class FrameParser:
    def __init__(self):
        self.buffer = bytearray()
        self._resync = False

    def reset(self):
        self.buffer.clear()
        self._resync = False

    def feed(self, data):
        self.buffer.extend(data)
        result = []
        while self.buffer:
            position = self.buffer.find(MAGIC)
            if position < 0:
                # Retain only a possible split magic prefix, preserving plain echo text.
                keep = next((n for n in (3, 2, 1) if self.buffer.endswith(MAGIC[:n])), 0)
                size = len(self.buffer) - keep
                if size:
                    if not self._resync:
                        result.append(bytes(self.buffer[:size]))
                    del self.buffer[:size]
                break
            if position:
                if not self._resync:
                    result.append(bytes(self.buffer[:position]))
                del self.buffer[:position]
            if len(self.buffer) < HEADER.size:
                break
            _, version, kind, flags, request, transfer, sequence, size, crc, header_crc = HEADER.unpack_from(self.buffer)
            if version != 1 or flags or kind not in range(1, 6) or size > MAX_PAYLOAD or zlib.crc32(self.buffer[:28]) != header_crc:
                if not self._resync:
                    result.append(ProtocolFault("Invalid frame header; resynchronizing"))
                self._resync = True
                del self.buffer[0]
                continue
            if len(self.buffer) < HEADER.size + size:
                break
            payload = bytes(self.buffer[HEADER.size:HEADER.size + size])
            if zlib.crc32(payload) != crc:
                if not self._resync:
                    result.append(ProtocolFault(
                        f"Frame payload CRC mismatch (transfer {transfer}, packet {sequence})",
                        transfer, kind, request, True))
                # A short USB write can put the next valid header inside the
                # failed payload range. Keep it available for resynchronization.
                self._resync = True
                del self.buffer[0]
                continue
            del self.buffer[:HEADER.size + size]
            self._resync = False
            result.append(Frame(kind, request, transfer, sequence, payload))
        return result
