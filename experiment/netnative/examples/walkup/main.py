# SPDX-License-Identifier: Apache-2.0
#
# Walk-up service (N79). Claims the radio with takeover, starts a hotspot
# (open unless KEY is a string), and once the access point is up binds plain
# HTTP port 80, enables the local portal when PORTAL is true and advertises
# the page. The status screen shows the open or protected state, the direct
# URL, the portal state and the control owner.
#
# Every teardown runs through unwind(): cancel the timer, close the listener
# (which tears down the portal and the advertisement), unwatch, and release
# the claim, which stops the hotspot and restores the saved network. A failed
# release is retried once; a second failure keeps the claim recorded and asks
# for the recovery reboot instead of reporting "released".
#
# Processes stop is not visible to apps: the shell's teardown does not call
# stop() today. Wiring that call (or the native znr_owner_stopped() hook it
# belongs beside) is the N80 gap recorded in examples/walkup/README.md. The
# stop() function is the single cleanup path for when it is wired.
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
RECOVERY_NOTE = "Reboot needed: release failed"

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
    "watching": False,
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
        finish("failed", "Hotspot refused")
        return
    try:
        znet.watch(ready)
    except OSError:
        finish("failed", "Watch refused")
        return
    S["watching"] = True
    try:
        S["timer"] = z.after(TICK_MS, tick, TICK_MS)
    except OSError:
        finish("failed", "Timer refused")


def torn_down():
    # Once unwind() has run, nothing may open a listener or change the phase.
    # The batch of events may still hold events queued before the teardown.
    return S["phase"] in ("released", "failed", "reboot")


def ready(ctx, handle):
    for source, kind, value, error in znet.events(handle):
        if torn_down():
            break
        if source == znet.SOURCE_LINK:
            if value[1] == znet.PHASE_UP:
                on_ap_up()
            else:
                on_ap_down()
        elif kind == znet.REQUEST:
            handle_request(value)
        elif kind == znet.CLOSED and source is S["server"]:
            listener_lost("Listener closed")


def on_ap_up():
    if S["server"] is not None or torn_down():
        return
    try:
        srv = znet.http_listen(port=PORT, clients=CLIENTS)
    except OSError:
        # Design unwind rule: a failed setup releases the claim, which stops
        # the access point, instead of leaving it up.
        finish("failed", "Port 80 is busy")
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
    if torn_down():
        return
    close_server()
    S["phase"] = "down"
    S["note"] = "Link lost"


def listener_lost(note):
    # The listener went away without a request from the app. The URL and the
    # portal are no longer served, so the screen leaves "up".
    drop_op()
    S["server"] = None
    S["portal"] = "off"
    S["phase"] = "down"
    S["note"] = note


def drop_op():
    op = S["op"]
    S["op"] = None
    if op is not None:
        try:
            op.close()
        except OSError:
            pass


def close_server():
    srv = S["server"]
    S["server"] = None
    drop_op()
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
    # The claim stays recorded until a release succeeds. One retry; a second
    # failure is not reported as released: the app asks for the recovery
    # reboot and keeps the claim recorded.
    radio = S["radio"]
    if radio is None:
        return True
    for attempt in (1, 2):
        try:
            radio.release()
        except OSError:
            continue
        S["radio"] = None
        S["owner"] = "saved network"
        return True
    request_recovery()
    return False


def request_recovery():
    # The binding exposes no reboot request to apps yet. The native service
    # requests the reboot itself after a failed cleanup; where a request hook
    # exists it is called here. See examples/walkup/README.md.
    hook = getattr(znet, "request_reboot", None)
    if hook is not None:
        hook()


def unwind():
    # Every teardown path. Idempotent: a step that is already done does
    # nothing. Returns False when the claim could not be released.
    if S["timer"] is not None:
        try:
            z.cancel(S["timer"])
        except OSError:
            pass
        S["timer"] = None
    close_server()
    if S["watching"]:
        S["watching"] = False
        try:
            znet.unwatch()
        except OSError:
            pass
    return release_claim()


def finish(phase, note):
    ok = unwind()
    if not ok:
        phase, note = "reboot", RECOVERY_NOTE
    S["phase"] = phase
    S["note"] = note
    draw()


def stop():
    # Processes stop (see the module comment on the wiring gap). A second
    # stop after a clean release does nothing.
    if S["phase"] == "released":
        return
    finish("released", "")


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
