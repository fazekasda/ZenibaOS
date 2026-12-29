# SPDX-License-Identifier: Apache-2.0
#
# The foreground of the bench app "scantest" (docs/emulator-badge-comparison.md,
# part X1). If the app's worker runs, it shows the worker's scan and leaves the
# radio alone. If not, it scans itself, from start().
import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc

import scan

EV_RESUMED = 0x4202
S = {"scan": None, "asked": False, "lines": ["asking the worker"]}


def draw():
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(2, 2, "SCAN TEST " + ("app" if S["scan"] else "worker"), 1, 0xFFFF)
    for n, line in enumerate(S["lines"]):
        b.text(2, 20 + 14 * n, line[:26], 1, 0x07E0 if line.startswith("FOUND") else 0xFFFF)
    b.present()


def on_reply(ctx, rid, status, value):
    S["asked"] = False
    S["lines"] = value if status == ipc.OK else ["the worker is gone: %d" % status]
    draw()


def tick(ctx, h):
    if S["scan"]:
        if S["scan"].step():
            S["lines"] = S["scan"].lines()
            draw()
    elif not S["asked"]:
        S["asked"] = ipc.request("scantest", None, on_reply) > 0
        if not S["asked"]:
            S["lines"] = ["the worker is gone"]
            draw()


def start(ctx):
    rid = ipc.request("scantest", None, on_reply)
    S["asked"] = rid > 0
    if rid == ipc.MISSING:
        S["scan"] = scan.Scan("app")
        S["scan"].begin()
        S["lines"] = S["scan"].lines()
    z.after(scan.EVERY_MS, tick, scan.EVERY_MS)
    draw()


def on_event(ctx, kind, arg):
    if kind == EV_RESUMED:
        draw()
