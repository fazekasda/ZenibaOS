# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the picture handling in smoke.py."""

import os
import struct
import tempfile
import unittest
import zlib

import smoke

W, H = smoke.WIDTH, smoke.HEIGHT


def rgb888(c):
    """An RGB565 value as the emulator writes it."""
    return (c >> 11 << 3, (c >> 5 & 63) << 2, (c & 31) << 3)


def png(path, pixels, filters=(0, 1, 2, 3, 4), alpha=False):
    """A PNG that cycles through the given row filters."""
    step = 4 if alpha else 3
    previous, raw = bytearray(W * step), b""
    for y in range(H):
        row = bytearray()
        for c in pixels[y * W:(y + 1) * W]:
            row += bytes(rgb888(c)) + (b"\xff" if alpha else b"")
        kind = filters[y % len(filters)]
        line = bytearray()
        for i in range(len(row)):
            a = row[i - step] if i >= step else 0
            b = previous[i]
            d = previous[i - step] if i >= step else 0
            line.append((row[i] - (0, a, b, (a + b) // 2, smoke._paeth(a, b, d))[kind]) & 255)
        raw += bytes([kind]) + line
        previous = row

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6 if alpha else 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# Every RGB565 channel value appears.
PICTURE = [(i * 7 + i // W) & 0xFFFF for i in range(W * H)]


class Pictures(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "p")

    def test_png_with_every_filter(self):
        for alpha in (False, True):
            png(self.path, PICTURE, alpha=alpha)
            self.assertEqual(smoke.read_png(self.path), PICTURE)

    def test_ppm_as_replay_scales_it(self):
        # replay.c: v * 255 / 31 and v * 255 / 63, rounded down.
        data = bytearray()
        for c in PICTURE:
            data += bytes(((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31))
        with open(self.path, "wb") as f:
            f.write(b"P6 %d %d 255\n" % (W, H) + data)
        self.assertEqual(smoke.read_ppm(self.path), PICTURE)

    def test_one_wrong_pixel_is_found_and_shown(self):
        found = list(PICTURE)
        found[100 * W + 200] ^= 1
        count, box = smoke.difference(PICTURE, found)
        self.assertEqual((count, box), (1, (200, 100, 201, 101)))
        view = smoke.text_view(PICTURE, found, box)
        expected, got = view.split("found:")
        self.assertNotEqual(expected.split("expected:")[1].strip(), got.strip())

    def test_a_single_pixel_stays_visible_in_a_large_region(self):
        flat, found = [0] * (W * H), [0] * (W * H)
        found[0] = found[W * H - 1] = 0xFFFF
        view = smoke.text_view(flat, found, smoke.difference(flat, found)[1])
        self.assertEqual(view.split("found:")[1].count("b"), 2)

    def test_equal_pictures(self):
        self.assertIsNone(smoke.difference(PICTURE, list(PICTURE)))

    def test_wait_points_are_changed_pixels(self):
        after = [0] * (W * H)
        after[5 * W + 3:5 * W + 13] = [7] * 10
        points = smoke.wait_points([0] * (W * H), after)
        self.assertEqual(len(points), 3)
        for x, y, c in points:
            self.assertEqual((after[y * W + x], c), (7, 7))
        self.assertEqual(smoke.wait_points(after, after), [])

    def test_colour_for_the_emulator(self):
        self.assertEqual(smoke.hex888(0xFFFF), "#f8fcf8")

    def test_failed_step(self):
        self.assertEqual(smoke.failed_step('msg="scenario failed" step=3 steps=20'), 3)
        self.assertIsNone(smoke.failed_step("no script line"))


if __name__ == "__main__":
    unittest.main()
