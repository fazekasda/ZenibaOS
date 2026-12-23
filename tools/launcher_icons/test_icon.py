#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Host tests of tools/launcher_icons/icon.py and the generated icons (task
GH01). Run as: python3 -I tools/launcher_icons/test_icon.py"""
import importlib.util
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


icon = load("icon", os.path.join(HERE, "icon.py"))
zi = icon.load_module()
ART = icon.load_art()


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(rows, depth=8, ctype=6, size=(24, 24), plte=None, trns=None, filt=0, interlace=0):
    """A PNG of the unfiltered scanline bytes in rows, encoded with filter filt."""
    bpp = max(1, {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype] * depth // 8)
    prev = bytes(len(rows[0]))
    raw = b""
    for line in rows:
        out = bytearray()
        for i, v in enumerate(line):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            p = a + b - c
            pred = (0, a, b, (a + b) // 2,
                    a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c)
                    else c)[filt]
            out.append((v - pred) & 255)
        raw += bytes([filt]) + out
        prev = line
    data = icon.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", size[0], size[1], depth, ctype, 0, 0, interlace))
    if plte:
        data += chunk(b"PLTE", plte)
    if trns:
        data += chunk(b"tRNS", trns)
    return data + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def rgba_rows(name):
    out = []
    for r in ART[name]:
        line = bytearray()
        for c in r:
            rgb = icon.COLOURS[icon.KEYS[c]] if c != "." else (9, 9, 9)
            line += bytes(rgb) + bytes([0 if c == "." else 255])
        out.append(bytes(line))
    return out


class Convert(unittest.TestCase):
    def test_round_trip_every_filter(self):
        for name in ART:
            want = zi.HEADER + icon.art_pixels(ART[name])
            for filt in range(5):
                self.assertEqual(icon.convert(png(rgba_rows(name), filt=filt), zi), want, (name, filt))

    def test_deterministic(self):
        data = png(rgba_rows("clock"))
        self.assertEqual(icon.convert(data, zi), icon.convert(data, zi))

    def test_other_png_types(self):
        want = zi.HEADER + icon.art_pixels(ART["recovery"])
        pal = [(9, 9, 9)] + list(icon.COLOURS[1:])
        indices = [[icon.KEYS[c] for c in r] for r in ART["recovery"]]
        plte = b"".join(bytes(c) for c in pal)
        self.assertEqual(icon.convert(png([bytes(r) for r in indices], ctype=3, plte=plte, trns=b"\0"), zi), want)
        packed = [bytes(r[i] << 4 | r[i + 1] for i in range(0, 24, 2)) for r in indices]
        self.assertEqual(icon.convert(png(packed, depth=4, ctype=3, plte=plte, trns=b"\0"), zi), want)
        grey = icon.convert(png([bytes([255] * 24)] * 24, ctype=0), zi)
        self.assertEqual(grey[8:], b"\x66" * 288)  # white
        self.assertEqual(icon.convert(png([bytes([1, 2, 3] * 24)] * 24, ctype=2, trns=struct.pack(">HHH", 1, 2, 3)),
                                      zi)[8:], bytes(288))
        self.assertEqual(icon.convert(png([bytes([0, 127] * 24)] * 24, ctype=4), zi)[8:], bytes(288))

    def test_rejected(self):
        rows = rgba_rows("clock")
        good = png(rows)
        for bad in (b"", b"GIF89a", good[:-20], good[:40] + b"x" + good[41:],
                    png(rows, size=(23, 24)), png(rows, size=(48, 48)), png(rows, interlace=1),
                    png([r[:-4] for r in rows]), png([bytes(48)] * 24, depth=16, ctype=0),
                    png([bytes(24)] * 24, ctype=3, plte=b""), icon.PNG_SIGNATURE + bytes(icon.PNG_MAX)):
            with self.assertRaises((icon.IconError, zlib.error)):
                icon.convert(bad, zi)

    def test_command(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, "a.png"), os.path.join(d, "icon.bin")
            with open(src, "wb") as f:
                f.write(png(rgba_rows("ctf")))
            run = [sys.executable, "-I", os.path.join(HERE, "icon.py")]
            self.assertEqual(subprocess.run(run + ["convert", src, out]).returncode, 0)
            with open(out, "rb") as f:
                self.assertEqual(len(f.read()), zi.FILE_BYTES)
            with open(src, "wb") as f:
                f.write(b"nonsense")
            self.assertEqual(subprocess.run(run + ["convert", src, out], capture_output=True).returncode, 1)


class Repository(unittest.TestCase):
    def test_up_to_date(self):
        icon.build(check=True)

    def test_palette_is_the_converter_colours(self):
        for i in range(1, 16):
            r, g, b = icon.COLOURS[i]
            self.assertEqual(zi.PALETTE[i], (r >> 3) << 11 | (g >> 2) << 5 | b >> 3, i)

    def test_entries(self):
        self.assertEqual(sorted(icon.APPS), ["citizen", "clock", "ctf", "minutely"])
        self.assertEqual(len(zi.SYSTEM) + len(icon.APPS), 11)
        self.assertEqual(sorted(icon.FROZEN), sorted(list(zi.SYSTEM.values()) + list(zi.KINDS) + ["warning"]))
        self.assertEqual(sorted(zi._ART), sorted(icon.FROZEN))
        for name, data in zi._ART.items():
            self.assertEqual(data, icon.art_pixels(ART[name]), name)

    def test_art_is_distinct_and_in_bounds(self):
        seen = {}
        for name, rows in ART.items():
            self.assertEqual((len(rows), set(map(len, rows))), (24, {24}), name)
            self.assertGreater(sum(c != "." for r in rows for c in r), 30, name)
            seen.setdefault("".join(rows), []).append(name)
        self.assertEqual(len(seen), len(ART))

    def test_system_orders_are_the_registered_rows(self):
        rows = {}
        for rel in ("launcher/zeniba_shell.py", "procman/zeniba_procman.py", "setup/zeniba_prefs.py",
                    "setup/zeniba_files.py", "refapps/zeniba_power.py"):
            with open(os.path.join(ROOT, "experiment", rel)) as f:
                rows.update((int(v), k) for k, v in re.findall(r"^(ROW_[A-Z]+) = (\d+)$", f.read(), re.M))
        self.assertEqual(sorted(rows), sorted(zi.SYSTEM), rows)

    def test_names_of_packages(self):
        import json

        labels = {}
        for app in icon.APPS:
            try:
                with open(os.path.join(ROOT, "apps", app, "app.json")) as f:
                    labels[app] = json.load(f)["name"]
            except FileNotFoundError:
                labels[app] = app
        self.assertEqual(labels, {"citizen": "Model Citizens", "clock": "clock", "ctf": "CTF Controls",
                                  "minutely": "Minutely"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
