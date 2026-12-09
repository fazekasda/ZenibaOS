# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04 reference foreground app "clock": the RTC time, redrawn every
# second with after(), and again on EV_RESUMED after a Home hold. It uses
# no network, so it runs the same with or without Wi-Fi
# (docs/reference-apps.md).
import _zeniba as z
import _zeniba_board as b

EV_RESUMED = 0x4202
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
OUT = [0, None]


def draw():
    st, t = b.rtc()
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    if st != 0:
        b.text(2, 50, "clock not set", 2, 0xFFE0)
        OUT[1] = None
    else:
        s = "%02d:%02d:%02d" % (t[3], t[4], t[5])
        b.text(8, 40, s, 3, 0xFFFF)
        b.text(8, 80, "%s %04d-%02d-%02d" % (DAYS[t[6] % 7], t[0], t[1], t[2]), 1, 0x8410)
        OUT[1] = s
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
