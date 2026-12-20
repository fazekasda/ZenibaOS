# SPDX-License-Identifier: Apache-2.0
# N80: lifecycle of the native radio owners on the zeniba-netlifecycle unix
# port: the znet radio binding (firmware/runtime/znet_radio.c) over the real
# claim.rs, mode.rs and scan.rs (radio_bridge.rs), with _znrtest playing the
# runtime, core 0 and the peers. The peers are the scripted clients of the
# access point (zt.set CLIENTS) and the scripted join of the station. Names
# and keys are synthetic.
#
# Covered: the walk-up owner stop through the native owner-stop hook
# znr_owner_stopped(), which a Processes stop would call (no shell call site is
# wired, see README.md); a second stop of the same owner; a stop of another
# generation; an independent worker's stop beside a held foreground (Home holds
# the claim); an owned worker; a forced switch by a takeover grant; a failed
# cleanup that asks for the reboot.
#
# Native-binding models, not production sequences: USB handoff and wake (the
# owner stop, then znr_force_stop(), then a new owner joins the saved selection)
# and the callback of an ended VM (zo_shutdown(), then znr_reset()). Production
# calls none of znr_force_stop(), znr_reset() or znr_owner_stopped(): see
# README.md for the chain. crash_takes_the_stop_path is the same zt.stop() call
# as the walk-up case; it exercises no crash handling.
# Prints "case_<name>: ok" for each case and "lifecycle: ok" last. A failing
# case prints "FAIL <name>" and ends the run with status 1.
import sys

import _znrtest as zt
import znet

if sys.implementation._build != "zeniba-netlifecycle":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
EPERM, EBUSY, ENODEV, EINVAL = 1, 16, 19, 22
OFF, STA, HOT = znet.MODE_OFF, znet.MODE_STATION, znet.MODE_HOTSPOT
DOWN, STARTING, UP = znet.PHASE_DOWN, znet.PHASE_STARTING, znet.PHASE_UP
IO = -7
# zt.set() knobs (radio_bridge.rs)
TRAFFIC, TRIAL, WRITING, SAVED, STALL, STOPFAIL, RESERVE, CLIENTS, JOIN, APFAULT, SCANBUSY = range(11)
J_UP, J_PENDING, J_AUTH, J_NOTFOUND = range(4)
CAUSE_SHUTDOWN = 9
SECRET = "zn-secret-pass-77"
AP = b"zn-test-ap"
LAB = b"zn-lab-net"
LAB_KEY = "zn-lab-key-1"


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
    """One process instance: its slot, generation and watch callback."""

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


def up_hotspot(o, takeover=False, key=None):
    o.claim(takeover)
    o.r("hotspot", AP, key)
    eq(link(info()), (HOT, UP), "hotspot up")
    zt.log()
    zt.published()


def up_station(o, takeover=False):
    o.claim(takeover)
    o.r("connect", LAB, LAB_KEY)
    eq(link(info()), (STA, UP), "station up")
    zt.log()
    zt.published()


def case_walkup_stop_releases_and_rejoins():
    # The walk-up app's claim (takeover, open hotspot) with two live clients.
    # The Processes stop reaches the native binding as znr_owner_stopped().
    clean()
    zt.set(CLIENTS, 2)
    o = Owner(FG)
    up_hotspot(o, True)
    eq(len(o.r("clients")), 2, "two clients associated")
    zt.stop(FG, 1)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "stop tears down and rejoins")
    eq(zt.holder(), None, "claim released")
    eq(zt.stats()[7], 1, "owner stop reached the service")
    oserr(EPERM, o.r, "clients")
    eq(zt.published()[-1][0], STA, "published station after the stop")
    # A second stop of the same instance does nothing more.
    zt.stop(FG, 1)
    eq(acts(), [], "second stop is a no-op")
    eq(zt.stats()[7], 2, "second stop still forwarded, with no effect")


def case_crash_takes_the_stop_path():
    # The same zt.stop() call as the walk-up stop case, with a plain hotspot:
    # it exercises no crash handling. It checks that an ordinary end without a
    # failure rejoins and does not reboot.
    clean()
    o = Owner(FG)
    up_hotspot(o)
    zt.stop(FG, 1)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "crash cleanup and rejoin")
    eq((zt.stats()[6], zt.stats()[10]), (0, 0), "no reboot for an ordinary crash")


def case_protected_stop_rejoins():
    # A protected hotspot stopped by its owner rejoins like an open one. The key
    # must not reach any snapshot: info(), zt.published() and capabilities() are
    # checked for it, so a key field added later would fail here. Today the link
    # snapshot has no key field, so this assertion passes by construction. The
    # release-without-rejoin mutant of run.sh would also be caught here, but the
    # runner stops at the first failing case, so the walk-up case catches it.
    clean()
    zt.set(CLIENTS, 1)
    o = Owner(FG)
    up_hotspot(o, True, SECRET)
    zt.stop(FG, 1)
    eq(acts()[-1], "start_station", "protected stop rejoins")
    blob = repr(info()) + repr(zt.published()) + repr(znet.capabilities())
    check(SECRET not in blob, "key in snapshots after the stop")


def case_stale_generation_stop_ignored():
    # Generation 1 holds the claim; generation 2 of the same slot stops. The
    # stop is for another owner, so the hotspot and the claim stay.
    clean()
    zt.set(CLIENTS, 2)
    o1 = Owner(FG, 1)
    up_hotspot(o1, True)
    zt.stop(FG, 2)
    eq(acts(), [], "stale generation changed nothing")
    eq(zt.holder()[:2], (FG, 1), "holder is still generation 1")
    eq(link(info()), (HOT, UP), "hotspot kept")
    eq(len(o1.r("clients")), 2, "clients kept")


def case_home_hold_keeps_claim():
    # Home holds the foreground: its instance keeps the claim, the clients stay,
    # and an independent worker that stops or asks for the radio changes nothing.
    clean()
    zt.set(CLIENTS, 3)
    fg, wk = Owner(FG), Owner(WK)
    up_hotspot(fg, True)
    zt.stop(WK, 1)
    eq(acts(), [], "worker stop leaves the held foreground alone")
    oserr(EBUSY, lambda: wk.run(lambda: znet.claim_radio(True)))
    eq(zt.holder()[:2], (FG, 1), "foreground still holds")
    eq(len(fg.r("clients")), 3, "clients still associated")
    eq(link(info()), (HOT, UP), "hotspot still up")


def case_owned_worker_stop():
    # A worker that holds the radio releases it when its stop arrives, and its
    # object refuses afterwards. This is the stale-object path; the foreign
    # release path is in case_forced_switch_by_takeover.
    clean()
    wk = Owner(WK)
    up_hotspot(wk, True)
    zt.stop(WK, 1)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "worker stop releases")
    eq(zt.holder(), None, "worker claim released")
    oserr(EPERM, wk.run, wk.radio.release)


def case_forced_switch_by_takeover():
    # Traffic on the hotspot (two clients) keeps a holder without takeover from
    # switching mode, and a claim cannot steal the radio. Once the holder has
    # released, a takeover grant may interrupt the traffic for a forced switch
    # to the station, and the old object refuses every call.
    clean()
    zt.set(CLIENTS, 2)
    fg, wk = Owner(FG), Owner(WK)
    up_hotspot(fg)
    zt.set(TRAFFIC, 1)
    eq(len(fg.r("clients")), 2, "two clients on the hotspot")
    oserr(EBUSY, fg.r, "connect", LAB, LAB_KEY)
    eq(len(fg.r("clients")), 2, "traffic kept after the refused switch")
    oserr(EBUSY, lambda: wk.run(lambda: znet.claim_radio(True)))
    eq(zt.holder()[:2], (FG, 1), "no stealing")
    fg.r("release")
    zt.log()
    wk.claim(True)
    wk.r("hotspot", AP, None)
    zt.log()
    wk.r("connect", LAB, LAB_KEY)
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "takeover interrupts the traffic")
    eq(link(info()), (STA, UP), "station up under the takeover grant")
    # Foreign release: the old holder is no longer the holder, so its release
    # is refused (EPERM) with the takeover holder in place.
    oserr(EPERM, fg.run, fg.radio.clients)
    oserr(EPERM, fg.run, fg.radio.release)
    check("reboot" not in acts(), "no reboot for a takeover")


def case_failed_cleanup_on_stop_reboots():
    # The owner stop cannot tear the hotspot down: the binding asks for the
    # recovery reboot once, and the published status is the I/O failure.
    clean()
    o = Owner(FG)
    up_hotspot(o, True)
    zt.set(STOPFAIL, 1)
    zt.stop(FG, 1)
    eq(acts()[-1], "reboot", "reboot after a failed stop")
    eq((zt.get(1), zt.stats()[6], zt.stats()[10]), (1, 1, 1), "reboot requested once")
    eq(zt.published()[-1][5], IO, "published I/O failure")
    eq(zt.holder(), None, "the claim is gone with the owner")


def case_usb_handoff_offline():
    # MODEL: the N52 documented sequence for USB handoff (owner stop, then forced
    # stop with the shutdown cause). No production path calls znr_force_stop(),
    # so this checks the binding, not a device handoff. A rejoin that the release
    # would start is redirected to offline.
    clean()
    zt.set(CLIENTS, 2)
    o = Owner(FG)
    up_hotspot(o, True)
    zt.set(JOIN, J_PENDING)
    zt.stop(FG, 1)
    eq(link(info()), (STA, STARTING), "rejoin started by the release")
    zt.force_stop(CAUSE_SHUTDOWN)
    eq(link(info()), (OFF, DOWN), "forced stop ends offline")
    eq(info()["cause"], CAUSE_SHUTDOWN, "cause is the handoff")
    eq((zt.get(5), zt.get(6)), (0, 0), "no interface while handed off")
    eq(zt.holder(), None, "no claim while handed off")
    oserr(EPERM, o.run, o.radio.off)
    zt.set(JOIN, J_UP)


def case_wake_rejoins_saved_selection():
    # MODEL: after the handoff model above, a new generation joins the saved
    # selection with no name. Not a production wake path.
    clean()
    o = Owner(FG, 1)
    up_station(o, True)
    zt.stop(FG, 1)
    eq(link(info()), (STA, UP), "saved selection rejoined by the release")
    zt.force_stop(CAUSE_SHUTDOWN)
    eq(link(info()), (OFF, DOWN), "handed off")
    w = Owner(FG, 2)
    w.claim()
    w.r("connect")
    eq(link(info()), (STA, UP), "wake joins the saved selection")
    eq(zt.holder()[:2], (FG, 2), "the new generation holds")
    oserr(EPERM, o.run, o.radio.release)


def case_stale_callback_after_reset():
    # MODEL for the radio part: zo_shutdown() is the runtime's soft reset step,
    # but znr_reset() (the reset of the claim) has no production caller, so the
    # harness calls it through soft_reset(). zo_reset() is the next VM's init.
    # A watch of the old VM has a pending event when the VM ends. Its callback
    # must not run, the old object refuses, and a stop of the old instance in
    # the new VM changes nothing. A new instance receives only its own events.
    clean()
    old = Owner(FG, 1).watch()
    up_hotspot(old, True)
    zt.soft_reset()
    eq(old.flush(), [], "no callback of the ended VM")
    eq(zt.holder(), None, "claim dropped by the reset")
    eq(acts(), ["retire", "stop_ap", "clear", "start_station"], "the reset ends the hotspot and rejoins")
    oserr(EPERM, old.run, old.radio.release)
    zt.stop(FG, 1)
    eq(acts(), [], "stale stop changed nothing")
    zt.new_vm()
    new = Owner(FG, 2).watch()
    new.claim()
    new.r("hotspot", AP, None)
    got = new.flush()
    check(len(got) >= 1 and all(batch for batch in got), "new VM receives its events")
    check(all(e for batch in got for e in batch), "new VM events are non-empty")
    eq(zt.holder()[:2], (FG, 2), "new generation holds")
    check(old.flush() == [], "old callback silent after the new VM starts")


CASES = [
    case_walkup_stop_releases_and_rejoins,
    case_crash_takes_the_stop_path,
    case_protected_stop_rejoins,
    case_stale_generation_stop_ignored,
    case_home_hold_keeps_claim,
    case_owned_worker_stop,
    case_forced_switch_by_takeover,
    case_failed_cleanup_on_stop_reboots,
    case_usb_handoff_offline,
    case_wake_rejoins_saved_selection,
    case_stale_callback_after_reset,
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
print("lifecycle: ok")
