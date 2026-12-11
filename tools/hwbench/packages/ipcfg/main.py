# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS hwbench foreground app "ipcfg": keeps up to 4 "weather" requests
# outstanding against the worker "ipcsrv" and prints every ending on the USB
# console, one line starting with "IPCFG ", so a person at the bench can run
# the S01 scenario: send, stop the worker (endings arrive as PEER_GONE then
# MISSING), and hold HOME while endings arrive.
import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc
import time

EV_RESUMED = 0x4202
# S["out"]: outstanding requests. S["sent"]: total requests sent. S["endings"]:
# total endings received. S["last"]: the last ending status, or None. S["counts"]:
# how many times each status number was seen.
S = {"out": 0, "sent": 0, "endings": 0, "last": None, "counts": {}}


def draw():
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(2, 2, "IPCFG weather", 1, 0xFFFF)
    b.text(2, 20, "out %d sent %d" % (S["out"], S["sent"]), 1, 0xFFFF)
    b.text(2, 34, "endings %d" % S["endings"], 1, 0xFFFF)
    color = 0x07E0 if S["last"] == 0 else 0xFFE0
    b.text(2, 48, "last %s" % S["last"], 1, color)
    c = S["counts"]
    b.text(2, 62, "OK %d PG %d MS %d TO %d"
           % (c.get(ipc.OK, 0), c.get(ipc.PEER_GONE, 0),
              c.get(ipc.MISSING, 0), c.get(ipc.TIMEOUT, 0)), 1, 0xFFFF)
    b.present()


def tick(ctx, h):
    try:
        while S["out"] < 4:
            rid = ipc.request("weather", "latest", on_end, 3000)
            if rid < 0:
                S["counts"][rid] = S["counts"].get(rid, 0) + 1
                print("IPCFG refused status=%d out=%d" % (rid, S["out"]))
                break
            S["out"] += 1
            S["sent"] += 1
            print("IPCFG sent rid=%d out=%d" % (rid, S["out"]))
        draw()
    except Exception as e:
        print("IPCFG error %r" % (e,))


def on_end(ctx, rid, status, value):
    try:
        if S["out"] > 0:
            S["out"] -= 1
        S["endings"] += 1
        S["counts"][status] = S["counts"].get(status, 0) + 1
        S["last"] = status
        print("IPCFG end rid=%d status=%d value=%r out=%d t=%d"
              % (rid, status, value, S["out"], time.ticks_ms()))
        draw()
    except Exception as e:
        print("IPCFG error %r" % (e,))


def on_event(ctx, kind, arg):
    try:
        if kind == EV_RESUMED:
            print("IPCFG resumed t=%d endings=%d"
                  % (time.ticks_ms(), S["endings"]))
            draw()
    except Exception as e:
        print("IPCFG error %r" % (e,))


def start(ctx):
    draw()
    z.after(500, tick, 1000)
