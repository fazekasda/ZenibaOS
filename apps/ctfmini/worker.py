# SPDX-License-Identifier: Apache-2.0
import os
import time
import json
import _zeniba as z
import zeniba_ipc as ipc
import znet

PAGE = b"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>ParcelDesk</title><style>body{font:18px system-ui;background:#06232b;color:white;margin:8%}textarea,input,button{display:block;width:100%;margin:12px 0;padding:12px;font:inherit;box-sizing:border-box}button{background:#65dec9}</style>
<h2>Leave a message</h2><form><textarea placeholder="Note (280 bytes)" maxlength=280 required></textarea><input placeholder="Contact (optional)" maxlength=120><button>Send</button></form><p></p>
<script>let f=document.forms[0],p=document.querySelector('p');f.onsubmit=async e=>{e.preventDefault();f[2].disabled=true;try{let r=await fetch('/send',{method:'POST',body:JSON.stringify([f[0].value,f[1].value])});p.textContent=await r.text();if(r.ok)f.reset()}catch{p.textContent='Connection lost'}f[2].disabled=false}</script>"""
BODY_MAX = 1024
BAD_TEXT = b"Text too long or not allowed"
START_TICKS = 150  # of 200 ms: a hotspot can take 30 seconds to come up
state = "Waiting for inbox"
key = ""
store = radio = server = watch = None
job = count = tries = 0
sender = None
answer = None  # the reply that sender waits for
requests = []
last = None
enabled = False
given = False  # the firmware has put the store into the module cache


def status(ctx, rid, value):
    global enabled
    if store and isinstance(value, list) and len(value) == 1 and store.controls(value[0]):
        enabled = True
        ipc.reply(rid, [state, key if server else "", count])
    else:
        ipc.reply(rid, None)


def wake(ctx, handle):
    pass  # The periodic callback drains the watch and partial bodies.


def receive(req, body):
    global job, sender
    if req.header("host") not in ("192.168.4.1", "192.168.4.1:80"):
        req.reply(403, b"Use 192.168.4.1")
    elif req.method == "GET" and req.path == "/":
        req.reply(200, PAGE, content_type="text/html; charset=utf-8")
    elif req.method != "POST" or req.path != "/send":
        req.reply(404, b"Not found")
    elif req.header("origin") != "http://192.168.4.1":
        req.reply(403, b"Open the badge page")
    elif job or sender or (last is not None and time.ticks_diff(time.ticks_ms(), last) < 5000):
        req.reply(429, b"Wait five seconds")
    else:
        try:
            data = json.loads(body)
            if type(data) is not list or len(data) != 2 or not all(type(s) is str for s in data):
                raise ValueError()
            sub = "".join("%02x" % n for n in os.urandom(8))
            job = store.mail_append(data[0], data[1], sub)
            sender = req
        except ValueError:
            req.reply(400, BAD_TEXT)
        except OSError as e:
            if e.args and e.args[0] == 22:  # EINVAL: the store's limits, in bytes
                req.reply(400, BAD_TEXT)
            else:
                req.reply(503, b"Inbox busy, try again")


def serve():
    for event in znet.events(watch):
        if event.kind == znet.REQUEST and event.source is server:
            try:
                requests.append((event.value, bytearray(), time.ticks_ms()))
            except MemoryError:
                event.value.close()  # it is off the queue: nothing else will answer
    for item in requests[:]:
        req, body, began = item
        try:
            if time.ticks_diff(time.ticks_ms(), began) > 5000:
                req.close()
            else:
                buf = bytearray(256)
                n = req.readinto(buf)
                if n is None:
                    continue
                if n:
                    # reply() needs the whole body read first: keep a little
                    # over the limit and drop the rest.
                    if len(body) <= BODY_MAX:
                        try:
                            body.extend(memoryview(buf)[:n])
                        except MemoryError:
                            # The chunk is gone, and the text would be cut.
                            req.close()
                            requests.remove(item)
                    continue
                if len(body) > BODY_MAX:
                    req.reply(413, b"Too long")
                else:
                    receive(req, bytes(body))
        except (OSError, ValueError, UnicodeError):
            req.close()
        requests.remove(item)


def look():
    global state
    try:
        info = znet.info()
    except OSError:
        return  # ask again
    if info["mode"] != znet.MODE_HOTSPOT or info["phase"] != znet.PHASE_UP:
        state = "Hotspot down. A to stop"
    elif state == "Hotspot down. A to stop":
        state = "Hotspot active"


def tick(ctx, handle):
    try:
        step()
    except MemoryError:
        pass  # the next tick goes on


def step():
    global store, job, radio, watch, server, key, state, tries, sender, answer, count, last
    if store is None:
        # Only after EV_STORE: an earlier import would search the public
        # volume from core 1, which has no lock.
        if not given:
            return
        import zeniba_ctfstore
        store = zeniba_ctfstore
    if not enabled:
        return
    if job:
        try:
            saved = store.result(job)
            code, msg = 200, b"Delivered"
            if saved:
                count += 1
                last = time.ticks_ms()
        except MemoryError:
            return  # ask again
        except OSError as e:
            if not e.args or e.args[0] == 11:  # no memory, or not done yet
                return
            if sender is None:
                raise
            code, msg = 503, b"Inbox full or unavailable"
        answer = (code, msg)
        job = 0
    if sender is not None:
        try:
            sender.reply(*answer)
        except OSError:
            pass
        sender = None  # after a MemoryError the next tick replies again
    if server:
        look()
        serve()
        return
    if tries >= START_TICKS:
        state = "Start failed. A to stop"
        return
    tries += 1
    try:
        if watch is None:
            job = store.mail_limit(True, 50)
            watch = znet.watch(wake)
            state = "Starting Wi-Fi"
            return
        if radio is None:
            radio = znet.claim_radio(takeover=True)
        if not key:
            password = "".join("abcdefghijkmnpqrstuvwxyz23456789"[n & 31] for n in os.urandom(12))
            radio.hotspot("ParcelDesk-7", key=password, channel=9)
            key = password
            return
        info = znet.info()
        if info["mode"] == znet.MODE_HOTSPOT and info["phase"] == znet.PHASE_UP:
            server = znet.http_listen(80, 4)
            state = "Hotspot active"
    except OSError as e:
        if e.args and e.args[0] not in (11, 16):
            state = "Radio error %d" % e.args[0]
            tries = START_TICKS


def start(ctx):
    if ipc.register("minimail", status) != ipc.OK:
        return z.EXIT
    z.after(200, tick, 200)


def on_event(ctx, kind, arg):
    global given
    if kind == 0x4230 and arg == 0:  # EV_STORE: the store is in the module cache
        given = True
