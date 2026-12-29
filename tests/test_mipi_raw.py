"""Independent receiver fixtures for NT533 1280x480 MIPI RAW."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from thermal_toolkit.mipi_raw import decode_file, decode_frame, SIZES


def sample():
    # Distinct row markers and high/low bytes expose row shifts and byte swaps.
    return b"".join(y.to_bytes(2, "little") + b"\x34\x12" * 638 + (65535-y).to_bytes(2, "little")
                    for y in range(480))


class MipiRawTests(unittest.TestCase):
    def test_every_pixel_and_row_boundary(self):
        self.assertEqual(SIZES, {"y": 614400, "nv12": 921600, "rgb888": 1843200})
        data = sample()
        self.assertEqual(decode_frame(data), data)
        self.assertEqual(decode_frame(data + b"\x80" * 307200), data)
        for slot in range(3):
            rgb = bytearray(b"\x80" * (3 * len(data)))
            rgb[slot::3] = data
            self.assertEqual(decode_frame(bytes(rgb)), data)
            self.assertEqual(decode_frame(bytes(rgb), slot), data)

    def test_rgb888_grayscale_all_byte_values(self):
        # 0x1234 occupies two RGB pixels. Include 0x00 and 0xff in both byte positions.
        words = [0x1234, *(v << 8 | (255 - v) for v in range(256))]
        row = (words * 3)[:640]
        rgb = b"".join(bytes([v & 255]) * 3 + bytes([v >> 8]) * 3 for v in row) * 480
        self.assertEqual(rgb[:6], bytes.fromhex("34 34 34 12 12 12"))
        expected = b"".join(v.to_bytes(2, "little") for v in row) * 480
        self.assertEqual(decode_frame(rgb), expected)
        for channel in range(3):
            self.assertEqual(decode_frame(rgb, channel), expected)
        with self.assertRaisesRegex(ValueError, "R=G=B"):
            decode_frame(rgb[:-1] + bytes([rgb[-1] ^ 1]))

    def test_rgb_detection_and_explicit_position(self):
        self.assertEqual(decode_frame(b"\x80" * 1843200), b"\x80" * 614400)
        rgb = b"\x00\x34\xff\x00\x12\xff" * 307200
        with self.assertRaisesRegex(ValueError, "channel"):
            decode_frame(rgb)
        self.assertEqual(decode_frame(rgb, 1), b"\x34\x12" * 307200)
        for invalid in (-1, 3):
            with self.assertRaises(ValueError):
                decode_frame(rgb, invalid)
        with self.assertRaises(ValueError):
            decode_frame(sample(), 0)

    def test_low_byte_first_in_all_formats(self):
        # Two RAW16 words, 0x1234 and 0xABCD, occupy four successive positions.
        y = bytes.fromhex("34 12 CD AB") * (320 * 480)
        rgb = bytes.fromhex("34 34 34 12 12 12 CD CD CD AB AB AB") * (320 * 480)
        for frame in (y, y + b"\x80" * 307200, rgb):
            decoded = decode_frame(frame)
            self.assertEqual(decoded, y)
            self.assertEqual(int.from_bytes(decoded[:2], "little"), 0x1234)
            self.assertEqual(int.from_bytes(decoded[2:4], "little"), 0xABCD)

    def test_reject_wrong_sizes_before_writing(self):
        data = sample()
        for bad in (b"", data[:-1], data + bytes(2560)):
            with self.assertRaises(ValueError):
                decode_frame(bad)
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "input.bin", Path(tmp) / "out"
            path.write_bytes(data + data[:-1])
            with self.assertRaises(ValueError):
                decode_file(path, out, "y")
            self.assertFalse(out.exists())

    def test_keeps_each_scan_in_order_without_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "input.bin", Path(tmp) / "out"
            path.write_bytes(sample() * 2 + b"\xcd\xab" * 307200)
            self.assertEqual(decode_file(path, out, "y"), 3)
            names = sorted(out.iterdir())
            self.assertEqual([p.name for p in names], [f"{i:06d}_raw16_640x480.raw" for i in range(3)])
            self.assertEqual(names[0].read_bytes(), sample())
            self.assertEqual(names[0].read_bytes(), names[1].read_bytes())
            self.assertEqual(names[2].read_bytes(), b"\xcd\xab" * 307200)
            names[0].write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                decode_file(path, out, "y")
            self.assertEqual(names[0].read_bytes(), b"existing")

    def test_cleanup_after_failed_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "input.bin", Path(tmp) / "out"
            path.write_bytes(sample())
            original_open = Path.open

            def fail_write(target, mode):
                handle = original_open(target, mode)
                if mode == "xb":
                    handle.write = Mock(side_effect=OSError("disk full"))
                return handle

            with patch.object(Path, "open", fail_write):
                with self.assertRaisesRegex(OSError, "disk full"):
                    decode_file(path, out, "y")
            self.assertEqual(list(out.iterdir()), [])
            self.assertEqual(decode_file(path, out, "y"), 1)
