#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Launcher icons on the host (task GH01). Only the standard library, run
with the python3 of the locked flake (nix develop).

  icon.py convert IN.png OUT.bin   a 24 x 24 PNG to a package's assets/icon.bin
  icon.py build [--check]          regenerate the repository's icons from art.py
                                   (--check: fail if a committed file differs)

The output depends only on the pixels of the input. A pixel with alpha under
128 is transparent; every other one takes the nearest colour of the firmware
palette (COLOURS), the lowest index on a tie. docs/launcher-icons.md
describes the format.
"""
import argparse
import importlib.util
import os
import re
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MODULE = os.path.join(ROOT, "experiment", "launcher", "zeniba_icons.py")

# Indices 1 to 15 of zeniba_icons.PALETTE, as the colour asked for.
COLOURS = (None,
           (0xDF, 0xEE, 0xD5), (0x75, 0xB5, 0x4B), (0xFA, 0xB9, 0x3E), (0x03, 0x12, 0x02),
           (0x2E, 0x5E, 0x28), (0xFF, 0xFF, 0xFF), (0xFF, 0x75, 0x6B), (0x46, 0xF5, 0xEE),
           (0x4A, 0x7B, 0xD0), (0xA5, 0x6B, 0xD8), (0xF0, 0x80, 0x30), (0xFF, 0xE4, 0x5A),
           (0x8A, 0x9A, 0x84), (0x4A, 0x5A, 0x46), (0x00, 0x00, 0x00))
# The characters of art.py, by index.
KEYS = {".": 0, "c": 1, "g": 2, "a": 3, "k": 4, "d": 5, "w": 6, "r": 7, "y": 12}
# The packages of apps/ that ship an icon, and the drawing each one takes.
APPS = {"citizen": "citizen", "clock": "clock", "ctf": "ctf", "minutely": "minutely"}
FROZEN = ("processes", "settings", "files", "screen_off", "sleep", "usb", "recovery",
          "foreground", "worker", "combined", "warning")
PNG_MAX = 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class IconError(Exception):
    pass


def load_module(path=MODULE):
    spec = importlib.util.spec_from_file_location("zeniba_icons", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_art():
    spec = importlib.util.spec_from_file_location("launcher_art", os.path.join(HERE, "art.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.ART


def pack(indices):
    """576 palette indices, row by row, as 288 bytes: the left pixel of a
    pair in the high nibble."""
    if len(indices) != 576 or any(not 0 <= i <= 15 for i in indices):
        raise IconError("an icon is 576 pixels with indices 0 to 15")
    return bytes(indices[i] << 4 | indices[i + 1] for i in range(0, 576, 2))


def art_pixels(rows):
    if len(rows) != 24 or any(len(r) != 24 for r in rows):
        raise IconError("art must be 24 rows of 24 characters")
    try:
        return pack([KEYS[c] for r in rows for c in r])
    except KeyError as e:
        raise IconError("unknown art character %s" % e)


def icon_file(pixels, zi):
    return zi.HEADER + pixels


# ---- PNG ----

def _chunks(data):
    if data[:8] != PNG_SIGNATURE:
        raise IconError("not a PNG file")
    pos = 8
    while pos + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if pos + 12 + length > len(data) or struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0] \
                != zlib.crc32(kind + body):
            raise IconError("damaged PNG chunk %r" % kind)
        yield kind, body
        if kind == b"IEND":
            return
        pos += 12 + length
    raise IconError("PNG ends early")


def read_png(data):
    """The 576 (r, g, b, a) pixels of a 24 x 24 non-interlaced PNG: 8-bit
    grey, grey+alpha, RGB or RGBA, or a palette or grey image of 1, 2, 4 or 8
    bits."""
    if len(data) > PNG_MAX:
        raise IconError("PNG larger than %d bytes" % PNG_MAX)
    head = None
    plte, trns, idat = b"", b"", b""
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            plte = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat += body
    if head is None:
        raise IconError("PNG without IHDR")
    w, h, depth, ctype, comp, filt, interlace = head
    if (w, h) != (24, 24):
        raise IconError("icon must be 24 x 24, not %d x %d" % (w, h))
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None or comp or filt or interlace or \
            not (depth == 8 or (ctype in (0, 3) and depth in (1, 2, 4))):
        raise IconError("unsupported PNG type (colour type %d, %d bits, interlace %d)" % (ctype, depth, interlace))
    stride = (w * channels * depth + 7) // 8
    d = zlib.decompressobj()
    raw = d.decompress(idat, (stride + 1) * h + 1)
    if len(raw) != (stride + 1) * h:
        raise IconError("PNG pixel data has the wrong length")
    bpp = max(1, channels * depth // 8)
    rows, prev = [], bytearray(stride)
    for y in range(h):
        line = raw[y * (stride + 1):(y + 1) * (stride + 1)]
        f, cur = line[0], bytearray(line[1:])
        if f > 4:
            raise IconError("unknown PNG filter %d" % f)
        for i in range(stride):
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                cur[i] = (cur[i] + a) & 255
            elif f == 2:
                cur[i] = (cur[i] + b) & 255
            elif f == 3:
                cur[i] = (cur[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(cur)
        prev = cur
    out = []
    for cur in rows:
        if depth == 8:
            vals = list(cur)
        else:
            vals = [(cur[i * depth // 8] >> (8 - depth - i * depth % 8)) & ((1 << depth) - 1) for i in range(w)]
        for x in range(w):
            v = vals[x * channels:x * channels + channels]
            if ctype == 3:
                n = v[0]
                if 3 * n + 3 > len(plte):
                    raise IconError("PNG palette index out of range")
                out.append((plte[3 * n], plte[3 * n + 1], plte[3 * n + 2], trns[n] if n < len(trns) else 255))
            elif ctype == 0:
                key = struct.unpack(">H", trns[:2])[0] if len(trns) >= 2 else None
                g = v[0] * 255 // ((1 << depth) - 1)
                out.append((g, g, g, 0 if v[0] == key else 255))
            elif ctype == 4:
                out.append((v[0], v[0], v[0], v[1]))
            elif ctype == 2:
                key = struct.unpack(">HHH", trns[:6]) if len(trns) >= 6 else None
                out.append((v[0], v[1], v[2], 0 if tuple(v) == key else 255))
            else:
                out.append(tuple(v))
    return out


def nearest(rgb):
    return min(range(1, 16), key=lambda i: (sum((x - y) ** 2 for x, y in zip(rgb, COLOURS[i])), i))


def convert(data, zi):
    """The icon file for the bytes of a PNG."""
    return icon_file(pack([0 if a < 128 else nearest((r, g, b)) for r, g, b, a in read_png(data)]), zi)


# ---- the repository's icons ----

def frozen_block(art):
    lines = ["_ART = {"]
    for name in FROZEN:
        hexed = "".join("\\x%02x" % b for b in art_pixels(art[name]))
        lines.append('    "%s": (' % name)
        lines += ['        b"%s"' % hexed[i:i + 96] for i in range(0, len(hexed), 96)]
        lines.append("    ),")
    lines.append("}")
    return "\n".join(lines) + "\n"


def outputs(zi):
    """{path relative to the repository: bytes} of everything generated."""
    art = load_art()
    if sorted(art) != sorted(tuple(APPS.values()) + FROZEN):
        raise IconError("art.py and icon.py list different icons")
    with open(MODULE) as f:
        source = f.read()
    new, n = re.subn(r"^_ART = \{\n.*?^\}\n(?=# fmt: on$)", lambda m: frozen_block(art), source,
                     flags=re.M | re.S)
    if n != 1:
        raise IconError("_ART block not found in zeniba_icons.py")
    out = {os.path.relpath(MODULE, ROOT): new.encode()}
    for app, name in APPS.items():
        out["apps/%s/assets/icon.bin" % app] = icon_file(art_pixels(art[name]), zi)
    return out


def build(check):
    stale = []
    for rel, data in sorted(outputs(load_module()).items()):
        path = os.path.join(ROOT, rel)
        try:
            with open(path, "rb") as f:
                old = f.read()
        except FileNotFoundError:
            old = None
        if old == data:
            continue
        stale.append(rel)
        if not check:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
    if check and stale:
        raise IconError("out of date, run icon.py build: " + ", ".join(stale))
    print("icons: %s" % (", ".join(stale) if stale else "up to date"))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert")
    c.add_argument("png")
    c.add_argument("out")
    b = sub.add_parser("build")
    b.add_argument("--check", action="store_true")
    a = p.parse_args(argv)
    try:
        if a.cmd == "build":
            build(a.check)
            return 0
        with open(a.png, "rb") as f:
            data = f.read(PNG_MAX + 1)
        out = convert(data, load_module())
        with open(a.out, "wb") as f:
            f.write(out)
        return 0
    except (IconError, OSError, zlib.error) as e:
        print("icon.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
