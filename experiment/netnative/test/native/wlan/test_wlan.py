# SPDX-License-Identifier: Apache-2.0
# N59: the znet WLAN aliases (firmware/runtime/znet_wlan.c) on the unix port,
# over the real claim.rs, mode.rs and scan.rs (radio_bridge.rs through
# _znrtest) and the real scan.c and scan_service.c (through _znwtest). All
# names and keys are synthetic. Prints "case_<name>: ok" for each case and
# "wlan: ok" last. A failing case prints "FAIL <name>" and ends the run.
import sys

import _znrtest as zt
import _znwtest as zw
import znet

if sys.implementation._build != "zeniba-netwlan":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
EPERM, EBUSY, ENODEV, EINVAL, ENOMEM = 1, 16, 19, 22, 12
EAGAIN, ETIMEDOUT, ECONNRESET, EOPNOTSUPP, ENOTCONN, ECANCELED = 11, 110, 104, 95, 107, 125
OFF, STA, HOT = znet.MODE_OFF, znet.MODE_STATION, znet.MODE_HOTSPOT
DOWN, STARTING, UP = znet.PHASE_DOWN, znet.PHASE_STARTING, znet.PHASE_UP
# zt.set() knobs
TRAFFIC, TRIAL, WRITING, SAVED, STALL, STOPFAIL, RESERVE, CLIENTS, JOIN, APFAULT, SCANBUSY = range(11)
J_UP, J_PENDING, J_AUTH, J_NOTFOUND = range(4)
A_NONE, A_DHCP, A_OPEN, A_KEYED, A_BOTH, A_DRIVER = range(6)
SECRET = "zn-secret-pass-77"
SECRET2 = "zn-other-secret-88"
AP = "zn-test-ap"
WPA = znet.SEC_WPA_WPA2
UNKNOWN = znet.SEC_UNKNOWN

sta = znet.WLAN(znet.STA_IF)
ap = znet.WLAN(znet.AP_IF)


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
        self.radio = None

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def claim(self, takeover=False):
        self.radio = self.run(lambda: znet.claim_radio(takeover))
        return self.radio

    def w(self, obj, name, *args, **kw):
        return self.run(lambda: getattr(obj, name)(*args, **kw))

    def stop(self):
        zt.stop(self.slot, self.gen)
        zw.stopped(self.slot, self.gen)


def clean(bound=True):
    zt.reset(bound)
    zw.reset()


def acts():
    s = zt.log()
    return s.split(",") if s else []


def info():
    return znet.info()


def link(i):
    return (i["mode"], i["phase"])


def switches():
    # The snapshot sequence moves with every change of the link, so a call that
    # reached the service and changed something shows here; a refusal or a
    # no-op does not.
    return info()["sequence"]


def hotspot_up(o, key=None):
    o.claim()
    o.w(ap, "config", ssid=AP, **({"key": key} if key else {}))
    o.w(ap, "active", True)
    eq(link(info()), (HOT, UP), "hotspot up")
    zt.log()


def case_constants_and_aliases():
    clean()
    check(znet.WLAN(0) is sta and znet.WLAN(znet.STA_IF) is sta and znet.WLAN() is sta, "station object")
    check(znet.WLAN(1) is ap and znet.WLAN(znet.AP_IF) is ap, "access point object")
    raises(ValueError, znet.WLAN, 2)
    raises(ValueError, znet.WLAN, -1)
    eq((znet.STA_IF, znet.AP_IF, znet.WLAN.IF_STA, znet.WLAN.IF_AP), (0, 1, 0, 1), "interface ids")
    eq((znet.STAT_IDLE, znet.STAT_CONNECTING, znet.STAT_CONNECT_NO_IP, znet.STAT_GOT_IP), (0, 1, 2, 3), "status")
    eq((znet.STAT_CONNECT_FAIL, znet.STAT_NO_AP_FOUND, znet.STAT_WRONG_PASSWORD), (-1, -2, -3), "failures")
    eq(znet.SEC_OPEN, 0, "open")
    eq(znet.SEC_WPA_WPA2, 0x00400006, "wpa wpa2")
    eq(znet.SEC_WPA3, 0x01000004, "wpa3")
    eq(znet.SEC_WPA2_WPA3, 0x01400004, "wpa2 wpa3")
    eq(UNKNOWN, -1, "unknown")
    eq((znet.PM_NONE, znet.PM_PERFORMANCE, znet.PM_POWERSAVE), (0x11140, 0xa11140, 0xa11142), "pm")
    for n in ("SEC_OPEN", "SEC_WPA_WPA2", "SEC_UNKNOWN", "PM_NONE", "PM_POWERSAVE"):
        eq(getattr(znet.WLAN, n), getattr(znet, n), "class constant " + n)
    for n in ("active", "isconnected", "status", "config", "ifconfig", "ipconfig", "connect", "disconnect",
              "scan_start", "scan"):
        check(hasattr(sta, n) and hasattr(ap, n), n)


def case_queries_need_no_claim():
    clean()
    for w in (sta, ap):
        eq((w.active(), w.isconnected(), w.status()), (False, False, 0), "off")
        eq(w.ifconfig(), ("0.0.0.0",) * 4, "no address")
        eq(w.ipconfig("addr4"), ("0.0.0.0", "0.0.0.0"), "addr4")
        eq((w.ipconfig("dhcp4"), w.ipconfig("has_dhcp4")), (False, False), "dhcp")
        eq(w.config("ssid"), "", "no ssid")
        eq(w.config("channel"), 0, "no channel")
        eq(w.config("pm"), znet.PM_PERFORMANCE, "default pm")
    oserr(ENODEV, sta.config, "mac")  # nothing published yet
    raises(ValueError, sta.config, "hostname")
    raises(ValueError, sta.config, "txpower")
    raises(ValueError, sta.config, "nothing")
    raises(ValueError, ap.config, "key")
    raises(ValueError, ap.config, "password")
    raises(TypeError, sta.config)
    raises(ValueError, sta.status, "nothing")
    eq(ap.config("security"), znet.SEC_OPEN, "open by default")
    raises(ValueError, sta.config, "security")
    raises(ValueError, sta.ipconfig, "addr6")
    # A query from an instance that holds nothing works the same.
    o = Owner(FG)
    eq(o.w(sta, "status"), 0, "query in an instance")
    eq(acts(), [], "queries touch nothing")
    eq(zw.stats()[:2], (0, 0), "no setter ran")


def case_authority_each_setter():
    clean()
    s0 = switches()
    fg, wk = Owner(FG), Owner(WK)
    setters = [
        ("sta.active(True)", lambda o: o.w(sta, "active", True)),
        ("sta.active(False)", lambda o: o.w(sta, "active", False)),
        ("ap.active(True)", lambda o: o.w(ap, "active", True)),
        ("ap.active(False)", lambda o: o.w(ap, "active", False)),
        ("sta.connect", lambda o: o.w(sta, "connect", "zn-lab-net", "zn-lab-key-1")),
        ("sta.connect bad ssid", lambda o: o.w(sta, "connect", 5)),
        ("sta.disconnect", lambda o: o.w(sta, "disconnect")),
        ("sta.config pm", lambda o: o.w(sta, "config", pm=znet.PM_NONE)),
        ("sta.config country", lambda o: o.w(sta, "config", country="YY")),
        ("ap.config ssid", lambda o: o.w(ap, "config", ssid=AP)),
        ("ap.config key", lambda o: o.w(ap, "config", key=SECRET)),
        ("ap.config bad", lambda o: o.w(ap, "config", channel=99)),
        ("sta.ifconfig dhcp", lambda o: o.w(sta, "ifconfig", "dhcp")),
        ("sta.ifconfig static", lambda o: o.w(sta, "ifconfig", ("10.1.1.2", "255.255.255.0", "10.1.1.1", "10.1.1.1"))),
        ("sta.ipconfig dhcp4", lambda o: o.w(sta, "ipconfig", dhcp4=True)),
        ("sta.ipconfig static", lambda o: o.w(sta, "ipconfig", addr4=("10.1.1.2", "255.255.255.0"), gw4="10.1.1.1", dns="10.1.1.1")),
        ("ap.status stations", lambda o: o.w(ap, "status", "stations")),
    ]
    # Nobody holds the claim.
    for name, fn in setters:
        e = oserr(EPERM, fn, fg)
    eq(zw.stats()[:2], (0, len(setters)), "refusals counted")
    eq(acts(), [], "no driver action")
    eq((switches(), zw.addr()), (s0, []), "service untouched")
    # Another instance holds it: still EPERM, first.
    wk.claim()
    for name, fn in setters:
        oserr(EPERM, fn, fg)
    eq(zw.stats()[:2], (0, 2 * len(setters)), "refusals counted again")
    eq(acts(), [], "no driver action")
    eq((switches(), zw.addr()), (s0, []), "service untouched")
    # The holder's own calls pass the check.
    n = zw.stats()[0]
    wk.w(sta, "active", True)
    wk.w(sta, "config", pm=znet.PM_NONE)
    wk.w(sta, "ifconfig", "dhcp")
    eq(zw.stats()[0] - n, 3, "three setters passed")
    eq(link(info()), (STA, UP), "station")
    # An argument error of the holder is a ValueError, of a stranger an EPERM.
    raises(ValueError, wk.w, sta, "connect", "")
    oserr(EPERM, fg.w, sta, "connect", "")


def case_stale_and_foreign_grants():
    clean()
    fg, wk = Owner(FG), Owner(WK)
    old = fg.claim()
    wk_fail = lambda: oserr(EPERM, wk.w, sta, "active", True)
    wk_fail()
    # Release: the former holder keeps the Radio object and its WLAN objects.
    fg.w(old, "release")
    oserr(EPERM, fg.w, sta, "active", True)
    wk.claim()
    oserr(EPERM, fg.w, sta, "active", True)
    oserr(EPERM, fg.w, ap, "config", ssid=AP)
    oserr(EPERM, fg.w, ap, "status", "stations")
    eq(acts(), [], "stale calls touched nothing")
    wk.w(sta, "active", True)
    eq(link(info()), (STA, UP), "the new holder works")
    # The old holder claims again after wk released: wk is now stale.
    wk.w(wk.radio, "release")
    fg.claim()
    oserr(EPERM, wk.w, sta, "disconnect")
    oserr(EPERM, wk.w, sta, "ifconfig", "dhcp")
    fg.w(sta, "disconnect")
    eq(link(info())[0], OFF, "off")
    zt.log()
    # Generation reset: the slot restarts with a new generation while the old
    # claim stands.
    g2 = Owner(FG, 2)
    oserr(EPERM, g2.w, sta, "active", True)
    oserr(EPERM, g2.w, sta, "config", pm=znet.PM_NONE)
    oserr(EBUSY, lambda: g2.run(lambda: znet.claim_radio()))
    eq(acts(), [], "new generation touched nothing")
    # The stop of the old generation frees the claim; only then g2 may claim.
    fg.stop()
    g2.claim()
    g2.w(sta, "active", True)
    eq(link(info()), (STA, UP), "new generation works")
    oserr(EPERM, fg.w, sta, "active", False)
    eq(link(info()), (STA, UP), "the old generation changed nothing")


def case_key_rules():
    clean()
    o = Owner(FG)
    o.claim()
    n = switches()
    bad = [
        ("empty ssid", dict(ssid="")),
        ("long ssid", dict(ssid="x" * 33)),
        ("int ssid", dict(ssid=5)),
        ("short key", dict(ssid="zn-lab-net", key="short")),
        ("empty key", dict(ssid="zn-lab-net", key="")),
        ("long key", dict(ssid="zn-lab-net", key="k" * 64)),
        ("control key", dict(ssid="zn-lab-net", key="zn-lab-key\x01x")),
        ("high key", dict(ssid="zn-lab-net", key=b"zn-lab-key\xc3\xa9x")),
        ("open with key", dict(ssid="zn-lab-net", key="zn-lab-key-1", security=znet.SEC_OPEN)),
        ("wpa without key", dict(ssid="zn-lab-net", security=WPA)),
        ("wpa3", dict(ssid="zn-lab-net", key="zn-lab-key-1", security=znet.SEC_WPA3)),
        ("bssid str", dict(ssid="zn-lab-net", bssid="02:00:00:00:00:09")),
        ("bssid short", dict(ssid="zn-lab-net", bssid=b"\x02\x00")),
        ("channel", dict(ssid="zn-lab-net", channel=15)),
        ("channel neg", dict(ssid="zn-lab-net", channel=-1)),
    ]
    for name, kw in bad:
        e = raises((ValueError, TypeError), o.w, sta, "connect", **kw)
        for text in (str(e), repr(e)):
            check(SECRET not in text and "zn-lab-key" not in text, "key in text: " + name)
    eq(switches(), n, "nothing reached the service")
    eq(acts(), [], "no driver action")
    # Station keys on the AP object, and the other way round.
    raises(ValueError, o.w, ap, "connect", "zn-lab-net")
    raises(ValueError, o.w, ap, "disconnect")
    raises(ValueError, o.w, sta, "config", ssid=AP)
    raises(ValueError, o.w, sta, "config", key=SECRET)
    raises(ValueError, o.w, sta, "config", channel=3)
    raises(ValueError, o.w, sta, "config", security=WPA)
    # Accepted forms: positional key, auth alias, bssid and channel.
    o.w(sta, "connect", "zn-lab-net", "zn-lab-key-1", auth=WPA, bssid=b"\x02\x00\x00\x00\x00\x09", channel=6)
    eq(link(info()), (STA, UP), "joined")
    eq(info()["ssid"], b"zn-lab-net", "ssid")
    o.w(sta, "disconnect")
    o.w(sta, "connect", b"zn-lab-net")
    eq(link(info()), (STA, UP), "open join with bytes")
    o.w(sta, "disconnect")
    o.w(sta, "connect", "zn-lab-net", None, security=znet.SEC_OPEN, channel=0)
    eq(link(info()), (STA, UP), "open join")


def case_sta_active_connect_disconnect():
    clean()
    o = Owner(FG)
    o.claim()
    o.w(sta, "active", True)
    eq(acts(), ["retire", "clear", "start_station"], "saved selection join")
    i = info()
    eq(link(i), (STA, UP), "up")
    eq((sta.active(), sta.isconnected(), sta.status()), (True, True, znet.STAT_GOT_IP), "station")
    eq((ap.active(), ap.isconnected(), ap.status()), (False, False, 0), "access point idle")
    eq(sta.ifconfig(), ("10.0.0.7", "255.255.255.0", "10.0.0.1", "10.0.0.1"), "ifconfig")
    eq(ap.ifconfig(), ("0.0.0.0",) * 4, "the other interface has none")
    eq(sta.ipconfig("addr4"), ("10.0.0.7", "255.255.255.0"), "addr4")
    eq((sta.ipconfig("gw4"), sta.ipconfig("dns")), ("10.0.0.1", "10.0.0.1"), "gw4 and dns")
    eq((sta.ipconfig("dhcp4"), sta.ipconfig("has_dhcp4")), (True, True), "dhcp")
    eq(sta.config("mac"), b"\x02\x00\x00\x00\x00\x01", "mac")
    eq(sta.config("ssid"), "zn-saved-net", "ssid")
    eq((sta.config("channel"), sta.status("rssi")), (6, -51), "channel and rssi")
    # Active again changes nothing.
    n = switches()
    o.w(sta, "active", True)
    eq((switches(), acts()), (n, []), "repeat is a no-op")
    # Off through the other interface's setter is a no-op as well.
    o.w(ap, "active", False)
    eq((switches(), link(info())), (n, (STA, UP)), "the other interface's off")
    o.w(sta, "active", False)
    eq(link(info())[0], OFF, "off")
    eq((sta.active(), sta.isconnected(), sta.status()), (False, False, 0), "down")
    m = switches()
    o.w(sta, "active", False)
    o.w(sta, "disconnect")
    eq(switches(), m, "off when off is a no-op")
    # Connect names the network and joins; disconnect leaves.
    zt.log()
    o.w(sta, "connect", "zn-lab-net", "zn-lab-key-1")
    eq(info()["ssid"], b"zn-lab-net", "named network")
    o.w(sta, "disconnect")
    eq((link(info())[0], sta.active()), (OFF, False), "disconnect turns the radio off")
    # A join that is still pending reads as connecting; the failures read as the pinned port.
    zt.set(JOIN, J_PENDING)
    o.w(sta, "active", True)
    eq((link(info()), sta.status(), sta.active(), sta.isconnected()), ((STA, STARTING), znet.STAT_CONNECTING, True, False), "pending")
    zt.event(1, 0)
    eq((sta.status(), sta.isconnected()), (znet.STAT_GOT_IP, True), "joined")
    o.w(sta, "disconnect")
    zt.set(JOIN, J_AUTH)
    o.w(sta, "active", True)
    eq((sta.status(), sta.active(), sta.isconnected()), (znet.STAT_WRONG_PASSWORD, False, False), "auth")
    zt.set(JOIN, J_NOTFOUND)
    o.w(sta, "active", True)
    eq(sta.status(), znet.STAT_NO_AP_FOUND, "no ap")
    # From the hotspot the station switches the mode: the radio decides.
    zt.set(JOIN, J_UP)
    o.w(sta, "active", True)
    o.w(sta, "disconnect")
    hotspot_up(o)
    zt.set(TRAFFIC, 1)
    oserr(EBUSY, o.w, sta, "active", True)
    eq(link(info()), (HOT, UP), "refused without takeover")
    zt.set(TRAFFIC, 0)
    o.w(sta, "active", True)
    eq(link(info()), (STA, UP), "switched")
    eq((ap.active(), sta.active()), (False, True), "one interface")


def case_ap_staging():
    clean()
    o = Owner(FG)
    o.claim()
    s0 = switches()
    # No name staged: refused before the radio.
    oserr(EINVAL, o.w, ap, "active", True)
    eq((acts(), switches()), ([], s0), "nothing started")
    o.w(ap, "config", ssid=AP)
    eq((ap.active(), link(info())[0]), (False, OFF), "staging starts nothing")
    eq(o.w(ap, "config", "ssid"), AP, "staged name reads back")
    o.w(ap, "active", True)
    i = info()
    eq(link(i), (HOT, UP), "open hotspot")
    eq(zt.get(9), 0, "open")
    eq((ap.active(), ap.isconnected(), ap.status()), (True, True, znet.STAT_GOT_IP), "hotspot")
    eq(ap.ifconfig(), ("192.168.4.1", "255.255.255.0", "0.0.0.0", "0.0.0.0"), "hotspot address")
    eq(o.w(ap, "config", "ssid"), AP, "ssid")
    eq((o.w(ap, "config", "security"), sta.active()), (znet.SEC_OPEN, False), "open security")
    n = switches()
    o.w(ap, "active", True)
    eq(switches(), n, "active again is a no-op")
    # Staging while up does not restart it.
    o.w(ap, "config", ssid="zn-test-two", channel=4, key=SECRET)
    eq((switches(), info()["ssid"]), (n, AP.encode()), "running hotspot untouched")
    eq(o.w(ap, "config", "security"), WPA, "staged security")
    raises(ValueError, ap.config, "key")
    o.w(ap, "active", False)
    eq(link(info())[0], OFF, "off")
    zt.log()
    o.w(ap, "active", True)
    i = info()
    eq((link(i), i["ssid"], i["channel"], zt.get(9)), ((HOT, UP), b"zn-test-two", 4, 1), "protected on channel 4")
    # Down and up again stays protected: the key is staged until the claim ends.
    o.w(ap, "active", False)
    o.w(ap, "active", True)
    eq(zt.get(9), 1, "still protected")
    # Never open: an open security with a staged key is refused.
    raises(ValueError, o.w, ap, "config", security=znet.SEC_OPEN)
    o.w(ap, "config", security=WPA)
    eq(o.w(ap, "config", "security"), WPA, "wpa2")
    raises(ValueError, o.w, ap, "config", security=znet.SEC_WPA3)
    raises(ValueError, o.w, ap, "config", key="short")
    raises(ValueError, o.w, ap, "config", key="")
    raises(ValueError, o.w, ap, "config", channel=15)
    raises(ValueError, o.w, ap, "config", ssid="")
    # A failed staging changed nothing.
    eq((o.w(ap, "config", "ssid"), o.w(ap, "config", "security")), ("zn-test-two", WPA), "unchanged by failures")
    o.w(ap, "active", False)
    # A hotspot that cannot be keyed is never opened instead.
    zt.set(APFAULT, A_OPEN)
    o.w(ap, "active", True)
    eq(link(info())[1] != UP, True, "no open fallback")
    zt.set(APFAULT, A_NONE)


def case_staged_claim_isolation():
    clean()
    fg, wk = Owner(FG), Owner(WK)
    fg.claim()
    fg.w(ap, "config", ssid=AP, key=SECRET, channel=5)
    eq(fg.w(ap, "config", "ssid"), AP, "own staging")
    fg.w(fg.radio, "release")
    b = zw.stats()
    # A reader that holds no claim does not see the staged hotspot.
    eq(wk.w(ap, "config", "ssid"), "", "other claim sees nothing")
    wk.claim()
    eq(wk.w(ap, "config", "ssid"), "", "still nothing")
    oserr(EINVAL, wk.w, ap, "active", True)
    wk.w(ap, "config", channel=3)
    eq((wk.w(ap, "config", "channel"), wk.w(ap, "config", "ssid"), wk.w(ap, "config", "security")), (3, "", znet.SEC_OPEN), "fresh staging")
    st = zw.stats()
    eq(st[5] - b[5], 1, "the first claim's hotspot was cleared")
    eq(st[6] - b[6], len(SECRET), "its key was wiped")
    wk.w(ap, "config", ssid="zn-test-wk")
    wk.w(ap, "active", True)
    eq((info()["ssid"], zt.get(9)), (b"zn-test-wk", 0), "open, with no key of the first claim")
    # The same instance claiming again gets a fresh claim and a fresh hotspot.
    wk.w(wk.radio, "release")
    wk.claim()
    wk.w(ap, "config", channel=2)
    eq(wk.w(ap, "config", "ssid"), "", "same instance, new claim")


def case_config_rules():
    clean()
    o = Owner(FG)
    o.claim()
    o.w(sta, "config", pm=znet.PM_POWERSAVE)
    eq(zt.get(8), 2, "power save")
    eq(sta.config("pm"), znet.PM_POWERSAVE, "pm reads back")
    o.w(ap, "config", pm=znet.PM_NONE)
    eq((zt.get(8), o.w(ap, "config", "pm")), (0, znet.PM_NONE), "none through either interface")
    o.w(sta, "config", pm=znet.PM_PERFORMANCE, country="YY")
    eq((zt.get(8), znet.capabilities()["channels"], znet.capabilities()["country"]), (1, (1, 13), "YY"), "pm and country")
    for kw in (dict(pm=1), dict(pm=0x11141), dict(country="yy"), dict(country="Y"), dict(country="YYY"), dict(country=5),
               dict(hostname="zn"), dict(txpower=5), dict(antenna=1), dict(monitor=1), dict(trace=1), dict(reconnects=1),
               dict(nothing=1)):
        raises((ValueError, TypeError), o.w, sta, "config", **kw)
    eq((zt.get(8), znet.capabilities()["country"]), (1, "YY"), "failures changed nothing")
    # One bad key rejects the whole call.
    raises(ValueError, o.w, ap, "config", pm=znet.PM_NONE, hostname="zn")
    eq(zt.get(8), 1, "nothing applied")
    raises(TypeError, o.w, sta, "config", "ssid", pm=znet.PM_NONE)
    # The service refuses a country change that would cut traffic: nothing is staged.
    o.w(sta, "active", True)
    zt.set(TRAFFIC, 1)
    oserr(EBUSY, o.w, ap, "config", ssid=AP, country="XX")
    eq((o.w(ap, "config", "ssid"), znet.capabilities()["country"]), ("", "YY"), "refused call staged nothing")
    zt.set(TRAFFIC, 0)
    o.w(ap, "config", ssid=AP, country="XX")
    eq((o.w(ap, "config", "ssid"), znet.capabilities()["country"]), (AP, "XX"), "applied")


def case_ifconfig_ipconfig():
    clean()
    o = Owner(FG)
    o.claim()
    net = ("192.168.7.2", "255.255.255.0", "192.168.7.1", "192.168.7.53")
    o.w(sta, "ifconfig", net)
    eq(zw.addr(), [(0, 24, bytes((192, 168, 7, 2)), bytes((192, 168, 7, 1)), bytes((192, 168, 7, 53)))], "static")
    o.w(sta, "ifconfig", "dhcp")
    eq(zw.addr()[1], (1, 0, b"\0" * 4, b"\0" * 4, b"\0" * 4), "dhcp")
    o.w(sta, "ifconfig", ["10.1.0.2", "255.255.0.0", "10.1.0.1", "10.1.0.1"])
    eq(zw.addr()[2][:2], (0, 16), "list and /16")
    o.w(sta, "ipconfig", dhcp4=True)
    eq(zw.addr()[3][0], 1, "ipconfig dhcp4")
    o.w(sta, "ipconfig", addr4=("172.16.0.9", "255.255.255.252"), gw4="172.16.0.10", dns="9.9.9.9")
    eq(zw.addr()[4], (0, 30, bytes((172, 16, 0, 9)), bytes((172, 16, 0, 10)), bytes((9, 9, 9, 9))), "ipconfig static")
    n = len(zw.addr())
    bad = [
        ("mask holes", lambda: o.w(sta, "ifconfig", ("10.0.0.2", "255.0.255.0", "10.0.0.1", "10.0.0.1")), ValueError),
        ("octet", lambda: o.w(sta, "ifconfig", ("10.0.0.256", "255.255.255.0", "10.0.0.1", "10.0.0.1")), ValueError),
        ("short", lambda: o.w(sta, "ifconfig", ("10.0.0.2", "255.255.255.0", "10.0.0.1")), ValueError),
        ("dotted", lambda: o.w(sta, "ifconfig", ("10.0.0", "255.255.255.0", "10.0.0.1", "10.0.0.1")), ValueError),
        ("trailing", lambda: o.w(sta, "ifconfig", ("10.0.0.2.", "255.255.255.0", "10.0.0.1", "10.0.0.1")), ValueError),
        ("word", lambda: o.w(sta, "ifconfig", "static"), ValueError),
        ("bytes", lambda: o.w(sta, "ifconfig", (b"10.0.0.2", "255.255.255.0", "10.0.0.1", "10.0.0.1")), TypeError),
        ("int", lambda: o.w(sta, "ifconfig", 5), TypeError),
        ("ap", lambda: o.w(ap, "ifconfig", net), ValueError),
        ("ap dhcp", lambda: o.w(ap, "ipconfig", dhcp4=True), ValueError),
        ("static partial", lambda: o.w(sta, "ipconfig", addr4=("10.0.0.2", "255.255.255.0")), ValueError),
        ("static no dns", lambda: o.w(sta, "ipconfig", addr4=("10.0.0.2", "255.255.255.0"), gw4="10.0.0.1"), ValueError),
        ("dhcp off", lambda: o.w(sta, "ipconfig", dhcp4=False), ValueError),
        ("dhcp and static", lambda: o.w(sta, "ipconfig", dhcp4=True, gw4="10.0.0.1"), ValueError),
        ("addr6", lambda: o.w(sta, "ipconfig", addr6="::1"), ValueError),
        ("pair", lambda: o.w(sta, "ipconfig", addr4=("10.0.0.2",), gw4="10.0.0.1", dns="10.0.0.1"), ValueError),
        ("positional and keyword", lambda: o.w(sta, "ipconfig", "dhcp4", dhcp4=True), TypeError),
    ]
    for name, fn, exc in bad:
        raises(exc, fn)
    eq(len(zw.addr()), n, "refusals reached no service")
    # The service's own refusals map to errno.
    oserr(EINVAL, o.w, sta, "ifconfig", ("10.0.0.2", "255.255.255.254", "10.0.0.1", "10.0.0.1"))
    oserr(EINVAL, o.w, sta, "ifconfig", ("10.0.0.2", "0.0.0.0", "10.0.0.1", "10.0.0.1"))
    zw.addr_rc(-1)
    oserr(EBUSY, o.w, sta, "ifconfig", "dhcp")
    zw.addr_rc(-2)
    oserr(EPERM, o.w, sta, "ifconfig", "dhcp")
    zw.addr_rc(-4)
    oserr(ENOMEM, o.w, sta, "ifconfig", "dhcp")
    zw.addr_rc(0)
    eq(len(zw.addr()), n, "service refusals recorded nothing")


def case_stations_authority():
    clean()
    fg, wk = Owner(FG), Owner(WK)
    hotspot_up(fg, SECRET)
    raises(ValueError, fg.w, sta, "status", "stations")
    eq(fg.w(ap, "status", "stations"), [], "no client")
    zt.set(CLIENTS, 2)
    got = fg.w(ap, "status", "stations")
    eq(len(got), 2, "two clients")
    check(all(type(t) is tuple and len(t) == 1 and type(t[0]) is bytes and len(t[0]) == 6 for t in got), "vendor shape")
    oserr(EPERM, wk.w, ap, "status", "stations")
    raises(RuntimeError, ap.status, "stations")  # no instance on the thread


def case_status_values():
    clean()
    o = Owner(FG)
    o.claim()
    raises(ValueError, ap.status, "rssi")
    oserr(ENOTCONN, sta.status, "rssi")
    zt.set(APFAULT, A_DRIVER)
    o.w(ap, "config", ssid=AP)
    o.w(ap, "active", True)
    eq((ap.status(), ap.active(), ap.isconnected()), (znet.STAT_CONNECT_FAIL, False, False), "access point failed")
    zt.set(APFAULT, A_NONE)
    o.w(ap, "active", True)
    eq((ap.status(), sta.status()), (znet.STAT_GOT_IP, znet.STAT_IDLE), "access point up")
    raises(ValueError, ap.status, "rssi")
    eq(link(info()), (HOT, UP), "up")


def case_scan_pending_and_results():
    clean()
    o = Owner(FG)
    eq(zw.scan_stats()[:3], (0, 0, 0), "nothing yet")
    # A missing scan is started once; EAGAIN until it is ready.
    oserr(EAGAIN, o.w, sta, "scan")
    ss = zw.scan_stats()
    eq((ss[0], ss[2], ss[3]), (1, 1, 1), "one request, one start, the station raised")
    check(zw.station_active(), "station up for the scan")
    for _ in range(3):
        oserr(EAGAIN, o.w, sta, "scan")
    o.w(sta, "scan_start")
    eq(zw.scan_stats()[0], 1, "pending scan is not asked again")
    eq(zw.stats()[2], 1, "one start counted")
    zw.step()
    zw.heard(3, "zn-open", -70, 0, 11)
    zw.heard(1, "zn-wpa", -40, 4, 6)
    zw.heard(2, "", -55, 4, 1)
    zw.heard(1, "zn-wpa", -45, 4, 6)  # a weaker repeat of one BSSID
    zw.heard(4, b"zn-\xff-raw", -60, 0, 3)
    oserr(EAGAIN, o.w, sta, "scan")
    zw.complete()
    zw.step()
    r = o.w(sta, "scan")
    eq(len(r), 4, "one tuple per BSSID")
    eq([t[3] for t in r], [-40, -55, -60, -70], "strongest first, the repeat merged")
    first = r[0]
    eq(first, (b"zn-wpa", b"\x02\x00\x00\x00\x00\x01", 6, -40, UNKNOWN, 0), "secured tuple")
    check(type(first[0]) is bytes and type(first[1]) is bytes, "bytes")
    by = {t[1][-1]: t for t in r}
    eq(by[3], (b"zn-open", b"\x02\x00\x00\x00\x00\x03", 11, -70, znet.SEC_OPEN, 0), "open tuple")
    eq(by[2], (b"", b"\x02\x00\x00\x00\x00\x02", 1, -55, UNKNOWN, 1), "hidden tuple")
    eq(by[4][0], b"zn-\xff-raw", "raw SSID bytes")
    eq(len(first), 6, "six fields")
    ss = zw.scan_stats()
    eq(ss[4], 1, "the station was released after the scan")
    check(not zw.station_active(), "station down again")
    eq(zw.stats()[3], 1, "one list returned")
    # The result is consumed: the next call asks again.
    oserr(EAGAIN, o.w, sta, "scan")
    eq(zw.scan_stats()[2], 2, "a new scan")
    eq(acts(), [], "the scan raised no radio mode")
    eq(link(info())[0], OFF, "radio mode untouched")


def case_scan_filters_and_arguments():
    clean()
    o = Owner(FG)
    raises(ValueError, o.w, ap, "scan")
    raises(ValueError, o.w, ap, "scan_start")
    oserr(EOPNOTSUPP, o.w, sta, "scan", passive=True)
    oserr(EOPNOTSUPP, o.w, sta, "scan_start", passive=True)
    raises(ValueError, o.w, sta, "scan", bssid=b"\x02")
    raises(ValueError, o.w, sta, "scan", bssid="02:00:00:00:00:01")
    raises(TypeError, o.w, sta, "scan", ssid=5)
    raises(TypeError, o.w, sta, "scan", nothing=1)
    eq(zw.scan_stats()[0], 0, "argument errors asked for nothing")
    o.w(sta, "scan_start", ssid="ignored")
    for b, name, rssi in ((1, "zn-a", -40), (2, "zn-b", -50), (3, "zn-a", -60)):
        zw.heard(b, name, rssi, 4, 6)
    zw.complete()
    zw.step()
    eq(len(o.w(sta, "scan")), 3, "no filter")
    o.w(sta, "scan_start")
    for b, name, rssi in ((1, "zn-a", -40), (2, "zn-b", -50), (3, "zn-a", -60)):
        zw.heard(b, name, rssi, 4, 6)
    zw.complete()
    zw.step()
    r = o.w(sta, "scan", ssid="zn-a")
    eq([t[3] for t in r], [-40, -60], "ssid filter")
    o.w(sta, "scan_start")
    for b, name, rssi in ((1, "zn-a", -40), (2, "zn-b", -50)):
        zw.heard(b, name, rssi, 4, 6)
    zw.complete()
    zw.step()
    eq([t[3] for t in o.w(sta, "scan", bssid=b"\x02\x00\x00\x00\x00\x02")], [-50], "bssid filter")
    o.w(sta, "scan_start")
    zw.complete()
    zw.step()
    eq(o.w(sta, "scan", essid=b"zn-none"), [], "empty list")


def case_scan_ownership():
    clean()
    fg, wk = Owner(FG), Owner(WK)
    oserr(EAGAIN, fg.w, sta, "scan")
    oserr(EAGAIN, wk.w, sta, "scan")
    ss = zw.scan_stats()
    eq((ss[0], ss[2]), (2, 1), "two readers share one physical scan")
    zw.heard(1, "zn-a", -40, 4, 6)
    # The first reader leaves: its stop cancels only its own reader.
    fg.stop()
    eq(zw.scan_stats()[6], 0, "the physical scan goes on for the other reader")
    eq(zw.stats()[4], 1, "the binding cancelled one")
    oserr(EAGAIN, wk.w, sta, "scan")
    zw.complete()
    zw.step()
    r = wk.w(sta, "scan")
    eq([t[0] for t in r], [b"zn-a"], "the other reader still gets the rows")
    # The stopped instance's next scan, in a new generation, is its own.
    g2 = Owner(FG, 2)
    oserr(EAGAIN, g2.w, sta, "scan")
    eq(zw.scan_stats()[2], 2, "a new scan for the new generation")
    # A newer generation of the slot drops the older reader without a stop.
    g3 = Owner(FG, 3)
    c = zw.stats()[4]
    oserr(EBUSY, g3.w, sta, "scan")  # the last reader left: the scan drains
    eq(zw.stats()[4], c + 1, "the old generation's reader was cancelled")
    zw.complete()
    zw.step()
    oserr(EAGAIN, g3.w, sta, "scan")
    zw.heard(1, "zn-b", -41, 4, 6)
    zw.complete()
    zw.step()
    eq([t[0] for t in g3.w(sta, "scan")], [b"zn-b"], "its own result")
    # No instance reads another's scan: a reader with none asks for its own.
    oserr(EAGAIN, wk.w, sta, "scan")
    n = zw.scan_stats()[2]
    zw.complete()
    zw.step()
    oserr(EAGAIN, g3.w, sta, "scan")
    eq(zw.scan_stats()[2], n + 1, "g3 had no reader")


def case_scan_cancel_and_errors():
    clean()
    o = Owner(FG)
    # Timeout: the reader is dropped and the error is raised once.
    oserr(EAGAIN, o.w, sta, "scan")
    zw.clock(9000)
    zw.step()
    oserr(ETIMEDOUT, o.w, sta, "scan")
    e = raises(OSError, o.w, sta, "scan")
    check(e.args[0] in (EAGAIN, EBUSY), "a new scan or the drain")
    # Lost: the driver dropped the scan.
    clean()
    oserr(EAGAIN, o.w, sta, "scan")
    zw.lose()
    zw.step()
    oserr(ECONNRESET, o.w, sta, "scan")
    # Refused while the hotspot is up: nothing is asked of the radio.
    clean()
    hotspot_up(o)
    n = zw.scan_stats()
    oserr(EBUSY, o.w, sta, "scan")
    oserr(EBUSY, o.w, sta, "scan_start")
    eq(zw.stats()[2], 0, "no start counted")
    check(not zw.station_active(), "the station stayed down")
    eq(link(info()), (HOT, UP), "hotspot untouched")
    # Before the network service has started: busy, and a VM reset is safe.
    clean()
    zw.scan_uninit()
    zw.vm_reset()
    oserr(EBUSY, o.w, sta, "scan")
    oserr(EBUSY, o.w, sta, "scan_start")
    eq(zw.stats()[2], 0, "no start counted")
    check(not zw.station_active(), "the station stayed down")
    # Reset ends the reader and the next scan is a new one.
    clean()
    oserr(EAGAIN, o.w, sta, "scan")
    zt.vm_reset()
    zw.vm_reset()
    eq(zw.scan_stats()[6], 1, "reset cancelled the reader")
    check(not zw.station_active(), "station released")


def case_owner_stop_and_reset():
    clean()
    fg = Owner(FG)
    hotspot_up(fg, SECRET)
    fg.w(ap, "active", False)
    fg.w(ap, "config", channel=3)
    oserr(EAGAIN, fg.w, sta, "scan")
    base = zw.stats()
    # Without the WLAN side of the stop nothing is cleared; with it both are.
    zt.stop(FG, 1)
    eq(zw.stats()[4:6], base[4:6], "the radio's stop alone clears nothing")
    zw.stopped(FG, 1)
    st = zw.stats()
    eq((st[4] - base[4], st[5] - base[5], st[6] - base[6]), (1, 1, len(SECRET)), "reader cancelled, hotspot wiped")
    g2 = Owner(FG, 2)
    g2.claim()
    eq((g2.w(ap, "config", "ssid"), g2.w(ap, "config", "channel")), ("", 0), "nothing of the old instance")
    # A stop of the other slot touches neither.
    wk = Owner(WK)
    g2.w(ap, "config", ssid=AP, key=SECRET2)
    zw.complete()  # the cancelled scan drains
    zw.step()
    oserr(EAGAIN, g2.w, sta, "scan")
    c = zw.stats()
    zw.stopped(WK, 1)
    eq(zw.stats()[4:6], c[4:6], "another slot's stop")
    # VM reset: the reader and the staged hotspot go, the counters restart.
    zt.vm_reset()
    ss = zw.scan_stats()[6]
    zw.vm_reset()
    eq(zw.scan_stats()[6], ss + 1, "reset cancelled the reader")
    eq(zw.stats(), (0, 0, 0, 0, 0, 0, 0), "counters restart")
    clean()
    g3 = Owner(FG)
    g3.claim()
    eq(g3.w(ap, "config", "ssid"), "", "no staged hotspot after reset")


def case_redaction():
    clean()
    o = Owner(FG)
    o.claim()
    seen = []

    def note(x):
        seen.append(repr(x))
        return x

    # Applied connect and a refused one wipe their stack copies.
    base = zw.stats()[6]
    o.w(sta, "connect", "zn-lab-net", SECRET)
    eq(zw.stats()[6] - base, len(SECRET), "connect key wiped")
    zt.set(RESERVE, 0)
    e = oserr(ENOMEM, o.w, sta, "connect", "zn-lab-net", SECRET)
    eq(zw.stats()[6] - base, 2 * len(SECRET), "refused key wiped")
    for t in (str(e), repr(e), repr(e.args)):
        check(SECRET not in t, "key in exception")
    zt.set(RESERVE, 1)
    # A rejected argument wipes whatever was copied before the error.
    raises(ValueError, o.w, sta, "connect", "zn-lab-net", SECRET, security=znet.SEC_OPEN)
    eq(zw.stats()[6] - base, 3 * len(SECRET), "rejected key wiped")
    raises(ValueError, o.w, sta, "connect", "zn-lab-net", SECRET, security=znet.SEC_WPA3)
    eq(zw.stats()[6] - base, 4 * len(SECRET), "unsupported security wiped")
    # A config call wipes its copy; the staged one lives until the claim ends.
    o.w(ap, "config", ssid=AP, key=SECRET)
    eq(zw.stats()[6] - base, 5 * len(SECRET), "config copy wiped")
    raises(ValueError, o.w, ap, "config", key=SECRET2, hostname="zn")
    check(zw.stats()[6] - base > 5 * len(SECRET), "rejected config key wiped")
    o.w(ap, "active", True)
    eq(zw.stats()[6] - base >= 6 * len(SECRET), True, "hotspot key copy wiped")
    # Nothing readable shows a key.
    for blob in (repr(info()), repr(znet.capabilities()), repr(zt.published()), repr(sta.ifconfig()), repr(ap.ifconfig()),
                 repr(o.w(ap, "config", "ssid")), repr(o.w(ap, "config", "security")), repr(sta.status()), repr(zw.addr()), repr(zw.stats()),
                 repr(zt.stats()), repr(o.w(ap, "status", "stations"))):
        check(SECRET not in blob and SECRET2 not in blob, "key in " + blob[:40])
    raises(ValueError, ap.config, "key")
    # Release and the next claim: the staged key is wiped at the first setter.
    o.w(o.radio, "release")
    w = zw.stats()[6]
    o.claim()
    o.w(ap, "config", channel=1)
    eq(zw.stats()[6] - w, len(SECRET), "staged key wiped when another claim stages")


CASES = [
    case_constants_and_aliases,
    case_queries_need_no_claim,
    case_authority_each_setter,
    case_stale_and_foreign_grants,
    case_key_rules,
    case_sta_active_connect_disconnect,
    case_ap_staging,
    case_staged_claim_isolation,
    case_config_rules,
    case_ifconfig_ipconfig,
    case_stations_authority,
    case_status_values,
    case_scan_pending_and_results,
    case_scan_filters_and_arguments,
    case_scan_ownership,
    case_scan_cancel_and_errors,
    case_owner_stop_and_reset,
    case_redaction,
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
print("wlan: ok")
