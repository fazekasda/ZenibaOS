# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba_board (experiment/lifecycle/c/
# modzeniba_board.c) for the U01 shell fixtures. The same public names as
# its module table (test/fake_names.py checks them against the C source),
# arguments and return values; what only a fixture uses is private
# (_reset, _press, _hold, _frames, _state). The framebuffer is a list of the strings drawn since the
# last full-screen fill; present() records it as a frame with the drawer
# (the shell, or the instance bound by the _zeniba stand-in) and the
# virtual time. Every fill() and text() since that fill is kept too, as
# ("fill", x, y, w, h, color) and ("text", x, y, s, scale, color), and
# _state["shown"] holds those of the last frame presented. Both calls take
# only the arguments the C binding takes. Presses are scheduled by the fixture and returned by poll()
# as the input service reports them. rtc() runs on the virtual clock and
# returns (status, (year, month, day, hour, minute, second, weekday)) with
# 0 = Sunday, as modzeniba_board.c does. rtc_set("YYYY-MM-DD HH:MM:SS")
# takes the text zb_time_parse() accepts ("T" for the space and a trailing
# CR or LF too), raises ValueError otherwise, sets the clock from the
# current virtual time on and returns the read-back status: 0, which also
# clears an unset (oscillator-stop) status and sets the always-on timer to
# the same time. The fixture can make the next set fail with
# _state["set_status"].
#
# The always-on timer (machine.RTC, time.time() and TLS read it) runs on
# the same virtual clock, modelled by _state["aon"] and _state["aon_at"].
# _reset(aon=(y, mo, d, h, mi, s)) starts it at a time other than the chip
# time; None (the default) keeps it equal to the chip time. init() applies
# P08's sync_clock() rule and stores the result in _state["clock_sync"],
# which clock_sync() returns: "kept", "copied-from-pcf85063a" or "unset".
#
# Power and rear lights (SET04): usb() returns _state["usb"]; light()
# returns _state["light"]; battery() turns _state["battery_mv"] into
# (millivolts, percent) with the same 10 mV table as src/power_calc.c.
# _state["sense_error"] set to an errno (16 EBUSY, 5 EIO) makes light() and
# battery() raise OSError with it, as the C binding does. lights() takes 0,
# 1 or 4 levels 0..255 and returns the four in effect; init() turns them off,
# as zb_lights_reset() does after a soft reset.
import _zeniba

WIDTH = 160
HEIGHT = 120
HOME = 0x20
A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01

_state = {}


def _reset(rtc_status=0, display_status=0, base=(2026, 12, 9, 12, 0, 0), aon=None):
    _state.update(inits=0, rtc_status=rtc_status, display_status=display_status, base=_seconds(*base),
                 base_at=0, aon=_seconds(*base) if aon is None else _seconds(*aon), aon_at=0, texts=[],
                 ops=[], shown=[],
                 frames=[], presses=[], polls=0, backlight=None, rtc_sets=[], set_status=0,
                 clock_sync="unset", usb=False, light=1000, battery_mv=3900, sense_error=0,
                 lights=[0, 0, 0, 0])


def _days(y, m, d):
    """Days from 2000-01-01."""
    n = 0
    for yy in range(2000, y):
        n += 366 if _leap(yy) else 365
    for mm in range(1, m):
        n += _month_days(y, mm)
    return n + d - 1


def _leap(y):
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


def _month_days(y, m):
    return 29 if m == 2 and _leap(y) else (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[m - 1]


def _seconds(y, mo, d, h, mi, s):
    return ((_days(y, mo, d) * 24 + h) * 60 + mi) * 60 + s


def _civil(t):
    days, rest = divmod(t, 86400)
    weekday = (days + 6) % 7  # 2000-01-01 was a Saturday
    y = 2000
    while days >= (366 if _leap(y) else 365):
        days -= 366 if _leap(y) else 365
        y += 1
    m = 1
    while days >= _month_days(y, m):
        days -= _month_days(y, m)
        m += 1
    return (y, m, days + 1, rest // 3600, rest // 60 % 60, rest % 60, weekday)


_reset()


def _rtc_seconds():
    return _state["base"] + (_zeniba._ticks_ms() - _state["base_at"]) // 1000


def _aon_seconds():
    return _state["aon"] + (_zeniba._ticks_ms() - _state["aon_at"]) // 1000


def _aon_year():
    return _civil(_aon_seconds())[0]


def init():
    _state["inits"] += 1
    _state["lights"] = [0, 0, 0, 0]
    # zb_display_init() lights the panel at BACKLIGHT_DEFAULT, 230, after
    # every init that leaves the display working (HF6).
    if _state["display_status"] == 0:
        _state["backlight"] = 230
    # P08's sync_clock() rule: a timer at 2025 or later is kept; otherwise a
    # valid chip time (status 0, year 2025 or later) is copied into it.
    if _aon_year() >= 2025:
        _state["clock_sync"] = "kept"
    else:
        t = _civil(_rtc_seconds())
        if _state["rtc_status"] == 0 and t[0] >= 2025:
            _state["aon"] = _rtc_seconds()
            _state["aon_at"] = _zeniba._ticks_ms()
            _state["clock_sync"] = "copied-from-pcf85063a"
        else:
            _state["clock_sync"] = "unset"
    return (_state["rtc_status"], _state["display_status"])


def clock_sync():
    return _state["clock_sync"]


def _who():
    cur = _zeniba.current()
    return "shell" if cur is None else cur


def _int(v, lo, hi):
    if not isinstance(v, int):
        raise TypeError("can't convert to int")
    if not lo <= v <= hi:
        raise ValueError("out of range")


def fill(x, y, w, h, color):
    _int(x, -32768, 32767)
    _int(y, -32768, 32767)
    _int(w, 0, 32767)
    _int(h, 0, 32767)
    _int(color, 0, 0xFFFF)
    if x <= 0 and y <= 0 and x + w >= WIDTH and y + h >= HEIGHT:
        _state["texts"] = []
        _state["ops"] = []
    _state["ops"].append(("fill", x, y, w, h, color))


def text(x, y, s, scale, color):
    _int(x, -32768, 32767)
    _int(y, -32768, 32767)
    if not isinstance(s, str):
        raise TypeError("can't convert to str")
    _int(scale, 1, 8)
    _int(color, 0, 0xFFFF)
    _state["texts"].append(s)
    _state["ops"].append(("text", x, y, s, scale, color))
    return len(s) * 6 * scale


def present(vsync=False):
    _state["frames"].append((_zeniba._ticks_ms(), _who(), list(_state["texts"])))
    _state["shown"] = list(_state["ops"])
    return 0


def ready():
    return True


def backlight(level):
    _state["backlight"] = level


def _press(mask, at=None):
    """Schedules a press (and its release) for the next poll at or after
    virtual time `at`."""
    _state["presses"].append((_zeniba._ticks_ms() if at is None else at, mask, mask, 0))


def _hold(mask, ms, at=None):
    """Schedules a press of mask held for ms: one poll reports it pressed
    and held, a later one released, as the input service does for a hold
    that spans polls."""
    t = _zeniba._ticks_ms() if at is None else at
    _state["presses"].append((t, mask, 0, mask))
    _state["presses"].append((t + ms, 0, mask, 0))


def poll():
    _state["polls"] += 1
    now = _zeniba._ticks_ms()
    for i, (t, pressed, released, held) in enumerate(_state["presses"]):
        if t <= now:
            del _state["presses"][i]
            return (pressed, released, held, now * 1000, now * 1000, 0, 0)
    return None


def rtc():
    t = _state["base"] + (_zeniba._ticks_ms() - _state["base_at"]) // 1000
    return (_state["rtc_status"], _civil(t))


def _parse(text):
    s = str(text)
    if len(s) == 20 and s[19] in "\r\n":
        s = s[:19]
    if (len(s) != 19 or s[4] != "-" or s[7] != "-" or s[10] not in " T" or s[13] != ":" or s[16] != ":"
            or not all(s[i].isdigit() for i in (0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18))):
        return None
    y, mo, d, h, mi, se = (int(s[0:4]), int(s[5:7]), int(s[8:10]), int(s[11:13]), int(s[14:16]),
                           int(s[17:19]))
    if not (2000 <= y <= 2099 and 1 <= mo <= 12 and 1 <= d <= _month_days(y, mo) and h < 24 and mi < 60
            and se < 60):
        return None
    return (y, mo, d, h, mi, se)


def rtc_set(text):
    t = _parse(text)
    if t is None:
        raise ValueError("expected YYYY-MM-DD HH:MM:SS")
    _state["rtc_sets"].append((_zeniba._ticks_ms(), t))
    st = _state["set_status"]
    if st == 0:
        _state["base"] = _seconds(*t)
        _state["base_at"] = _zeniba._ticks_ms()
        _state["rtc_status"] = 0
        _state["aon"] = _state["base"]
        _state["aon_at"] = _zeniba._ticks_ms()
    return st


def rgb(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def stats():
    return {"inits": _state["inits"], "frames": len(_state["frames"])}


def mem():
    return (0, 0)


def _frames(who=None, since=0):
    return [f for f in _state["frames"] if f[0] >= since and (who is None or f[1] == who or
                                                             (isinstance(f[1], tuple) and f[1][0] == who))]


def usb():
    return bool(_state["usb"])


def _sense():
    if _state["sense_error"]:
        raise OSError(_state["sense_error"])


def light():
    _sense()
    return _state["light"]


# src/power_calc.c: the vendor battery_level() curve at 3050..3630 mV.
_CURVE = (0, 1, 1, 1, 1, 2, 2, 2, 3, 4, 5, 6, 8, 9, 11, 13, 16, 18, 21, 24,
          27, 30, 33, 36, 39, 42, 45, 48, 51, 53, 56, 59, 61, 63, 66, 68, 70, 72, 74, 76,
          77, 79, 81, 82, 84, 85, 87, 88, 89, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100)


def _percent(mv):
    if mv <= 3050:
        return 0
    i, f = divmod(mv - 3050, 10)
    if i >= len(_CURVE) - 1:
        return _CURVE[-1]
    return (_CURVE[i] * (10 - f) + _CURVE[i + 1] * f + 5) // 10


def battery():
    _sense()
    mv = _state["battery_mv"]
    return (mv, _percent(mv))


def lights(*levels):
    if len(levels) not in (0, 1, 4):
        raise TypeError("lights() takes 0, 1 or 4 levels")
    for v in levels:
        _int(v, 0, 255)
    if levels:
        _state["lights"] = list(levels) * 4 if len(levels) == 1 else list(levels)
    return tuple(_state["lights"])
