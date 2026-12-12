# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04 reference foreground app "clock": the RTC time, redrawn every
# second with after(), and again on EV_RESUMED after a Home hold. It uses
# no network, so it runs the same with or without Wi-Fi
# (docs/reference-apps.md). The colours are those of the firmware screens
# (docs/console-design.md); an app carries its own copy.
import _zeniba as z
import _zeniba_board as b

EV_RESUMED = 0x4202
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
NAVY, BLUE, RULE = 0x0064, 0x116C, 0x2AB2
WHITE, SOFT, CYAN, AMBER = 0xF7BF, 0xA5FC, 0x47BD, 0xFE8B
# The stepped Z and its speed stripe, in units of the mark's scale.
MARK = ((0, 0, 9, 2, CYAN), (5, 2, 3, 1, CYAN), (4, 3, 3, 1, CYAN), (2, 4, 3, 1, CYAN), (1, 5, 3, 1, CYAN),
        (0, 6, 9, 2, CYAN), (10, 3, 4, 1, AMBER), (8, 4, 4, 1, AMBER))
OUT = [0, None]


def draw():
    st, t = b.rtc()
    b.fill(0, 0, b.WIDTH, b.HEIGHT, NAVY)
    b.fill(0, 0, b.WIDTH, 22, BLUE)
    for x, y, w, h, c in MARK:
        b.fill(6 + x * 2, 3 + y * 2, w * 2, h * 2, c)
    b.fill(0, 22, b.WIDTH, 1, RULE)
    b.fill(0, 23, 42, 1, CYAN)
    if st != 0:
        b.text(8, 36, "--:--", 5, SOFT)
        b.text(3, 82, "clock not set", 2, AMBER)
        OUT[1] = None
    else:
        b.text(74, 8, "%s %04d-%02d-%02d" % (DAYS[t[6] % 7], t[0], t[1], t[2]), 1, WHITE)
        b.text(8, 36, "%02d:%02d" % (t[3], t[4]), 5, WHITE)
        # One 2-pixel step per second of the minute, the current one amber.
        b.fill(20, 84, 120, 3, BLUE)
        b.fill(20, 84, t[5] * 2, 3, CYAN)
        b.fill(20 + t[5] * 2, 82, 2, 7, AMBER)
        b.text(63, 96, ":%02d" % t[5], 2, CYAN)
        OUT[1] = "%02d:%02d:%02d" % (t[3], t[4], t[5])
    b.present()
    OUT[0] += 1


def tick(ctx, h):
    draw()


def start(ctx):
    draw()
    z.after(1000, tick, 1000)


def on_event(ctx, kind, arg):
    if kind == EV_RESUMED:
        draw()
