#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Builds and checks the artwork of apps/citizen.

  citizen_art.py atlas FONT.ttf        write apps/citizen/jersey10.bin
  citizen_art.py check NAME [...]      can the name card show these names?
  citizen_art.py preview NAME DIR [TOPIC]
                                       draw the card and the break as PNG files

atlas needs fontTools and exactly this font, Jersey 10 version 1.001:

  FONT_URL below, SHA-256 FONT_SHA256

With the nixpkgs pinned by flake.lock, from the repository root:

  nix shell --impure --expr 'with (builtins.getFlake
    (toString ./.)).inputs.nixpkgs.legacyPackages.${builtins.currentSystem};
    python3.withPackages (p: [ p.fonttools ])' \\
    -c python3 tools/citizen_art.py atlas Jersey10-Regular.ttf

check and preview need only Python. preview reads the 5 x 7 font from
experiment/board-services/src/clockface.c.

The font is drawn on a grid of 75 units, so one bit per grid cell keeps its
letters exactly. The atlas, all numbers little-endian:

  "J10A", u16 count
  count entries by code point: u16 code point, u16 offset, u8 advance, u8 n
  at each offset n rectangles: u8 x + 16, u8 y, u8 width, u8 height

y counts down from row 0, 15 rows above the baseline. A rectangle is a
horizontal run and the number of rows that repeat it. Kerning is left out.
"""
import hashlib
import os
import re
import struct
import sys
import types
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "apps", "citizen")
ATLAS = os.path.join(APP, "jersey10.bin")
CLOCKFACE = os.path.join(ROOT, "experiment", "board-services", "src", "clockface.c")
FONT_URL = ("https://raw.githubusercontent.com/googlefonts/soft-type-jersey/"
            "d8446c4c9c2ba14cf408c295be35213c006e19ff/fonts/ttf/Jersey10-Regular.ttf")
FONT_SHA256 = "db9cbd091617048a145d249daa2b815fe7083be6ab66ac26626e21a4e01c3e82"
CELL = 75
ASCENT, DESCENT = 15, 5


def inside(contours, px, py):
    """Nonzero winding test of a point against polygons."""
    winding = 0
    for points in contours:
        for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
            if (y0 <= py) != (y1 <= py) and x0 + (py - y0) * (x1 - x0) / (y1 - y0) > px:
                winding += 1 if y1 > y0 else -1
    return winding != 0


def rectangles(contours):
    out, live = [], {}
    if not contours:
        return out
    xs = [x for points in contours for x, _ in points]
    left, right = min(xs) // CELL, -(-max(xs) // CELL)
    for y in range(ASCENT + DESCENT):
        py = (ASCENT - y - 0.5) * CELL
        runs, start = [], None
        for x in range(left, right + 1):
            on = inside(contours, (x + 0.5) * CELL, py)
            if on and start is None:
                start = x
            elif not on and start is not None:
                runs.append((start, x - start))
                start = None
        grown = {}
        for run in runs:
            if run in live:
                grown[run] = live[run]
                grown[run][3] += 1
            else:
                grown[run] = [run[0], y, run[1], 1]
                out.append(grown[run])
        live = grown
    return out


def build(path):
    with open(path, "rb") as f:
        if hashlib.sha256(f.read()).hexdigest() != FONT_SHA256:
            raise SystemExit("%s is not the pinned font, see FONT_URL" % path)
    from fontTools.ttLib import TTFont
    font = TTFont(path)
    glyf, hmtx = font["glyf"], font["hmtx"]
    entries = []
    for cp, name in sorted(font.getBestCmap().items()):
        points, ends, flags = glyf[name].getCoordinates(glyf)
        contours, start = [], 0
        for end in ends:
            contours.append([tuple(p) for p in points[start:end + 1]])
            start = end + 1
        assert all(f & 1 for f in flags), "curve in %s" % name
        rects = rectangles(contours)
        # Combining marks and thin spaces need shaping the card does not do.
        if 0x300 <= cp < 0x370 or (not rects and cp not in (0x20, 0xA0)):
            continue
        entries.append((cp, round(hmtx[name][0] / CELL), rects))
    offset = 6 + 6 * len(entries)
    index, data = b"", b""
    for cp, advance, rects in entries:
        index += struct.pack("<HHBB", cp, offset + len(data), advance, len(rects))
        for x, y, w, h in rects:
            data += struct.pack("BBBB", x + 16, y, w, h)
    return b"J10A" + struct.pack("<H", len(entries)) + index + data


def load_cart():
    """apps/citizen/cart.py with a _zeniba that reads the package folder."""
    def read(name):
        with open(os.path.join(APP, name), "rb") as f:
            return f.read()
    zeniba = types.ModuleType("_zeniba")
    zeniba.read = read
    sys.modules["_zeniba"] = zeniba
    cart = types.ModuleType("cart")
    exec(compile(read("cart.py"), os.path.join(APP, "cart.py"), "exec"), cart.__dict__)
    return cart


def small_font():
    with open(CLOCKFACE) as f:
        source = f.read()
    found = re.findall(r"\{'(\\?.)', \{([^}]*)\}\}", source)
    return {ch[-1]: [int(v, 16) for v in rows.split(",")] for ch, rows in found}


class Board:
    """_zeniba_board's fill() and text() on a 160 x 120 list of RGB565."""
    WIDTH, HEIGHT = 160, 120

    def __init__(self):
        self.pixels = [0xF81F] * (160 * 120)
        self.ops = []
        self.font = small_font()

    def _rect(self, x, y, w, h, color):
        for row in range(max(y, 0), min(y + h, 120)):
            for col in range(max(x, 0), min(x + w, 160)):
                self.pixels[row * 160 + col] = color

    def fill(self, x, y, w, h, color):
        for v, lo, hi in ((x, -32768, 32767), (y, -32768, 32767), (w, 0, 32767), (h, 0, 32767),
                          (color, 0, 0xFFFF)):
            if not isinstance(v, int):
                raise TypeError("can't convert to int")
            if not lo <= v <= hi:
                raise ValueError("out of range")
        self.ops.append(("fill", x, y, w, h, color))
        self._rect(x, y, w, h, color)

    def text(self, x, y, s, scale, color):
        if not 1 <= scale <= 8:
            raise ValueError("out of range")
        self.ops.append(("text", x, y, s, scale, color))
        for n, byte in enumerate(s.encode()):
            rows = self.font.get(chr(byte), [0x1F] * 7)
            for r, bits in enumerate(rows):
                for c in range(5):
                    if bits & 0x10 >> c:
                        self._rect(x + (n * 6 + c) * scale, y + r * scale, scale, scale, color)
        return max(0, len(s.encode()) * 6 - 1) * scale


def png(path, board, zoom=2):
    raw = b""
    for y in range(120):
        row = b""
        for v in board.pixels[y * 160:(y + 1) * 160]:
            r, g, b = v >> 11, v >> 5 & 63, v & 31
            row += bytes((r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2)) * zoom
        raw += (b"\0" + row) * zoom

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 160 * zoom, 120 * zoom, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main(args):
    if len(args) == 2 and args[0] == "atlas":
        data = build(args[1])
        with open(ATLAS, "wb") as f:
            f.write(data)
        print("%d glyphs, %d bytes" % (struct.unpack_from("<H", data, 4)[0], len(data)))
        return 0
    if len(args) >= 2 and args[0] == "check":
        cart = load_cart()
        bad = 0
        for name in args[1:]:
            found = cart._layout(name)
            bad += isinstance(found, str)
            print("%s: %s" % (name, found if isinstance(found, str) else "fits, %d x %d pixels" % found[1:]))
        return 1 if bad else 0
    if len(args) in (3, 4) and args[0] == "preview":
        cart = load_cart()
        os.makedirs(args[2], exist_ok=True)
        topic = args[3] if len(args) == 4 else None
        for label, frame in (("card", 0), ("bob", 5), ("blink", cart.BLINK), ("break", None)):
            board = Board()
            if frame is None:
                cart.quiet(board, args[1])
            else:
                cart.card(board, args[1], topic, frame)
            png(os.path.join(args[2], label + ".png"), board)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
