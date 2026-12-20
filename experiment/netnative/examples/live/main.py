# SPDX-License-Identifier: Apache-2.0
#
# Callback-based live WebSocket service for the native networking example
# (N73). A self-contained page is served on `/`, and `/ws` upgrades after the
# route and Origin checks. Each peer echoes its text and binary messages and
# receives the periodic tick. A per-peer pending queue holds messages that the
# bounded one-message output refused with EAGAIN until WRITABLE arrives; a
# fifth durable peer gets a bounded 503 refusal without evicting the others.
# Teardown closes the server and every peer on link loss or stop().
import _zeniba as z
import znet

PORT = 8080
MAX_CLIENTS = 4
TICK_MS = 1000
MAX_PENDING = 32
MAX_PENDING_BYTES = 8192
EAGAIN = 11

PAGE = (
    b"<!doctype html><meta charset=utf-8><h1>Live</h1>"
    b"<p>socket <b id=s>closed</b> tick <b id=t>0</b></p>"
    b"<input id=i value=hello><button id=a>text</button>"
    b"<button id=b>binary</button><pre id=o></pre><script>"
    b"var w,s=document.getElementById('s'),o=document.getElementById('o'),"
    b"t=document.getElementById('t');"
    b"function log(x){o.textContent=x+'\\n'+o.textContent;}"
    b"function open(){w=new WebSocket('ws://'+location.host+'/ws');"
    b"w.binaryType='arraybuffer';w.onopen=function(){s.textContent='open';};"
    b"w.onclose=function(){s.textContent='closed';setTimeout(open,1000);};"
    b"w.onmessage=function(e){if(typeof e.data=='string'){s.textContent='open';"
    b"if(e.data.indexOf('tick ')===0)t.textContent=e.data.slice(5);"
    b"log('echo '+e.data);}else{log('bin '+e.data.byteLength);}};}"
    b"document.getElementById('a').onclick=function(){"
    b"if(w&&w.readyState==1)w.send(document.getElementById('i').value);};"
    b"document.getElementById('b').onclick=function(){"
    b"if(w&&w.readyState==1){var a=new Uint8Array(8);"
    b"for(var k=0;k<8;k++)a[k]=k;w.send(a.buffer);}};open();</script>"
)

S = {"server": None, "peers": [], "timer": None, "ticks": 0}


def start(ctx):
    znet.watch(ready)
    S["timer"] = z.after(TICK_MS, tick, TICK_MS)


def ready(ctx, handle):
    for source, kind, value, error in znet.events(handle):
        if source == znet.SOURCE_LINK:
            if value[1] == znet.PHASE_UP:
                setup()
            else:
                teardown()
            continue
        if kind == znet.REQUEST:
            handle_request(value)
        elif kind == znet.TEXT:
            on_data(source, "text", value)
        elif kind == znet.BINARY:
            on_data(source, "binary", value)
        elif kind == znet.WRITABLE:
            pump(source)
        elif kind == znet.CLOSED:
            if source is S["server"]:
                S["server"] = None
            else:
                remove_peer(source)


def setup():
    if S["server"] is not None:
        return
    srv = None
    try:
        srv = znet.http_listen(port=PORT, clients=MAX_CLIENTS)
    except Exception:  # noqa: BLE001 - close what setup created, then report
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        raise
    S["server"] = srv


def teardown():
    S["peers"] = []
    srv = S["server"]
    S["server"] = None
    if srv is not None:
        try:
            srv.close()
        except OSError:
            pass


def stop():
    if S["timer"] is not None:
        try:
            z.cancel(S["timer"])
        except Exception:  # noqa: BLE001 - a spent timer is already stopped
            pass
        S["timer"] = None
    teardown()
    try:
        znet.unwatch()
    except Exception:  # noqa: BLE001 - not watching is already stopped
        pass


def handle_request(req):
    try:
        method = req.method
        path = req.path
    except OSError:
        return
    if method == "GET" and path == "/":
        try:
            req.reply(200, PAGE, content_type="text/html; charset=utf-8")
        except OSError:
            pass
        return
    if method == "GET" and path == "/ws":
        handle_ws(req)
        return
    try:
        if path == "/" or path == "/ws":
            req.reply(405, b"", content_type=None)
        else:
            req.reply(404, b"Missing", content_type="text/plain")
    except OSError:
        pass


def handle_ws(req):
    host = req.header("Host", "")
    allowed = ["http://" + host] if host else []
    origin = req.header("Origin")
    if origin is None or origin not in allowed:
        try:
            req.reply(403, b"", content_type=None)
        except OSError:
            pass
        return
    prune_closed()
    if len(S["peers"]) >= MAX_CLIENTS:
        try:
            req.reply(503, b"", content_type=None)
        except OSError:
            pass
        return
    try:
        peer = req.upgrade_websocket(path="/ws", origin=allowed)
    except OSError:
        # EAGAIN already queued 503 with Connection: close; EBADF is stale.
        return
    if peer is not None:
        S["peers"].append({"peer": peer, "pending": [], "bytes": 0})


def prune_closed():
    keep = []
    for st in S["peers"]:
        if not st["peer"].closed:
            keep.append(st)
    S["peers"] = keep


def find(peer):
    for st in S["peers"]:
        if st["peer"] is peer:
            return st
    return None


def remove_peer(peer):
    for i, st in enumerate(S["peers"]):
        if st["peer"] is peer:
            del S["peers"][i]
            return


def close_peer(st):
    st["pending"] = []
    st["bytes"] = 0
    try:
        st["peer"].close()
    except OSError:
        pass


def on_data(peer, kind, data):
    st = find(peer)
    if st is None:
        return
    queue(st, kind, data, False)


def queue(st, kind, data, optional):
    q = st["pending"]
    if len(q) >= MAX_PENDING or st["bytes"] + len(data) > MAX_PENDING_BYTES:
        if not optional:
            close_peer(st)
        return False
    q.append((kind, data))
    st["bytes"] += len(data)
    pump_state(st)
    return True


def pump(peer):
    st = find(peer)
    if st is not None:
        pump_state(st)


def send_frame(peer, kind, data):
    if kind == "text":
        peer.send_text(data)
    else:
        peer.send_bytes(data)


def pump_state(st):
    q = st["pending"]
    if not q:
        return
    kind, data = q[0]
    peer = st["peer"]
    try:
        send_frame(peer, kind, data)
    except OSError as err:
        code = err.args[0] if err.args else 0
        if code == EAGAIN:
            return
        del q[:]
        st["bytes"] = 0
        return
    q.pop(0)
    st["bytes"] -= len(data)


def tick(ctx, handle):
    if S["server"] is None:
        return
    S["ticks"] += 1
    msg = "tick %d" % S["ticks"]
    for st in list(S["peers"]):
        queue(st, "text", msg, True)
