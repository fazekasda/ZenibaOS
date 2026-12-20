# SPDX-License-Identifier: Apache-2.0
# N79: the walk-up example app (experiment/netnative/examples/walkup/main.py)
# on the zeniba-walkup unix port. The app's znet, _zeniba and display seams
# are replaced by recording stubs installed in sys.modules before the import,
# so the cases exercise the app's own state machine: claim, hotspot, listener,
# portal enable and disable, link loss, listener close, stop, release retry
# and recovery, and the refusals with their unwind. Prints "case_<name>: ok"
# for each passing case and "walkup: ok" last; a failing case prints
# "FAIL <name>: <reason>".
import sys

BASE = sys.argv[1]
if sys.implementation._build != "zeniba-walkup":
    raise SystemExit("wrong port: " + sys.implementation._build)
sys.path.insert(0, BASE)

EPERM = 1
ENODEV = 19
EBUSY = 16
EADDRINUSE = 98
PROTECTED_KEY = "correct horse 1"


class Module:
    pass


# ---- stub znet ----

calls = []
events = []
FAIL = {}
claims = {"last": None}


class Radio:
    def __init__(self):
        self.released = False

    def hotspot(self, ssid, key=None):
        calls.append(("hotspot", ssid, key))
        if key == "":
            raise ValueError("empty key")
        if FAIL.get("hotspot"):
            raise OSError(FAIL["hotspot"])

    def release(self):
        calls.append(("release",))
        n = FAIL.get("release_fail", 0)
        if n > 0:
            FAIL["release_fail"] = n - 1
            raise OSError(EPERM)
        self.released = True


class PortalOp:
    def __init__(self, path):
        self.path = path
        self.closed = False

    def done(self):
        return True

    def result(self):
        if FAIL.get("portal_result"):
            raise OSError(EADDRINUSE)

    def close(self):
        self.closed = True
        calls.append(("op_close",))


class Server:
    def __init__(self, port, clients):
        self.port = port
        self.clients = clients

    def advertise(self, name, service_type):
        calls.append(("advertise", name, service_type))
        if FAIL.get("advertise"):
            raise OSError(ENODEV)

    def portal(self, path="/"):
        calls.append(("portal", path))
        if path is not None and FAIL.get("portal_refused"):
            raise OSError(EBUSY)
        return PortalOp(path)

    def close(self):
        calls.append(("close",))


znet = Module()
znet.SOURCE_LINK = "link"
znet.PHASE_UP = 1
znet.PHASE_DOWN = 0
znet.REQUEST = 2
znet.CLOSED = 3
znet.servers = []
znet.watched = []


def claim_radio(takeover=False):
    calls.append(("claim", takeover))
    if FAIL.get("claim"):
        raise OSError(FAIL["claim"])
    radio = Radio()
    claims["last"] = radio
    return radio


def watch(cb):
    calls.append(("watch",))
    if FAIL.get("watch"):
        raise OSError(ENODEV)
    znet.watched.append(cb)


def unwatch():
    calls.append(("unwatch",))


def request_reboot():
    calls.append(("reboot",))


def events_of(handle):
    out = list(events)
    del events[:]
    return out


def http_listen(port, clients):
    calls.append(("listen", port, clients))
    if FAIL.get("listen"):
        raise OSError(FAIL["listen"])
    if FAIL.get("listen_once"):
        FAIL["listen_once"] = 0
        raise OSError(EADDRINUSE)
    srv = Server(port, clients)
    znet.servers.append(srv)
    return srv


znet.claim_radio = claim_radio
znet.watch = watch
znet.unwatch = unwatch
znet.request_reboot = request_reboot
znet.events = events_of
znet.http_listen = http_listen
sys.modules["znet"] = znet

# ---- stub _zeniba timers ----

timers = {"next": 1, "live": {}}
zeniba = Module()


def after(ms, fn, period):
    calls.append(("after",))
    if FAIL.get("after"):
        raise OSError(ENODEV)
    tid = timers["next"]
    timers["next"] += 1
    timers["live"][tid] = (fn, period)
    return tid


def cancel(tid):
    if tid not in timers["live"]:
        raise OSError(EPERM)
    del timers["live"][tid]
    calls.append(("cancel",))


zeniba.after = after
zeniba.cancel = cancel
sys.modules["_zeniba"] = zeniba

import main as app  # noqa: E402


# ---- helpers ----

class Req:
    def __init__(self, method, path):
        self.method = method
        self.path = path
        self.replies = []

    def reply(self, code, body, content_type=None):
        self.replies.append((code, body))


class Recorder:
    def __init__(self):
        self.ops = []
        self.presented = 0

    def fill(self, x, y, w, h, color):
        self.ops.append(("fill", x, y, w, h, color))

    def text(self, x, y, s, color=0, scale=1):
        self.ops.append(("text", x, y, s, color, scale))

    def present(self):
        self.presented += 1

    def strings(self):
        return [op[3] for op in self.ops if op[0] == "text"]


FRESH = {
    "radio": None, "watching": False, "server": None, "timer": None,
    "op": None, "sh": None, "want": True, "keymode": "open", "portal": "off",
    "phase": "idle", "owner": "", "note": "", "ticks": 0,
}


def reset(portal=True, key=None):
    del calls[:]
    del events[:]
    FAIL.clear()
    timers["live"].clear()
    del znet.watched[:]
    del znet.servers[:]
    claims["last"] = None
    app.S.clear()
    app.S.update(dict(FRESH))
    app.PORTAL = portal
    app.KEY = key


def check(cond, what):
    if not cond:
        raise AssertionError(what)


def count(name):
    return len([c for c in calls if c[0] == name])


def link(phase):
    events.append((znet.SOURCE_LINK, None, ("ap", phase), 0))
    znet.watched[-1](None, None)


def closed_event():
    events.append((znet.servers[-1], znet.CLOSED, None, 0))
    znet.watched[-1](None, None)


def request(method, path):
    req = Req(method, path)
    events.append((znet.servers[-1], znet.REQUEST, req, 0))
    znet.watched[-1](None, None)
    return req


def tick():
    for tid in list(timers["live"]):
        fn, period = timers["live"][tid]
        fn(None, None)


def up(portal=True, key=None):
    reset(portal=portal, key=key)
    app.start(None)
    link(znet.PHASE_UP)


def render_strings():
    rec = Recorder()
    app.attach(rec)
    app.draw()
    return rec.strings(), rec


def case_open_portal_on():
    up()
    check(("claim", True) in calls, "claim with takeover")
    check(("hotspot", "Tufty", None) in calls, "open hotspot")
    check(("listen", 80, 4) in calls, "listener on plain HTTP 80")
    check(("advertise", "Tufty", "_http._tcp") in calls, "advertise")
    check(("portal", "/") in calls, "portal enabled at /")
    tick()
    check(app.S["portal"] == "on", "portal on after poll")
    check(app.S["phase"] == "up", "phase up")
    check(app.S["owner"] == "walk-up app", "control owner")
    req = request("GET", "/")
    check(req.replies and req.replies[0][0] == 200, "page served")
    check(b"Open network" in req.replies[0][1], "page shows open")
    strings, rec = render_strings()
    check("Open network" in strings, "screen open state")
    check(app.LOCAL_URL in strings, "screen direct URL")
    check("walk-up app" in strings, "screen control owner")
    check("on" in strings, "screen portal state")
    check(rec.presented == 1, "screen presented once")


def case_portal_disabled():
    up(portal=False)
    check(("portal", "/") not in calls, "no portal enable when disabled")
    tick()
    check(app.S["portal"] == "off", "portal off")
    req = request("GET", "/hotspot-detect.html")
    check(req.replies and req.replies[0][0] == 404, "probe not intercepted")
    req = request("GET", "/")
    check(req.replies and req.replies[0][0] == 200, "direct URL still served")
    strings, _ = render_strings()
    check("off" in strings, "screen shows portal off")
    check(app.LOCAL_URL in strings, "direct URL shown with portal off")


def case_toggle_portal():
    up()
    tick()
    app.press_a()
    check(("portal", None) in calls, "press A disables portal")
    tick()
    check(app.S["portal"] == "off", "portal off after disable")
    app.press_a()
    tick()
    check(app.S["portal"] == "on", "press A enables portal again")
    check(count("portal") == 3, "one enable, one disable, one enable")
    # While a request is pending a second press is refused, not queued.
    app.press_a()
    app.press_a()
    check(app.S["note"] == "Portal busy", "second press while pending")
    check(count("portal") == 4, "pending press queued nothing")


def case_protected_key():
    up(key=PROTECTED_KEY)
    check(("hotspot", "Tufty", PROTECTED_KEY) in calls, "protected hotspot")
    tick()
    req = request("GET", "/")
    body = req.replies[0][1]
    check(b"Protected network" in body, "page shows protected")
    check(PROTECTED_KEY.encode() not in body, "page never shows the key")
    strings, _ = render_strings()
    check("Protected network" in strings, "screen protected state")
    check(not any(PROTECTED_KEY in s for s in strings), "screen never shows the key")


def case_refused_empty_key():
    reset(key="")
    app.start(None)
    check(app.S["phase"] == "failed", "empty key fails")
    check(app.S["note"] == "Hotspot refused", "refusal shown")
    check(("hotspot", "Tufty", "") in calls, "hotspot asked with empty key")
    check(count("release") == 1, "claim released after refusal")
    check(app.S["radio"] is None, "no radio kept")
    check(not znet.watched, "no watch after a refused hotspot")
    check(not znet.servers, "no listener after refusal")


def case_stop_processes():
    up()
    tick()
    radio = claims["last"]
    app.stop()
    check(("close",) in calls, "listener closed on stop")
    check(count("release") == 1, "claim released once")
    check(radio is not None and radio.released, "stub radio saw the release")
    check(app.S["radio"] is None, "claim cleared after a clean release")
    check(("unwatch",) in calls, "unwatched")
    check(("cancel",) in calls, "timer cancelled")
    check(not timers["live"], "no live timer")
    check(app.S["owner"] == "saved network", "saved network restored")
    check(app.S["portal"] == "off", "portal off after stop")
    check(app.S["phase"] == "released", "released phase")
    check(app.S["note"] == "", "clean release has no note")
    strings, _ = render_strings()
    check("saved network" in strings, "screen shows saved network")
    before = len(calls)
    app.stop()
    check(len(calls) == before, "second stop makes no calls")
    check(count("release") == 1, "second stop releases nothing")
    check(count("unwatch") == 1, "second stop unwatches nothing")
    check(app.S["phase"] == "released", "second stop keeps released")


def case_release_failure():
    up()
    FAIL["release_fail"] = 2
    radio = claims["last"]
    app.stop()
    check(count("release") == 2, "release retried once, then given up")
    check(app.S["radio"] is radio, "claim kept until a release succeeds")
    check(not radio.released, "stub radio not released")
    check(count("reboot") == 1, "recovery reboot requested")
    check(app.S["phase"] == "reboot", "reboot phase, not released")
    check(app.S["note"] == app.RECOVERY_NOTE, "reboot note")
    check(app.S["owner"] == "walk-up app", "claim still shown as held")
    check(("close",) in calls, "listener still closed")
    check(not timers["live"], "timer still cancelled")
    strings, _ = render_strings()
    check("reboot" in strings, "screen shows reboot phase")
    app.stop()
    check(count("release") == 3, "a second stop retries the release once")
    check(radio.released, "the retry that works releases the claim")
    check(app.S["phase"] == "released", "second stop ends released")
    check(app.S["radio"] is None, "claim cleared once released")
    check(count("reboot") == 1, "no second recovery request after a clean release")


def case_release_retry():
    up()
    FAIL["release_fail"] = 1
    radio = claims["last"]
    app.stop()
    check(count("release") == 2, "one failed attempt, one retry")
    check(radio.released, "retry released the claim")
    check(count("reboot") == 0, "no recovery when the retry works")
    check(app.S["phase"] == "released", "released after retry")
    check(app.S["radio"] is None, "claim cleared after retry")


def case_busy_claim():
    reset()
    FAIL["claim"] = EBUSY
    app.start(None)
    check(app.S["phase"] == "busy", "busy phase")
    check(not any(c[0] == "hotspot" for c in calls), "no hotspot on busy radio")
    check(not znet.watched, "no watch on busy radio")
    strings, _ = render_strings()
    check("busy" in strings, "screen busy phase")


def case_port_busy():
    reset()
    FAIL["listen"] = EADDRINUSE
    app.start(None)
    link(znet.PHASE_UP)
    check(app.S["phase"] == "failed", "failed phase")
    check(app.S["note"] == "Port 80 is busy", "port busy note")
    check(count("portal") == 0, "no portal without a listener")
    check(count("release") == 1, "design unwind: the claim is released")
    check(app.S["radio"] is None, "no claim kept after the unwind")
    check(app.S["owner"] == "saved network", "saved network after the unwind")
    check(count("unwatch") == 1, "watch removed by the unwind")
    before = len(calls)
    app.stop()
    check(len(calls) == before, "stop after the unwind makes no calls")


def case_watch_refused():
    reset()
    FAIL["watch"] = 1
    app.start(None)
    check(app.S["phase"] == "failed", "failed phase on watch refusal")
    check(app.S["note"] == "Watch refused", "watch refusal note")
    check(count("release") == 1, "hotspot unwound after watch refusal")
    check(app.S["radio"] is None, "no claim kept")
    check(not timers["live"], "no timer started")


def case_timer_refused():
    reset()
    FAIL["after"] = 1
    app.start(None)
    check(app.S["phase"] == "failed", "failed phase on timer refusal")
    check(app.S["note"] == "Timer refused", "timer refusal note")
    check(count("unwatch") == 1, "watch removed after timer refusal")
    check(count("release") == 1, "hotspot unwound after timer refusal")


def case_link_loss_restores():
    up()
    tick()
    link(znet.PHASE_DOWN)
    check(("close",) in calls, "link loss closes listener")
    check(app.S["portal"] == "off", "portal off after link loss")
    check(app.S["phase"] == "down", "down phase")
    check(app.S["note"] == "Link lost", "link loss note")
    link(znet.PHASE_UP)
    check(count("listen") == 2, "listener rebuilt on link up")
    check(count("portal") == 2, "portal re-enabled after rebuild")
    tick()
    check(app.S["portal"] == "on", "portal on again")


def case_listener_closed():
    up()
    tick()
    app.press_a()
    op = app.S["op"]
    check(op is not None, "a portal request is pending")
    closed_event()
    check(app.S["server"] is None, "listener forgotten")
    check(app.S["phase"] == "down", "phase leaves up")
    check(app.S["note"] == "Listener closed", "closed note")
    check(app.S["portal"] == "off", "portal off")
    check(app.S["op"] is None, "pending op dropped")
    check(op.closed, "pending op closed")
    strings, _ = render_strings()
    check(app.LOCAL_URL not in strings, "URL not shown after close")
    app.press_a()
    check(count("portal") == 2, "no portal request without a listener")


def case_link_down_drops_op():
    up()
    app.press_a()
    op = app.S["op"]
    link(znet.PHASE_DOWN)
    check(op.closed, "link loss closes the pending op")
    check(app.S["op"] is None, "no op kept after link loss")


def batch(*phases):
    for phase in phases:
        events.append((znet.SOURCE_LINK, None, ("ap", phase), 0))
    znet.watched[-1](None, None)


def case_stale_link_up_after_port_busy():
    # The port-busy unwind releases the claim; a LINK UP later in the same batch
    # must not open a listener or set phase up.
    reset()
    FAIL["listen_once"] = 1
    app.start(None)
    batch(znet.PHASE_UP, znet.PHASE_UP)
    check(count("listen") == 1, "second link up in the batch opens no listener")
    check(app.S["server"] is None, "no listener after the unwind")
    check(app.S["phase"] == "failed", "phase stays failed")
    check(app.S["radio"] is None, "claim stays released")
    check(count("release") == 1, "one release only")


def case_stale_link_down_after_reboot():
    # The reboot phase must survive a LINK DOWN that was queued before the
    # release failed.
    up()
    FAIL["release_fail"] = 2
    app.stop()
    check(app.S["phase"] == "reboot", "reboot phase after failed release")
    batch(znet.PHASE_DOWN)
    check(app.S["phase"] == "reboot", "LINK DOWN keeps the reboot phase")
    check(app.S["note"] == app.RECOVERY_NOTE, "reboot note kept")
    check(app.S["radio"] is not None, "claim still held")
    check(count("close") == 1, "no second close")


def case_stale_link_up_after_reboot():
    # Release failure and a busy port in one batch: the LINK UP that follows
    # must not open a listener while the claim is still held.
    reset()
    FAIL["listen_once"] = 1
    FAIL["release_fail"] = 2
    app.start(None)
    radio = claims["last"]
    batch(znet.PHASE_UP, znet.PHASE_UP)
    check(count("listen") == 1, "no listener opened after the reboot phase")
    check(app.S["server"] is None, "no listener kept")
    check(app.S["phase"] == "reboot", "reboot phase kept")
    check(app.S["radio"] is radio, "claim still held and recorded")


def case_portal_refused():
    reset()
    FAIL["portal_refused"] = 1
    app.start(None)
    link(znet.PHASE_UP)
    check(app.S["portal"] == "failed", "refused enable shows failed")
    check(app.S["note"] == "Portal refused", "refused note")
    check(app.S["server"] is not None, "listener still serves after refusal")
    req = request("GET", "/")
    check(req.replies and req.replies[0][0] == 200, "direct URL served after refusal")


def case_portal_result_failure():
    up()
    tick()
    app.press_a()
    FAIL["portal_result"] = 1
    tick()
    check(app.S["portal"] == "failed", "portal result failure shown")
    check(app.S["note"] == "Portal failed", "portal failure note")


def case_render_without_shell():
    reset()
    app.draw()
    check(app.S["sh"] is None, "no shell attached")
    rec = Recorder()
    app.attach(rec)
    app.render(rec)
    check(rec.ops and rec.ops[0][0] == "fill", "first draw paints the canvas")


CASES = [
    ("open_portal_on", case_open_portal_on),
    ("portal_disabled", case_portal_disabled),
    ("toggle_portal", case_toggle_portal),
    ("protected_key", case_protected_key),
    ("refused_empty_key", case_refused_empty_key),
    ("stop_processes", case_stop_processes),
    ("release_failure", case_release_failure),
    ("release_retry", case_release_retry),
    ("busy_claim", case_busy_claim),
    ("port_busy", case_port_busy),
    ("watch_refused", case_watch_refused),
    ("timer_refused", case_timer_refused),
    ("link_loss_restores", case_link_loss_restores),
    ("listener_closed", case_listener_closed),
    ("link_down_drops_op", case_link_down_drops_op),
    ("stale_link_up_after_port_busy", case_stale_link_up_after_port_busy),
    ("stale_link_down_after_reboot", case_stale_link_down_after_reboot),
    ("stale_link_up_after_reboot", case_stale_link_up_after_reboot),
    ("portal_refused", case_portal_refused),
    ("portal_result_failure", case_portal_result_failure),
    ("render_without_shell", case_render_without_shell),
]

failed = 0
for name, fn in CASES:
    try:
        fn()
        print("case_%s: ok" % name)
    except Exception as err:  # noqa: BLE001 - report every case
        failed += 1
        print("FAIL %s: %s" % (name, err))

if failed:
    raise SystemExit(1)
print("walkup: ok")
