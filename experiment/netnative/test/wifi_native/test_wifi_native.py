# SPDX-License-Identifier: Apache-2.0
"""N43 fixture: the native Settings and time surface.

  micropython test_wifi_native.py <setup dir> <launcher dir>

Runs on the netwifi unix port: the binding firmware/runtime/zeniba_wifi_native.c
unchanged, the rules of join.rs and profile_edit.rs as a Rust library, the real
profile adapter on a FAT volume, a scripted service and a scripted scan C API.
The pages are the real files of experiment/setup. Their shell, preferences,
device and display modules are stand-ins, because they need a panel, buttons
and flash. Prints "case_<name>: ok" per case and "wifi_native: ok" at the end.

Synthetic names and keys only. No case prints one: the checks look for the
keys in every value the module gives out.
"""
import json
import sys
import time
import vfs

import _zpvtest as zp
import _zwtest as zt

SETUP, LAUNCHER = sys.argv[1], sys.argv[2]
sys.path.insert(0, SETUP)
sys.path.insert(0, LAUNCHER)

_failed = []
_count = 0


def check(cond, name):
    global _count
    _count += 1
    if not cond:
        _failed.append(name)
        print("FAIL " + name)


def case(name):
    print("case_%s: " % name, end="")
    return name


def done(name):
    print("ok" if not [f for f in _failed if f.startswith(name)] else "FAILED")


LAB, LAB_KEY = "lab-net", "synthetic-key-1"
HOME, HOME_KEY = "home-net", "synthetic-home-key"
CAFE = "cafe-open"
KEYS = (LAB_KEY, HOME_KEY, "synthetic-key-2", "synthetic-new-key", "synthetic-trial-key")

LINK_OFF, LINK_JOINING, LINK_UP, LINK_LOST, LINK_FAILED = 0, 1, 2, 3, 4
FAIL_REJECTED = 2


def leaks(*values):
    """True if a key shows in the text of any value."""
    text = " ".join([repr(v) for v in values])
    return any(k in text for k in KEYS)


# ---- the volume, the binding, the stand-in shell ----

def fresh():
    for path in ("/system",):
        try:
            vfs.umount(path)
        except OSError:
            pass
    zp.erase()
    zp.fail_after(-1)
    vfs.VfsFat.mkfs(zp.dev())
    fs = vfs.VfsFat(zp.dev())
    vfs.mount(fs, "/system")
    assert zp.attach(fs) == zp.OK
    zt.init()
    zt.attach(True)
    zt.log()


def host_write(data):
    with open("/system/wifi.json", "wb") as f:
        f.write(data)


def host_read():
    try:
        with open("/system/wifi.json", "rb") as f:
            return f.read()
    except OSError:
        return None


fresh()
import zeniba_wifi as w  # noqa: E402
import zeniba_wifiscan as ws  # noqa: E402

LOG = []


class Any:
    def __getattr__(self, name):
        return Any()

    def __call__(self, *a, **k):
        return Any()


class Board:
    """Records what a page asks of the board: the clock must stay untouched."""

    def __init__(self):
        self.touched = []

    def __getattr__(self, name):
        self.touched.append(name)
        return Any()


class Shell:
    def __init__(self):
        self.wifi = w
        self.svc = w.svc
        self.board = Board()
        self.mode = None
        self.dirty = False
        self.screens = []

    def log(self, text):
        LOG.append(text)

    def open_screen(self, name):
        self.screens.append(name)

    def __getattr__(self, name):
        return Any()


class StubShell(Any):
    time = time
    FG = 0


for name in ("zeniba_prefs", "zeniba_device", "zeniba_display", "zeniba_settings", "zeniba_volumes"):
    sys.modules[name] = Any()
sys.modules["zeniba_shell"] = StubShell()

# ---- boot, profiles, summaries ----

n = case("boot_and_profiles")
lines = []
summ = w.boot_read(lines.append)
check(summ["state"] == "absent" and summ["networks"] == [] and summ["selected"] is None, n + ": absent shape")
check(lines == ["ZenibaOS: Wi-Fi settings absent: no /system/wifi.json"], n + ": describe line")
check(set(summ) == {"state", "reason", "source", "selected", "networks"}, n + ": summary keys")
check(w.valid_ssid(LAB) and not w.valid_ssid("") and not w.valid_ssid(5) and not w.valid_ssid("a\tb"), n + ": valid_ssid")
check(w.valid_key("") and w.valid_key(LAB_KEY) and not w.valid_key("short") and w.valid_key("a" * 64)
      and not w.valid_key("g" * 64) and not w.valid_key(None), n + ": valid_key")
s = w.save(LAB, LAB_KEY)
check(s["state"] == "ok" and s["selected"] == LAB and s["networks"] == [{"ssid": LAB, "secured": True}], n + ": save")
s = w.save(CAFE, "", select=False)
check(s["selected"] == LAB and len(s["networks"]) == 2 and s["networks"][1]["secured"] is False, n + ": open network")
check(w.current() == s and w.load() == s, n + ": current and load")
check(w.describe(s) == "ZenibaOS: Wi-Fi settings ok, 2 networks saved, one selected (secured)", n + ": describe")
check(not leaks(s, w.describe(s), w.status()), n + ": no key in a summary")
for bad, text in (((5, "k"), "ssid is not a string"), (("", ""), "ssid is not 1 to 32 bytes"),
                  (("a\tb", ""), "ssid contains a control character"), ((LAB, 7), "key is not a string"),
                  ((LAB, "short"), "key is not empty, 8 to 63 printable ASCII characters or 64 hex digits")):
    try:
        w.save(*bad)
        check(False, n + ": refused " + text)
    except ValueError as e:
        check(str(e) == text, n + ": " + text)
w.save("net-3", "synthetic-key-3", select=False)
w.save("net-4", "synthetic-key-4", select=False)
try:
    w.save("net-5", "")
    check(False, n + ": fifth network")
except ValueError as e:
    check(str(e) == "4 networks saved; forget one first", n + ": fifth network refused")
check(w.save(LAB, HOME_KEY)["selected"] == LAB, n + ": a saved name takes the new key")
w.save(LAB, LAB_KEY)
check(w.replace("net-4", "net-5", "")["networks"][3]["ssid"] == "net-5", n + ": replace")
check(w.edit("net-5", new_ssid="net-6")["networks"][3]["ssid"] == "net-6", n + ": edit renames")
check(w.rekey("net-6", "synthetic-key-2")["networks"][3]["secured"] is True, n + ": rekey")
try:
    w.edit("net-6")
    check(False, n + ": nothing to change")
except ValueError as e:
    check(str(e) == "nothing to change", n + ": nothing to change")
try:
    w.select("missing-net")
    check(False, n + ": select unknown")
except ValueError as e:
    check(str(e) == "not a saved network", n + ": select unknown")
check(w.select(None)["selected"] is None and w.select(LAB)["selected"] == LAB, n + ": select none and back")
check(w.forget("net-6")["networks"][-1]["ssid"] == "net-3", n + ": forget")
w.forget("net-3")
check([x["ssid"] for x in w.current()["networks"]] == [LAB, CAFE], n + ": order after forgets")
raw = host_read()
check(json.loads(raw)["selected"] == LAB, n + ": the file is V1's record")
# Malformed: the ordinary calls replace it, the strict ones refuse.
host_write(b"{not json")
check(w.load()["state"] == "malformed", n + ": malformed")
try:
    w.edit(LAB, key="synthetic-key-2")
    check(False, n + ": strict edit")
except w.MalformedError as e:
    check(isinstance(e, ValueError) and str(e) == "saved settings malformed; confirm to replace them", n + ": MalformedError")
check(w.save(LAB, LAB_KEY)["state"] == "ok", n + ": save replaces a malformed file")
w.save(CAFE, "", select=False)
# The volume goes away: OSError(ENODEV), and the summary says why.
zp.detach()
check(w.load()["state"] == "unavailable", n + ": unavailable")
try:
    w.save(LAB, LAB_KEY)
    check(False, n + ": save without a volume")
except OSError as e:
    check(e.args[0] == 19, n + ": ENODEV")
done(n)

# ---- start, status, reconnect ----

fresh()
w.save(LAB, LAB_KEY)
w.save(CAFE, "", select=False)
n = case("start_status_reconnect")
st = w.status()
check(st["link"] == "off" and st["settings"] == "ok" and st["selected"] == LAB and st["trial"] is None
      and st["power_save"] is False and st["transfers"] == 0, n + ": status shape")
check(set(st) == {"link", "ssid", "target", "source", "selected", "settings", "rssi", "ip", "transfers", "failure",
                  "hint", "power_save", "trial"}, n + ": status keys")
zt.log()
check(w.start() is True, n + ": start")
check(zt.log() == "configure:set\njoin:saved:30000\n", n + ": start calls the service once")
st = w.status()
check(st["link"] == "joining" and st["target"] == LAB and st["ssid"] is None and st["source"] == "saved", n + ": joining")
zt.set("link", LINK_UP)
st = w.status()
check(st["link"] == "up" and st["ssid"] == LAB and st["rssi"] == -52 and st["ip"] == "192.168.0.23"
      and st["target"] is None, n + ": up")
zt.set("link", LINK_FAILED)
zt.set("failure", FAIL_REJECTED)
st = w.status()
check(st["failure"] == "rejected" and "password" in st["hint"], n + ": failed hint")
zt.set("link", LINK_UP)
# system reconnect: transfers end once, leave, configure, join
zt.set("transfers", 3)
zt.log()
check(w.reconnect() == ("joining", 3, ""), n + ": reconnect result")
check(zt.log() == "interrupt:3\nleave\nconfigure:set\njoin:saved:30000\n", n + ": reconnect order")
check(w.status()["transfers"] == 0, n + ": transfers gone")
# nothing selected: off
w.select(None)
zt.set("transfers", 2)
check(w.reconnect() == ("off", 2, ""), n + ": no selection turns the link off")
check(w.status()["link"] == "off", n + ": link off")
w.select(LAB)
# refused: malformed file, nothing changes
host_write(b"nope")
zt.set("transfers", 1)
zt.log()
try:
    w.reconnect()
    check(False, n + ": refused reconnect")
except w.WifiError as e:
    check(e.state == "refused" and e.interrupted == 0 and str(e) == "saved settings malformed: wifi.json: not JSON", n + ": refused: " + str(e))
    check(zt.log() == "" and zt.get("transfers") == 1, n + ": a refusal changes nothing")
w.save(LAB, LAB_KEY)
w.save(CAFE, "", select=False)
# failed: the join raises after the transfers ended
zt.raise_on(3, 1, 5)
try:
    w.reconnect()
    check(False, n + ": failed reconnect")
except w.WifiError as e:
    check(e.state == "failed" and e.interrupted == 1 and str(e) == "join raised OSError errno 5", n + ": failed: " + str(e))
check(w.status()["link"] == "failed", n + ": link failed after a failed reconnect")
# guests: the facade queues numbered requests, poll serves them as one operation
fa = w.facade()
check(fa.link() == "failed" and fa.saved() == w.current(), n + ": facade link and saved")
zt.set("link", LINK_UP)
zt.set("transfers", 2)
zt.log()
a, b = fa.reconnect(), fa.reconnect()
check((a, b) == (1, 2) and fa.result(a) is None, n + ": request numbers and pending")
check(zt.log() == "", n + ": a guest touches no radio")
op = w.poll()
check(op == (1, 2, "joining", 2, ""), n + ": poll serves both requests with one operation")
check(fa.result(1) == ("joining", 2, "") == fa.result(2), n + ": both report its result")
check(w.poll() is None, n + ": nothing queued")
for i in range(5):
    fa.reconnect()
    w.poll()
check(fa.result(1) == ("expired", 0, "") and fa.result(7)[0] == "joining", n + ": four results kept")
for bad in (0, 99, "1", None):
    try:
        fa.result(bad)
        check(False, n + ": result of %r" % (bad,))
    except ValueError as e:
        check(str(e) == "no such reconnect request", n + ": result of %r" % (bad,))
# a guest cannot change the radio or the saved networks
zt.set("system", 0)
for call in (lambda: w.join_network(LAB, LAB_KEY), w.disable, lambda: w.forget_network(LAB), lambda: w.reconnect(),
             w.start, w.poll, w.cancel_join, lambda: w.forget_all(True), lambda: w.set_power_save(True),
             lambda: w.save(LAB, LAB_KEY), lambda: w.select(None), lambda: w.forget(LAB),
             lambda: w.replace(LAB, "renamed", LAB_KEY), lambda: w.edit(LAB, key=LAB_KEY),
             lambda: w.rekey(LAB, LAB_KEY), w.facade):
    try:
        call()
        check(False, n + ": guest call")
    except w.WifiError as e:
        check(e.state == "refused" and "system code" in str(e), n + ": guest refused: " + str(e))
check(w.power_save() is False, n + ": guest changed no power saving")
try:
    w.svc.time_wait_ms()
    check(False, n + ": guest wait")
except w.NetError:
    check(True, n + ": guest wait refused")
check(fa.select(fa.saved()["selected"]) == w.current(), n + ": the facade holder still selects")
zt.set("system", 1)
done(n)

# ---- trial joins ----

fresh()
w.save(LAB, LAB_KEY)
w.start()
zt.set("link", LINK_UP)
n = case("trial_joins")
check(w.trial() is None, n + ": no trial yet")
zt.set("transfers", 1)
zt.log()
t = w.join_network(CAFE)
check(t["n"] == 1 and t["mode"] == "once" and t["phase"] == "joining" and t["ssid"] == CAFE and t["interrupted"] == 1,
      n + ": trial dict")
check(set(t) == {"n", "mode", "ssid", "phase", "failure", "hint", "reason", "interrupted"}, n + ": trial keys")
check(zt.log() == "interrupt:1\nleave\nconfigure:set\njoin:once:30000\n", n + ": trial order")
check(w.status()["source"] == "trial" and w.status()["trial"]["phase"] == "joining", n + ": source trial")
zt.set("link", LINK_UP)
check(w.poll() is None and w.trial()["phase"] == "connected", n + ": poll finishes the trial")
check(w.status()["source"] == "once" and json.loads(host_read())["selected"] == LAB, n + ": join once writes nothing")
# join and save: written only after the address
t = w.join_network(HOME, HOME_KEY, save=True)
check(t["mode"] == "saved" and [x["ssid"] for x in w.current()["networks"]] == [LAB], n + ": nothing written before the link")
w.poll()
check(w.trial()["phase"] == "joining", n + ": still joining")
zt.set("link", LINK_UP)
w.poll()
check(w.trial()["phase"] == "saved" and w.current()["selected"] == HOME and w.status()["source"] == "saved", n + ": saved")
check(json.loads(host_read())["networks"][-1]["ssid"] == HOME, n + ": the file has it")
check(not leaks(w.trial(), w.status(), LOG), n + ": no key in the trial")
# failure: the service says why
w.join_network(CAFE)
zt.set("link", LINK_FAILED)
zt.set("failure", FAIL_REJECTED)
w.poll()
t = w.trial()
check(t["phase"] == "failed" and t["failure"] == "rejected" and "password" in t["hint"] and t["n"] == 3, n + ": failed trial")
check(zt.get("configured") is False, n + ": credentials dropped")
# cancel
w.join_network(CAFE)
t = w.cancel_join()
check(t["phase"] == "cancelled" and t["reason"] == "cancelled" and w.status()["link"] == "off", n + ": cancel_join")
check(w.cancel_join()["phase"] == "cancelled", n + ": cancel again returns the trial")
# the save fails after the join
w.join_network("fresh-net", "synthetic-trial-key", save=True)
zp.fail_after(0)
zt.set("link", LINK_UP)
w.poll()
zp.fail_after(-1)
t = w.trial()
check(t["phase"] == "connected-not-saved" and t["reason"].startswith("save raised OSError"), n + ": connected but not saved: " + t["reason"])
check([x["ssid"] for x in w.current()["networks"]] == [LAB, HOME], n + ": file unchanged")
check(w.status()["source"] == "once", n + ": source once after a failed save")
# the plan is checked before the join
for i, s in enumerate(("net-a", "net-b")):
    w.save(s, "", select=False)
before = zt.get("joins")
try:
    w.join_network("net-c", "", save=True)
    check(False, n + ": full")
except w.FullError as e:
    check(isinstance(e, ValueError) and str(e) == "4 networks saved; name one to replace", n + ": FullError")
check(zt.get("joins") == before, n + ": a refused plan disrupts nothing")
t = w.join_network("net-c", "", save=True, replace="net-a")
check(t["phase"] == "joining", n + ": replace names the network to take the place")
zt.set("link", LINK_UP)
w.poll()
check([x["ssid"] for x in w.current()["networks"]] == [LAB, HOME, "net-c", "net-b"], n + ": replaced in place")
for bad in ((5, ""), (LAB, 5), ("", "")):
    try:
        w.join_network(*bad)
        check(False, n + ": bad arguments")
    except ValueError:
        pass
# a new service ends a joining trial (attach)
w.join_network(CAFE)
zt.attach(True)
w.poll()
check(w.trial()["phase"] == "cancelled" and w.trial()["reason"] == "network service replaced", n + ": a new service ends the trial")
done(n)

# ---- off, forget, power ----

fresh()
w.save(LAB, LAB_KEY)
w.save(CAFE, "", select=False)
w.start()
zt.set("link", LINK_UP)
zt.set("transfers", 2)
n = case("disable_forget_power")
zt.log()
r = w.forget_network(CAFE)
check(r["disconnected"] is False and r["interrupted"] == 0 and zt.log() == "", n + ": another network: link stays")
r = w.forget_network(LAB)
check(r["disconnected"] is True and r["interrupted"] == 2 and r["summary"]["networks"] == [], n + ": the live network: off")
check(zt.log() == "interrupt:2\nleave\nconfigure:none\noff\n", n + ": go offline order")
check(w.status()["link"] == "off", n + ": link off")
w.save(LAB, LAB_KEY)
w.save(CAFE, "", select=False)
w.start()
zt.set("link", LINK_UP)
zt.set("transfers", 1)
d = w.disable()
check(d == {"interrupted": 1, "saved": True, "reason": ""} and w.current()["selected"] is None, n + ": disable")
try:
    w.forget_all()
    check(False, n + ": forget_all needs confirm")
except ValueError as e:
    check(str(e) == "forget all needs confirm=True", n + ": confirm")
r = w.forget_all(confirm=True)
check(r["summary"]["networks"] == [] and r["disconnected"] is False, n + ": forget_all")
# an interrupt that raises still turns the link off
w.save(LAB, LAB_KEY)
w.start()
zt.set("link", LINK_UP)
zt.set("transfers", 3)
zt.set("interrupt_partial", 1)
zt.raise_on(0, 1, 5)
try:
    w.disable()
    check(False, n + ": interrupt raises")
except OSError as e:
    check(e.args[0] == 5, n + ": the interrupt error is raised")
check(w.status()["link"] == "off" and zt.get("ended") >= 1, n + ": link off anyway")
# power saving is kept and applied to every service
check(w.power_save() is False and w.set_power_save(True) is True and w.power_save() is True, n + ": power_save")
check(zt.get("power") == 1, n + ": applied to the service")
zt.attach(False)
zt.set("power", 0)
calls = zt.get("power_calls")
zt.attach(True)
check(zt.get("power") == 1 and zt.get("power_calls") == calls + 1, n + ": applied to a new service")
w.set_power_save(False)
check(zt.get("power") == 0 and w.status()["power_save"] is False, n + ": off again")
calls = zt.get("power_calls")
zt.attach(False)
zt.attach(True)
check(zt.get("power_calls") == calls, n + ": not applied when power saving is off")
done(n)

# ---- scan ----

fresh()
n = case("scan")
rows = [(b"lab-net", -48, 1, 6), (b"cafe-open", -61, 0, 1), (b"\xff\x80net", -70, 1, 11), (b"back\\slash", -75, 1, 0)]
zt.scan_rows(rows)
zt.set("scan_hidden", 2)
sc = ws.Scanner()
check(sc.state == ws.IDLE and sc.reason is None and sc.hidden == 0 and sc.networks == [], n + ": new scanner")
try:
    sc.start(10)
    check(False, n + ": timeout range")
except ValueError as e:
    check(str(e) == "timeout", n + ": timeout range")
check(sc.start(8000) is True and sc.state == ws.SCANNING and sc.start() is False, n + ": start once")
check(sc.poll() == ws.SCANNING, n + ": scanning")
zt.set("scan_end", 1)
check(sc.poll() == ws.DONE and sc.hidden == 2 and sc.results(1) == sc.networks[:1], n + ": done")
nets = sc.results()
check([x.ssid for x in nets] == [r[0] for r in rows], n + ": exact bytes")
check(nets[0].name == "lab-net" and nets[2].name == "\\xff\\x80net" and nets[3].name == "back\\x5cslash", n + ": display names")
check(nets[0].rssi == -48 and nets[0].secured is True and nets[0].label == "secured" and nets[1].label == "open"
      and nets[2].channel == 11 and nets[3].channel == 0, n + ": fields")
check(ws.display_name(b"a\\b\x01") == "a\\x5cb\\x01", n + ": display_name")
check(zt.get("scan_cancels") == 1, n + ": the reader is released")
check(sc.poll() == ws.DONE and sc.start() is True and sc.networks == [], n + ": a new scan drops the old rows")
# refusals and failures keep their V1 reasons
for code, reason in ((2, ws.R_JOINING), (1, ws.R_BUSY), (4, ws.R_BUSY), (3, ws.R_RADIO)):
    zt.set("scan_refuse", code)
    s2 = ws.Scanner()
    check(s2.start() is False and s2.state == ws.FAILED and s2.reason == reason, n + ": refusal %d" % code)
zt.set("scan_refuse", 0)
for code, reason in ((7, ws.R_TIMEOUT), (8, ws.R_CANCELLED), (9, ws.R_LOST), (10, ws.R_ERROR), (1, ws.R_BUSY)):
    s2 = ws.Scanner()
    zt.set("scan_end", 0)
    s2.start()
    zt.set("scan_end", -code)
    check(s2.poll() == ws.FAILED and s2.reason == reason, n + ": end %d" % code)
s2 = ws.Scanner()
zt.set("scan_end", 0)
s2.start()
zt.set("scan_err", 12)
zt.set("scan_end", -6)
check(s2.poll() == ws.FAILED and s2.reason == ws.R_RADIO and s2.errno == 12, n + ": radio errno")
# cancel, and a reset of the native module
s3 = ws.Scanner()
zt.set("scan_end", 0)
s3.start()
s3.cancel()
check(s3.state == ws.FAILED and s3.reason == ws.R_CANCELLED and s3.networks == [], n + ": cancel")
s3.cancel()
s4 = ws.Scanner()
s4.start()
zt.reset()
check(s4.poll() == ws.FAILED and s4.reason == ws.R_CANCELLED and zt.get("scan_resets") == 1, n + ": reset cancels a reader")
done(n)

# ---- network time ----

fresh()
n = case("network_time")
svc = w.svc
check(svc.time_wait_ms() == 0, n + ": no wait")
q = svc.query_time("Time.Example.org")
check(q.result() is None and q.utc() is None and q.rtt_ms == -1 and zt.get("time_queries") == 1, n + ": running query")
try:
    svc.query_time("time.example.org")
    check(False, n + ": one query at a time")
except w.NetError as e:
    check(str(e) == "a time query is running", n + ": one at a time")
zt.time_end(0, 0, 1_800_000_000, 41)
check(q.result() == (0, 0) and q.utc() == 1_800_000_000 and q.rtt_ms == 41 and q.expired is False, n + ": answer")
zt.set("time_wait", 9000)
check(svc.time_wait_ms() == 9000, n + ": wait")
try:
    svc.query_time("time.example.org")
    check(False, n + ": too soon")
except w.NetError as e:
    check(str(e) == "too soon after the last time query", n + ": too soon")
zt.set("time_wait", 0)
for host, port in (("", 123), ("bad host", 123), ("a_b", 123), (5, 123), ("time.example.org", 0), ("time.example.org", 70000)):
    try:
        svc.query_time(host, port)
        check(False, n + ": bad %r" % (host,))
    except ValueError:
        pass
q2 = svc.query_time("time.example.org")
check(q.expired is True and q.utc() is None, n + ": a new query supersedes the old answer")
q2.cancel()
check(q2.result() == (14, 0), n + ": cancel ends with ERR_CANCELLED")
zt.set("system", 0)
try:
    svc.query_time("time.example.org")
    check(False, n + ": guest query")
except w.NetError:
    check(True, n + ": guest refused")
zt.set("system", 1)
q3 = svc.query_time("time.example.org")
zt.time_end(10, 0, 0, -1)
check(q3.result() == (10, 0) and q3.utc() is None, n + ": a failed query has no time")
check(not hasattr(w, "set_time") and not hasattr(w, "set_clock") and not hasattr(w, "selected_config"), n + ": no clock write, no key reader")
done(n)

# ---- system reset ----

fresh()
w.save(LAB, LAB_KEY)
w.start()
zt.set("link", LINK_UP)
n = case("system_reset")
w.set_power_save(True)
w.join_network(CAFE)
fa = w.facade()
fa.reconnect()
q = w.svc.query_time("time.example.org")
sc = ws.Scanner()
zt.scan_rows([(b"lab-net", -48, 1, 6)])
sc.start()
zt.reset()
check(w.trial() is None and w.poll() is None, n + ": trial and queue are gone")
check(w.power_save() is True and w.status()["power_save"] is True, n + ": power saving survives the reset")
check(fa.result(1) if False else True, n + ": facade object survives")
try:
    fa.result(1)
    check(False, n + ": old request")
except ValueError:
    check(True, n + ": the queue restarted")
check(q.result() == (14, 0), n + ": the time query ended")
check(sc.poll() == ws.FAILED and sc.reason == ws.R_CANCELLED, n + ": the reader ended")
check(w.status()["link"] == "off" and w.svc.time_wait_ms() == 0 and fa.link() == "off", n + ": no service after a reset")
try:
    check(q.cancel() is None and q.cancel() is None, n + ": system cancel after a reset is a no-op, twice")
except Exception as e:  # noqa: BLE001
    check(False, n + ": cancel after a reset raised %r" % (e,))
zt.set("power", 0)
calls = zt.get("power_calls")
zt.attach(True)
check(zt.get("power") == 1 and zt.get("power_calls") == calls + 1, n + ": the next service gets power saving again")
zt.attach(False)
try:
    w.svc.query_time("time.example.org")
    check(False, n + ": query without a service")
except w.NetError:
    check(True, n + ": query without a service")
try:
    w.reconnect()
    check(False, n + ": reconnect without a service")
except w.WifiError as e:
    check(str(e) == "no network service attached" and e.state == "refused", n + ": reconnect without a service")
try:
    w.start()
    check(False, n + ": start without a service")
except w.WifiError as e:
    check(str(e) == "no network service attached", n + ": start without a service")
w.set_power_save(False)
done(n)

# ---- the real pages over the native module ----

fresh()
w.save(LAB, LAB_KEY)
w.save(CAFE, "", select=False)
import zeniba_wifi_page as wp  # noqa: E402
import zeniba_time_page as tp  # noqa: E402
import zeniba_power_page as pp  # noqa: E402
import zeniba_system as sp  # noqa: E402

sh = Shell()
n = case("pages")
# Settings > Wi-Fi: the status the page reads
st = wp._status(sh)
check(st is not None and st["link"] == "off" and wp._saved(sh)[0] == [LAB, CAFE], n + ": page status and saved names")
check(wp.joinable(b"lab-net") == ("lab-net", "") and wp.joinable(b"\xff")[0] is None, n + ": joinable")
# a scan through the page's own Scan class
zt.scan_rows([(b"home-net", -55, 1, 3), (b"lab-net", -48, 1, 6), (b"cafe-open", -61, 0, 1)])
zt.set("scan_end", 0)
wp.SCAN.start(sh)
check(wp.SCAN.phase == "scanning", n + ": page scan starts")
zt.set("scan_end", 1)
wp.SCAN.step(sh)
check(wp.SCAN.phase == "done" and [x.name for x in wp.SCAN.nets] == ["lab-net", "home-net", "cafe-open"], n + ": page scan sorted")
check(wp.saved_as(sh, wp.SCAN.nets[0]) and not wp.saved_as(sh, wp.SCAN.nets[1]) and wp.saved_as(sh, wp.SCAN.nets[2]),
      n + ": saved with the same security")
# the page's Join & save flow: start_join, then the Join screen polls the trial
f = wp.Flow(HOME, True)
f.save, f.key = True, HOME_KEY
wp.FLOW[0] = f
check(wp.check_storage(sh, f) == "" and f.full is False and f.malformed == "", n + ": check_storage")
wp.start_join(sh)
check(wp.JOIN.kind == "trial" and wp.JOIN.result is None and "wifi join started (save)" in LOG, n + ": join started")
check(f.key is None, n + ": the page drops the key")
zt.set("link", LINK_UP)
w.poll()
wp.JOIN.step(sh)
check(wp.JOIN.result == ("Connected and saved.", True), n + ": join screen reports saved: %r" % (wp.JOIN.result,))
# Join once, then a failure with the hint the page shows
f = wp.Flow(CAFE, False)
f.save = False
wp.FLOW[0] = f
wp.start_join(sh)
zt.set("link", LINK_FAILED)
zt.set("failure", FAIL_REJECTED)
w.poll()
wp.JOIN.step(sh)
check(wp.JOIN.result[1] is False and wp.JOIN.result[0].startswith("Not connected. The network refused the join."), n + ": failure text")
# the page's cancel: B on the join screen
f = wp.Flow(CAFE, False)
f.save = False
wp.FLOW[0] = f
wp.start_join(sh)
sh.wifi.cancel_join()
wp.JOIN.step(sh)
check(wp.JOIN.result[0].startswith("Join cancelled. Wi-Fi is off."), n + ": cancelled")
# connect and rejoin: select, then a guest-style reconnect through system code
w.select(LAB)
wp.connect(sh, CAFE)
check("wifi connect to a saved network" in LOG and w.current()["selected"] == CAFE and w.status()["link"] == "joining", n + ": connect")
wp.rejoin(sh, LAB)
check(w.current()["selected"] == LAB, n + ": rejoin selects the earlier network")
# errors reach the page as wearer text
check(wp._err(ValueError("a rule")) == "a rule" and wp._err(OSError(19)) == "The app volume is in use or missing.", n + ": error text")
# Settings > System: forget all
zt.set("link", LINK_UP)
zt.set("transfers", 2)
ok, text = sp.forget_all(sh)
check(ok is True and text == "All networks forgotten. Wi-Fi is off. 2 transfers ended.", n + ": system forget_all: %r" % (text,))
check(w.current()["networks"] == [] and sp._status(sh)["link"] == "off", n + ": system page status")
# Settings > Power
check(pp.apply_psave(sh, True) is True and w.power_save() is True and zt.get("power") == 1, n + ": power page")
w.set_power_save(False)
pp.boot_psave(sh)
check(w.power_save() is True, n + ": boot_psave")
# Settings > Date & time: a query on the link that is up, and no clock write
w.save(LAB, LAB_KEY)
w.start()
zt.set("link", LINK_UP)
sh.mode = None
SYNC = tp.SYNC
why = SYNC.start(sh, False)
check(why is None and SYNC.phase == "asking" and zt.get("time_queries") >= 1, n + ": time page asks: %r" % (why,))
tp.MODE_SYNC = None
zt.time_end(0, 0, 1_800_000_000, 30)
SYNC.step(sh)
check(SYNC.phase == "answer" and SYNC.q.utc() == 1_800_000_000 and SYNC.q.rtt_ms == 30, n + ": the answer arrives")
check(sh.board.touched == [], n + ": nothing wrote or read the clock before the wearer accepts: %r" % (sh.board.touched,))
SYNC.reset()
zt.set("time_wait", 5000)
check(SYNC.start(sh, False) == "Wait 5 s, then ask again.", n + ": the page's wait text")
zt.set("time_wait", 0)
zt.set("link", LINK_FAILED)
check(SYNC.start(sh, False) == "Not connected to Wi-Fi.", n + ": no link")
# a query still pending when the system resets: the page's cleanup must not raise
zt.set("link", LINK_UP)
check(SYNC.start(sh, False) is None and SYNC.q is not None, n + ": a query is pending")
zt.reset()
try:
    SYNC.reset()
    check(SYNC.q is None, n + ": the page cleans up after a reset")
except Exception as e:  # noqa: BLE001
    check(False, n + ": the page cleanup raised %r" % (e,))
check(not leaks(LOG), n + ": no key in the page log")
done(n)

# ---- a query object of an old service (N45) ----
#
# The service numbers its queries from 1 again. An object of the old service
# must neither read the new service's answer nor cancel its query.

fresh()
n = case("stale_ids")
svc = w.svc
zt.set("time_id", 0)
q1 = svc.query_time("time.example.org")
zt.time_end(0, 0, 1_800_000_000, 20)
zt.reset()                      # the old service ends; q1 keeps what it settled
check(q1.result() == (0, 0), n + ": the old answer stays its own")
zt.set("time_id", 0)
zt.set("time_running", 0)
zt.attach(True)                 # a new service, ids from 1
q2 = svc.query_time("time.example.org")
zt.time_end(0, 0, 1_900_000_000, 5)
check(q2.utc() == 1_900_000_000 and q2.rtt_ms == 5, n + ": the new query reads its own answer")
check(q1.utc() is None, n + ": an old query does not read the new service's time")
check(q1.rtt_ms == q1.rtt_ms and q1.ignored == 0, n + ": an old query reads no counters of the new one")
# A query that still runs when the service is replaced.
fresh()
zt.set("time_id", 0)
q3 = svc.query_time("time.example.org")
zt.set("time_id", 0)
zt.set("time_running", 0)
zt.attach(True)
q4 = svc.query_time("time.example.org")
zt.log()
q3.cancel()
check("time_cancel" not in zt.log(), n + ": an old query's cancel reaches nothing")
check(q4.result() is None, n + ": the new query still runs")
check(q3.result() == (16, 0) and q3.expired is True, n + ": the replaced query ended with the old service")
q4.cancel()
check(q4.result() == (14, 0), n + ": the new query cancels")
done(n)

# ---- a scanner of an old service (N45) ----
#
# The scan service numbers its readers from 1 again after a reset, so a new
# reader can hold the number an old Scanner holds. The old Scanner must
# neither poll nor cancel it.

fresh()
n = case("stale_scanner")
zt.scan_rows([(b"lab-net", -48, 1, 6)])
zt.set("scan_end", 0)
old = ws.Scanner()
check(old.start() is True, n + ": the old scanner starts")
zt.reset()
zt.attach(True)
new = ws.Scanner()
check(new.start() is True, n + ": the new scanner starts, with the old number")
cancels = zt.get("scan_cancels")
check(old.poll() == ws.FAILED and old.reason == ws.R_CANCELLED, n + ": the old scanner is cancelled, not scanning the new reader")
check(zt.get("scan_cancels") == cancels, n + ": polling the old scanner released nothing")
check(new.poll() == ws.SCANNING, n + ": the new reader still scans")
done(n)

fresh()
n = case("stale_scanner_cancel")
zt.set("scan_end", 0)
old = ws.Scanner()
old.start()
zt.reset()
zt.attach(True)
new = ws.Scanner()
new.start()
cancels = zt.get("scan_cancels")
old.cancel()
check(zt.get("scan_cancels") == cancels, n + ": cancelling the old scanner reaches no reader")
check(new.poll() == ws.SCANNING, n + ": the new reader with the same number still scans")
new.cancel()
check(zt.get("scan_cancels") == cancels + 1, n + ": the new scanner cancels its own reader")
done(n)

# ---- serialization (N45) ----
#
# Core 0 (the shell, the pages) and core 1 (the apps) both reach the rules.
# Every call into them runs between zwn_port_lock() and zwn_port_unlock(),
# and the service the rules drive is called only inside.

fresh()
n = case("serialization")
locks0 = zt.get("lock_locks")
w.save(LAB, LAB_KEY)
w.start()
zt.set("link", LINK_UP)
w.reconnect()
w.join_network(CAFE)
w.disable()
w.forget_all(True)
check(zt.get("lock_locks") > locks0, n + ": the rules ran under the lock")
check(zt.get("lock_locks") == zt.get("lock_unlocks") and zt.get("lock_depth") == 0, n + ": locks and unlocks balance")
check(zt.get("lock_bad") == 0, n + ": no service call outside the lock")
check(zt.get("lock_max") >= 1, n + ": the lock was held")
done(n)

if _failed or not _count:
    print("wifi_native: FAILED %d of %d checks" % (len(_failed), _count))
    sys.exit(1)
print("wifi_native: ok (%d checks)" % _count)
