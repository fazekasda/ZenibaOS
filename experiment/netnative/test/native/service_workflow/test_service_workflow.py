# SPDX-License-Identifier: Apache-2.0
"""N45 production-service workflow test on the host.

  micropython test_service_workflow.py <src> <fakes> <harness> <fixtures> <root>

Runs on the zeniba-netsvcwf unix port: the N45 patched shell and the
production zeniba_netsvc service, with the real station rules, Settings
binding, resolver, lwIP core, Mbed TLS, transfer table and worker handover.
Only board I/O is replaced by `_nsvctest`. A test volume holds the real
apps/clock and apps/minutely (with url.txt pointing at tls.test), a saved
network and the N36 test CA. Minutely runs as the independent worker before
networking; Clock is the foreground. The production handover gives the
worker EV_NET once before any IP address exists. Station association, DHCP
and DNS then complete against the test peers and a paced verified-TLS HTTPS
peer serves the N40 65,536-byte body while the foreground changes through
the shell's real Home and launcher paths. The test requires one GET, the
expected request bytes, the expected Minutely digest, one successful
terminal result, no second GET in the rest of the 60 s period, unchanged
worker generation and a clean shutdown.
"""
import sys

from shellkit import (A, DOWN, FG, HOME, RUNNING, WK, board, check, h, shell, volume, z)
import _nsvctest as n
import _zpvtest as zp
sys.modules["_nsvctest"] = n

SRC, FAKES, HARNESS, FIXTURES, ROOT = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]

LINK_UP = 2
HAS_ADDRESS = 32
URL = "https://tls.test:8443/paced/native-001"
EXPECT_REQ = (b"GET /paced/native-001 HTTP/1.1\r\nHost: tls.test\r\n"
              b"User-Agent: ZenibaOS-P07\r\nAccept-Encoding: identity\r\n"
              b"Connection: close\r\n\r\n")
SSID = "lab-net"
KEY = "synthetic-key-1"
WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'
OTHER = b'''import _zeniba as z
import _zeniba_board as b
import zeniba_netsvc as netsvc
OUT = [0]
PROBE = [None]


def tick(ctx, h):
    f, PROBE[0] = PROBE[0], None
    if f is not None:
        f(netsvc)


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, "OTHER", 2, 0xFFFF)
    b.present()
    OUT[0] += 1
    z.after(100, tick, 100)


def on_event(ctx, kind, arg):
    pass
'''

# _nsvctest.peer_state() indices.
(P_ACCEPTED, P0_ACTIVE, P0_READY, P0_RESPONDED, P0_OFF, P0_LEN, P0_GETS, P0_REQLEN,
 P0_BROKEN, P0_RET, P1_GETS, P1_REQLEN, P1_ACTIVE) = range(13)
# _nsvctest.handover() indices.
(H_STEPS, H_OPENED, H_OPEN_REFUSED, H_OPEN_FAILED, H_INSTALLED, H_INSTALL_FAILED,
 H_INSTALL_STALE, H_POSTS, H_POST_FULL, H_POST_STALE, H_DROPPED) = range(11)
# _nsvctest.legacy() indices.
(L_OPENED, L_REFUSED, L_OP_REFUSED, L_OP_RELEASED, L_ROLLED_BACK, L_NOTIFIED,
 L_DIRECT, L_SIGNALS, L_STALE) = range(9)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def try_import(name):
    try:
        __import__(name)
        return True
    except ImportError:
        return False


def wire_step(sh):
    """One shell loop tick with the service clock, the wire and the peer
    advanced by the same 5 ms."""
    n.set_ticks(z._ticks_ms())
    sh.step()
    n.advance(5)


def press_step(sh, mask, steps=2):
    board._press(mask)
    for _ in range(steps):
        wire_step(sh)


def select_step(sh, label):
    labels = [i.label for i in sh.items]
    if label not in labels:
        return False
    for _ in range((labels.index(label) - sh.sel) % len(labels)):
        press_step(sh, DOWN, 1)
    return sh.items[sh.sel].label == label


# ---- the native port and the excluded V1 modules ----------------------------

check(sys.implementation._build == "zeniba-netsvcwf", "runs on the zeniba-netsvcwf port")
for name in ("zeniba_net", "zeniba_netapi", "zeniba_net_device", "zeniba_p08", "zeniba_s02",
             "zeniba_net_cases", "zeniba_net_experiment", "_zeniba_net"):
    check(not try_import(name), "V1 module %s is absent and cannot be imported" % name)
import zeniba_wifi as native_wifi
import zeniba_wifiscan as native_wifiscan
import znet
import zeniba_netsvc as native_svc
check(getattr(native_wifi, "__file__", None) is None, "zeniba_wifi is the native module, not a Python file")
check(getattr(native_wifiscan, "__file__", None) is None,
      "zeniba_wifiscan is the native module, not a Python file")
check(getattr(native_svc, "__file__", None) is None, "zeniba_netsvc is the production native module")
check(native_svc.LINK_NAMES == ("off", "joining", "up", "lost", "failed"),
      "production link names")

# ---- fixtures, volume and peer ----------------------------------------------

CA = read(FIXTURES + "/ca.der")
body_expected = read(FIXTURES + "/expected.txt").split()
check(len(body_expected) == 2 and int(body_expected[0]) == 65536,
      "fixture expectation holds the 65,536-byte body")
EXPECT_DIGEST = body_expected[1].decode()

n.init()
n.vm_start()
n.set_dns_ip(b"\x0a\x00\x00\x64")  # tls.test -> the client's own netif address
n.peer_start(FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128)

files = {
    "apps/clock/main.py": read(ROOT + "/apps/clock/main.py"),
    "apps/minutely/app.json": read(ROOT + "/apps/minutely/app.json"),
    "apps/minutely/worker.py": read(ROOT + "/apps/minutely/worker.py"),
    "apps/minutely/url.txt": (URL + "\n").encode(),
    "apps/minutely/late.py": b"VALUE = 1\n",
    "apps/minutely/inner.py": b"VALUE = 2\n",
    "apps/other/main.py": OTHER,
    "wifi.json": WIFI_JSON,
    "ca.der": CA,
}
volume(files, selection=("clock", "minutely"))

# The block device runs `flash_event` on each transfer, before the mount binds it.
import rp2

flash_event = [None]


def hooked(transfer):
    def call(self, *args):
        if flash_event[0] is not None:
            flash_event[0]()
        return transfer(self, *args)

    return call


rp2.Flash.readblocks = hooked(rp2.Flash.readblocks)
rp2.Flash.writeblocks = hooked(rp2.Flash.writeblocks)

# ---- boot: worker before networking, then the foreground --------------------

sh = shell()
check(read("/system/ca.der") == CA, "volume holds /system/ca.der")
check(read("/system/wifi.json") == WIFI_JSON, "volume holds /system/wifi.json")
check(read("/system/apps/minutely/url.txt") == (URL + "\n").encode(),
      "Minutely url.txt points at the tls.test peer")
check(read("/system/apps/clock/main.py") == files["apps/clock/main.py"],
      "volume holds the real apps/clock")
check(read("/system/apps/minutely/worker.py") == files["apps/minutely/worker.py"],
      "volume holds the real apps/minutely")
check(sh.mode == "app" and sh.fg_label == "clock" and sh.wk_label == "Minutely",
      "boot launched Minutely as the worker and clock as the foreground")
check(z.phase(WK) == RUNNING and z.phase(FG) == RUNNING, "both slots are running")
wk_gen = z.occupant(WK)
check(wk_gen != 0 and z.occupant(FG) != 0, "worker and foreground generations")
check(sh.svc is not None and sh.zn is native_svc, "the shell started the production zeniba_netsvc")
check(n.running() is True and n.stats()[1] == 1 and n.stats()[2] == 0,
      "the production service is running after one start")
cache = z.modules(WK)
wmod = cache.get("worker") if cache is not None else None
check(wmod is not None and wmod.S["net"] is None, "no network facade before the handover")
check(wmod is not None and len(wmod.STARTS) == 0, "Minutely has not started a fetch yet")
hs = n.handover()
check(hs[H_OPENED] == 0 and hs[H_INSTALLED] == 0 and hs[H_POSTS] == 0,
      "handover has not run before a service poll")

# Poll the shell without pumping the wire: the service is up, but association
# and DHCP are still in flight, so no IP address exists yet. The handover must
# deliver EV_NET once to the worker generation regardless.
delivered = False
for _ in range(20):
    n.set_ticks(z._ticks_ms())
    sh.step()
    cache = z.modules(WK)
    wmod = cache.get("worker") if cache is not None else None
    if wmod is not None and wmod.S["net"] is not None:
        delivered = True
        break
check(delivered, "the production handover delivered EV_NET to the worker")
hs = n.handover()
check(hs[H_INSTALLED] == 1, "the facade was installed once on the worker dispatcher")
check(hs[H_POSTS] == 1 and hs[H_POST_FULL] == 0 and hs[H_POST_STALE] == 0,
      "EV_NET was posted exactly once")
check(hs[H_OPEN_REFUSED] == 0 and hs[H_OPEN_FAILED] == 0 and hs[H_INSTALL_STALE] == 0,
      "the install operation was clean")
check(cache is not None and cache.get("zeniba_net") is not None
      and cache.get("zeniba_net") is wmod.S["net"],
      "the worker imports the installed native facade")
check(len(wmod.STARTS) == 1 and wmod.S["t"] is not None,
      "Minutely starts its single fetch on EV_NET")
snap = n.published()
check(snap is None or (snap[2] & HAS_ADDRESS) == 0,
      "EV_NET was delivered before any IP address was published")
check(n.dhcp()[2] == 0, "no DHCP ACK existed when EV_NET was delivered")
check(z.occupant(WK) == wk_gen and z.phase(WK) == RUNNING,
      "the worker generation is unchanged after the handover")

# ---- station association, DHCP, DNS and the paced HTTPS response -----------

in_flight = False
for _ in range(3000):
    wire_step(sh)
    st = n.peer_state()
    snap = n.published()
    if (st[P0_RESPONDED] and 0 < st[P0_OFF] < st[P0_LEN] and snap is not None
            and (snap[2] & HAS_ADDRESS)):
        in_flight = True
        break
check(in_flight, "the paced HTTPS response is in progress after association, DHCP and DNS")
drv = n.driver()
check(drv[0] == 1 and drv[2] == SSID.encode() and drv[3] == 0x00400006,
      "the fake radio joined the saved WPA2 network once")
dhcp = n.dhcp()
check(dhcp[0] >= 1 and dhcp[1] >= 1 and dhcp[2] == 1, "DHCP completed with one ACK")
dns = n.dns()
check(dns[0] >= 1 and dns[1] >= 1 and dns[2] == "tls.test",
      "the test DNS peer answered tls.test")
snap = n.published()
check(sh.svc.link == LINK_UP and snap[13] == 2 and (snap[2] & HAS_ADDRESS),
      "the production service reached a published up link")
check(snap[3] == bytes([10, 0, 0, 100]), "published DHCP address is 10.0.0.100")
st = n.peer_state()
check(st[P_ACCEPTED] == 1, "the test peer accepted one connection")
check(st[P0_READY] and st[P0_RESPONDED] and not st[P0_BROKEN],
      "the verified TLS handshake completed and the peer saw the request")
check(st[P0_GETS] == 1 and st[P1_GETS] == 0, "the peer counted one GET so far")
check(st[P0_REQLEN] == len(EXPECT_REQ) and n.peer_request() == EXPECT_REQ,
      "the request bytes are the expected GET on tls.test")
check(sh.mode == "app" and sh.fg_label == "clock", "Clock was the foreground during the handshake")
clock_gen = z.occupant(FG)

# ---- foreground change during the paced response ----------------------------

off_before = st[P0_OFF]
press_step(sh, HOME, 2)
check(sh.mode == "launcher", "Home opened the launcher")
check(z.phase(FG) == 3 and z.occupant(FG) == clock_gen, "Home held the Clock foreground")
check(select_step(sh, "other"), "the other foreground app is listed")
press_step(sh, A, 2)
check(sh.mode == "app" and sh.fg_label == "other", "the launcher launched the other foreground app")
check(z.phase(FG) == RUNNING and z.occupant(FG) != clock_gen,
      "the foreground is a new generation")
check(z.occupant(WK) == wk_gen and z.phase(WK) == RUNNING,
      "the independent worker generation is unchanged across the foreground change")
st = n.peer_state()
check(off_before < st[P0_OFF] < st[P0_LEN] and not st[P0_BROKEN],
      "the foreground changed while the paced response was still in flight")

# ---- drain, one terminal result and no repeat inside the period -------------

done = False
for _ in range(4000):
    wire_step(sh)
    cache = z.modules(WK)
    wmod = cache.get("worker") if cache is not None else None
    if wmod is not None and wmod.S["t"] is None and wmod.LATEST["seq"] >= 1:
        done = True
        break
check(done, "Minutely finished the transfer and drained it")
latest = wmod.LATEST
check(latest["seq"] == 1 and latest["status"] == 0,
      "one successful terminal result (status 0)")
check(latest["body_digest"] == EXPECT_DIGEST,
      "the Minutely rolling digest matches the 65,536-byte fixture body (%s)" % EXPECT_DIGEST)
check(wmod.S["size"] == 65536 and len(wmod.STARTS) == 1,
      "all 65,536 bytes were read from one request")
st = n.peer_state()
check(st[P_ACCEPTED] == 1 and st[P0_GETS] == 1 and st[P1_GETS] == 0,
      "exactly one GET reached the peer")
check(st[P0_REQLEN] == len(EXPECT_REQ) and n.peer_request() == EXPECT_REQ,
      "the peer saw the exact expected request bytes")
check(st[P0_RESPONDED] and st[P0_OFF] == st[P0_LEN] and not st[P0_BROKEN],
      "the peer sent the whole response")
check(st[P0_RET] == 0, "no TLS failure on the test peer")
check(z.occupant(WK) == wk_gen and z.occupant(FG) != clock_gen and sh.fg_label == "other",
      "worker and new foreground are the same generations after the transfer")
leg = n.legacy()
check(leg[L_OPENED] == 1 and leg[L_REFUSED] == 0, "the production transfer table opened one transfer")
hs = n.handover()
check(hs[H_POSTS] == 1 and hs[H_INSTALLED] == 1 and hs[H_DROPPED] == 0,
      "the handover delivered EV_NET once for the whole run")
check(n.runtime()[5] == 0, "no live transfer remains after drain")

# Keep polling the shell through the rest of the 60 s period: Minutely's
# periodic tick must not open a second request.
start_ms = wmod.STARTS[0] if wmod.STARTS else 0
target = start_ms + 55000
for _ in range(12000):
    if z._ticks_ms() >= target:
        break
    wire_step(sh)
check(z._ticks_ms() >= target, "polled past 55 s of the 60 s period")
st = n.peer_state()
check(st[P_ACCEPTED] == 1 and st[P0_GETS] == 1 and st[P1_GETS] == 0,
      "no second GET was made after further polls within the period")
check(len(wmod.STARTS) == 1 and wmod.LATEST["seq"] == 1,
      "Minutely started no second fetch")
check(z.occupant(WK) == wk_gen, "the worker generation stayed the same throughout")

# ---- only system code controls the service (kernel task K05) ----------------

# Every entry that changes the service or hands it out. An app can reach
# `zeniba_netsvc`, and here it holds the shell's service object too.
refusals = {}


def attempt(netsvc, out):
    svc = sh.svc
    before = (n.stats(), n.published(), n.runtime()[5], n.running(), zp.attached())
    for name, call in (
        ("start", lambda: netsvc.start(None)),
        ("attach_volume", lambda: netsvc.attach_volume(object())),
        ("poll", svc.poll),
        ("instance_stopped", lambda: svc.instance_stopped(WK, wk_gen)),
        ("time_wait_ms", svc.time_wait_ms),
        ("query_time", lambda: svc.query_time("tls.test")),
        ("detach_volume", netsvc.detach_volume),
        ("shutdown", svc.shutdown),
        ("Service.shutdown", lambda: type(svc).shutdown(svc)),
    ):
        try:
            call()
            out[name] = "ran"
        except Exception as e:  # noqa: BLE001 - the report names what was raised
            out[name] = "%s: %s" % (type(e).__name__, e)
    out["unchanged"] = before == (n.stats(), n.published(), n.runtime()[5], n.running(), zp.attached())
    out["read"] = (netsvc.shutdown_hang(), netsvc.LINK_NAMES[svc.link])


def check_refused(who, out):
    for name in ("start", "attach_volume", "poll", "instance_stopped", "time_wait_ms",
                 "query_time", "detach_volume", "shutdown", "Service.shutdown"):
        check(out.get(name) == "RuntimeError: system code only",
              "%s: %s raises RuntimeError (%s)" % (who, name, out.get(name)))
    check(out.get("unchanged"), "%s: the service state is unchanged" % who)
    check(out.get("read") == (None, "up"), "%s: the read-only names still answer" % who)


# The foreground app, from its own timer callback.
fg_out = {}
z.modules(FG)["main"].PROBE[0] = lambda netsvc: attempt(netsvc, fg_out)
for _ in range(400):
    wire_step(sh)
    if "read" in fg_out:
        break
check_refused("foreground app", fg_out)

# The worker, from Minutely's tick. Its fetch() is a global of the worker, so
# the probe takes its place.
wk_out = {}


def worker_attempt():
    if "read" not in wk_out:
        import zeniba_netsvc

        attempt(zeniba_netsvc, wk_out)


wmod.fetch = worker_attempt
for _ in range(1500):
    wire_step(sh)
    if "read" in wk_out:
        break
check_refused("worker", wk_out)

# Core 1 with no instance bound is refused too.
n.set_core(1)
for name, call in (("start", lambda: native_svc.start(None)), ("poll", sh.svc.poll),
                   ("shutdown", sh.svc.shutdown), ("detach_volume", native_svc.detach_volume)):
    try:
        call()
        out = "ran"
    except RuntimeError as e:
        out = str(e)
    check(out == "system code only", "core 1: %s is refused (%s)" % (name, out))
n.set_core(0)
check(n.running() is True and zp.attached() is True and n.stats()[2] == 0,
      "nothing stopped the service or detached the volume")

# The shell's own calls go through: it polls on every step, and the Settings
# Date & time page reads the wait and starts a query.
steps = n.stats()[0]
wire_step(sh)
check(n.stats()[0] == steps + 1, "the shell's poll still steps the service")
check(isinstance(sh.svc.time_wait_ms(), int), "system code reads the time wait")
query = sh.svc.query_time("tls.test")
check(query is not None, "system code starts a time query")
query.cancel()

# The trust anchor is on /system, which core 1 reads under the files lock.
loads, locked = n.trust_loads()
check(loads >= 1 and locked == loads,
      "the trust anchor is read under the files lock (%d of %d loads)" % (locked, loads))

# ---- only system code controls the network through zeniba_wifi (K05) --------

# `zeniba_wifi` reaches the same service and the saved networks. An app may
# read. It changes a saved network or asks for a reconnect only through a facade
# that system code hands it, as in V1.
SYSTEM_CALLS = "WifiError: network changes run in system code"
WIFI_REFUSALS = (
    ("svc.time_wait_ms", "NetError: system code only"),
    ("svc.query_time", "NetError: system code only"),
    ("poll", SYSTEM_CALLS),
    ("start", SYSTEM_CALLS),
    ("set_power_save", SYSTEM_CALLS),
    ("cancel_join", SYSTEM_CALLS),
    ("join_network", SYSTEM_CALLS),
    ("reconnect", "WifiError: reconnect runs in system code"),
    ("disable", SYSTEM_CALLS),
    ("forget_network", SYSTEM_CALLS),
    ("forget_all", SYSTEM_CALLS),
    ("rekey", SYSTEM_CALLS),
    ("edit", SYSTEM_CALLS),
    ("replace", SYSTEM_CALLS),
    ("save", SYSTEM_CALLS),
    ("select", SYSTEM_CALLS),
    ("forget", SYSTEM_CALLS),
    ("facade", SYSTEM_CALLS),
)


def wifi_calls(w):
    return {
        "svc.time_wait_ms": lambda: w.svc.time_wait_ms(),
        "svc.query_time": lambda: w.svc.query_time("tls.test"),
        "poll": w.poll,
        "start": w.start,
        "set_power_save": lambda: w.set_power_save(True),
        "cancel_join": w.cancel_join,
        "join_network": lambda: w.join_network(SSID, KEY),
        "reconnect": w.reconnect,
        "disable": w.disable,
        "forget_network": lambda: w.forget_network(SSID),
        "forget_all": lambda: w.forget_all(True),
        "rekey": lambda: w.rekey(SSID, "intruder-key-1"),
        "edit": lambda: w.edit(SSID, key="intruder-key-2"),
        "replace": lambda: w.replace(SSID, "renamed", "intruder-key-1"),
        "save": lambda: w.save("intruder", "intruder-key-1"),
        "select": lambda: w.select(None),
        "forget": lambda: w.forget("intruder"),
        "facade": w.facade,
    }


def wifi_state():
    st = native_wifi.status()
    return (read("/system/wifi.json"), st["link"], st["ssid"], st["target"], st["transfers"],
            st["power_save"], native_wifi.trial(), n.driver()[0], n.stats(), n.running(), zp.attached(),
            native_wifi.current())


def refused(w, name):
    try:
        wifi_calls(w)[name]()
        return "ran"
    except Exception as e:  # noqa: BLE001 - the report names what was raised
        return "%s: %s" % (type(e).__name__, e)


# System code takes the facade it hands out.
handed = native_wifi.facade()


def stored(obj, name):
    try:
        setattr(obj, name, None)
        return True
    except AttributeError:
        return False


def attempt_wifi(w, out):
    before = wifi_state()
    request = handed.reconnect()
    for name, _ in WIFI_REFUSALS:
        out[name] = refused(w, name)
        if name == "poll":
            out["pending"] = handed.result(request) is None
    out["unchanged"] = before == wifi_state()
    out["read"] = (w.power_save(), w.current()["state"], handed.link())
    out["holder"] = handed.save(SSID, KEY)["selected"]
    answers = repr((w.current(), w.load(), w.status(), w.trial(), handed.saved(), handed.reload()))
    out["no_key"] = SSID in answers and KEY not in answers
    out["stored"] = [name for obj, name in ((w, "save"), (w.svc, "query_time"), (handed, "save"), (znet, "watch"),
                                          (native_svc, "start"), (sh.svc, "link")) if stored(obj, name)]
    out["request"] = request


def check_wifi_refused(who, out):
    for name, want in WIFI_REFUSALS:
        check(out.get(name) == want,
              "%s: zeniba_wifi %s is refused (%s)" % (who, name, out.get(name)))
    check(out.get("pending"), "%s: poll left the queued reconnect request pending" % who)
    check(out.get("unchanged"), "%s: the network and the saved file are unchanged" % who)
    check(out.get("holder") == SSID, "%s: the facade it was handed still saves" % who)
    check(out.get("no_key"), "%s: the reads name the saved network and give no key" % who)
    check(out.get("stored") == [], "%s: no attribute can be written (%s)" % (who, out.get("stored")))


def served(request):
    """The shell's own poll serves a request an app queued."""
    result = None
    for _ in range(400):
        wire_step(sh)
        result = native_wifi.facade().result(request)
        if result is not None:
            break
    check(result is not None and result[0] == "joining",
          "the shell served the app's reconnect request (%s)" % (result,))


fg_wifi = {}


def fg_wifi_attempt(netsvc):
    import zeniba_wifi

    attempt_wifi(zeniba_wifi, fg_wifi)


z.modules(FG)["main"].PROBE[0] = fg_wifi_attempt
for _ in range(400):
    wire_step(sh)
    if "request" in fg_wifi:
        break
check_wifi_refused("foreground app", fg_wifi)
served(fg_wifi.get("request", 0))

wk_wifi = {}


def worker_wifi_attempt():
    if "request" not in wk_wifi:
        import zeniba_wifi

        attempt_wifi(zeniba_wifi, wk_wifi)


wmod.fetch = worker_wifi_attempt
for _ in range(1500):
    wire_step(sh)
    if "request" in wk_wifi:
        break
check_wifi_refused("worker", wk_wifi)
served(wk_wifi.get("request", 0))

# Core 1 with no instance bound is refused too.
before = wifi_state()
n.set_core(1)
for name, want in WIFI_REFUSALS:
    out = refused(native_wifi, name)
    check(out == want, "core 1: zeniba_wifi %s is refused (%s)" % (name, out))
n.set_core(0)
check(wifi_state() == before, "core 1: the network and the saved file are unchanged")

# System code on core 0 keeps the calls: the Power page sets power saving.
check(native_wifi.set_power_save(True) is True and native_wifi.set_power_save(False) is False,
      "system code sets radio power saving")
check(isinstance(native_wifi.svc.time_wait_ms(), int), "system code reads the wait through zeniba_wifi")

# The volume owner asks the service before it forgets the mounted volume, so a
# refused caller leaves the record and the mount as they were.
import zeniba_volumes as volumes

record = volumes._s["fs"]
n.set_core(1)
try:
    volumes._unmount()
    out = "ran"
except RuntimeError as e:
    out = str(e)
n.set_core(0)
check(out == "system code only" and record is not None and volumes._s["fs"] is record
      and volumes._at(volumes.PUBLIC_ROOT) is record,
      "a refused unmount keeps the volume recorded and mounted (%s)" % out)

# The saved-network file is on the volume of the trust anchor: a load from core 1,
# as a worker makes it, takes the files lock like every other profile access.
ios, locked = n.profile_ios()
n.set_core(1)
native_wifi.load()
n.set_core(0)
now, now_locked = n.profile_ios()
check(now > ios and now_locked - locked == now - ios,
      "a load from core 1 reads under the files lock (%d of %d)" % (now_locked - locked, now - ios))
check(now_locked == now,
      "every saved-network read and write took the files lock (%d of %d)" % (now_locked, now))

# ---- a stop ends a transfer that is on the wire (kernel task K04) ------------

# The stopped owner's only transfer sits in the second slot, with the first one
# free, which is where a stop used to miss it. The service host test covers a
# transfer that never left `open`; only this port has a TLS peer.
for _ in range(3000):
    wire_step(sh)
    snap = n.published()
    if sh.svc.link == LINK_UP and snap is not None and (snap[2] & HAS_ADDRESS):
        break
check(sh.svc.link == LINK_UP and n.runtime()[6] == 0, "the link is up and no transfer is held")


def stop_while(stage, reached):
    n.peer_stop()
    n.peer_start(FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128)
    opened = []

    def open_two():
        if not opened:
            import zeniba_net

            first = zeniba_net.open(URL)
            opened.append(zeniba_net.open(URL))
            first.close()

    wmod.fetch = open_two
    for _ in range(3000):
        wire_step(sh)
        if opened and reached(n.peer_state()):
            break
    st = n.peer_state()
    check(opened and reached(st) and n.runtime()[5] == 1 and n.runtime()[6] == 1,
          "%s: the worker's one transfer is on the wire" % stage)
    sh.svc.instance_stopped(WK, wk_gen)
    check(n.runtime()[5] == 0 and n.runtime()[6] == 0, "%s: the stop of its owner ends it" % stage)
    for _ in range(400):
        wire_step(sh)
    st = n.peer_state()
    check(st[P_ACCEPTED] == 1 and (not st[P0_ACTIVE] or st[P0_BROKEN]),
          "%s: the peer lost the connection" % stage)


stop_while("TLS handshake", lambda st: st[P_ACCEPTED] == 1 and not st[P0_READY])
stop_while("receiving", lambda st: st[P0_RESPONDED] and 0 < st[P0_OFF] < st[P0_LEN])

# ---- scheduled callbacks and the files lock ---------------------------------

# On the badge rp2_flash_readblocks() and writeblocks() run scheduled callbacks
# (Timer, pin, micropython.schedule) on core 0, also in the middle of a read under
# the files lock. That lock is not recursive, and core 1 takes it while it holds
# the Settings lock. So no callback may run until core 0 has released it. Here the
# block device is Python, and the VM runs a scheduled callback at its bytecode.
import micropython
import _zltest as zl


def bound_to_worker(call):
    zl.bind(WK)
    try:
        return call()
    finally:
        zl.bind(None)


def during(outer, callback):
    """Runs outer() and schedules callback at its first transfer under the lock."""
    pending = [callback]

    def event():
        if pending and n.files_lock()[0]:
            micropython.schedule(pending.pop(), None)
            for _ in range(100):  # bytecode boundaries, where the VM looks for work
                pass

    flash_event[0] = event
    try:
        return outer()
    finally:
        flash_event[0] = None
        for _ in range(100):
            pass
        check(not pending, "a transfer was made under the files lock")


def callback_case(name, outer, module):
    seen = {}

    def callback(_):
        seen["held"] = n.files_lock()[0]
        nested = n.files_lock()[1]
        seen["import"] = bound_to_worker(lambda: __import__(module).VALUE)
        seen["asset"] = bound_to_worker(lambda: bytes(zl.read("url.txt")))
        seen["nested"] = n.files_lock()[1] - nested
        if not seen["held"]:  # under the lock the next two would be core 1's order reversed
            seen["status"] = native_wifi.status()["link"]
            seen["load"] = native_wifi.load() is not None

    during(outer, callback)
    check(seen.get("held") == 0,
          "%s: the callback ran with the files lock free (held %s)" % (name, seen.get("held")))
    check(seen["nested"] == 0, "%s: the callback waited for no lock of its own core" % name)
    check(seen["asset"] == files["apps/minutely/url.txt"] and seen.get("load") is True
          and seen.get("status") == native_wifi.status()["link"],
          "%s: import, asset read, status() and load() ran in the callback" % name)
    check(n.files_lock()[0] == 0, "%s: the files lock is free again" % name)


callback_case("a saved-network read", native_wifi.load, "late")
callback_case("an asset read", lambda: bound_to_worker(lambda: zl.read("url.txt")), "inner")
callback_case("a saved-network write",
              lambda: native_wifi.save(SSID, KEY, True), "late")


def scheduler_runs():
    ran = []
    micropython.schedule(ran.append, True)
    for _ in range(100):
        pass
    return ran == [True]


def interrupted(outer):
    def event():
        if n.files_lock()[0]:
            flash_event[0] = None
            raise KeyboardInterrupt

    flash_event[0] = event
    try:
        outer()
        out = "ran"
    except KeyboardInterrupt:
        out = "KeyboardInterrupt"
    except OSError:
        out = "OSError"
    except native_wifi.WifiError:
        out = "WifiError"
    check(flash_event[0] is None, "a transfer under the files lock raised")
    flash_event[0] = None
    return out


# A Ctrl-C leaves the block device as an exception whatever the scheduler does.
for name, outer in (("an asset read", lambda: bound_to_worker(lambda: zl.read("url.txt"))),
                    ("a saved-network read", native_wifi.load)):
    out = interrupted(outer)
    check(n.files_lock()[0] == 0 and scheduler_runs(),
          "%s: after an exception (%s) the lock is free and callbacks run" % (name, out))

# Core 1 runs no scheduled work, and the lock would be core 0's too: it takes the
# files lock and leaves the scheduler alone. This port has one thread, so the
# callback that core 0 scheduled runs inside core 1's read.
held = []
n.set_core(1)
during(native_wifi.load, lambda _: held.append(n.files_lock()[0]))
n.set_core(0)
check(held == [1], "core 1's read leaves the scheduler unlocked (%s)" % held)

# ---- clean shutdown ---------------------------------------------------------

check(sh.stop_guests() is True, "sh.stop_guests stopped both slots and shut the service down")
check(z.occupant(FG) == 0 and z.occupant(WK) == 0, "both slots are free")
check(sh.svc is None and n.running() is False, "the production service is stopped")
stats = n.stats()
check(stats[1] == 1 and stats[2] == 1, "zns_stats: one start and one shutdown")
hs = n.handover()
check(hs[H_POSTS] == 1, "no further EV_NET after shutdown")
rt = n.runtime()
check(rt[5] == 0, "no live transfer after shutdown")

# With no service attached the saved networks and the power saving choice are
# still system code's alone.
check(native_wifi.status()["link"] == "off", "no service is attached after shutdown")
saved, record = read("/system/wifi.json"), native_wifi.current()
n.set_core(1)
for name in ("poll", "set_power_save", "disable", "forget_network", "forget_all", "save",
             "select", "forget", "replace", "edit", "rekey", "facade"):
    out = refused(native_wifi, name)
    check(out == SYSTEM_CALLS, "no service: zeniba_wifi %s is refused (%s)" % (name, out))
n.set_core(0)
check(read("/system/wifi.json") == saved and native_wifi.current() == record
      and native_wifi.power_save() is False,
      "no service: the saved file and the power saving choice are unchanged")

# The volume owner refuses its other transitions before it records anything. A
# refusal is no fault of the volume: the state CORRUPT would offer to format it.
def volume_state():
    return (volumes.public_state(), volumes.public_available(), volumes.needs_recovery(),
            volumes._s["fs"], volumes._at(volumes.PUBLIC_ROOT), volumes._s["attempts"],
            list(volumes._s["created"]), list(volumes._s["issues"]), zp.attached())


def volume_refused(who, name, call):
    before = volume_state()
    n.set_core(1)
    try:
        out = "ran, %s" % (call(),)
    except RuntimeError as e:
        out = str(e)
    n.set_core(0)
    check(out == "system code only", "%s: %s is refused (%s)" % (who, name, out))
    check(volume_state() == before, "%s: %s left the volume as it was (%s)" % (who, name, volumes.public_state()))


VOLUME_CALLS = (
    ("mount_boot", lambda: volumes.mount_boot(lambda line: None)),
    ("release_public", volumes.release_public),
    ("format_public", lambda: volumes.format_public(volumes.CONFIRM, lambda line: None)),
)
check(volumes.public_state()[0] == volumes.MOUNTED, "the public volume is mounted")
for name, call in VOLUME_CALLS:
    volume_refused("mounted", name, call)
check(volumes.release_public()[0] == volumes.RELEASED, "system code releases the volume")
volume_refused("released", "retry_public", lambda: volumes.retry_public(lambda line: None))
volume_refused("released", "mount_boot", lambda: volumes.mount_boot(lambda line: None))
check(volumes.retry_public()[0] == volumes.MOUNTED and zp.attached() is True,
      "system code mounts it again")

# Close the test peer and let lwIP drop any TIME_WAIT state, then require
# nothing left of either side.
n.peer_stop()
n.advance(130000)
rt = n.runtime()
check(rt[0] > 0, "Mbed TLS entropy hardware poll ran")
check(rt[1] == 0, "no live Mbed TLS allocation after shutdown")
check(rt[2] == 0, "no live TCP PCB after shutdown and peer close")
check(rt[3] == 0, "no lwIP lock violation")
check(rt[4] == 0, "no dropped wire frame")
check(rt[5] == 0, "no live transfer after shutdown")

h.down()
n.vm_end()
stats = n.stats()
check(stats[1] == 1 and stats[2] == 1, "vm end does not start or shut down twice")
h.finish("service workflow")
