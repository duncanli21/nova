#!/usr/bin/env python3
"""Draws the Nova tray/app icon: the page's blob colour (--brand-pink, #f59eb9) as a soft disc.

Pure stdlib (zlib + struct) so it runs anywhere; the PNGs it writes are committed, so a build never runs this.
Usage: python3 make_icons.py
"""
import math
import struct
import zlib
from pathlib import Path

PINK = (0xF5, 0x9E, 0xB9)
HERE = Path(__file__).resolve().parent


def chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def blob(size: int) -> bytes:
    """RGBA rows: a filled blob, alpha antialiased, radius breathing a little with the angle."""
    cx = cy = size / 2 - 0.5
    r0 = size * 0.44
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            dx, dy = x - cx, y - cy
            d = math.hypot(dx, dy)
            angle = math.atan2(dy, dx)
            r = r0 * (1 + 0.035 * math.sin(3 * angle + 0.7) + 0.02 * math.sin(5 * angle))
            alpha = max(0.0, min(1.0, r - d + 0.5))  # one-pixel soft edge
            row += bytes((PINK[0], PINK[1], PINK[2], round(255 * alpha)))
        rows.append(bytes(row))
    raw = b"".join(b"\x00" + row for row in rows)
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


for name, size in (("tray.png", 64), ("32x32.png", 32), ("128x128.png", 128), ("icon.png", 256)):
    path = HERE / name
    path.write_bytes(blob(size))
    print(f"{path} {path.stat().st_size} bytes")
