"""Decode NT533 MIPI RAW16 frames (low byte first, no headers or line padding)."""
import argparse
from pathlib import Path


WIDTH, HEIGHT = 640, 480
Y_SIZE = WIDTH * HEIGHT * 2
SIZES = {"y": Y_SIZE, "nv12": Y_SIZE * 3 // 2, "rgb888": Y_SIZE * 3}


def _rgb_bytes(data: bytes) -> bytes:
    """Each grayscale RGB888 pixel carries one byte, alternating low then high."""
    r, g, b = data[0::3], data[1::3], data[2::3]
    if r == g == b:
        return r

    # A bypass panel can put the data in one component and keep two at 0x80.
    active = [plane for plane in (r, g, b) if plane.count(128) != Y_SIZE]
    if len(active) == 1:
        return active[0]
    raise ValueError("Expected grayscale RGB888 RAW (R=G=B). Check the panel and receiver "
                     "or specify --channel 0, 1 or 2 for a known layout.")


def decode_frame(data: bytes, channel: int | None = None) -> bytes:
    """Extract little-endian RAW16. The incoming byte order matches the .raw file."""
    if channel is not None and (len(data) != SIZES["rgb888"] or channel not in (0, 1, 2)):
        raise ValueError("Channel must be 0, 1 or 2 and is only valid for RGB888.")
    if len(data) == SIZES["rgb888"]:
        return _rgb_bytes(data) if channel is None else data[channel::3]
    if len(data) == SIZES["nv12"]:
        return data[:Y_SIZE]
    if len(data) == Y_SIZE:
        return data
    raise ValueError("Expected a packed 1280x480 Y, NV12 or RGB888 frame.")


def decode_file(path: Path, output: Path, layout: str, channel: int | None = None) -> int:
    """Keep every received frame, including repeated scans. Never overwrite existing captures."""
    size = SIZES[layout]
    length = path.stat().st_size
    if not length or length % size:
        raise ValueError(f"Expected a non-empty dump of complete {size}-byte {layout} frames.")
    output.mkdir(parents=True, exist_ok=True)
    written = 0
    with path.open("rb") as stream:
        while data := stream.read(size):
            if len(data) != size:
                raise ValueError(f"Truncated {layout} frame at byte {stream.tell()-len(data)}.")
            raw = decode_frame(data, channel)
            target = output / f"{written:06d}_raw16_{WIDTH}x{HEIGHT}.raw"
            pixels = target.open("xb")
            try:
                with pixels:
                    pixels.write(raw)
            except OSError:
                target.unlink(missing_ok=True)
                raise
            written += 1
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--format", choices=SIZES, required=True)
    parser.add_argument("--channel", type=int, choices=(0, 1, 2),
                        help="Read one RGB888 component explicitly (default checks grayscale or neutral components)")
    args = parser.parse_args()
    try:
        count = decode_file(args.input, args.output, args.format, args.channel)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Decoded {count} frames in {args.output}")


if __name__ == "__main__":
    main()
