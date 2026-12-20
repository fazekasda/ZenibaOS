# SPDX-License-Identifier: Apache-2.0
#
# Walk-up service (N79). Claims the radio with takeover, starts a hotspot
# (open unless KEY is a string), and once the access point is up binds plain
# HTTP port 80, enables the local portal when PORTAL is true and advertises
# the page. The status screen shows the open or protected state, the direct
# URL, the portal state and the control owner. Stop, from Processes, closes
# the listener, cancels the timer, releases the claim so the saved network is
# restored, and unwatches. Link loss closes the listener and the portal.
#
# The screen is drawn through an sh object the shell hands over with attach(sh)
# (fill and text, as zeniba_shell.py provides them). Without attach nothing is
# drawn, so the app runs headless in the host tests.
import _zeniba as z
import znet

SSID = "Tufty"
# None selects an open network for walk-up users. A string of 8 to 63
# printable ASCII characters selects protected mode; an explicit empty string
# is refused by the radio and never becomes an open network. The app never
# shows the key.
KEY = None
PORTAL = True
PORT = 80
CLIENTS = 4
TICK_MS = 1000
PATH = "/"
SERVICE_NAME = "Tufty"
LOCAL_URL = "http://192.168.4.1/"

# Host errno numbers (Linux, as MicroPython reports them).
EPERM = 1
ENODEV = 19
EBUSY = 16
EADDRINUSE = 98

# Display geometry and RGB565 palette of zeniba_ui.py.
W = 160
H = 120
X = 2
CANVAS = 0x0064
PANEL = 0x116C
RULE = 0x2AB2
TEXT = 0xF7BF
SOFT = 0xA5FC
FOCUS = 0x47BD
KEY_COLOR = 0xFE8B
DANGER = 0xFBAD

S = {
    "radio": None,
    "server": None,
    "timer": None,
    "op": None,
    "sh": None,
    "want": True,
    "keymode": "open",
    "portal": "off",
    "phase": "idle",
    "owner": "",
    "note": "",
    "ticks": 0,
}

PAGE_HEAD = (
    "<!doctype html><meta charset=utf-8><h1>Tufty</h1>"
    "<p>%s</p><p>Control: %s</p>"
)


def errno_of(err):
    return err.args[0] if err.args else 0


def start(ctx):
    S["want"] = PORTAL
    S["keymode"] = "open" if KEY is None else "protected"
    S["phase"] = "starting"
    S["note"] = ""
    try:
        radio = znet.claim_radio(takeover=True)
    except OSError as err:
        S["phase"] = "busy" if errno_of(err) == EBUSY else "failed"
        S["note"] = "Radio claim refused"
        return
    S["radio"] = radio
    S["owner"] = "walk-up app"
    try:
        radio.hotspot(SSID, key=KEY)
    except (OSError, ValueError):
        release_claim()
        S["phase"] = "failed"
        S["note"] = "Hotspot refused"
        return
    znet.watch(ready)
    S["timer"] = z.after(TICK_MS, tick, TICK_MS)


def ready(ctx, handle):
    for source, kind, value, error in znet.events(handle):
        if source == znet.SOURCE_LINK:
            if value[1] == znet.PHASE_UP:
                on_ap_up()
            else:
                on_ap_down()
        elif kind == znet.REQUEST:
            handle_request(value)
        elif kind == znet.CLOSED and source is S["server"]:
            S["server"] = None
            S["op"] = None
            S["portal"] = "off"


def on_ap_up():
    if S["server"] is not None or S["phase"] == "released":
        return
    try:
        srv = znet.http_listen(port=PORT, clients=CLIENTS)
    except OSError:
        S["phase"] = "failed"
        S["note"] = "Port 80 is busy"
        return
    S["server"] = srv
    S["phase"] = "up"
    S["note"] = ""
    try:
        srv.advertise(SERVICE_NAME, "_http._tcp")
    except OSError:
        S["note"] = "Advertise refused"
    set_portal(S["want"])


def on_ap_down():
    if S["phase"] == "released":
        return
    close_server()
    S["phase"] = "down"
    S["note"] = "Link lost"


def close_server():
    srv = S["server"]
    S["server"] = None
    S["op"] = None
    S["portal"] = "off"
    if srv is not None:
        try:
            srv.close()
        except OSError:
            pass


def set_portal(want):
    # Enabling or disabling is one queued request; poll_portal() reads it.
    # A request still pending is never replaced, so the wanted state changes
    # only when a new request is actually queued.
    srv = S["server"]
    if srv is None:
        S["want"] = want
        S["portal"] = "off"
        return
    if S["op"] is not None:
        S["note"] = "Portal busy"
        return
    S["want"] = want
    try:
        S["op"] = srv.portal(PATH if want else None)
        S["portal"] = "pending"
    except OSError:
        S["portal"] = "failed"
        S["note"] = "Portal refused"


def toggle_portal():
    set_portal(not S["want"])


def press_a():
    # Key A on the walk-up screen. The portal changes only while the listener
    # is up; the result shows on the next tick.
    if S["phase"] == "up":
        toggle_portal()
    draw()


def poll_portal():
    op = S["op"]
    if op is None or not op.done():
        return
    S["op"] = None
    try:
        op.result()
        S["portal"] = "on" if S["want"] else "off"
    except OSError:
        S["portal"] = "failed"
        S["note"] = "Portal failed"
    try:
        op.close()
    except OSError:
        pass


def release_claim():
    radio = S["radio"]
    S["radio"] = None
    if radio is None:
        return True
    try:
        radio.release()
    except OSError:
        S["owner"] = "release failed"
        return False
    S["owner"] = "saved network"
    return True


def stop():
    # Processes stop. Idempotent: a second stop finds nothing to do.
    if S["phase"] == "released":
        return
    if S["timer"] is not None:
        try:
            z.cancel(S["timer"])
        except OSError:
            pass
        S["timer"] = None
    close_server()
    try:
        znet.unwatch()
    except OSError:
        pass
    ok = release_claim()
    S["phase"] = "released"
    S["note"] = "" if ok else "Cleanup failed"
    draw()


def handle_request(req):
    try:
        method = req.method
        path = req.path
    except OSError:
        return
    if method == "GET" and path == "/":
        mode = "Protected network" if S["keymode"] == "protected" else "Open network"
        body = (PAGE_HEAD % (mode, S["owner"])).encode()
        try:
            req.reply(200, body, content_type="text/html; charset=utf-8")
        except OSError:
            pass
        return
    try:
        if path == "/":
            req.reply(405, b"", content_type=None)
        else:
            req.reply(404, b"Missing", content_type="text/plain")
    except OSError:
        pass


def tick(ctx, handle):
    S["ticks"] += 1
    poll_portal()
    draw()


def attach(sh):
    S["sh"] = sh


def draw():
    sh = S["sh"]
    if sh is not None:
        render(sh)
        sh.present()


def clip(s, cols=26):
    return s if len(s) <= cols else s[:cols]


def render(sh):
    sh.fill(0, 0, W, H, CANVAS)
    sh.fill(0, 0, W, 11, PANEL)
    sh.text(X, 2, "WALK-UP", TEXT, 1)
    sh.text(W - X - 6 * len(S["phase"]), 2, S["phase"], SOFT, 1)
    sh.fill(0, 11, W, 1, RULE)
    if S["keymode"] == "protected":
        net, net_color = "Protected network", FOCUS
    else:
        net, net_color = "Open network", KEY_COLOR
    url = LOCAL_URL if S["phase"] == "up" else "-"
    rows = (
        ("NETWORK", net, net_color),
        ("ADDRESS", url, TEXT),
        ("PORTAL", S["portal"], TEXT),
        ("CONTROL", S["owner"] or "none", TEXT),
    )
    y = 15
    for label, value, color in rows:
        sh.text(X, y, label, SOFT, 1)
        sh.text(X, y + 9, clip(value), color, 1)
        y += 22
    if S["note"]:
        sh.text(X, 100, clip(S["note"]), DANGER, 1)
    sh.fill(0, 109, W, 11, PANEL)
    sh.text(X, 111, "A PORTAL", KEY_COLOR, 1)
