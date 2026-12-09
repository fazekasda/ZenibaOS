# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba_board (experiment/lifecycle/c/
# modzeniba_board.c) for the U01 shell fixtures. Same names, arguments and
# return values. The framebuffer is a list of the strings drawn since the
# last full-screen fill; present() records it as a frame with the drawer
# (the shell, or the instance bound by the _zeniba stand-in) and the
# virtual time. Presses are scheduled by the fixture and returned by poll()
# as the input service reports them. rtc() runs on the virtual clock.
import _zeniba

WIDTH = 160
HEIGHT = 120
HOME = 0x20
A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01

state = {}


def reset(rtc_status=0, display_status=0, base=(2026, 12, 9, 12, 0, 0)):
    state.update(inits=0, rtc_status=rtc_status, display_status=display_status, base=base, texts=[],
                 frames=[], presses=[], polls=0, backlight=None)


reset()


def init():
    state["inits"] += 1
    return (state["rtc_status"], state["display_status"])


def _who():
    cur = _zeniba.current()
    return "shell" if cur is None else cur


def fill(x, y, w, h, color):
    if x <= 0 and y <= 0 and x + w >= WIDTH and y + h >= HEIGHT:
        state["texts"] = []


def text(x, y, s, scale, color):
    if not 1 <= scale <= 8:
        raise ValueError("out of range")
    state["texts"].append(s)
    return len(s) * 6 * scale


def present(vsync=False):
    state["frames"].append((_zeniba.ticks_ms(), _who(), list(state["texts"])))
    return 0


def ready():
    return True


def backlight(level):
    state["backlight"] = level


def press(mask, at=None):
    """Schedules a press (and its release) for the next poll at or after
    virtual time `at`."""
    state["presses"].append((_zeniba.ticks_ms() if at is None else at, mask))


def poll():
    state["polls"] += 1
    now = _zeniba.ticks_ms()
    for i, (t, mask) in enumerate(state["presses"]):
        if t <= now:
            del state["presses"][i]
            return (mask, mask, 0, now * 1000, now * 1000, 0, 0)
    return None


def rtc():
    y, mo, d, h, mi, s = state["base"]
    t = s + mi * 60 + h * 3600 + _zeniba.ticks_ms() // 1000
    return (state["rtc_status"], (y, mo, d, (t // 3600) % 24, (t // 60) % 60, t % 60))


def rgb(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def stats():
    return {"inits": state["inits"], "frames": len(state["frames"])}


def mem():
    return (0, 0)


def frames(who=None, since=0):
    return [f for f in state["frames"] if f[0] >= since and (who is None or f[1] == who or
                                                             (isinstance(f[1], tuple) and f[1][0] == who))]
