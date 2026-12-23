# SPDX-License-Identifier: Apache-2.0
#
# The worker for the bench run H02 of docs/ctf-radio.md, with the image tufty2350-ctf
# and the maintainer's request for that run. It is no part of the game.
#
# Launching it starts one access point. It prints the key, which is new each time,
# then what it sees. The end is /off, /crash, /fault or Stop in Processes. A call that finds
# core 0 busy (EBUSY) is reported and made again.
#   /      a short page        /big   30,000 bytes        /off   takes it down
#   /crash raises an error in the worker
#   /fault reads an address that nothing answers: a hard fault on core 1
#
# Each line is "H02 <ms> event=<name>" and then key=value, without spaces in a value:
#   call     name, ms                     how long core 1 waited for the call
#   state    mode, phase, cause, epoch    on every change
#   start    ssid, channel, key           or: error, errno
#   busy     name                         claim_radio, off, release or capabilities
#   up       address, channel, max_clients
#   clients  n, slowest_ms                every 5 s, or: error, errno
#   down     verified                     1, or 0 if info() does not show it down
import os
import time

import _zeniba as z
import znet

SSID = "ZenibaOS-bench"
CHANNEL = 9  # 1, 5, 9 or 13
TAKEOVER = True  # False: EBUSY while an app has an HTTPS transfer
BIG = 30000
TURN_MS = 20
EBUSY = 16
REPORT_MS = 5000
PIECE = bytes(range(256)) * 2

S = {"radio": None, "server": None, "watch": None, "report": 0, "off": None, "state": None, "slowest": 0,
     "started": False, "up": False}
OPEN = []  # [request, bytes left]


def say(event, *pairs):
    print("H02 %d event=%s" % (time.ticks_ms(), event), *["%s=%s" % p for p in pairs])


def failed(event, e):
    say(event, ("error", type(e).__name__), ("errno", e.errno))


def timed(name, fn, *args, **kw):
    # How long core 1 waited for core 0: the mailbox and the call itself.
    t = time.ticks_ms()
    try:
        return fn(*args, **kw)
    finally:
        took = time.ticks_diff(time.ticks_ms(), t)
        if name != "clients":
            say("call", ("name", name), ("ms", took))
        elif took > S["slowest"]:
            S["slowest"] = took


def busy(name, e):
    if e.errno != EBUSY:
        raise e
    say("busy", ("name", name))


def answer(request):
    path = request.path
    if path == "/big":
        request.reply(200, length=BIG)
        OPEN.append([request, BIG])
    elif path == "/crash":
        raise RuntimeError("asked to crash")
    elif path == "/fault":
        import machine

        machine.mem32[0x30000000]
    else:
        if path == "/off":
            S["off"] = time.ticks_ms()
        request.reply(200, b"<h1>Bench</h1>", content_type="text/html")


def write():
    for item in OPEN[:]:
        try:
            while item[1]:
                n = item[0].write(PIECE[: min(len(PIECE), item[1])])
                if not n:
                    break
                item[1] -= n
            if not item[1]:
                item[0].close()
                OPEN.remove(item)
        except OSError:
            OPEN.remove(item)


def finish():
    try:
        timed("off", S["radio"].off)
    except OSError as e:
        busy("off", e)
        return
    i = znet.info()
    down = i["mode"] == znet.MODE_OFF and i["phase"] == znet.PHASE_DOWN
    say("down", ("verified", int(down)))
    if down:
        if S["server"] is not None:
            S["server"].close()
            S["server"] = None
        try:
            S["radio"].release()
        except OSError as e:
            busy("release", e)
            return
        S["radio"] = None


def begin():
    try:
        S["radio"] = timed("claim_radio", znet.claim_radio, takeover=TAKEOVER)
    except OSError as e:
        busy("claim_radio", e)
        return
    S["started"] = True
    key = "".join("%02x" % b for b in os.urandom(8))
    try:
        timed("hotspot", S["radio"].hotspot, SSID, key=key, channel=CHANNEL)
    except OSError as e:
        failed("start", e)
        return
    say("start", ("ssid", SSID), ("channel", CHANNEL), ("key", key))


def tick(ctx, handle):
    now = time.ticks_ms()
    i = znet.info()
    state = (i["mode"], i["phase"], i["cause"], i["epoch"])
    if state != S["state"]:
        S["state"] = state
        say("state", *zip(("mode", "phase", "cause", "epoch"), state))
    for e in znet.events(S["watch"]):
        if e.kind == znet.REQUEST:
            answer(e.value)
    write()
    if not S["started"]:
        begin()
    if S["radio"] is None:
        return
    if S["off"] is not None:
        if time.ticks_diff(now, S["off"]) > 1000:
            finish()
        return
    if i["mode"] == znet.MODE_HOTSPOT and i["phase"] == znet.PHASE_UP and not S["up"]:
        if S["server"] is None:
            S["server"] = znet.http_listen(80)
        try:
            limit = znet.capabilities()["max_clients"]
        except OSError as e:
            busy("capabilities", e)
            return
        S["up"] = True
        address = ".".join(str(b) for b in i["address"])
        say("up", ("address", address), ("channel", i["channel"]), ("max_clients", limit))
    if time.ticks_diff(now, S["report"]) >= REPORT_MS:
        S["report"] = now
        try:
            n = len(timed("clients", S["radio"].clients))
            say("clients", ("n", n), ("slowest_ms", S["slowest"]))
        except OSError as e:
            failed("clients", e)


def start(ctx):
    S["watch"] = znet.watch(lambda ctx, handle: None)
    S["report"] = time.ticks_ms()
    z.after(TURN_MS, tick, TURN_MS)
    begin()
