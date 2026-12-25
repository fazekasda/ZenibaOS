#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The window of the emulated badge (emulator task E08): shows the picture and
turns keys into the badge's buttons. See README.md, "The window".

badgesim.py runs it as a process of its own, so that nothing in it can block or
end the badge. It talks to the emulator over an inherited SOCK_STREAM socket
(patch 0016); the emulator never gets the display:

    from the emulator  'F' width:u16 height:u16 backlight:u8 pixels:RGB565, little endian
    to the emulator    "press ID\\n" or "release ID\\n"

It ends with 0 when the emulator closes the socket, with CLOSED when a person
closes the window, and with anything else when it fails.
"""

import argparse
import os
import select
import socket
import struct
import sys
import time
import warnings

CLOSED = 10
HELP = "Arrows A B C   H/Esc/Home: HOME   R: RESET"
FOOTER = 22  # pixels of the margin that holds HELP
# Shown in place of a dark picture, so that a slow boot does not look like a crash.
STARTING = ("Starting.", "This can take a minute.")
DARK = ("The badge's screen is off.", "A restart can take a minute.", "If the badge is off, R starts it.")
DARK_AFTER = 1  # seconds, so that a short dark moment shows no text
_HEADER = struct.Struct("<cHHB")
_MOST = 2048  # a larger side is not a picture

# pygame's key codes follow the layout. A, B, C, H and R are in the same place
# on US and Hungarian keyboards.
KEYS = {"K_UP": "up", "K_DOWN": "down", "K_a": "a", "K_b": "b", "K_c": "c",
        "K_HOME": "home", "K_h": "home", "K_ESCAPE": "home", "K_r": "reset"}


class Frames:
    """Takes the emulator's bytes and keeps the newest whole frame."""

    def __init__(self):
        self._data = bytearray()

    def feed(self, data):
        """Returns (width, height, backlight, pixels) of the newest frame that
        data completed, or None."""
        self._data += data
        newest, at = None, 0
        while len(self._data) - at >= _HEADER.size:
            magic, width, height, level = _HEADER.unpack_from(self._data, at)
            if magic != b"F" or not (0 < width <= _MOST and 0 < height <= _MOST):
                raise ValueError("not a frame from the emulator")
            end = at + _HEADER.size + width * height * 2
            if len(self._data) < end:
                break
            newest = (width, height, level, at + _HEADER.size, end)
            at = end
        if newest:
            width, height, level, start, end = newest
            newest = (width, height, level, bytes(self._data[start:end]))
        del self._data[:at]
        return newest


class Keys:
    """Turns key events into the lines for the emulator. Several keys can be
    one button: it is released when the last of them is."""

    def __init__(self, mapping):
        self.mapping = mapping  # key code -> button
        self.held = set()  # key codes
        self.focused = True

    def down(self, key):
        button = self.mapping.get(key)
        if button is None or not self.focused:
            return []
        # A key that repeats comes down again: its button is pressed already.
        first = button not in (self.mapping[k] for k in self.held)
        self.held.add(key)
        return ["press " + button] if first else []

    def up(self, key):
        if key not in self.held:
            return []
        self.held.remove(key)
        button = self.mapping[key]
        return [] if button in (self.mapping[k] for k in self.held) else ["release " + button]

    def focus(self, focused):
        """Without the focus nothing stays pressed and no key counts."""
        self.focused = focused
        if focused:
            return []
        buttons = sorted({self.mapping[k] for k in self.held})
        self.held.clear()
        return ["release " + b for b in buttons]


def layout(width, height, window_width, window_height):
    """Where the badge's picture goes: (scale, x, y). The scale is a whole
    number, so that the pixels stay sharp."""
    scale = max(1, min(window_width // width, (window_height - FOOTER) // height))
    return scale, max(0, (window_width - width * scale) // 2), max(0, (window_height - FOOTER - height * scale) // 2)


def start_scale(screen_width, screen_height):
    """3 if a 320x240 badge fits the screen three times with room for bars."""
    return 3 if screen_width >= 320 * 3 and screen_height >= 240 * 3 + 120 else 2


def open_window(pygame, size):
    """Opens the window with at least `size` pixels, if the desktop lets it.

    On Wayland, SDL divides the size by the scale of one monitor. The desktop can
    show the window on another one with a smaller scale, and it comes out too
    small. Asking for the same size again changes nothing, so the second time
    asks for as much more as was missing."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # "forcibly resized by the OS"
        screen = pygame.display.set_mode(size, pygame.RESIZABLE)
        got = screen.get_size()
        if got[0] < size[0] or got[1] < size[1]:
            screen = pygame.display.set_mode([max(want, -(-want * want // have)) for want, have in zip(size, got)],
                                             pygame.RESIZABLE)
    return screen


class Window:
    """The pygame window. `pygame` is the module."""

    def __init__(self, pygame, title):
        self.pg = pygame
        pygame.display.init()
        # SDL would otherwise stop the screensaver and the screen lock.
        pygame.display.set_allow_screensaver(True)
        pygame.font.init()
        desktop = pygame.display.get_desktop_sizes()[0]
        scale = start_scale(*desktop)
        self.size = (320, 240)
        self.screen = open_window(pygame, (320 * scale, 240 * scale + FOOTER))
        pygame.display.set_caption(title)
        self.font = pygame.font.Font(None, 20)
        self.help = self.font.render(HELP, True, (170, 170, 170))
        self.picture = None
        self.lit = False  # the backlight is on
        self.dark_since = None  # when it went off; None before it was ever on
        self.shown_note = ()
        self.note_font = pygame.font.Font(None, 28)
        self.keys = Keys({getattr(pygame, name): button for name, button in KEYS.items()})

    def note(self):
        """The lines to show in place of a dark picture."""
        if self.lit:
            return ()
        if self.dark_since is None:
            return STARTING
        return DARK if time.monotonic() - self.dark_since >= DARK_AFTER else ()

    def show(self, frame):
        width, height, level, pixels = frame
        if self.lit and not level:
            self.dark_since = time.monotonic()
        self.lit = bool(level)
        if self.picture is None or self.picture.get_size() != (width, height):
            self.picture = self.pg.Surface((width, height), 0, 16, (0xF800, 0x07E0, 0x001F, 0))
        if level:
            pitch = self.picture.get_pitch()
            if pitch != width * 2:  # the surface pads its rows
                pixels = b"".join(pixels[y * width * 2:(y + 1) * width * 2].ljust(pitch, b"\0")
                                  for y in range(height))
            self.picture.get_buffer().write(pixels)
        else:  # the badge's backlight is off
            self.picture.fill((0, 0, 0))
        self.size = (width, height)

    def draw(self):
        self.screen = self.pg.display.get_surface()
        window_width, window_height = self.screen.get_size()
        self.screen.fill((32, 32, 32))
        if self.picture is not None:
            width, height = self.size
            scale, x, y = layout(width, height, window_width, window_height)
            self.screen.blit(self.pg.transform.scale(self.picture, (width * scale, height * scale)), (x, y))
        self.shown_note = self.note()
        line = self.note_font.get_linesize()
        top = (window_height - FOOTER - line * len(self.shown_note)) // 2
        for i, text in enumerate(self.shown_note):
            text = self.note_font.render(text, True, (170, 170, 170))
            self.screen.blit(text, ((window_width - text.get_width()) // 2, top + i * line))
        self.screen.blit(self.help, (max(0, (window_width - self.help.get_width()) // 2),
                                     window_height - FOOTER + 4))
        self.pg.display.flip()

    def events(self):
        """Returns the lines to send, whether to draw again, and whether a
        person closed the window."""
        pg, out, again = self.pg, [], False
        for event in pg.event.get():
            if event.type == pg.QUIT:
                return out, again, True
            if event.type == pg.KEYDOWN:
                # Ctrl+C and Ctrl+R are not C and RESET. Releases all count.
                if not getattr(event, "mod", 0) & (pg.KMOD_CTRL | pg.KMOD_ALT | pg.KMOD_GUI):
                    out += self.keys.down(event.key)
            elif event.type == pg.KEYUP:
                out += self.keys.up(event.key)
            elif event.type == pg.WINDOWFOCUSLOST:
                out += self.keys.focus(False)
            elif event.type == pg.WINDOWFOCUSGAINED:
                out += self.keys.focus(True)
            elif event.type in (pg.WINDOWSIZECHANGED, pg.WINDOWEXPOSED, pg.VIDEORESIZE):
                again = True
        return out, again, False


def serve(window, sock):
    """Runs the window until the emulator ends or a person closes it."""
    sock.setblocking(False)
    frames, unsent = Frames(), b""
    window.draw()
    while True:
        lines, again, closed = window.events()
        if closed:
            return CLOSED
        unsent += "".join(line + "\n" for line in lines).encode()
        ready, writable, _ = select.select([sock], [sock] if unsent else [], [], 0.01)
        if writable:
            try:
                unsent = unsent[sock.send(unsent):]
            except BlockingIOError:
                pass
            except OSError:
                return 0  # the emulator ended
        if ready:
            try:
                data = sock.recv(1 << 20)
            except BlockingIOError:
                data = None
            except OSError:
                return 0
            if data == b"":
                return 0
            frame = frames.feed(data) if data else None
            if frame:
                window.show(frame)
                again = True
        if again or window.note() != window.shown_note:
            window.draw()


def main(argv=None):
    p = argparse.ArgumentParser(description="The window of the emulated badge; badgesim.py starts it.")
    p.add_argument("--fd", type=int, required=True, help="the socket to the emulator")
    p.add_argument("--title", default="ZenibaOS sim")
    a = p.parse_args(argv)
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame

    sock = socket.socket(fileno=a.fd)
    try:
        return serve(Window(pygame, a.title), sock)
    except pygame.error as e:  # no display to reach, or it went away
        print("sim window: %s" % e, file=sys.stderr)
        return 1
    finally:
        sock.close()
        pygame.quit()


if __name__ == "__main__":
    sys.exit(main())
