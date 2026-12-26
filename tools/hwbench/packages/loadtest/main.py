# SPDX-License-Identifier: Apache-2.0
#
# The foreground of the bench app "loadtest" (docs/emulator-badge-comparison.md,
# part X2). It counts the seconds, so that a person can press HOME at a chosen
# moment of the worker's load, and says whether the worker started.
import time

import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc

EV_RESUMED = 0x4202
LIMIT_S = 30  # the load takes about 8 s
S = {"t0": 0, "asked": False, "reads": None}


def draw():
    seconds = time.ticks_diff(time.ticks_ms(), S["t0"]) // 1000
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(2, 2, "LOAD TEST", 1, 0xFFFF)
    if S["reads"] is not None:
        b.text(2, 24, "LOADED", 3, 0x07E0)
        b.text(2, 60, "reads %d" % S["reads"], 1, 0xFFFF)
    elif seconds >= LIMIT_S:
        b.text(2, 24, "NOT LOADED", 2, 0xF800)
    else:
        b.text(2, 24, "%d" % seconds, 4, 0xFFE0)
        b.text(2, 70, "worker loading: press HOME", 1, 0xFFFF)
    b.present()


def on_reply(ctx, rid, status, value):
    S["asked"] = False
    if status == ipc.OK:
        S["reads"] = value
    draw()


def tick(ctx, h):
    if S["reads"] is None and not S["asked"]:
        S["asked"] = ipc.request("loadtest", None, on_reply) > 0
        draw()


def start(ctx):
    S["t0"] = time.ticks_ms()
    z.after(250, tick, 250)
    draw()


def on_event(ctx, kind, arg):
    if kind == EV_RESUMED:
        draw()
