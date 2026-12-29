"""Makes PGS (Blu-ray picture) subtitles for the tests: ffmpeg copies them but can't write them.

``python3 tests/pgs.py <kind> <file.sup>``. Every picture is a plain red box, at a set place."""

import struct
import sys

RED = (63, 240, 102)  # Y, Cr, Cb (BT.709, limited range)
START, NORMAL = 0x80, 0x00


def segment(kind: int, seconds: float, body: bytes) -> bytes:
    pts = round(seconds * 90000)
    return b"PG" + struct.pack(">IIBH", pts, 0, kind, len(body)) + body


def rle(width: int, height: int, colour: int = 1, noise: bool = False) -> bytes:
    """A box of one colour. ``noise``: a pixel at a time instead of runs, for an object of many segments."""
    line = b""
    if noise:
        line = bytes([colour]) * width
    else:
        left = width
        while left:
            n = min(left, 0x3FFF)
            line += bytes([0, 0xC0 | n >> 8, n & 0xFF, colour])
            left -= n
    return (line + b"\0\0") * height


def show(t, canvas, at, size, state=START, alpha=255, palette_only=False, noise=False, crop=None, version=0):
    """One display set that shows a box."""
    (w, h), (x, y), (bw, bh) = canvas, at, size
    obj = struct.pack(">HBBHH", 0, 0, 0x80 if crop else 0, x, y) + (
        struct.pack(">HHHH", *crop) if crop else b""
    )
    out = segment(
        0x16, t, struct.pack(">HHBHBBBB", w, h, 0x10, 0, state, 0x80 if palette_only else 0, 0, 1) + obj
    )
    out += segment(0x17, t, struct.pack(">BBHHHH", 1, 0, x, y, bw, bh))
    out += segment(0x14, t, bytes([0, version, 1, *RED, alpha]))
    if not palette_only:
        data = rle(bw, bh, noise=noise)
        parts = [data[i : i + 60000] for i in range(0, len(data), 60000)]
        for i, part in enumerate(parts):
            flag = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0)
            head = struct.pack(">HBB", 0, version, flag)
            if i == 0:
                head += (len(data) + 4).to_bytes(3, "big") + struct.pack(">HH", bw, bh)
            out += segment(0x15, t, head + part)
    return out + segment(0x80, t, b"")


def clear(t, canvas):
    return (
        segment(0x16, t, struct.pack(">HHBHBBBB", *canvas, 0x10, 0, START, 0, 0, 0))
        + segment(0x17, t, struct.pack(">BBHHHH", 1, 0, 0, 0, 8, 8))
        + segment(0x80, t, b"")
    )


HD, FULL_HD = (1280, 720), (1920, 1080)
KINDS = {
    # 1 to 18 s, at 100,60, 400 wide
    "plain": lambda: show(1, HD, (100, 60), (400, 60)) + clear(18, HD),
    # the same place on a bigger canvas than the video's picture, in many segments
    "big": lambda: show(1, FULL_HD, (150, 90), (600, 180), noise=True) + clear(18, FULL_HD),
    # fades in: drawn once, invisible, then only its palette changes
    "fade": lambda: (
        show(1, HD, (100, 60), (400, 60), alpha=0)
        + show(1.5, HD, (100, 60), (400, 60), NORMAL, 128, True, version=1)
        + show(2, HD, (100, 60), (400, 60), NORMAL, 255, True, version=2)
        + clear(18, HD)
    ),
    # the right half of a box is cut off
    "crop": lambda: show(1, HD, (100, 60), (800, 60), crop=(0, 0, 400, 60)) + clear(18, HD),
}

if __name__ == "__main__":
    with open(sys.argv[2], "wb") as f:
        f.write(KINDS[sys.argv[1]]())
