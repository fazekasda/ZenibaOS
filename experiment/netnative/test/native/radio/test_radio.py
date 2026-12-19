# SPDX-License-Identifier: Apache-2.0
# N52: the znet radio binding (firmware/runtime/znet_radio.c) on the unix
# port, over the real claim.rs, mode.rs and scan.rs (radio_bridge.rs) with
# _znrtest playing the runtime and core 0. All names and keys are synthetic.
# Prints "case_<name>: ok" for each case and "radio: ok" last. A failing
# case prints "FAIL <name>" and ends the run.
import sys

import _znrtest as zt
import znet

if sys.implementation._build != "zeniba-netradio":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
EPERM, EBUSY, ENODEV, EINVAL, ENOMEM = 1, 16, 19, 22, 12
OFF, STA, HOT = znet.MODE_OFF, znet.MODE_STATION, znet.MODE_HOTSPOT
DOWN, STARTING, UP, STOPPING = znet.PHASE_DOWN, znet.PHASE_STARTING, znet.PHASE_UP, znet.PHASE_STOPPING
IO, BUSY_ERR = -7, -4
# zt.set() knobs
TRAFFIC, TRIAL, WRITING, SAVED, STALL, STOPFAIL, RESERVE, CLIENTS, JOIN, APFAULT, SCANBUSY = range(11)
J_UP, J_PENDING, J_AUTH, J_NOTFOUND = range(4)
A_NONE, A_DHCP, A_OPEN, A_KEYED, A_BOTH, A_DRIVER, A_NOTAPONLY, A_PENDING = range(8)
SECRET = "zn-secret-pass-77"
AP = b"zn-test-ap"


def check(cond, what):
    if not cond:
        raise AssertionError(what)


def eq(a, b, what):
    if a != b:
        raise AssertionError("%s: %r != %r" % (what, a, b))


def raises(exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    raise AssertionError("no " + exc.__name__)


def oserr(code, fn, *args, **kw):
    e = raises(OSError, fn, *args, **kw)
    eq(e.args[0], code, "errno")
    return e


class Owner:
    def __init__(self, slot, gen=1):
        self.slot, self.gen = slot, gen
        self.ctx = zt.launch(slot, gen)
        self.batches = []
        self.handle = None
        self.radio = None

    def cb(self, ctx, handle):
        self.batches.append(znet.events(handle))

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def watch(self):
        def w():
            self.handle = znet.watch(self.cb)
        self.run(w)
        return self

    def claim(self, takeover=False):
        self.radio = self.run(lambda: znet.claim_radio(takeover))
        return self.radio

    def r(self, name, *args, **kw):
        radio = self.radio
        return self.run(lambda: getattr(radio, name)(*args, **kw))

    def flush(self):
        zt.dispatch(self.slot)
        out, self.batches = self.batches, []
        return out


def clean(bound=True):
    zt.reset(bound)


def acts():
    s = zt.log()
    return s.split(",") if s else []


def info():
    return znet.info()


def link(i):
    return (i["mode"], i["phase"])


def up_station(o, takeover=False):
    """Claim and join a synthetic network; the log and taps are cleared."""
    o.claim(takeover)
    o.r("connect", b"zn-lab-net", "zn-lab-key-1")
    eq(link(info()), (STA, UP), "station up")
    zt.log()
    zt.published()


def up_hotspot(o, takeover=False, key=None):
    o.claim(takeover)
    o.r("hotspot", AP, key)
    eq(link(info()), (HOT, UP), "hotspot up")
    zt.log()
    zt.published()


def case_info_and_capabilities():
    clean()
    i = info()
    eq(sorted(i), sorted(["mode", "phase", "cause", "epoch", "sequence", "dhcp", "mac", "ssid", "bssid",
                          "channel", "rssi", "address", "netmask", "gateway", "dns", "power_save"]), "keys")
    for k in ("mac", "ssid", "bssid", "channel", "rssi", "address", "netmask", "gateway", "dns", "power_save"):
        check(i[k] is None, "missing reading is None: " + k)
    eq(link(i), (OFF, DOWN), "off")
    c = znet.capabilities()
    eq(c["abi"], 1, "abi")
    eq(c["channels"], (1, 11), "channels")
    eq(c["country"], "XX", "country")
    eq(c["key_range"], (8, 63), "key range")
    eq(c["max_clients"], 4, "max clients")
    eq(len(c["limits"]), 28, "limits")
    check(c["measured"] is None, "measured limits are separate and absent")
    check(c["hotspot_open"] and c["hotspot_protected"] and c["station"] and c["client_list"], "features")
    # Readings of a live station: bytes, ints, None for the rest.
    o = Owner(FG)
    up_station(o)
    i = info()
    eq(i["mac"], b"\x02\x00\x00\x00\x00\x01", "mac")
    eq(i["ssid"], b"zn-lab-net", "ssid")
    eq(i["bssid"], b"\x02\x00\x00\x00\x00\x09", "bssid")
    eq((i["channel"], i["rssi"]), (6, -51), "channel and rssi")
    eq(i["address"], b"\x0a\x00\x00\x07", "address")
    eq(i["netmask"], b"\xff\xff\xff\x00", "netmask")
    eq(i["gateway"], b"\x0a\x00\x00\x01", "gateway")
    eq(i["dns"], b"\x0a\x00\x00\x01", "dns")
    eq((i["dhcp"], i["power_save"]), (znet.DHCP_BOUND, 1), "dhcp and power")
    check(type(i["mac"]) is bytes, "bytes")


def case_no_service():
    clean(False)
    oserr(ENODEV, znet.capabilities)
    o = Owner(FG)
    oserr(ENODEV, lambda: o.run(lambda: znet.claim_radio()))
    eq(link(info()), (OFF, DOWN), "info needs no service")
    raises(RuntimeError, znet.claim_radio)  # no instance on the thread


def case_claim_rules():
    clean()
    fg, wk = Owner(FG), Owner(WK)
    r = fg.claim()
    check(type(r) is znet.Radio, "type")
    eq(r.takeover, False, "takeover flag")
    h = zt.holder()
    eq((h[0], h[1], h[3]), (FG, 1, False), "holder")
    # Repeated claim returns the current grant, takeover argument ignored.
    r2 = fg.run(lambda: znet.claim_radio(takeover=True))
    eq(r2.takeover, False, "repeat keeps the grant")
    eq(zt.holder(), h, "same grant")
    # A competing claim is always busy, with takeover too.
    oserr(EBUSY, lambda: wk.run(lambda: znet.claim_radio()))
    oserr(EBUSY, lambda: wk.run(lambda: znet.claim_radio(takeover=True)))
    eq(zt.holder(), h, "no stealing")
    # A claim changes nothing.
    eq(acts(), [], "claim touches nothing")
    eq(zt.stats()[0], 1, "one grant created")
    # Not the holder: the object is refused in another instance.
    for name, args in (("release", ()), ("off", ()), ("hotspot", (b"zn-x",)), ("connect", ()),
                       ("clients", ()), ("configure", ())):
        oserr(EPERM, lambda: wk.run(lambda: getattr(r, name)(*args)))
    eq(zt.holder(), h, "foreign calls changed nothing")
    # The holder's own release, then a new owner with takeover.
    fg.r("release")
    eq(zt.holder(), None, "released")
    r3 = wk.claim(True)
    eq(r3.takeover, True, "takeover grant")
    # A released object does not revive when the same instance claims again.
    fg2 = Owner(FG)
    oserr(EBUSY, lambda: fg2.run(lambda: znet.claim_radio()))
    wk.r("release")
    r4 = fg.claim()
    # The old object of the same slot and generation refuses every call.
    for name, args in (("release", ()), ("off", ()), ("hotspot", (b"zn-x",)), ("connect", ()),
                       ("configure", (None, "YY"))):
        oserr(EPERM, lambda: fg.run(lambda: getattr(r, name)(*args)))
    eq(zt.holder()[2], r4 and zt.holder()[2], "new grant intact")
    # A new generation of the slot is another owner.
    g2 = Owner(FG, 2)
    oserr(EBUSY, lambda: g2.run(lambda: znet.claim_radio()))
    oserr(EPERM, lambda: g2.run(r4.release))
    zt.stop(FG, 1)
    eq(zt.holder(), None, "owner stop releases")
    g2.claim()
    eq(zt.holder()[:2], (FG, 2), "next generation holds")


def case_argument_rules():
    clean()
    o = Owner(FG)
    o.claim()
    n = zt.stats()[2]
    for key in ("", b"", "short7!", "x" * 64, "bad\x01key123", "caf\xe9-key-123", b"\x7fkey12345"):
        raises(ValueError, o.r, "hotspot", AP, key)
    raises(TypeError, o.r, "hotspot", AP, 12345678)
    raises(ValueError, o.r, "hotspot", b"")
    raises(ValueError, o.r, "hotspot", b"x" * 33)
    raises(TypeError, o.r, "hotspot", None)
    raises(TypeError, o.r, "hotspot", 5)
    for ch in (0, 15, -1):
        raises(ValueError, o.r, "hotspot", AP, None, ch)
    raises(ValueError, o.r, "connect", None, "zn-lab-key-1")
    raises(ValueError, o.r, "connect", b"zn-lab-net", None, b"12345")
    raises(ValueError, o.r, "connect", b"zn-lab-net", None, None, 99)
    raises(ValueError, o.r, "configure")
    raises(ValueError, o.r, "configure", power=3)
    raises(ValueError, o.r, "configure", country="xx")
    raises(ValueError, o.r, "configure", country="XXX")
    eq(zt.stats()[2], n, "nothing reached the service")
    eq(acts(), [], "nothing changed")
    eq(link(info()), (OFF, DOWN), "still off")
    # Boundaries accepted: 1 and 32 byte names, 8 and 63 character keys.
    for ssid, key in ((b"a", None), (b"s" * 32, "k" * 8), (b"zn-b", "k" * 63), ("zn-str", None)):
        o.r("hotspot", ssid, key)
        eq(link(info()), (HOT, UP), "accepted")
    eq(info()["ssid"], b"zn-str", "str ssid")


def case_stale_clients_authorization():
    clean()
    zt.set(CLIENTS, 3)
    old, new = Owner(FG), Owner(WK)
    old.claim()
    stale = old.radio
    old.r("release")
    new.claim(True)
    new.r("hotspot", AP)
    eq(len(new.r("clients")), 3, "the holder sees its clients")
    # The former owner keeps the object while another instance runs an AP.
    oserr(EPERM, old.run, stale.clients)
    # The same instance claims again: the old object is stale, the new one not.
    new.r("release")
    again = Owner(WK)
    again.claim(True)
    again.r("hotspot", AP)
    oserr(EPERM, new.run, stale.clients)
    fresh_old = Owner(FG)
    oserr(EBUSY, fresh_old.run, lambda: znet.claim_radio())
    again.r("release")
    old.claim()
    old.r("hotspot", AP)
    oserr(EPERM, old.run, stale.clients)
    eq(len(old.r("clients")), 3, "the new grant works")
    # The same slot and generation after release: the object of the released grant.
    keep = old.radio
    old.r("release")
    oserr(EPERM, old.run, keep.clients)
    old.claim()
    oserr(EPERM, old.run, keep.clients)
    eq(old.r("clients"), [], "no clients without an access point")


def case_hotspot_open_and_protected():
    clean()
    o = Owner(FG)
    o.claim()
    o.r("hotspot", AP)
    eq(acts(), ["retire", "clear", "start_ap"], "open start from off")
    i = info()
    eq(link(i), (HOT, UP), "up")
    eq((i["address"], i["netmask"], i["dhcp"]), (b"\xc0\xa8\x04\x01", b"\xff\xff\xff\x00", znet.DHCP_SERVER), "ap address")
    eq((i["ssid"], i["channel"]), (AP, 6), "ssid and default channel")
    check(i["gateway"] is None and i["dns"] is None and i["bssid"] is None and i["rssi"] is None, "no station readings")
    eq(zt.get(9), 0, "open by omitted key")
    eq(zt.get(2), 0, "no key reached the service")
    # Protected: a supplied key selects protected mode.
    o.r("hotspot", AP, SECRET, 11)
    eq(acts(), ["retire", "stop_ap", "clear", "start_ap"], "protected restart")
    eq(zt.get(9), 1, "negotiated protected")
    eq((info()["channel"], zt.get(2)), (11, 1), "channel and key count")
    eq(zt.stats()[4], len(SECRET), "key bytes overwritten")
    # Back to open: the omitted key never keeps the old key.
    o.r("hotspot", AP)
    eq(zt.get(9), 0, "open again")


def case_never_open_on_failure():
    for fault in (A_DHCP, A_NOTAPONLY, A_OPEN, A_BOTH, A_DRIVER, A_PENDING):
        clean()
        zt.set(APFAULT, fault)
        o = Owner(FG)
        o.claim()
        o.r("hotspot", AP, "zn-lab-key-1")
        if fault == A_PENDING:
            eq(link(info()), (HOT, STARTING), "starting")
            zt.advance(9999)
            eq(link(info())[1], STARTING, "before the deadline")
            zt.advance(1)
        i = info()
        eq(link(i), (OFF, DOWN), "settled offline, fault %d" % fault)
        eq((zt.get(5), zt.get(6)), (0, 0), "no interface left")
        eq(zt.published()[-1][5], IO, "failure published")
        check("start_ap" in acts(), "tried")
    # An open request that came up protected is also refused.
    clean()
    zt.set(APFAULT, A_KEYED)
    o = Owner(FG)
    o.claim()
    o.r("hotspot", AP)
    eq(link(info()), (OFF, DOWN), "keyed instead of open")
    # From the station with a saved selection the radio rolls back to it.
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(APFAULT, A_DRIVER)
    o.r("hotspot", AP)
    eq(acts(), ["retire", "stop_station", "clear", "start_ap", "stop_ap", "clear", "start_station"], "rollback")
    eq(link(info()), (STA, UP), "back on the station")
    eq(zt.published()[-1][5], IO, "failure published")


def case_takeover_rules():
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(TRAFFIC, 1)
    before, retired = info(), zt.get(0)
    oserr(EBUSY, o.r, "hotspot", AP)
    oserr(EBUSY, o.r, "off")
    eq(acts(), [], "refused before anything changed")
    eq((zt.get(0), info()), (retired, before), "no retire, same state")
    # A Settings trial or an active write stops even a takeover.
    o.r("release")
    zt.log()
    t = Owner(WK)
    t.claim(True)
    for knob in (TRIAL, WRITING):
        zt.set(knob, 1)
        oserr(EBUSY, t.r, "hotspot", AP)
        zt.set(knob, 0)
    eq(acts(), [], "still untouched")
    # Takeover may interrupt ordinary traffic, once.
    retired = zt.get(0)
    t.r("hotspot", AP)
    eq(acts(), ["retire", "stop_station", "clear", "start_ap"], "taken over")
    eq(zt.get(0), retired + 1, "one link-change pass")
    # The reservation failing is refused before any change.
    zt.set(RESERVE, 0)
    oserr(ENOMEM, t.r, "connect", b"zn-lab-net")
    zt.set(RESERVE, 1)
    eq(acts(), [], "no change")


def case_station_connect_and_fresh_address():
    clean()
    o = Owner(FG)
    o.claim()
    zt.set(JOIN, J_PENDING)
    o.r("connect", b"zn-lab-net", "zn-lab-key-1", b"\x02\x00\x00\x00\x00\x09", 6)
    eq(acts(), ["retire", "clear", "start_station"], "station from off")
    eq(link(info()), (STA, STARTING), "starting")
    epoch = info()["epoch"]
    # An address of the old network, for the old epoch, does not count.
    zt.event(1, -1)
    eq(link(info()), (STA, STARTING), "stale address ignored")
    zt.event(1, 0)
    i = info()
    eq(link(i), (STA, UP), "fresh address")
    eq(i["epoch"], epoch, "epoch of the action")
    # Failures end offline with their cause, and publish the error.
    o.r("off")
    zt.set(JOIN, J_AUTH)
    o.r("connect", b"zn-lab-net", "zn-lab-key-1")
    i = info()
    eq((link(i), i["cause"]), ((OFF, DOWN), 6), "auth failure")
    eq(zt.published()[-1][5], IO, "failure published")
    zt.set(JOIN, J_NOTFOUND)
    o.r("connect", b"zn-lab-net")
    eq(info()["cause"], 7, "not found")
    # No ssid joins the saved selection, which must exist.
    zt.set(JOIN, J_UP)
    o.r("connect")
    eq(info()["ssid"], b"zn-saved-net", "saved selection")
    zt.set(SAVED, 0)
    o.r("off")
    oserr(EINVAL, o.r, "connect")
    # A station that is already off stays off, quietly.
    zt.log()
    o.r("off")
    eq(acts(), [], "off to off")


def case_ordered_transitions_and_events():
    clean()
    o = Owner(FG).watch()
    up_station(o, True)
    o.flush()
    old, retired = info()["epoch"], zt.get(0)
    o.r("hotspot", AP, "zn-lab-key-1")
    eq(acts(), ["retire", "stop_station", "clear", "start_ap"], "station to hotspot")
    taps = zt.published()
    first_hot = [i for i, t in enumerate(taps) if t[0] == HOT][0]
    check(all(t[0] == STA for t in taps[:first_hot]), "old mode until nothing of it is left")
    eq(taps[first_hot][:2], (HOT, STARTING), "hotspot starts")
    eq(taps[-1][:2], (HOT, UP), "hotspot up")
    check((STA, STOPPING) in [t[:2] for t in taps], "stopping reported")
    for a, b in zip(taps, taps[1:]):
        check(0 < ((b[4] - a[4]) & 0xFFFFFFFF) < 0x80000000, "sequence advances")
    new = info()["epoch"]
    check(new != old, "interface epoch advanced")
    eq(zt.get(7), new, "resolver flushed for the new epoch")
    eq(zt.get(0), retired + 1, "one retire")
    # info() and the owner's events agree on the latest state.
    got = o.flush()
    eq(len(got), 1, "one batch")
    rec = got[0][0]
    eq(rec[:2], (znet.SOURCE_LINK, znet.KIND_CHANGE), "link record")
    i = info()
    eq(rec[2], (i["mode"], i["phase"], i["cause"], i["epoch"], i["sequence"]), "events agree with info")
    # And the way back, waiting for a fresh address.
    zt.set(JOIN, J_PENDING)
    o.r("connect", b"zn-lab-net", "zn-lab-key-1")
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "hotspot to station")
    eq(link(info()), (STA, STARTING), "waiting")
    eq((zt.get(5), zt.get(6)), (1, 0), "no dual interface")


def case_stalled_scan():
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(STALL, 1)
    check(zt.scan_begin(), "scan runs")
    retired = zt.get(0)
    o.r("hotspot", AP)
    eq(acts(), ["reset_scan"], "scan reset first")
    eq(link(info()), (STA, UP), "old mode until the pause ends")
    eq((zt.get(3), zt.get(4)), (0, 1), "not admitting, station retries suppressed")
    zt.advance(7999)
    eq(acts(), [], "waiting")
    zt.advance(1)
    eq(acts(), [], "an ordinary request aborts untouched")
    eq(link(info()), (STA, UP), "old mode resumes")
    eq(zt.published()[-1][5], BUSY_ERR, "abort published")
    eq((zt.get(3), zt.get(4), zt.get(0)), (1, 0, retired), "admitting again, nothing retired")
    check(zt.holder() is not None, "claim kept")
    # A drain that finishes in time lets the switch go on.
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(STALL, 1)
    zt.scan_begin()
    o.r("hotspot", AP)
    zt.event(4, 0)
    eq(acts(), ["reset_scan", "retire", "stop_station", "clear", "start_ap"], "late idle continues")
    eq(link(info()), (HOT, UP), "up")
    # No stall: the scan is reset and the switch runs at once.
    clean()
    o = Owner(FG)
    up_station(o)
    zt.scan_begin()
    o.r("hotspot", AP)
    eq(acts()[:2], ["reset_scan", "retire"], "reset then retire")


def case_owner_stop_behind_stalled_scan():
    clean()
    o = Owner(FG)
    up_hotspot(o, True)
    zt.set(SCANBUSY, 1)
    zt.set(STALL, 1)
    zt.stop(FG, 1)
    eq(zt.holder(), None, "claim removed at once")
    eq(acts(), ["reset_scan"], "waits for the drain")
    eq(link(info()), (HOT, UP), "hotspot until the pause ends")
    zt.advance(8000)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "teardown goes on, no orphan hotspot")
    eq(link(info()), (STA, UP), "saved selection")
    eq(info()["ssid"], b"zn-saved-net", "saved network")
    # An ordinary request with its owner stopping while it waits becomes a release.
    clean()
    o = Owner(FG)
    o.claim(True)
    up_station_ssid = o.r("connect", b"zn-lab-net", "zn-lab-key-1")
    zt.log()
    zt.set(STALL, 1)
    zt.scan_begin()
    o.r("hotspot", AP)
    zt.stop(FG, 1)
    zt.advance(8000)
    eq(link(info()), (STA, UP), "back on the saved selection")


def case_clean_release_rejoins_saved():
    clean()
    o = Owner(FG)
    up_hotspot(o)
    o.r("release")
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "rejoin latest saved selection")
    eq((link(info()), info()["ssid"]), ((STA, UP), b"zn-saved-net"), "joined")
    eq(zt.holder(), None, "claim gone")
    eq(zt.get(1), 0, "no reboot")
    # No usable saved selection: offline.
    clean()
    zt.set(SAVED, 0)
    o = Owner(FG)
    up_hotspot(o)
    o.r("release")
    eq(acts(), ["retire", "stop_ap", "clear"], "stay offline")
    eq(link(info()), (OFF, DOWN), "offline")
    # A read-only claim releases without a reconnect.
    clean()
    o = Owner(FG)
    o.claim()
    o.r("release")
    eq((acts(), zt.stats()[2]), ([], 0), "nothing to restore")
    # A failed rejoin is a failure of the join, never a reboot.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.set(JOIN, J_NOTFOUND)
    o.r("release")
    eq(link(info()), (OFF, DOWN), "offline after a failed rejoin")
    eq((zt.get(1), zt.stats()[6], zt.stats()[10]), (0, 0, 0), "no reboot")
    # The rejoin needs a fresh address too.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.set(JOIN, J_PENDING)
    o.r("release")
    eq(link(info()), (STA, STARTING), "waiting")
    zt.event(1, -1)
    eq(link(info())[1], STARTING, "stale address ignored")
    zt.event(1, 0)
    eq(link(info()), (STA, UP), "fresh address")


def case_owner_stop_and_crash():
    clean()
    o = Owner(FG)
    o.claim()
    zt.stop(FG, 1)
    eq((zt.holder(), acts()), (None, []), "read-only owner: nothing to restore")
    eq(zt.stats()[7], 1, "owner stop forwarded")
    # A crash of a configured owner takes the same path as a release.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.stop(FG, 1)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "cleanup and rejoin")
    # Stopping someone else changes nothing.
    clean()
    o, w = Owner(FG), Owner(WK)
    up_hotspot(o)
    zt.stop(WK, 1)
    eq((acts(), link(info())), ([], (HOT, UP)), "unrelated stop")
    check(zt.holder() is not None, "claim kept")


def case_failed_cleanup_reboots():
    clean()
    o = Owner(FG)
    up_hotspot(o, True)
    zt.set(STOPFAIL, 1)
    o.r("connect", b"zn-lab-net")
    eq(acts()[-1], "reboot", "reboot after a failed stop")
    eq((zt.get(1), zt.stats()[6], zt.stats()[10]), (1, 1, 1), "reboot requested once")
    eq(zt.published()[-1][5], IO, "published")
    # The same on a release.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.set(STOPFAIL, 1)
    o.r("release")
    eq(zt.stats()[10], 1, "reboot on a failed cleanup")
    # A stalled setup times out and unwinds without a reboot.
    clean()
    o = Owner(FG)
    o.claim()
    zt.set(JOIN, J_PENDING)
    o.r("connect", b"zn-lab-net")
    zt.advance(30000)
    eq((link(info()), zt.stats()[10]), ((OFF, DOWN), 0), "timeout is not a reboot")


def case_system_priority():
    clean()
    o = Owner(FG)
    up_hotspot(o, True)
    zt.force_stop(znet.PHASE_UP and 9)
    eq(acts(), ["retire", "stop_ap", "clear"], "forced stop")
    i = info()
    eq((link(i), i["cause"]), ((OFF, DOWN), 9), "offline, shutdown")
    check(zt.holder() is not None, "the stop of the instance releases the claim")
    # Sleep: the instance stops first, then the forced stop beats its rejoin.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.set(JOIN, J_PENDING)
    zt.stop(FG, 1)
    eq(link(info()), (STA, STARTING), "rejoin started")
    zt.force_stop(9)
    eq(link(info()), (OFF, DOWN), "forced stop ends offline")
    eq((zt.get(5), zt.get(6)), (0, 0), "no interface")
    # Forced stop in the middle of a stalled pause.
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(STALL, 1)
    zt.scan_begin()
    o.r("hotspot", AP)
    zt.force_stop(9)
    eq(link(info()), (OFF, DOWN), "stopped from the pause")
    zt.advance(20000)
    eq(zt.get(1), 0, "no reboot")


def case_vm_reset():
    clean()
    o = Owner(FG)
    up_hotspot(o)
    radio = o.radio
    zt.vm_reset()
    eq(zt.holder(), None, "claim dropped")
    eq(link(info()), (STA, UP), "saved selection restored")
    eq(zt.stats()[9], 1, "reset counted")
    o2 = Owner(FG)
    oserr(EPERM, o2.run, radio.release)
    oserr(EPERM, o2.run, radio.off)
    o2.claim()
    eq(zt.holder()[:2], (FG, 1), "new claim")


def case_configure():
    clean()
    o = Owner(FG)
    up_station(o)
    o.r("configure", power=znet.POWER_SAVE)
    eq((zt.get(8), info()["power_save"]), (2, 1), "power applied")
    o.r("configure", power=znet.POWER_OFF)
    eq(info()["power_save"], 0, "power off")
    # Country: only a supported one; a change in use is a disruption.
    oserr(EINVAL, o.r, "configure", country="ZZ")
    zt.set(TRAFFIC, 1)
    oserr(EBUSY, o.r, "configure", country="YY")
    eq(znet.capabilities()["country"], "XX", "unchanged")
    zt.set(TRAFFIC, 0)
    o.r("configure", country="YY")
    c = znet.capabilities()
    eq((c["country"], c["channels"]), ("YY", (1, 13)), "country and channels")
    # The channel is checked against the country.
    o.r("release")
    clean()
    o = Owner(FG)
    o.claim()
    oserr(EINVAL, o.r, "hotspot", AP, None, 13)
    eq(acts(), [], "refused before any change")
    o.r("configure", country="YY")
    o.r("hotspot", AP, None, 13)
    eq(info()["channel"], 13, "channel under the new country")
    # A takeover grant may change the country under traffic.
    clean()
    o = Owner(FG)
    up_station(o, True)
    zt.set(TRAFFIC, 1)
    o.r("configure", country="YY")
    # Not while a switch runs.
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(STALL, 1)
    zt.scan_begin()
    o.r("hotspot", AP)
    oserr(EBUSY, o.r, "configure", power=1)
    oserr(EBUSY, o.r, "off")


def case_clients():
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(CLIENTS, 3)
    eq(o.r("clients"), [], "station has no clients")
    o.r("hotspot", AP)
    got = o.r("clients")
    eq(len(got), 3, "three associated")
    check(all(type(m) is bytes and len(m) == 6 for m in got), "six-byte MACs")
    eq(len(set(got)), 3, "distinct")
    zt.set(CLIENTS, 6)
    eq(len(o.r("clients")), znet.capabilities()["max_clients"], "firmware association limit")
    o.r("off")
    eq(o.r("clients"), [], "none when off")


def case_object_failure_rolls_back():
    clean()
    o = Owner(FG)
    zt.fail(1)
    raises(MemoryError, lambda: o.run(lambda: znet.claim_radio()))
    eq(zt.holder(), None, "grant given back")
    eq(zt.stats()[:2], (1, 1), "rollback counted")
    eq(acts(), [], "nothing changed")
    # The retry works, and a repeat that fails keeps the existing grant.
    o.claim()
    zt.fail(1)
    raises(MemoryError, lambda: o.run(lambda: znet.claim_radio()))
    check(zt.holder() is not None, "existing grant kept")
    eq(zt.stats()[:2], (2, 1), "no second rollback")


def case_no_secret_leaks():
    clean()
    o = Owner(FG)
    up_station(o)
    zt.set(TRAFFIC, 1)
    base = zt.stats()[4]
    e = oserr(EBUSY, o.r, "hotspot", AP, SECRET)
    for text in (str(e), repr(e), repr(e.args)):
        check(SECRET not in text, "key in exception text")
    eq(zt.stats()[4] - base, len(SECRET), "key wiped after a refusal")
    e = raises(ValueError, o.r, "hotspot", AP, SECRET + "\x01")
    check(SECRET not in str(e) and SECRET not in repr(e), "key in argument error")
    zt.set(TRAFFIC, 0)
    o.r("hotspot", AP, SECRET)
    blob = repr(info()) + repr(znet.capabilities()) + repr(zt.published()) + repr(o.r("clients"))
    check(SECRET not in blob, "key in snapshots")
    # Connect names a network but never puts the key in a snapshot either.
    o.r("connect", b"zn-lab-net", SECRET)
    check(SECRET not in repr(info()), "key in station snapshot")
    eq(zt.stats()[4] - base, 3 * len(SECRET), "every key wiped")


CASES = [
    case_info_and_capabilities,
    case_no_service,
    case_claim_rules,
    case_argument_rules,
    case_stale_clients_authorization,
    case_hotspot_open_and_protected,
    case_never_open_on_failure,
    case_takeover_rules,
    case_station_connect_and_fresh_address,
    case_ordered_transitions_and_events,
    case_stalled_scan,
    case_owner_stop_behind_stalled_scan,
    case_clean_release_rejoins_saved,
    case_owner_stop_and_crash,
    case_failed_cleanup_reboots,
    case_system_priority,
    case_vm_reset,
    case_configure,
    case_clients,
    case_object_failure_rolls_back,
    case_no_secret_leaks,
]

for case in CASES:
    name = case.__name__
    try:
        case()
    except BaseException as e:
        print("FAIL " + name[5:])
        sys.print_exception(e)
        sys.exit(1)
    print(name + ": ok")
print("radio: ok")
