"""Generate the app icons (no extra libraries needed): a green rounded
square with a white coin. Run: python scripts/make_icons.py"""

import struct
import zlib
from pathlib import Path

GREEN = (21, 122, 99)
WHITE = (255, 255, 255)
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"


def pixel(x, y, size):
    c = size / 2
    d2 = (x + 0.5 - c) ** 2 + (y + 0.5 - c) ** 2
    ring_out, ring_in = size * 0.30, size * 0.24
    if ring_in ** 2 <= d2 <= ring_out ** 2:
        return WHITE
    # Vertical bar in the middle of the coin.
    if abs(x + 0.5 - c) < size * 0.035 and abs(y + 0.5 - c) < size * 0.15:
        return WHITE
    return GREEN


def png(size):
    rows = b"".join(
        b"\x00" + b"".join(bytes(pixel(x, y, size)) for x in range(size))
        for y in range(size))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in [("icon-192.png", 192), ("icon-512.png", 512),
                       ("apple-touch-icon.png", 180)]:
        (OUT / name).write_bytes(png(size))
        print("wrote", OUT / name)
