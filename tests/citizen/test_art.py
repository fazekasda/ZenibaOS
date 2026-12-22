#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Host tests of the citizen app's artwork, apps/citizen/cart.py.

  python3 tests/citizen/test_art.py

Set MICROPYTHON to a unix port of MicroPython to compare every drawing call
there with CPython's. Set JERSEY10_TTF to the pinned font, with fontTools
installed, to rebuild the atlas and compare it.
"""
import importlib.util
import json
import os
import struct
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import citizen_art as art

NAMES = ("PIXEL", "Jürgen", "Dávid Fazekas", "Łukasz", "Ñș", "Zoë-Ångström", "ĥ", "W" * 12, "", "\u00a0", " \u00a0 ", "A\u00a0B")
TOPICS = (None, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "\u00a0", "ASK ME ABOUT ZENIBAOS", "FRAG MICH ÜBER GRÖSSE", "word " * 30)

# Runs in MicroPython: prints a checksum of the calls per name and topic.
PORT = """
import sys
class Z:
    @staticmethod
    def read(name):
        with open(%(app)r + "/" + name, "rb") as f:
            return f.read()
sys.modules["_zeniba"] = Z
sys.path.insert(0, %(app)r)
import cart
class B:
    def fill(self, *a):
        self.add("fill", a)
    def text(self, *a):
        self.add("text", a)
    def add(self, kind, a):
        for b in repr((kind,) + a).encode():
            self.sum = (self.sum * 31 + b) %% 1000003
for name in %(names)r:
    for topic in %(topics)r:
        b = B()
        b.sum = 0
        for frame in range(40):
            cart.card(b, name, topic, frame)
        cart.quiet(b, name)
        cart.sprite(b, -3, 118)
        print(b.sum, cart.fits(name))
"""


def ink(board, rows, color=None):
    """Bounds (x0, y0, x1, y1), inclusive, of what is not background."""
    at = [(i % 160, i // 160) for i, v in enumerate(board.pixels)
          if i // 160 in rows and (v == color if color is not None else v != 0x0080)]
    xs, ys = [x for x, _ in at], [y for _, y in at]
    return (min(xs), min(ys), max(xs), max(ys)) if at else None


class Art(unittest.TestCase):
    def setUp(self):
        self.cart = art.load_cart()

    def card(self, name="PIXEL", topic=None, frame=0):
        board = art.Board()
        self.cart.card(board, name, topic, frame)
        return board

    def quiet(self, name):
        board = art.Board()
        self.cart.quiet(board, name)
        return board

    def test_palette(self):
        for value, rgb in ((self.cart.BG, 0x031202), (self.cart.FG, 0xDFEED5), (self.cart.GREEN, 0x75B54B),
                           (self.cart.GOLD, 0xFAB93E)):
            r, g, b = rgb >> 16, rgb >> 8 & 255, rgb & 255
            self.assertEqual(value, (r & 0xF8) << 8 | (g & 0xFC) << 3 | b >> 3)

    def test_atlas_is_well_formed(self):
        with open(art.ATLAS, "rb") as f:
            data = f.read()
        self.assertEqual(data[:4], b"J10A")
        count, = struct.unpack_from("<H", data, 4)
        end, previous = 6 + 6 * count, 0
        for i in range(count):
            cp, offset, advance, n = struct.unpack_from("<HHBB", data, 6 + 6 * i)
            self.assertGreater(cp, previous)
            self.assertEqual(offset, end)
            self.assertGreater(advance, 0)
            for j in range(n):
                _, y, w, h = data[offset + 4 * j:offset + 4 * j + 4]
                self.assertTrue(w and h and y + h <= art.ASCENT + art.DESCENT)
            previous, end = cp, offset + 4 * n
        self.assertEqual(end, len(data))
        self.assertLess(len(data), 65536)

    @unittest.skipUnless(os.environ.get("JERSEY10_TTF"), "JERSEY10_TTF is not set")
    def test_atlas_matches_the_font(self):
        with open(art.ATLAS, "rb") as f:
            self.assertEqual(f.read(), art.build(os.environ["JERSEY10_TTF"]))

    def test_license_ships_with_the_font(self):
        with open(os.path.join(art.APP, "OFL.txt")) as f:
            text = f.read()
        self.assertIn("The Soft Type Project Authors", text)
        self.assertIn("SIL OPEN FONT LICENSE Version 1.1", text)

    def test_coverage(self):
        for ch in map(chr, range(0x21, 0x7F)):
            self.assertTrue(self.cart.fits(ch), ch)
        for ch in "ÄÖÜäöüßẞÀÁÂÃÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÝÞàáâãåæçèéêëìíîïðñòóôõøùúûýþÿ" \
                  "ĄąĆćČčĎďĐđĘęĚěĞğİıŁłŃńŇňŐőŒœŘřŚśŞşŠšŤťŮůŰűŹźŻżŽžȘșȚț":
            self.assertTrue(self.cart.fits(ch), ch)

    def test_letter_shape(self):
        # An L is a stem and a foot, at three pixels per font pixel.
        rows = [ink(self.quiet("L"), (y,)) for y in range(45, 75)]
        x0 = rows[0][0]
        self.assertTrue(all(r and r[0] == x0 for r in rows))
        self.assertGreater(rows[-1][2], rows[0][2])
        self.assertIsNone(ink(self.quiet("L"), (44, 75)))

    def test_accents_are_drawn(self):
        for plain, accented in ("oö", "aá", "cç", "nñ", "sș", "OŐ", "lł"):
            self.assertNotEqual(self.quiet(plain).pixels, self.quiet(accented).pixels, accented)

    def test_unsupported_names_are_refused(self):
        for name in ("", "   ", "\u00a0", " \u00a0 ", None, 7, ["A"], "ĥ", "Иван", "太郎", "Zoë", "A\nB", "\U0001F600", "W" * 12,
                     "A" * 5000):
            self.assertIs(self.cart.fits(name), False)
            for draw in (self.card, self.quiet):
                texts = [op[3] for op in draw(name).ops if op[0] == "text"]
                self.assertIn("CANNOT SHOW NAME", texts)
        self.assertIn("LETTER NOT IN FONT", [op[3] for op in self.quiet("PIXEĤ").ops if op[0] == "text"])
        self.assertIn("USE A SHORTER NAME", [op[3] for op in self.quiet("W" * 12).ops if op[0] == "text"])

    def test_name_is_centered_and_bounded(self):
        for name in ("I", "PIXEL", "Jürgen", "Ñș", "Ãg", "Christopher", "Dávid Fazekas", "jjj", "Ő", "_", "."):
            self.assertTrue(self.cart.fits(name), name)
            board = self.quiet(name)
            x0, y0, x1, y1 = ink(board, range(120))
            self.assertLessEqual(x1 - x0 + 1, 152, name)
            self.assertLessEqual(y1 - y0 + 1, 34, name)
            self.assertLessEqual(abs(x0 + x1 - 159), 1, name)
            self.assertLessEqual(abs(y0 + y1 - 119), 1, name)
            self.assertEqual({op[5] for op in board.ops}, {self.cart.BG, self.cart.FG})

    def test_name_shrinks_before_it_is_refused(self):
        heights = []
        for n in range(1, 40):
            if not self.cart.fits("H" * n):
                break
            box = ink(self.quiet("H" * n), range(120))
            heights.append(box[3] - box[1] + 1)
        self.assertEqual(sorted(set(heights), reverse=True), [30, 25, 20, 15])
        self.assertEqual(heights, sorted(heights, reverse=True))
        self.assertFalse(any(self.cart.fits("H" * n) for n in range(len(heights) + 1, 40)))

    def test_animation(self):
        frames = [self.card("Jürgen", "HELLO", f) for f in range(40)]
        still = [p for y in list(range(20)) + list(range(50, 120)) for p in frames[0].pixels[y * 160:y * 160 + 160]]
        tops = []
        for board in frames:
            self.assertEqual(still, [p for y in list(range(20)) + list(range(50, 120))
                                     for p in board.pixels[y * 160:y * 160 + 160]])
            self.assertIsNone(ink(board, range(20), self.cart.GREEN))
            x0, y0, x1, y1 = ink(board, range(120), self.cart.GREEN)
            self.assertEqual((x0 + x1, y1 - y0), (158, 25))
            self.assertTrue(20 <= y0 and y1 <= 49)
            tops.append(y0 - 22)
        self.assertEqual((tops[0], min(tops), max(tops)), (0, -2, 2))
        self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(tops, tops[1:] + tops[:1])))
        # The eyes are the only FG in the citizen's rows.
        closed = [f for f in range(40) if ink(frames[f], range(20, 50), self.cart.FG) is None]
        self.assertEqual(closed, [self.cart.BLINK])
        self.assertEqual(self.card("Jürgen", "HELLO", 40).pixels, frames[0].pixels)

    def test_card_covers_the_whole_canvas(self):
        self.assertEqual(self.card().ops[0], ("fill", 0, 0, 160, 120, self.cart.BG))
        self.assertEqual(self.quiet("PIXEL").ops[0], ("fill", 0, 0, 160, 120, self.cart.BG))

    def test_labels(self):
        with_topic = {op[3]: op for op in self.card(topic="HELLO").ops if op[0] == "text"}
        self.assertEqual(set(with_topic), {"40C3", "MODEL_CITIZENS", "HELLO", "A TOPIC", "B GAMES", "C HIDE"})
        for topic in (None, ""):
            texts = {op[3] for op in self.card(topic=topic).ops if op[0] == "text"}
            self.assertEqual(texts, {"40C3", "MODEL_CITIZENS", "B GAMES", "C HIDE"})
        for _, x, y, s, scale, _ in with_topic.values():
            self.assertTrue(x >= 4 and x + (len(s) * 6 - 1) * scale <= 156, s)

    def test_topics_stay_in_their_rows(self):
        for topic in ("HELLO", "I build tiny computers and talk about them", "word " * 30, "x" * 90,
                      "FRAG MICH ÜBER GRÖSSE", "É" * 60, "ĥello", "two\nlines"):
            board = self.card(topic=topic)
            box = ink(board, range(50, 120), self.cart.GOLD)
            self.assertTrue(4 <= box[0] <= 6 and box[2] <= 158 and 84 <= box[1] and box[3] <= 101, (topic, box))
            for op in board.ops:
                if op[0] == "text":
                    self.assertTrue(all(32 <= ord(ch) < 127 for ch in op[3]))
        lines = [op[3] for op in self.card(topic="word " * 30).ops if op[0] == "text" and op[5] == self.cart.GOLD]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].endswith("..."))

    def topic_lines(self, topic):
        return [op[1:4] for op in self.card(topic=topic).ops if op[0] == "text" and op[5] == self.cart.GOLD]

    def test_topic_fills_the_line_before_it_is_cut(self):
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        self.assertEqual(self.topic_lines(alphabet), [(4, 89, alphabet)])
        self.assertEqual(ink(self.card(topic="H" * 26), range(84, 102)), (4, 89, 158, 95))
        self.assertEqual(self.topic_lines(alphabet + "!"), [(4, 89, alphabet[:23] + "...")])
        for n in range(1, 27):
            self.assertEqual(self.topic_lines("x" * n), [(4, 89, "x" * n)])
        words = "A" * 12 + " " + "B" * 13
        self.assertEqual(self.topic_lines(words), [(4, 89, words)])
        self.assertEqual(self.topic_lines(words + "B"), [(4, 85, "A" * 12), (4, 94, "B" * 14)])

    @unittest.skipUnless(os.path.exists(os.path.join(art.APP, "settings.py")), "settings.py is not there yet")
    def test_every_topic_the_settings_accept_is_shown_whole(self):
        spec = importlib.util.spec_from_file_location("settings", os.path.join(art.APP, "settings.py"))
        settings = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(settings)
        topics = ["x" * n for n in range(1, 60)] + ["A" * 12 + " " + "B" * 13]
        found, _ = settings.parse(json.dumps({"name": "PIXEL", "topics": topics}).encode())
        self.assertIn("x" * settings.TOPIC_MAX, found.topics)
        for topic in found.topics:
            self.assertEqual(self.topic_lines(topic), [(4, 89, topic)])

    def test_break_shows_only_the_name(self):
        self.assertFalse([op for op in self.quiet("PIXEL").ops if op[0] == "text"])

    def test_sprite(self):
        board = art.Board()
        self.cart.sprite(board, 20, 30)
        rows = ["".join({self.cart.GREEN: "#", self.cart.BG: "o"}.get(board.pixels[y * 160 + x], ".")
                        for x in range(19, 28)) for y in range(29, 38)]
        self.assertEqual(rows, [".........", "....#....", "...###...", "..#####..", "..#o#o#..", "..#####..",
                                ".#######.", "..#...#..", "........."])
        self.cart.sprite(board, -3, 118)

    @unittest.skipUnless(os.environ.get("MICROPYTHON"), "MICROPYTHON is not set")
    def test_micropython_draws_the_same(self):
        script = PORT % {"app": art.APP, "names": NAMES, "topics": TOPICS}
        results = [subprocess.run([exe, "-c", script], stdout=subprocess.PIPE, check=True).stdout
                   for exe in (sys.executable, os.environ["MICROPYTHON"])]
        self.assertEqual(len(results[0].splitlines()), len(NAMES) * len(TOPICS))
        self.assertEqual(results[0], results[1])


if __name__ == "__main__":
    unittest.main()
