# SPDX-License-Identifier: Apache-2.0
#
# The worker for the bench run H02 of docs/ctf-radio.md. It needs the image
# tufty2350-ctf-bench-ap and the maintainer's request for that run. In
# tufty2350-ctf it prints that the start is refused. It is no part of the game.
#
# Launching it starts one access point. It prints the key, which is new each time,
# then what it sees. The end is /off, /crash or Stop in Processes.
#   /      a short page        /big   30,000 bytes        /off   takes it down
#   /crash raises an error in the worker
import os
import time

import _zeniba as z
import znet

SSID = "ZenibaOS-bench"
CHANNEL = 1
TAKEOVER = True  # False: EBUSY while an app has an HTTPS transfer
BIG = 30000
TURN_MS = 20
REPORT_MS = 5000
PIECE = bytes(range(256)) * 2

S = {"radio": None, "server": None, "watch": None, "report": 0, "off": None, "state": None, "slowest": 0}
OPEN = []  # [request, bytes left]


def say(text):
    print("H02 %d %s" % (time.ticks_ms(), text))


def timed(name, fn, *args, **kw):
    # How long core 1 waited for core 0: the mailbox and the call itself.
    t = time.ticks_ms()
    try:
        return fn(*args, **kw)
    finally:
        took = time.ticks_diff(time.ticks_ms(), t)
        if name != "clients":
            say("%s took %d ms" % (name, took))
        elif took > S["slowest"]:
            S["slowest"] = took


def answer(request):
    path = request.path
    if path == "/big":
        request.reply(200, length=BIG)
        OPEN.append([request, BIG])
    elif path == "/crash":
        raise RuntimeError("asked to crash")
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
    timed("off()", S["radio"].off)
    i = znet.info()
    down = i["mode"] == znet.MODE_OFF and i["phase"] == znet.PHASE_DOWN
    say("verified down: %s" % down)
    if down:
        S["server"].close()
        S["server"] = None
        S["radio"].release()
        S["radio"] = None


def tick(ctx, handle):
    now = time.ticks_ms()
    i = znet.info()
    state = (i["mode"], i["phase"], i["cause"], i["epoch"])
    if state != S["state"]:
        S["state"] = state
        say("mode %d phase %d cause %d epoch %d" % state)
    for e in znet.events(S["watch"]):
        if e.kind == znet.REQUEST:
            answer(e.value)
    write()
    if S["radio"] is None:
        return
    if S["off"] is not None:
        if time.ticks_diff(now, S["off"]) > 1000:
            finish()
        return
    if S["server"] is None and i["mode"] == znet.MODE_HOTSPOT and i["phase"] == znet.PHASE_UP:
        S["server"] = znet.http_listen(80)
        say("listening on 192.168.4.1, channel %d" % i["channel"])
        say("limit of the radio: %d" % znet.capabilities()["max_clients"])
    if time.ticks_diff(now, S["report"]) >= REPORT_MS:
        S["report"] = now
        try:
            say("clients %d" % len(timed("clients", S["radio"].clients)))
        except OSError as e:
            say("clients() raised %r" % (e,))
        say("slowest clients() %d ms" % S["slowest"])


def start(ctx):
    S["watch"] = znet.watch(lambda ctx, handle: None)
    S["report"] = time.ticks_ms()
    z.after(TURN_MS, tick, TURN_MS)
    S["radio"] = timed("claim_radio()", znet.claim_radio, takeover=TAKEOVER)
    key = "".join("%02x" % b for b in os.urandom(8))
    try:
        timed("hotspot()", S["radio"].hotspot, SSID, key=key, channel=CHANNEL)
    except OSError as e:
        say("no access point: %r" % (e,))
        return
    say("name %s key %s" % (SSID, key))
