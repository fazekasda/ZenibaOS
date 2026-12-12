#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Writes the screens replay.c rendered as PNG files and a contact sheet.

  sheet.py <directory with .ppm files> <output directory> <name> [<name> ...]

Every .ppm becomes a 320 x 240 PNG, the panel's own pixels. The names pick
the screens on contact-sheet.png, left to right, COLUMNS in a row.
"""
import os
import struct
import sys
import zlib

W, H = 320, 240
COLUMNS = 4
GAP = 12
BACKDROP = b"\x60\x60\x60"


def png(path, width, height, rows):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows), 9)) + chunk(b"IEND", b""))


def read(path):
    with open(path, "rb") as f:
        data = f.read()
    head = b"P6 %d %d 255\n" % (W, H)
    if not data.startswith(head) or len(data) != len(head) + W * H * 3:
        raise SystemExit("%s: not a %dx%d panel image" % (path, W, H))
    data = data[len(head):]
    return [data[i:i + W * 3] for i in range(0, len(data), W * 3)]


def main():
    src, out, names = sys.argv[1], sys.argv[2], sys.argv[3:]
    screens = {f[:-4]: read(os.path.join(src, f)) for f in sorted(os.listdir(src)) if f.endswith(".ppm")}
    for name, rows in screens.items():
        png(os.path.join(out, name + ".png"), W, H, rows)
    width = COLUMNS * (W + GAP) + GAP
    blank = BACKDROP * width
    sheet = [blank] * GAP
    for i in range(0, len(names), COLUMNS):
        line = [screens[n] for n in names[i:i + COLUMNS]]
        for y in range(H):
            row = b"".join(BACKDROP * GAP + s[y] for s in line)
            sheet.append(row + BACKDROP * (width - len(row) // 3))
        sheet += [blank] * GAP
    png(os.path.join(out, "contact-sheet.png"), width, len(sheet), sheet)
    print("%d screens, %d on the contact sheet" % (len(screens), len(names)))


main()
