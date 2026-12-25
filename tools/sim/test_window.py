# SPDX-License-Identifier: Apache-2.0
"""Tests of window.py. The ones with pygame run on SDL's dummy display, and
are skipped without pygame."""

import contextlib
import io
import os
import socket
import struct
import threading
import unittest
from unittest import mock

import window

try:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
except ImportError:
    pygame = None


def frame(width, height, level, pixel):
    return struct.pack("<cHHB", b"F", width, height, level) + struct.pack("<H", pixel) * (width * height)


class Keys(unittest.TestCase):
    def setUp(self):
        self.keys = window.Keys({1: "a", 2: "home", 3: "home"})

    def test_press_and_release(self):
        self.assertEqual(self.keys.down(1), ["press a"])
        self.assertEqual(self.keys.up(1), ["release a"])
        self.assertEqual(self.keys.up(1), [])
        self.assertEqual(self.keys.down(9), [])

    def test_a_repeating_key_presses_once(self):
        self.assertEqual(self.keys.down(1), ["press a"])
        self.assertEqual(self.keys.down(1), [])

    def test_two_keys_of_one_button(self):
        self.assertEqual(self.keys.down(2), ["press home"])
        self.assertEqual(self.keys.down(3), [])
        self.assertEqual(self.keys.up(2), [])
        self.assertEqual(self.keys.up(3), ["release home"])

    def test_focus_loss_releases_everything_and_keys_are_ignored(self):
        self.keys.down(1), self.keys.down(2), self.keys.down(3)
        self.assertEqual(self.keys.focus(False), ["release a", "release home"])
        self.assertEqual(self.keys.down(1), [])
        self.assertEqual(self.keys.up(2), [])
        self.assertEqual(self.keys.focus(True), [])
        self.assertEqual(self.keys.down(1), ["press a"])

    def test_the_map_has_the_six_buttons_and_reset(self):
        self.assertEqual(set(window.KEYS.values()), {"up", "down", "a", "b", "c", "home", "reset"})
        self.assertEqual({k for k, v in window.KEYS.items() if v == "home"}, {"K_HOME", "K_h", "K_ESCAPE"})
        for key, button in (("K_UP", "up"), ("K_DOWN", "down"), ("K_a", "a"), ("K_b", "b"), ("K_c", "c"),
                            ("K_r", "reset")):
            self.assertEqual(window.KEYS[key], button)


class Parser(unittest.TestCase):
    def test_split_and_joined_messages(self):
        frames = window.Frames()
        data = frame(2, 1, 9, 0x1234) + frame(2, 1, 7, 0xABCD)
        for byte in data[:-1]:
            got = frames.feed(bytes([byte]))
            if got:
                self.assertEqual(got, (2, 1, 9, b"\x34\x12\x34\x12"))
        self.assertEqual(frames.feed(data[-1:]), (2, 1, 7, b"\xcd\xab\xcd\xab"))

    def test_only_the_newest_of_several(self):
        frames = window.Frames()
        data = frame(2, 1, 1, 1) + frame(2, 1, 2, 2) + frame(2, 1, 3, 3)[:5]
        self.assertEqual(frames.feed(data)[2], 2)
        self.assertEqual(frames.feed(frame(2, 1, 3, 3)[5:])[2], 3)

    def test_not_a_frame(self):
        for data in (b"X" * 6, frame(1, 1, 0, 0)[:1] + struct.pack("<HHB", 0, 5, 1),
                     struct.pack("<cHHB", b"F", 60000, 1, 1)):
            with self.assertRaises(ValueError):
                window.Frames().feed(data)


class Scaling(unittest.TestCase):
    def test_whole_numbers_and_centred(self):
        self.assertEqual(window.layout(320, 240, 640, 480 + window.FOOTER), (2, 0, 0))
        self.assertEqual(window.layout(320, 240, 1000, 700), (2, 180, 99))
        self.assertEqual(window.layout(320, 240, 1000, 3000)[0], 3)
        self.assertEqual(window.layout(320, 240, 100, 100), (1, 0, 0))

    def test_the_key_list_keeps_its_margin(self):
        # Twice the picture fits this window only without the margin.
        self.assertEqual(window.layout(320, 240, 640, 480), (1, 160, (480 - window.FOOTER - 240) // 2))

    def test_start_size(self):
        self.assertEqual(window.start_scale(1920, 1080), 3)
        self.assertEqual(window.start_scale(1366, 768), 2)


@unittest.skipUnless(pygame, "pygame is not installed")
class Drawing(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "dummy"})
        patch.start()
        self.addCleanup(patch.stop)
        self.window = window.Window(pygame, "a title")
        self.addCleanup(pygame.quit)

    def pixel(self):
        self.window.draw()
        screen = pygame.display.get_surface()
        scale, x, y = window.layout(320, 240, *screen.get_size())
        return tuple(screen.get_at((x + 319 * scale + scale - 1, y + 239 * scale + scale - 1)))[:3]

    def test_a_window_that_comes_out_too_small_is_asked_for_again(self):
        def opened(*sizes):
            """What open_window asks for if the desktop gives these sizes."""
            surfaces = [mock.Mock(**{"get_size.return_value": size}) for size in sizes]
            with mock.patch.object(pygame.display, "set_mode", side_effect=surfaces) as set_mode:
                self.assertIs(window.open_window(pygame, (960, 742)), surfaces[-1])
            return [tuple(call.args[0]) for call in set_mode.call_args_list]

        self.assertEqual(opened((960, 742)), [(960, 742)])
        self.assertEqual(opened((960, 743)), [(960, 742)])
        # SDL took the scale 1.5 of another monitor.
        self.assertEqual(opened((640, 495), (960, 742)), [(960, 742), (1440, 1113)])
        # A desktop that decides the size itself is asked only once more, and
        # never for less than at first.
        self.assertEqual(opened((1000, 700), (1000, 700)), [(960, 742), (960, 787)])
        self.assertEqual(opened((500, 1400), (500, 1400)), [(960, 742), (1844, 742)])

    def test_the_window_is_opened_that_way(self):
        with mock.patch.object(window, "open_window") as open_window:
            window.Window(pygame, "a title")
        open_window.assert_called_once()

    def test_a_dark_screen_says_why(self):
        dark, lit = (320, 240, 0, bytes(153600)), (320, 240, 255, bytes(153600))
        with mock.patch.object(window.time, "monotonic", return_value=100) as now:
            self.assertEqual(self.window.note(), window.STARTING)
            self.window.show(dark)
            now.return_value = 200
            self.assertEqual(self.window.note(), window.STARTING)  # still the first boot
            self.window.show(lit)
            self.assertEqual(self.window.note(), ())
            self.window.show(dark)
            self.assertEqual(self.window.note(), ())
            now.return_value = 200 + window.DARK_AFTER / 2
            self.window.show(dark)  # the picture changed in the dark
            now.return_value = 200 + window.DARK_AFTER
            self.assertEqual(self.window.note(), window.DARK)
            self.window.show(lit)
            self.assertEqual(self.window.note(), ())

    def test_the_text_is_drawn_and_goes_away(self):
        def bright():
            self.window.draw()
            screen = pygame.display.get_surface()
            width, height = screen.get_size()
            return sum(screen.get_at((x, y))[0] > 100 for x in range(width) for y in range(height - window.FOOTER))

        self.window.show((320, 240, 0, bytes(153600)))
        self.assertGreater(bright(), 100)
        self.window.show((320, 240, 255, bytes(153600)))
        self.assertEqual(bright(), 0)

    def test_the_text_comes_without_a_new_frame(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        self.window.show((320, 240, 255, bytes(153600)))
        self.window.show((320, 240, 0, bytes(153600)))
        timer = threading.Timer(0.5, lambda: pygame.event.post(pygame.event.Event(pygame.QUIT)))
        timer.start()
        self.addCleanup(timer.join)
        with mock.patch.object(window, "DARK_AFTER", 0.1):
            self.assertEqual(window.serve(self.window, ours), window.CLOSED)
        self.assertEqual(self.window.shown_note, window.DARK)

    def test_title_colours_and_backlight_off(self):
        self.assertEqual(pygame.display.get_caption()[0], "a title")
        self.window.show((320, 240, 255, struct.pack("<H", 0xF81F) * 76800))
        self.assertEqual(self.pixel(), (255, 0, 255))
        self.window.show((320, 240, 0, struct.pack("<H", 0xF81F) * 76800))
        self.assertEqual(self.pixel(), (0, 0, 0))

    def test_keys_focus_and_close(self):
        def post(kind, **more):
            pygame.event.post(pygame.event.Event(kind, **more))

        pygame.event.clear()
        post(pygame.KEYDOWN, key=pygame.K_a)
        post(pygame.KEYDOWN, key=pygame.K_ESCAPE)
        post(pygame.WINDOWFOCUSLOST)
        post(pygame.KEYDOWN, key=pygame.K_b)
        post(pygame.WINDOWFOCUSGAINED)
        post(pygame.KEYDOWN, key=pygame.K_r)
        post(pygame.KEYUP, key=pygame.K_r)
        lines, _, closed = self.window.events()
        self.assertEqual(lines, ["press a", "press home", "release a", "release home", "press reset",
                                 "release reset"])
        self.assertFalse(closed)
        post(pygame.QUIT)
        self.assertTrue(self.window.events()[2])

    def test_screensaver_stays_allowed(self):
        self.assertTrue(pygame.display.get_allow_screensaver())

    def test_keys_with_ctrl_alt_or_gui_press_nothing(self):
        def post(kind, key, mod):
            pygame.event.post(pygame.event.Event(kind, key=key, mod=mod))

        pygame.event.clear()
        for mod in (pygame.KMOD_LCTRL, pygame.KMOD_RCTRL, pygame.KMOD_LALT, pygame.KMOD_LGUI):
            post(pygame.KEYDOWN, pygame.K_c, mod)
            post(pygame.KEYDOWN, pygame.K_r, mod)
        post(pygame.KEYDOWN, pygame.K_a, pygame.KMOD_SHIFT | pygame.KMOD_NUM | pygame.KMOD_CAPS)
        post(pygame.KEYUP, pygame.K_a, pygame.KMOD_LCTRL)
        self.assertEqual(self.window.events()[0], ["press a", "release a"])

    def test_resize_and_expose_draw_again(self):
        for kind in (pygame.WINDOWSIZECHANGED, pygame.WINDOWEXPOSED, pygame.VIDEORESIZE):
            pygame.event.clear()
            pygame.event.post(pygame.event.Event(kind, size=(640, 502), w=640, h=502, x=640, y=502))
            self.assertTrue(self.window.events()[1], pygame.event.event_name(kind))
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        pygame.event.clear()
        with mock.patch.object(self.window, "events", side_effect=[([], True, False), ([], False, True)]), \
                mock.patch.object(self.window, "draw") as draw:
            self.assertEqual(window.serve(self.window, ours), window.CLOSED)
        self.assertEqual(draw.call_count, 2)  # at the start, and again

    def test_a_display_that_cannot_be_reached_is_one_line(self):
        pygame.quit()
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        with mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "no-such-driver"}), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(window.main(["--fd", str(ours.detach())]), 1)
        self.assertEqual(len(errors.getvalue().splitlines()), 1, errors.getvalue())
        self.assertIn("sim window: ", errors.getvalue())

    def test_serve_until_the_emulator_ends_or_the_window_closes(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        theirs.sendall(frame(4, 2, 255, 0x07E0))
        theirs.close()
        self.assertEqual(window.serve(self.window, ours), 0)
        self.assertEqual(self.window.size, (4, 2))
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_c))
        timer = threading.Timer(0.3, lambda: pygame.event.post(pygame.event.Event(pygame.QUIT)))
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual(window.serve(self.window, ours), window.CLOSED)
        theirs.settimeout(10)
        self.assertEqual(theirs.recv(100), b"press c\n")


if __name__ == "__main__":
    unittest.main()
