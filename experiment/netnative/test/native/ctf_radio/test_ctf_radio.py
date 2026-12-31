# SPDX-License-Identifier: Apache-2.0
"""CTF12 access point test on the host.

  micropython test_ctf_radio.py <folder of the bench worker>

Runs on the zeniba-netctfradio unix port: the network service of the CTF image
with the radio runtime, the HTTP server and its lwIP transport, the pinned lwIP
core, the pinned CYW43 driver with the image's patches and the access point's DHCP
server. `_ctfradio` plays the radio chip, the phones and core 1, `_nsvctest` the
clock and the station's network.

Every scenario is a process that starts from a badge that has just joined its
Wi-Fi. A scenario may end with the reboot of the badge. The end of each one checks
that nothing touched a chip without power, that no access point without protection or
outside of its radio profile went on the air and that the driver ran on core 0 under its lock.
"""
import sys
import vfs

import _ctfradio as c
import _nsvctest as n
import _zpvtest as zp

import znet
import zeniba_netsvc as zn
import zeniba_wifi as w
import zeniba_wifiscan as ws

WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'
EPERM, EIO, ENODEV, EBUSY, EINVAL, ENOTSUP = 1, 5, 19, 16, 22, 95
EBADF, ENOMEM, EADDRINUSE = 9, 12, 98
NAME, KEY = "ctf-test", b"synthetic-key-2"
OFF, STATION, HOTSPOT = znet.MODE_OFF, znet.MODE_STATION, znet.MODE_HOTSPOT
DOWN, STARTING, UP = znet.PHASE_DOWN, znet.PHASE_STARTING, znet.PHASE_UP
RUNNING, STOPPING = 2, 4
REQUESTED, DRIVER = 1, 8
REBOOT = 77
# The timer of the guard took the power and restarted the badge.
GUARD, GUARD_MS = 79, 20000
# What fault() does to a command: the radio refuses it, does not answer it, is dead
# from there on, refuses everything from there on, refuses with the error flag alone,
# does what it is told and does not say so.
REFUSED, LOST, DEAD, REFUSES, FLAGGED, UNHEARD = range(1, 7)
# The bits of _ctfradio.quirk() (chip.h).
STALE, IOVAR, NEEDS_DOWN, KEEPS_11M, REBUILT, NO_114, NO_CUR, OTHER, SLOW, NO_BASIC, COUNT_17, SHORT, EMPTY, NO_DHCP = (1 << i for i in range(14))
# _ctfradio.chip() indices.
POWER, LOADED, AP_UP, ITF, AP_UPS, POWER_UPS, CALLS, CHANNEL, MAXASSOC, RX_LOST, FAULT, DEFECT = range(12)
# _ctfradio.radio() indices.
(ENGAGED, BOUND, ENGAGEMENTS, ORPHANS, FAILED_STARTS, BOOTS, RESUMES, QUIESCES, INCOMPLETE,
 ADMITTED, SETTINGS_REFUSED, SETTINGS_COUNT, WRONG_CORE, TIMEOUTS, DROPPED) = range(15)

count = 0


def check(cond, name):
    global count
    count += 1
    if not cond:
        print("FAIL " + name)
        c.quit(1)


def errno(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except OSError as e:
        return e.args[0]
    return 0


check(sys.implementation._build == "zeniba-netctfradio", "runs on the zeniba-netctfradio port")

BENCH = sys.argv[1]
svc = fs = None
apps = []


def pump(turns=1, ms=5):
    for _ in range(turns):
        n.advance(ms)
        if svc is not None:
            svc.poll()
        for a in apps:
            a.events()


def until(cond, name, turns=600):
    for _ in range(turns):
        if cond():
            break
        pump()
    check(cond(), name)


def core1(fn, *args, **kw):
    """fn as the worker calls it, with core 0 at work beside it."""
    c.core(1, lambda: (n.advance(1), svc.poll()))
    try:
        return fn(*args, **kw)
    finally:
        c.core(0, None)


class App:
    """An instance: the worker of a package, or a foreground app in slot 0."""

    def __init__(self, gen=7, root="/system/apps/ctf", slot=1):
        self.slot, self.gen, self.root = slot, gen, root
        self.requests = 0
        c.instance(slot, gen, RUNNING, root)
        self.enter()
        self.handle = znet.watch(lambda ctx, h: None)
        apps.append(self)

    def enter(self):
        c.enter(self.slot, self.gen)

    def events(self):
        self.enter()
        for e in znet.events(self.handle):
            if e.kind == znet.REQUEST:
                self.requests += 1
                e.value.reply(200, b"score 7", content_type="text/plain")

    def claim(self, takeover=True):
        self.enter()
        self.radio = core1(znet.claim_radio, takeover)
        return self.radio

    def start(self):
        self.claim()
        core1(self.radio.hotspot, NAME, key=KEY, channel=9)

    def stop(self, phase=STOPPING):
        c.instance(self.slot, self.gen, phase, self.root)

    def end(self):
        """The instance is gone: the runtime's cleanup on core 0."""
        apps.remove(self)
        c.instance(self.slot, 0, 0, "")
        c.ended(self.slot)
        svc.instance_stopped(self.slot, self.gen)
        c.enter(0, 0)


def info():
    return znet.info()


def is_up():
    i = info()
    return i["mode"] == HOTSPOT and i["phase"] == UP


def is_off():
    i = info()
    return i["mode"] == OFF and i["phase"] == DOWN


def verified_down(name):
    """What the worker reads as off, against the chip and lwIP."""
    chip, stack = c.chip(), c.stack()
    check(is_off(), name + ": info() says off")
    check(not chip[POWER] and not chip[AP_UP] and chip[ITF] == 0, name + ": the chip has no power")
    check(stack[3] == 0 and stack[4] == 0, name + ": no DHCP server and no interface")
    check(stack[0] == 0 and stack[1] == 0, name + ": no listener and no connection")
    check(not c.radio()[ENGAGED] and not c.radio()[ADMITTED], name + ": the station machine has the radio")


def up(app):
    app.start()
    until(is_up, "the access point comes up")


def phone(i):
    check(c.join(i), "phone %d associates" % i)
    c.lease(i)
    until(lambda: c.phone(i)[1] == 3, "phone %d gets a lease" % i)


def get(k, i, port=80, window=6400):
    c.connect(k, i, port, window)
    until(lambda: c.conn(k)[0], "connection %d opens" % k)
    c.send(k, b"GET /state HTTP/1.1\r\nHost: 192.168.4.1\r\n\r\n", 0, 0)
    until(lambda: c.conn(k)[1], "connection %d is answered and closed" % k)
    check(c.received(k).startswith(b"HTTP/1.1 200 ") and c.received(k).endswith(b"score 7"),
          "connection %d has the reply" % k)
    c.send(k, b"", 0, 1)
    pump(3)


scenarios = []


def scenario(expect=0, cases=((),)):
    """A scenario runs once for each case, a tuple of its arguments."""
    def add(fn):
        for case in cases:
            scenarios.append((fn, case, expect))
        return fn
    return add


def boot(radio=True):
    global svc, fs
    n.init()
    c.operations()
    zp.erase()
    vfs.VfsFat.mkfs(zp.dev())
    fs = vfs.VfsFat(zp.dev())
    vfs.mount(fs, "/system")
    with open("/system/wifi.json", "wb") as f:
        f.write(WIFI_JSON)
    n.vm_start()
    zn.attach_volume(fs)
    check(w.boot_read()["state"] == "ok", "the saved network is loaded")
    c.instance(1, 7, RUNNING, "/system/apps/ctf")
    c.enter(1, 7)
    check(errno(znet.claim_radio) == ENODEV, "no service: claim_radio raises ENODEV")
    svc = zn.start(object())
    r = c.radio()
    if radio:
        check(r[BOUND] and r[BOOTS] == 1 and r[FAILED_STARTS] == 0, "the radio runtime is started with the service")
    else:
        check(not r[BOUND] and r[BOOTS] == 0 and r[FAILED_STARTS] == 1, "the board start of the radio failed")
    check(not c.chip()[POWER] and c.chip()[CALLS] == 0, "and has not touched the chip")
    check(w.start() is True, "the station joins")
    until(lambda: svc.link == 2, "the station is up")
    check(info()["mode"] == STATION and info()["address"] == b"\x0a\x00\x00\x64", "with its address")
    check(c.chip()[AP_UPS] == 0 and c.stack()[3] == 0, "no access point starts by itself")


def failed_board_start(cause):
    """The board start touches no hardware. The radio stays unused, the station and
    Settings work, and the next end of the service reboots with the radio off."""
    c.no_spin_lock()
    boot(radio=False)
    app = App()
    check(errno(app.claim) == ENODEV, "a claim raises ENODEV")
    check(reconnect(), "Settings: Reconnect")
    until(lambda: svc.link == 2, "the station works")
    app.end()
    pump(50)
    check(svc.link == 2 and c.chip()[AP_UPS] == 0, "and goes on")
    cause()


def svc_shutdown():
    svc.shutdown()


def run():
    for cause in (svc_shutdown, n.soft_reset):
        status = c.fork()
        if status is None:
            failed_board_start(cause)
            c.quit(0)
        if status != REBOOT:
            print("FAIL failed_board_start ended with %d, not %d" % (status, REBOOT))
            raise SystemExit(1)
    print("ok   failed_board_start: 2 cases, 2 ended with a reboot")
    boot()
    done = []
    for fn, case, expect in scenarios:
        name = fn.__name__
        status = c.fork()
        if status is None:
            n.waits()
            fn(*case)
            chip = c.chip()
            check(chip[DEFECT] is None, "%s: %s" % (name, chip[DEFECT]))
            check(chip[RX_LOST] == 0, name + ": no packet was lost")
            check(n.runtime()[3] == 0, name + ": every lwIP call held the port lock")
            check(n.waits()[2] == 0, name + ": the driver's lock was given back")
            c.quit(0)
        if status not in (expect if isinstance(expect, tuple) else (expect,)):
            args = ", ".join(getattr(a, "__name__", str(a)) for a in case)
            print("FAIL %s(%s) ended with %d, not %s" % (name, args, status, expect))
            raise SystemExit(1)
        if not done or done[-1][0] != name:
            done.append((name, []))
        done[-1][1].append(status)
    for name, results in done:
        reboots = results.count(REBOOT) + results.count(GUARD)
        print("ok   %s: %d case%s%s" % (name, len(results), "s" if len(results) > 1 else "",
              ", %d ended with a reboot" % reboots if reboots else ""))
    return len(scenarios)


# ---- the normal life of the access point ---------------------------------------

@scenario()
def start_join_play_stop():
    app = App()
    before = info()
    radio = app.claim()
    check(c.holder() == (1, 7) and info()["mode"] == STATION, "a claim alone changes nothing")
    core1(radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "the access point comes up")
    i, chip = info(), c.chip()
    check(i["address"] == b"\xc0\xa8\x04\x01" and i["netmask"] == b"\xff\xff\xff\x00", "at 192.168.4.1/24")
    check(i["ssid"] == NAME.encode() and i["channel"] == 9 and i["dhcp"] == znet.DHCP_SERVER, "as asked")
    check(i["epoch"] != before["epoch"] and i["sequence"] > before["sequence"], "with an epoch of its own")
    check(chip[AP_UP] and chip[CHANNEL] == 9 and chip[MAXASSOC] == 4 and c.key() == KEY, "the chip has the settings")
    check(c.stack()[3] == 1 and chip[ITF] == 2, "one DHCP server, and no station interface")
    server = znet.http_listen(80)
    for k in range(3):
        phone(k)
    check([c.phone(k)[2][3] for k in range(3)] == [16, 17, 18], "three leases")
    check(len(core1(radio.clients)) == 3, "clients() lists three phones")
    for k in range(3):
        get(k, k)
    check(app.requests == 3, "the worker saw three requests")
    core1(radio.off)
    until(is_off, "off() ends it")
    verified_down("off()")
    server.close()
    check(info()["cause"] == REQUESTED and info()["epoch"] > i["epoch"], "the cause and a new epoch are kept")
    sequence = info()["sequence"]
    pump(400)
    check(is_off() and info()["sequence"] == sequence, "nothing joins or starts by itself after it")
    core1(radio.release)
    pump(20)
    check(c.holder() is None and is_off(), "the claim is given back")


@scenario()
def station_returns_by_reconnect():
    """After the access point only the wearer brings the station back."""
    app = App()
    up(app)
    core1(app.radio.off)
    until(is_off, "off")
    app.end()
    pump(200)
    check(is_off() and svc.link == 0, "the station stays off")
    check(reconnect(), "Settings: Reconnect")
    until(lambda: svc.link == 2, "the station joins again")
    check(info()["mode"] == STATION and info()["phase"] == UP, "info() has the station again")
    check(c.chip()[AP_UPS] == 1, "and no access point")


# ---- every end of the access point, in every state ------------------------------

def none():
    pass


def play(app):
    """Three phones: an answered one, one in the middle of a request, one idle."""
    app.server = znet.http_listen(80)
    for k in range(3):
        phone(k)
    get(0, 0)
    c.connect(1, 1, 80, 6400)
    c.connect(2, 2, 80, 6400)
    until(lambda: c.conn(1)[0] and c.conn(2)[0], "two connections open")
    c.send(1, b"GET /state HTTP/1.1\r\nHo", 0, 0)
    pump(2)
    check(c.stack()[1] >= 2, "two connections are in use")


def state_claimed(app):
    app.claim()


def state_posted(app):
    """The call to start is in the mailbox when the end comes."""
    app.claim()
    c.hook("published", app.cause)
    app.cause = none
    app.lost = errno(core1, app.radio.hotspot, NAME, key=KEY, channel=9)


def state_admitted(app):
    """The end comes just before the call to start is in the mailbox."""
    app.claim()
    c.hook("admitted", app.cause)
    app.cause = none
    app.lost = errno(core1, app.radio.hotspot, NAME, key=KEY, channel=9)


def state_up(app):
    up(app)


def state_playing(app):
    up(app)
    play(app)


def state_leaving(app):
    """The phones are gone without a word, with data for them on the way."""
    up(app)
    play(app)
    for k in range(3):
        c.deaf(k, True)
        c.part(k)


def state_stopping(app):
    """off() is in the mailbox when the end comes."""
    up(app)
    play(app)
    c.hook("published", app.cause)
    app.cause = none
    app.lost = errno(core1, app.radio.off)


def state_failed(app):
    """The start failed in the middle, and the claim is still held."""
    app.claim()
    c.fault("ap key", REFUSED)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    check(c.chip()[FAULT] is not None and not is_up(), "the start failed")


def end_off(app):
    app.enter()
    try:
        app.radio.off()
    except OSError:
        pass


def end_release(app):
    app.enter()
    app.radio.release()


def end_worker(app):
    """The worker returned or crashed: nothing of the package cleans up."""
    app.end()


def end_stop(app):
    """Processes, Stop: the access point ends while the worker still runs."""
    taken = c.radio()[ENGAGED]
    app.stop()
    pump()
    if taken:
        verified_down("one step after Stop")
    app.end()


def end_sleep(app):
    """Sleep and USB disk mode: the shell stops the guests, then the service."""
    app.end()
    svc.shutdown()


def end_shutdown(app):
    """The service refuses to stop beside a worker and changes nothing. It stops when
    the worker is gone."""
    before = c.radio(), c.chip()[CALLS], c.stack(), info()
    check(errno(svc.shutdown) == EBUSY, "shutdown() raises EBUSY beside a worker")
    check((c.radio(), c.chip()[CALLS], c.stack(), info()) == before, "and changes nothing")
    app.end()
    svc.shutdown()


def end_soft_reset(app):
    """The soft reset, with nothing cleaned up before."""
    n.soft_reset()


STATES = (state_claimed, state_admitted, state_posted, state_failed, state_up, state_playing, state_leaving,
          state_stopping)
ENDS = (end_off, end_release, end_worker, end_stop, end_sleep, end_shutdown, end_soft_reset)
RESTARTS = (end_sleep, end_shutdown, end_soft_reset)


def new_service(cause):
    """What follows Sleep, USB disk mode or a soft reset."""
    global svc, fs
    if cause is end_soft_reset:
        c.operations()
        n.vm_start()
        zn.attach_volume(fs)
        check(w.boot_read()["state"] == "ok", "the saved network is loaded again")
    c.enter(1, 7)
    check(errno(znet.claim_radio) == ENODEV, "without the service a claim raises ENODEV")
    svc = zn.start(object())


def reconnect():
    return w.reconnect()[0] == "joining"


def join_again():
    check(w.start() is True, "the station joins")
    until(lambda: svc.link == 2, "the station is up again")


# A worker makes one call at a time, so its own calls do not meet each other.
@scenario(cases=[(s, e) for s in STATES for e in ENDS
                 if not (s in (state_admitted, state_posted, state_stopping) and e in (end_off, end_release))])
def ends(state, cause):
    global svc, fs
    app = App()
    ran = []
    engagements = c.radio()[ENGAGEMENTS]

    def once():
        ran.append(1)
        cause(app)
    app.cause = once
    state(app)
    if app.cause is once:
        once()
    check(ran == [1], "the end came")
    ups = c.chip()[AP_UPS]
    if cause in RESTARTS:
        svc_was, svc = svc, None
        chip, stack = c.chip(), c.stack()
        check(not chip[AP_UP] and stack[3] == 0 and stack[0] == 0 and stack[1] == 0,
              "nothing of the access point is left when the service has stopped")
        check(chip[POWER] is False or c.radio()[ENGAGEMENTS] == engagements, "and the chip has no power")
        check(c.radio()[ADMITTED] is False, "and gives the station back")
        if app in apps:
            apps.remove(app)
        new_service(cause)
        check(c.holder() is None, "no claim is left")
        check(c.chip()[POWER] == chip[POWER], "the next start of the service does not touch the radio")
    pump(20)
    if app in apps:
        app.end()
        pump(2)
    check(c.holder() is None, "the claim ends with the instance")
    if c.radio()[ENGAGEMENTS] != engagements and cause not in RESTARTS:
        verified_down("%s, %s" % (state.__name__, cause.__name__))
    pump(300)
    check(c.chip()[AP_UPS] == ups and not c.chip()[AP_UP], "no access point comes back")
    # The next game, with a new instance.
    again = App(gen=8)
    up(again)
    play(again)
    again.end()
    pump(2)
    verified_down("the next game")
    if cause in RESTARTS:
        join_again()
    else:
        check(reconnect(), "Settings: Reconnect")
        until(lambda: svc.link == 2, "the station joins again")


# ---- failures of the radio -------------------------------------------------------

def commands_of(fn):
    c.commands()
    fn()
    return tuple(c.commands().split("\n")[:-1])


# The commands of a start, in order. Those of the first part start the radio, for the
# station as well, and the pinned driver takes no notice of their answers. Those of
# the second make the access point, and each of them has to succeed. The last one asks
# for capabilities() when the access point is up.
GENERAL = ("leave", "firmware download", "cur_etheraddr?", "country", "antenna", "bus:txglom", "apsta",
           "ampdu_ba_wsize", "ampdu_mpdu", "ampdu_rx_factor", "bsscfg:event_msgs", "up", "pm2_sleep_ret",
           "bcn_li_bcn", "bcn_li_dtim", "assoc_listen", "pm", "gmode", "band")
ACCESS_POINT = ("bss?", "down", "nmode", "up", "bsscfg:ssid", "channel", "bsscfg:wsec", "ap mfp", "bsscfg:wpa_auth",
                "ap key", "dtim", "bsscfg:wsec?", "bsscfg:wpa_auth?", "bsscfg:ssid?", "channel?",
                "bsscfg:maxassoc", "bsscfg:maxassoc?", "ap gmode", "protection", "2g_mrate", "beacon",
                "qtxpower", "rates", "current?", "rates?", "gmode?", "protection?", "beacon?", "nmode?",
                "2g_mrate?", "qtxpower?", "chanspec?", "bss", "current?")
START = GENERAL + ACCESS_POINT + ("bsscfg:maxassoc?",)
AFTER_UP = len(START) - 2  # the rates once more, on the air


def stops(k, kind):
    """What a failed command means. Without the firmware no access point starts. The
    first "up" may fail, since the access point's own follows. The radio refuses "bss?"
    as long as none is up, so only no answer at all stops the start there."""
    what = START[k]
    if k == len(START) - 1:
        return False
    # A refused read has another to stand in, and a refused command 72 the next attempt.
    if what in ("current?", "rates?", "rates") and kind == REFUSED:
        return False
    if k < len(GENERAL):
        return kind in (DEAD, REFUSES) or what == "firmware download"
    return what != "bss?" or kind in (LOST, DEAD, REFUSES)


@scenario()
def number_of_radio_commands():
    """The sweep below covers every command of a start. A stop takes the power and
    needs no answer of the radio, so no fault of the radio can stop it."""
    app = App()
    app.claim()
    start = commands_of(lambda: core1(app.radio.hotspot, NAME, key=KEY, channel=9))
    until(is_up, "up")
    play(app)
    if start != START:
        print("     the commands were: %s" % ", ".join(start))
    check(start == START, "the commands of a start")
    check(commands_of(lambda: core1(app.radio.off)) == (), "a stop takes none")


@scenario(cases=[(k, kind) for kind in (REFUSED, LOST, DEAD, REFUSES) for k in range(len(START))])
def start_with_a_failed_command(k, kind):
    app = App()
    app.claim()
    c.fault(k + 1, kind)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    pump(5)
    hit = c.chip()[FAULT]
    check(hit == START[k], "command %d is %s, not %s" % (k, START[k], hit))
    check(is_up() != stops(k, kind), "%s failed: is it up?" % hit)
    if is_up():
        c.fault(0, 0)
        phone(0)
        core1(app.radio.off)
        pump(2)
    else:
        check(c.chip()[AP_UPS] == (k == AFTER_UP), "%s failed: nothing was on the air" % hit)
        check(info()["cause"] == DRIVER, "%s: the cause is the driver" % hit)
        if k >= len(GENERAL) and k < len(START) - 1 and kind == REFUSED:
            check("the radio refused" in c.printed(), "%s: the console says so" % hit)
    until(is_off, "%s: off" % hit)
    verified_down("start, failed: %s" % hit)
    check(not c.holds(KEY), "%s: the driver has no key left" % hit)
    check(KEY.decode() not in c.printed(), "%s: the console has no key" % hit)
    c.fault(0, 0)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "the next start works")
    phone(0)


@scenario()
def on_the_air_unheard():
    """The access point comes on the air and the radio does not say so. The badge does
    not know whether there is one, so the radio loses its power."""
    app = App()
    app.claim()
    c.fault("bss", UNHEARD)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    pump(2)
    check(c.chip()[AP_UPS] == 1 and info()["cause"] == DRIVER, "it was on the air")
    verified_down("unheard")


@scenario(cases=[(what,) for what in ("ap key", "bsscfg:wpa_auth", "channel", "bss")])
def refused_with_a_flag_only(what):
    """An answer that is an error by its flag and has no error code."""
    app = App()
    app.claim()
    c.fault(what, FLAGGED)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    pump(5)
    check(c.chip()[FAULT] == what and info()["cause"] == DRIVER, "%s stops the start" % what)
    verified_down("flagged: %s" % what)


@scenario(expect=REBOOT, cases=[(e,) for e in ENDS])
def stop_with_a_stuck_power_pin(cause):
    """The chip keeps its power. Nothing may count that as off."""
    app = App()
    up(app)
    c.stuck()
    cause(app)
    pump(3)


@scenario(expect=REBOOT)
def start_with_a_stuck_power_pin():
    app = App()
    app.claim()
    c.stuck()
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)


# The radio says yes to a setting and keeps another value: no protection, WPA beside
# WPA2, another name, another channel, no useful limit, and one value for each setting
# of the radio profile.
@scenario(cases=[("bsscfg:wsec", 0), ("bsscfg:wsec", 6), ("bsscfg:wpa_auth", 0), ("bsscfg:wpa_auth", 0x84),
                 ("bsscfg:ssid", ord("x")), ("channel", 1), ("bsscfg:maxassoc", 10), ("nmode", 1),
                 ("gmode", 1), ("protection", 0xffffffff), ("rates", 0x8c), ("2g_mrate", 22), ("beacon", 50),
                 ("qtxpower", 25), ("chanspec", 0x1801)])
def setting_not_kept(what, value):
    app = App()
    app.claim()
    c.lie(what, value)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    pump(5)
    check(c.chip()[AP_UPS] == 0 and info()["cause"] == DRIVER, "%s is %d: nothing on the air" % (what, value))
    printed = c.printed()
    check("did not keep" in printed and KEY.decode() not in printed and NAME not in printed, "%s: the console names it" % what)
    verified_down("not kept: %s" % what)
    for line in ("bsscfg:wsec want 0x4 got", "gmode want 0x2 got", "chanspec want 0x1009 got", "want rates count 6: 98 24 b0 48 60 6c",
                 "got rates(71) count", "got rates(114) count", "got cur_rateset count"):
        check(line in printed, "%s: the console has every setting, also %s" % (what, line))
    if what == "rates":
        check("got rates(114) count 6: 8c 24 b0 48 60 6c" in printed, "the console shows the rates read back")
        c.lie(what, 152)
        core1(app.radio.hotspot, NAME, key=KEY, channel=9)
        until(is_up, "the next start works after the rate readback matches")


# ---- chips that do not keep the rates as told --------------------------------------

def attempt(app):
    """A start, and its commands. The radio is off again after it."""
    app.claim()
    return commands_of(lambda: (core1(app.radio.hotspot, NAME, key=KEY, channel=9), pump(5)))


@scenario(cases=[(STALE, 1), (IOVAR, 2), (NEEDS_DOWN, 3), (OTHER, 1), (STALE | NO_114, 1), (NO_114 | NO_CUR, 1),
                 (IOVAR | NO_114, 2), (NEEDS_DOWN | STALE, 3)])
def rates_of_a_chip(quirks, attempts):
    """On the air after the first attempt whose rates in use pass."""
    app = App()
    c.quirk(quirks)
    sent = attempt(app)
    until(is_up, "chip %d: on the air" % quirks)
    check(sent.count("rates") + sent.count("rateset") == attempts, "chip %d: %d attempts, not %r" % (quirks, attempts, sent))
    check(("rateset" in sent) == (attempts > 1) and (sent.count("down") == 2) == (attempts == 3), "chip %d: in their order" % quirks)
    check(sent.count("ap key") == (2 if attempts == 3 else 1), "chip %d: down and up set all again" % quirks)
    check(("accepted, but rates(71)" in c.printed()) == bool(quirks & STALE), "chip %d: a stale command 71 is logged" % quirks)
    check(KEY.decode() not in c.printed(), "the console has no key")
    phone(0)


@scenario(cases=[(KEEPS_11M,), (KEEPS_11M | STALE,), (NO_114 | NO_CUR | STALE,), (NO_BASIC,)])
def never_with_slow_rates(quirks):
    app = App()
    c.quirk(quirks)
    sent = attempt(app)
    check(sent.count("rates") == 2 and sent.count("rateset") == 1 and sent.count("bss") == 0, "chip %d: three attempts" % quirks)
    check(c.chip()[AP_UPS] == 0 and info()["cause"] == DRIVER, "chip %d: never on the air" % quirks)
    printed = c.printed()
    check("chanspec want 0x1009 got 0x1009" in printed and KEY.decode() not in printed and NAME not in printed,
          "chip %d: the console has all settings" % quirks)
    verified_down("chip %d" % quirks)


@scenario(cases=[(COUNT_17, "a count of 17"), (SHORT, "a short answer"), (EMPTY, "an empty answer")])
def a_bad_answer(quirks, what):
    app = App()
    c.quirk(quirks)
    attempt(app)
    check(c.chip()[AP_UPS] == 0 and info()["cause"] == DRIVER, "%s: nothing on the air" % what)
    verified_down(what)


@scenario(cases=[("the DHCP server", NO_DHCP, None), ("the driver", 0, "bss")])
def a_late_failure_names_its_part(part, quirks, what):
    app = App()
    c.quirk(quirks)
    if what:
        c.fault(what, REFUSED)
    attempt(app)
    check(info()["cause"] == DRIVER, "%s: the cause is the driver" % part)
    printed = c.printed()
    check("access point: the start failed at " + part in printed and KEY.decode() not in printed,
          "the console names %s" % part)
    verified_down(part)


@scenario()
def rates_rebuilt_on_the_air():
    app = App()
    c.quirk(REBUILT)
    sent = attempt(app)
    check(sent[-2:] == ("bss", "current?"), "read once more on the air, and nothing after: %r" % (sent[-2:],))
    check(c.chip()[AP_UPS] == 1 and info()["cause"] == DRIVER, "it was on the air and the start failed")
    check("got rates(114) count 12:" in c.printed(), "the console shows them")
    verified_down("rebuilt")
    n.advance(3 * GUARD_MS)
    pump(3)


# The radio stops answering in each attempt: command 72, the variable, and each command
# of the attempt with the MAC down.
@scenario(cases=[(q, what, nth) for q, what, nth in (
    (0, "rates", 1), (0, "current?", 1), (IOVAR, "rateset", 1), (NEEDS_DOWN, "down", 2), (NEEDS_DOWN, "rates", 2),
    (NEEDS_DOWN, "up", 2), (NEEDS_DOWN, "ap key", 2), (NEEDS_DOWN, "current?", 2))])
def silent_in_an_attempt(quirks, what, nth):
    c.quirk(quirks)
    app = App()
    sent = attempt(app)[1:]  # without the station's "leave", which a later start has not
    where = [i for i, s in enumerate(sent) if s == what][nth - 1]
    core1(app.radio.off)
    until(is_off, "off")
    c.fault(where + 1, LOST)
    again = commands_of(lambda: (core1(app.radio.hotspot, NAME, key=KEY, channel=9), pump(5)))
    check(c.chip()[FAULT] == what and again == sent[:where + 1], "%s unanswered: no command after it" % what)
    check(c.chip()[AP_UPS] == 1 and info()["cause"] == DRIVER, "%s unanswered: not on the air again" % what)
    verified_down("silent: %s" % what)


@scenario(cases=[(0,), (NEEDS_DOWN,)])
def a_slow_radio(quirks):
    """A radio that answers slowly gets no command once the check took its time."""
    app = App()
    c.quirk(quirks | SLOW)
    sent = attempt(app)
    check(c.chip()[AP_UPS] == 0 and info()["cause"] == DRIVER, "not on the air")
    check(len(sent) - sent.index("bsscfg:wsec?") <= 18, "%d commands in 13 s" % (len(sent) - sent.index("bsscfg:wsec?")))
    printed = c.printed()
    check("bsscfg:wsec want 0x4 got 0x4" in printed, "the log has a time of its own")
    check("out of time" in printed and "no answer" not in printed, "and says why it stops")
    check("the check reached its time limit" in printed, "and that the check did")
    verified_down("slow")


@scenario()
def key_is_nowhere():
    """The driver's bus buffer has the key after a start. It goes with the power."""
    app = App()
    up(app)
    check(KEY.decode() not in str(info()) + c.printed(), "neither info() nor the console has the key")
    core1(app.radio.off)
    until(is_off, "off")
    check(not c.holds(KEY), "nor has the driver after the end")


@scenario()
def only_wpa2_at_the_driver():
    """The driver refuses an open access point, whoever asks for it."""
    c.instance(1, 0, 0, "")  # shutdown() refuses beside a worker
    svc.shutdown()
    check(c.drive() is False and c.chip()[AP_UPS] == 0, "no open access point")


@scenario()
def scan_without_the_service():
    """A scan after the service has stopped is refused and leaves the radio and the next
    scan alone. The scan comes from core 0 here. On the badge a saved worker can ask on
    core 1, on wake from Sleep before the network starts."""
    global svc
    c.instance(1, 0, 0, "")
    svc.shutdown()
    svc = None
    c.commands()  # forget those of the shutdown
    calls = c.chip()[CALLS]
    early = ws.Scanner()
    check(early.start() is False and early.reason == "busy", "a scan is refused as busy while the service is stopped")
    early.cancel()
    check(c.chip()[CALLS] == calls and c.commands() == "", "and does not touch the radio")
    svc = zn.start(object())
    join_again()
    check(ws.Scanner().start() is True, "the next scan starts")


# ---- the guard: core 0 makes no more steps ----------------------------------------

def repl(app):
    """Ctrl-C: the shell's loop is gone and core 0 waits at the prompt. The worker on
    core 1 goes on, and nobody can stop it."""
    app.events()


def stuck_foreground(app):
    """A callback of the foreground that does not return. Someone pressed Stop for the
    worker before that, which the next step of the shell would have seen."""
    app.stop()


@scenario(expect=GUARD, cases=[(s, h) for s in (state_up, state_playing, state_leaving) for h in (repl, stuck_foreground)])
def core0_stops_stepping(state, how):
    app = App()
    state(app)
    pump()
    how(app)
    n.advance(GUARD_MS - 100)
    check(is_up() and c.chip()[AP_UP] and c.chip()[POWER], "until then it is on the air")
    n.advance(200)
    check(False, "the guard restarted the badge")


@scenario(expect=GUARD)
def core0_stops_after_a_start():
    """The shell makes no step after the one that started the access point."""
    app = App()
    app.claim()
    c.core(1, lambda: (n.advance(1), svc.poll()))
    app.radio.hotspot(NAME, key=KEY, channel=9)
    c.core(0, None)
    check(c.chip()[AP_UP], "on the air")
    n.advance(GUARD_MS + 100)
    check(False, "the guard restarted the badge")


@scenario()
def long_gaps_between_steps():
    """What the shell may take with nothing wrong. The access point stays."""
    app = App()
    up(app)
    for _ in range(4):
        n.advance(GUARD_MS - 1000)
        pump(3)
        check(is_up(), "after a gap of 19 s")
    pump(600, 100)
    check(is_up(), "and after a minute of steps")
    phone(0)


@scenario(cases=[(e,) for e in ENDS])
def no_guard_after_the_end(cause):
    """After an end the station and the badge have no timer that runs."""
    global svc
    app = App()
    up(app)
    cause(app)
    pump(2)
    check(not c.chip()[POWER], "off")
    n.advance(3 * GUARD_MS)
    if cause in RESTARTS:
        apps[:] = []
        svc = None
        new_service(cause)
        again = App(gen=8)
        up(again)
        again.end()
        pump(2)
        n.advance(2 * GUARD_MS)


@scenario(cases=[(k,) for k in ("down", "bsscfg:ssid", "bsscfg:maxassoc?", "bss")])
def no_guard_after_a_failed_start(what):
    app = App()
    app.claim()
    c.fault(what, REFUSED)
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    pump(5)
    check(not is_up(), "the start failed")
    n.advance(3 * GUARD_MS)
    app.end()


AFTER_USB, AFTER_WATCHDOG, AFTER_GUARD = 1, 2, 3


@scenario(expect=GUARD, cases=[(AFTER_USB,), (AFTER_WATCHDOG,), (AFTER_GUARD,)])
def guard_and_an_old_watchdog(before):
    """After each of these resets the watchdog reads as enabled with no time left. The
    guard has a timer of its own. It neither reads that nor changes it until it is due,
    and then it restarts the badge as always."""
    left = c.watchdog(before)
    app = App()
    up(app)
    for _ in range(4):
        n.advance(GUARD_MS - 1000)
        pump(3)
    check(is_up() and c.watchdog() == left, "the access point stays, and the watchdog is as before")
    core1(app.radio.off)
    until(is_off, "off() ends it")
    n.advance(3 * GUARD_MS)
    check(c.watchdog() == left, "the end leaves it alone too")
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "up again")
    n.advance(GUARD_MS + 100)
    check(False, "the guard restarted the badge")


@scenario()
def no_guard_without_an_access_point():
    """A claim, and the station: the shell may stop as long as it wants."""
    app = App()
    app.claim()
    n.advance(3 * GUARD_MS)
    pump(2)
    check(svc.link == 2, "the station is up")


# ---- who may use it ----------------------------------------------------------------

@scenario()
def only_the_worker_of_the_game():
    for slot, root in ((1, "/apps/other"), (1, "/system/apps/xctf"), (1, "/private/ctf"), (1, "/system/apps/ctf/x"), (1, ""), (0, "/system/apps/ctf")):
        app = App(root=root, slot=slot)
        check(errno(app.claim) == EPERM, "slot %d of %r may not claim" % (slot, root))
        app.end()
    app = App()
    radio = app.claim()
    check(c.holder() == (1, 7), "the worker of the game may")
    check(not hasattr(radio, "connect") and not hasattr(radio, "configure"), "the object has no station calls")
    # An object of an earlier instance is worth nothing.
    app.end()
    new = App(gen=8)
    new.claim()
    check(errno(core1, radio.hotspot, NAME, key=KEY, channel=9) == EPERM, "the old object cannot start")
    check(errno(core1, radio.off) == EPERM and c.holder() == (1, 8), "nor stop")
    pump(5)
    check(c.chip()[AP_UPS] == 0, "nothing went on the air")


@scenario()
def replaced_without_cleanup():
    """The worker is gone and another runs in its slot before core 0 looked."""
    app = App()
    up(app)
    play(app)
    apps.remove(app)
    new = App(gen=8)
    check(errno(core1, app.radio.off) == EPERM, "the new worker has no use of the old object")
    pump()
    verified_down("one step later")
    check(c.radio()[ORPHANS] == 1, "core 0 took the claim back")
    up(new)


@scenario()
def bad_arguments():
    app = App()
    radio = app.claim()

    def raises(kind, *args, **kw):
        try:
            core1(radio.hotspot, *args, **kw)
        except kind:
            return True
        return False
    check(raises((OSError, ValueError, TypeError), NAME, channel=9), "no open access point")
    check(raises((OSError, ValueError, TypeError), NAME, key=None, channel=9), "not with None either")
    check(raises((OSError, ValueError, TypeError), NAME, key=b"", channel=9), "nor with an empty key")
    check(raises((OSError, ValueError, TypeError), NAME, key=b"1234567", channel=9), "the key has 8 bytes or more")
    check(raises((OSError, ValueError, TypeError), NAME, key=b"1" * 64, channel=9), "and 63 or less")
    check(raises((OSError, ValueError, TypeError), "", key=KEY, channel=9), "the name is not empty")
    check(raises((OSError, ValueError, TypeError), "n" * 33, key=KEY, channel=9), "and has 32 bytes or less")
    for channel in (0, 2, 6, 11, 14, -1, None):
        check(raises((OSError, ValueError, TypeError), NAME, key=KEY, channel=channel), "channel %s" % channel)
    pump(5)
    check(info()["mode"] == STATION and svc.link == 2, "the station was not touched")
    check(c.chip()[AP_UPS] == 0, "nothing went on the air")


@scenario()
def wrong_core():
    """Core 1 reaches the radio only through the mailbox."""
    app = App()
    up(app)
    calls = c.chip()[CALLS]
    c.core(1, None)
    c.step()
    down = c.quiesce()
    c.core(0, None)
    check(not down, "a quiesce on core 1 says nothing about the radio")
    check(is_up() and c.chip()[CALLS] == calls and c.chip()[POWER], "and changes nothing")
    c.core(1, None)
    refused = 0
    for call in (svc.poll, svc.shutdown):
        try:
            call()
        except RuntimeError:
            refused += 1
    c.core(0, None)
    check(refused == 2 and is_up() and c.chip()[CALLS] == calls, "the service refuses core 1")


@scenario(expect=REBOOT)
def failed_quiesce():
    """A teardown that says nothing about the radio is not taken for a stop. Here it
    comes from a VM end on the wrong core, which the quiesce refuses."""
    app = App()
    up(app)
    c.core(1, lambda: n.advance(50))
    n.vm_end()


@scenario()
def core0_too_late():
    """Core 0 does not take the call in 200 ms: EBUSY, and it is not run later."""
    app = App()
    app.claim()
    c.core(1, lambda: n.advance(20))
    check(errno(app.radio.hotspot, NAME, key=KEY, channel=9) == EBUSY, "the start is refused with EBUSY")
    check(errno(znet.capabilities) == EBUSY, "and capabilities() has no made-up answer")
    c.core(0, None)
    pump(20)
    check(info()["mode"] == STATION and c.chip()[AP_UPS] == 0, "and never happens")
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "the worker tries again")


# ---- Settings --------------------------------------------------------------------------

@scenario()
def settings_while_up():
    app = App()
    up(app)
    ssid = c.chip()[CHANNEL]
    refused = c.radio()[SETTINGS_REFUSED]
    outcomes = []
    for call in (w.reconnect, w.start, lambda: w.select(0), lambda: w.forget_all(), w.disable):
        try:
            outcomes.append(call())
        except Exception as e:
            outcomes.append(str(e))
    check(c.radio()[SETTINGS_REFUSED] >= refused + len(outcomes), "every call that changes the station is refused")
    check(is_up() and c.chip()[AP_UP] and c.chip()[CHANNEL] == ssid, "the access point stays")
    app.end()
    pump(2)
    check(reconnect(), "afterwards Reconnect works")
    until(lambda: svc.link == 2, "with the saved network")


@scenario()
def settings_race():
    """A start that comes between the check and the change of a Settings call."""
    app = App()
    app.claim()
    tried = []

    def start():
        c.enter(1, 7)
        tried.append(errno(app.radio.hotspot, NAME, key=KEY, channel=9))
    c.race(start)
    try:
        refused = not reconnect()
    except w.WifiError as e:
        refused = e.state == "refused"
    c.race(None)
    pump(5)
    check(tried, "the start came in between")
    chip = c.chip()
    check((tried == [0]) == chip[AP_UP] == refused, "one of the two won, and the other was refused")
    check(not (chip[AP_UP] and svc.link != 0), "never both")
    check(c.radio()[SETTINGS_COUNT] == 0, "and no Settings call is left counted")


@scenario()
def idle_step_and_settings():
    """An idle radio step takes no admission, so it refuses no Settings call."""
    app = App()
    app.claim()
    refused = c.radio()[SETTINGS_REFUSED]
    c.race(lambda: svc.poll())
    check(reconnect(), "Reconnect with a radio step in between")
    pump(50)
    check(c.radio()[SETTINGS_REFUSED] == refused, "was not refused")
    until(lambda: svc.link == 2, "the station is up")


@scenario()
def settings_during_start():
    """A write to the profile that runs when the start is asked for."""
    app = App()
    app.claim()
    tried = []

    def start():
        c.enter(1, 7)
        tried.append(errno(app.radio.hotspot, NAME, key=KEY, channel=9))
    c.race(start)
    try:
        w.save("other", "synthetic-key-3", True)
    except w.WifiError:
        pass
    c.race(None)
    pump(5)
    chip = c.chip()
    check(tried and (tried == [0]) == chip[AP_UP], "the write and the start did not mix")


# ---- the interface and the listeners ---------------------------------------------------

@scenario()
def one_epoch_per_network():
    app = App()
    epochs = [info()["epoch"]]
    for k in range(3):
        up(app) if k == 0 else (core1(app.radio.hotspot, NAME, key=KEY, channel=9), until(is_up, "up"))
        epochs.append(info()["epoch"])
        server = znet.http_listen(80)
        phone(0)
        get(0, 0)
        core1(app.radio.off)
        until(is_off, "off")
        epochs.append(info()["epoch"])
        check(c.stack()[0] == 0, "the listener ended with its network")
        server.close()
    check(all(a < b for a, b in zip(epochs, epochs[1:])), "each network and each end has a later epoch")


@scenario()
def request_of_a_dead_network():
    """The worker answers after the access point went down and came up again."""
    app = App()
    up(app)
    held = []
    server = znet.http_listen(80)
    app.events = lambda: held.extend(e.value for e in znet.events(app.handle) if e.kind == znet.REQUEST)
    phone(0)
    c.connect(0, 0, 80, 6400)
    until(lambda: c.conn(0)[0], "connected")
    c.send(0, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", 0, 0)
    until(lambda: held, "a request waits for its answer")
    core1(app.radio.off)
    until(is_off, "off")
    server.close()
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "up again")
    phone(1)
    heard = c.phone(1)[5]
    try:
        held[0].reply(200, b"late", content_type="text/plain")
    except OSError:
        pass
    pump(10)
    check(c.phone(1)[5] == heard, "the late answer reaches nobody")


@scenario()
def fourth_and_fifth_phone():
    app = App()
    up(app)
    for k in range(4):
        phone(k)
    check(not c.join(4), "the radio takes four phones")
    check(len(core1(app.radio.clients)) == 4, "clients() has four")
    c.part(0)
    check(c.join(4), "a place is free again")
    c.lease(4)
    until(lambda: c.phone(4)[1] == 3, "with a lease of its own")
    check(core1(znet.capabilities)["max_clients"] == 4, "capabilities() says four")


@scenario()
def nine_phones_one_after_the_other():
    """The phones leave without a word, so each keeps its address in the server's list."""
    app = App()
    up(app)
    phone(0)
    first = c.phone(0)[2]
    for k in range(1, 8):
        phone(k)
        c.part(k)
    check(c.join(8), "the ninth phone associates")
    c.lease(8)
    pump(3)
    check(c.phone(8)[1] == 1, "every address is taken")
    c.lease(8)
    until(lambda: c.phone(8)[1] == 3, "its next attempt gets one")
    check(c.phone(8)[2] != first, "not that of the phone that is still there")
    app.server = znet.http_listen(80)
    get(0, 8)
    get(1, 0)


@scenario()
def events_of_the_phones():
    """What the chip reports about phones changes nothing about the station."""
    app = App()
    up(app)
    server = znet.http_listen(80)
    phone(0)
    state = info()
    # Leaves with a wrong key, a checksum error, a key exchange that timed out or
    # failed, a mismatch of the security, a refused and an accepted phone, disassociation.
    for event in ((6, 0, 2), (49, 0, 0), (46, 4, 15), (46, 7, 0), (23, 0, 8), (3, 1, 0), (3, 0, 0), (11, 0, 0), (0, 3, 0)):
        c.event(*event)
        pump(4)
        check(is_up() and c.chip()[DEFECT] is None, "event %d of a phone: the access point stays" % event[0])
    check(info() == state, "and nothing else is reported")
    get(0, 0)
    check(svc.link == 0, "the station stays off")
    core1(app.radio.off)
    server.close()
    app.end()
    check(reconnect(), "the station can come back")
    until(lambda: svc.link == 2, "and joins with its own state")


@scenario()
def no_http_on_the_station():
    """Section 3 of the contract: what the listener does on the station's network."""
    app = App()
    up(app)
    znet.http_listen(80)
    app.end()
    pump(2)
    check(reconnect(), "Reconnect")
    until(lambda: svc.link == 2, "the station is up")
    check(c.stack()[0] == 0, "no listener of the game is left")


# ---- UDP, znet.udp_listen() (CTF16) ----------------------------------------------

def addr(i):
    return "192.168.4.%d" % c.phone(i)[2][3]


def listen(port):
    return core1(znet.udp_listen, port)


def recv(ep):
    return core1(ep.recvfrom)


def send(ep, data, to):
    return core1(ep.sendto, data, to)


def got(i, turns=100):
    for _ in range(turns):
        d = c.got(i)
        if d:
            return d
        pump()
    return None


def game(players=1):
    """The access point with phones that have their lease, and the worker."""
    app = App()
    up(app)
    for i in range(players):
        phone(i)
    return app


def stale(ep, name):
    """Every call of an ended endpoint but close() and closed."""
    check(ep.closed, name + ": closed")
    check(errno(recv, ep) == EBADF, name + ": recvfrom raises EBADF")
    check(errno(send, ep, b"x", ("192.168.4.16", 9)) == EBADF, name + ": sendto raises EBADF")
    check(errno(lambda: ep.port) == EBADF, name + ": port raises EBADF")
    ep.close()
    ep.close()


@scenario()
def udp_listen_rules():
    app = App()
    check(errno(listen, 4210) == EPERM, "no claim: EPERM")
    app.claim()
    check(errno(listen, 4210) == ENODEV, "no access point: ENODEV")
    core1(app.radio.hotspot, NAME, key=KEY, channel=9)
    until(is_up, "up")
    for port in (0, 1023, 65536, -1):
        try:
            listen(port)
            check(False, "port %d" % port)
        except ValueError:
            check(True, "port %d" % port)
    a = listen(4210)
    check(a.port == 4210 and not a.closed, "an endpoint")
    check(errno(listen, 4210) == EADDRINUSE, "a second on the port: EADDRINUSE")
    b, d = listen(1024), listen(65535)
    check(errno(listen, 5000) == ENOMEM, "a fourth: ENOMEM")
    check(sorted(c.ports()) == [1024, 4210, 65535], "three PCBs")
    b.close()
    check(b.closed, "closed at once")
    stale(b, "a closed one")
    e = listen(1024)
    check(e.port == 1024, "its port is free")
    check(b.closed and errno(recv, b) == EBADF, "the old object does not reach the new one")
    b.close()
    check(not e.closed, "nor close it")
    for ep in (a, d, e):
        ep.close()
    pump()
    check(c.ports() == [], "no PCB is left")


@scenario()
def udp_on_core0():
    app = App()
    up(app)
    app.enter()
    ep = znet.udp_listen(4210)
    check(ep.recvfrom() is None, "nothing waits")
    ep.close()
    pump()
    check(c.ports() == [], "gone")


@scenario()
def udp_ends_with_the_instance():
    app = game()
    ep = listen(4210)
    app.end()
    check(ep.closed, "closed as the instance ends")
    pump(3)
    check(c.ports() == [], "and its port is free")


@scenario()
def udp_ends_with_the_network():
    app = game()
    ep = listen(4210)
    epoch = info()["epoch"]
    app.enter()
    core1(app.radio.hotspot, NAME, key=KEY, channel=5)
    until(is_up, "the next network comes up")
    check(info()["epoch"] != epoch, "with an epoch of its own")
    check(ep.closed, "closed with the access point's network")
    check(c.ports() == [], "and its port is free")


@scenario()
def udp_order_wraps():
    app = game()
    ep = listen(4210)
    who = (addr(0), 5000)
    check(send(ep, b"first", who) and got(0)[2] == b"first", "the phone is known")
    app.enter()
    c.order(0xfffffffd)  # the four get fffffffe, ffffffff, 0 and 1
    check([ep.sendto(b"%d" % k, who) for k in range(4)] == [True] * 4, "four wait")
    pump()
    arrived = [got(0) for _ in range(4)]
    check([d and d[2] for d in arrived] == [b"0", b"1", b"2", b"3"], "in order across the wrap")
    # Entries that wait across the wrap are dropped as others are.
    app.enter()
    c.order(0xfffffffd)
    for k in range(4):
        ep.sendto(b"x", ("192.168.4.%d" % (200 + k), 9))
    pump(150)
    app.enter()
    check([ep.sendto(b"%d" % k, who) for k in range(4)] == [True] * 4, "the queue is empty again")
    pump()
    arrived = [got(0) for _ in range(4)]
    check([d and d[2] for d in arrived] == [b"0", b"1", b"2", b"3"], "and sends")


@scenario()
def udp_exchange():
    app = game(2)
    ep = listen(4210)
    check(recv(ep) is None, "nothing waits")
    pump()
    c.signals(1)
    c.udp(0, 5000, 4210, b"HELLO 1")
    for _ in range(4):
        n.advance(5)
        svc.poll()  # without the events() of pump()
    check(c.signals(1) == 1, "a datagram signals the watch")
    app.enter()
    check(list(znet.events(app.handle)) == [], "and brings no record")
    data, who = recv(ep)
    check(data == b"HELLO 1" and who == (addr(0), 5000), "the datagram and its source")
    check(recv(ep) is None, "taken")
    check(send(ep, b"part 1", who) is True, "sendto takes it")
    check(got(0) == (4210, 5000, b"part 1"), "and it arrives from the endpoint's port")
    check(c.got(1) is None, "only at the phone that asked")
    check(send(ep, b"", who) is True and got(0) == (4210, 5000, b""), "an empty datagram")
    # 512 bytes pass, 513 are dropped and never cut.
    c.udp(1, 6000, 4210, bytes(512))
    c.udp(1, 6000, 4210, bytes(513))
    c.udp(1, 6000, 4210, b"after")
    pump()
    check(recv(ep)[0] == bytes(512), "512 bytes")
    check(recv(ep)[0] == b"after", "513 bytes are dropped")
    check(send(ep, LONG, (addr(1), 6000)) is True and got(1)[2] == LONG, "512 bytes go out")
    try:
        send(ep, bytes(513), who)
        check(False, "513 bytes")
    except ValueError:
        check(True, "513 bytes: ValueError")
    for to in ("192.168.5.16", "10.0.0.1", "192.168.4.255", "192.168.4.0", "255.255.255.255", "224.0.0.1",
               "192.168.4.1", "192.168.4.016", "192.168.4", "192.168.4.16.", "192.168.4.256", ""):
        check(errno(send, ep, b"x", (to, 5000)) == EINVAL, "sendto %r: EINVAL" % to)
    for port in (0, 65536, -1):
        check(errno(send, ep, b"x", (addr(0), port)) == EINVAL, "to port %d" % port)
    check(c.got(0) is None and c.got(1) is None, "nothing of those left")
    # Sources outside the network, broadcast and multicast are not taken.
    for source in (0x0a000001, 0xc0a80501, 0xc0a804ff, 0xc0a80400, 0xc0a80401, 0xe0000001, 0, 0xffffffff):
        if source:
            c.udp(0, 5000, 4210, b"bad", source)
    c.udp(0, 0, 4210, b"no port")
    c.udp(0, 5000, 4210, b"broadcast", 0, 0xffffffff)
    c.udp(0, 5000, 4210, b"subnet broadcast", 0, 0xc0a804ff)
    pump(3)
    check(recv(ep) is None, "none of them waits")


@scenario()
def udp_rings_and_signals():
    app = game()
    ep, other = listen(4210), listen(4211)
    c.signals(1)
    total = 0
    for k in range(40):
        c.udp(0, 5000, 4210, b"n%d" % k)
        pump(1)
        total += c.signals(1)
    pump()
    total += c.signals(1)
    # One for each of the two that are kept, or one for both.
    check(1 <= total <= 2, "a flood that nobody reads makes no more signals")
    c.udp(0, 5000, 4210, b"more")
    pump()
    check(c.signals(1) == 0, "none for a dropped datagram")
    c.udp(0, 5000, 4211, b"mine")
    pump()
    check(recv(other)[0] == b"mine", "the other endpoint is not touched")
    c.signals(1)
    check(recv(ep)[0] == b"n0", "the oldest first")
    check(c.signals(1) == 1, "one that is left signals again")
    check(recv(ep)[0] == b"n1" and recv(ep) is None, "two are kept, the next ones are dropped")


@scenario()
def udp_send_queue():
    app = game()
    ep = listen(4210)
    who = (addr(0), 5000)
    app.enter()
    # On core 0 no step runs between the calls, so the queue fills.
    took = [ep.sendto(b"%d" % k, who) for k in range(6)]
    check(took == [True] * 4 + [False] * 2, "four wait, then False: %r" % took)
    pump()
    arrived = [got(0) for _ in range(4)]
    check([d and d[2] for d in arrived] == [b"0", b"1", b"2", b"3"], "all four arrive in order")
    check(send(ep, b"again", who) and got(0)[2] == b"again", "room again")
    # Addresses that nobody has do not wait in lwIP and hold no heap.
    heap = pool("heap")[1]
    app.enter()
    for k in range(4):
        ep.sendto(LONG, ("192.168.4.%d" % (200 + k), 9))
    pump(1)
    check(pool("heap")[1] == heap, "nothing of it is in lwIP's heap")
    pump(30)
    check(send(ep, b"known", who) is True and got(0)[2] == b"known", "a full queue of them makes room after 100 ms")
    pump(150)
    app.enter()
    check([ep.sendto(b"x", who) for _ in range(4)] == [True] * 4, "they are dropped in the end")
    pump()
    for _ in range(4):
        got(0)
    # close() sends what was queued.
    app.enter()
    ep.sendto(b"last", who)
    ep.close()
    check(got(0)[2] == b"last", "queued before close() still goes out")
    check(c.ports() == [], "and the port is free")


def baseline():
    p = c.pools(False)
    return (p["udp"][0], p["heap"][0], p["receive"][0])


def end_supervisor(app):
    """The supervisor's Stop or replacement, with the instance still counted."""
    app.stop()
    pump()


def end_replaced(app):
    apps.remove(app)
    c.instance(1, 8, RUNNING, app.root)


def end_radio_release(app):
    core1(app.radio.release)


def end_radio_off(app):
    core1(app.radio.off)


UDP_ENDS = (end_radio_off, end_radio_release, end_worker, end_stop, end_supervisor, end_replaced, end_sleep,
            end_shutdown, end_soft_reset)


@scenario(cases=[(e,) for e in UDP_ENDS])
def udp_ends(cause):
    global svc, fs
    app = game()
    before = baseline()
    ep, other = listen(4210), listen(4211)
    c.udp(0, 5000, 4210, b"waits")
    pump()
    app.enter()
    ep.sendto(b"queued", (addr(0), 5000))
    cause(app)
    if cause in RESTARTS:
        svc_was, svc = svc, None
        check(c.ports() == [], "the service has stopped: no PCB")
        if app in apps:
            apps.remove(app)
        new_service(cause)
    pump(30)
    check(c.ports() == [], "the ports are free")
    stale(ep, "after the end")
    stale(other, "after the end, the other")
    if cause is not end_soft_reset:
        check(c.pools(False)["udp"][0] <= before[0], "PCBs are back")
    if app in apps:
        app.end()
        pump(2)
    # The next game has all three places, and the old objects reach none.
    again = App(gen=9)
    up(again)
    eps = [listen(p) for p in (4210, 4211, 4212)]
    check(ep.closed and errno(recv, ep) == EBADF, "the old object stays ended")
    ep.close()
    check(not any(e.closed for e in eps), "and closes nothing")
    again.end()
    pump(3)
    check(c.ports() == [], "gone with the worker")


@scenario()
def udp_dropped_object():
    app = game()

    def make():
        listen(4210)
    make()
    import gc
    for _ in range(5):
        gc.collect()
        pump(2)
    check(c.ports() == [], "the finaliser of a dropped object frees the port")
    listen(4210).close()


@scenario()
def udp_memory_returns():
    app = game()
    pump(400)
    before = baseline()
    for k in range(30):
        ep = listen(4210)
        c.udp(0, 5000, 4210, LONG)
        pump()
        send(ep, LONG, (addr(0), 5000))
        check(got(0) is not None, "round %d" % k)
        ep.close()
        pump(2)
    check(baseline() == before, "lwIP's memory is back: %r, was %r" % (baseline(), before))


@scenario()
def udp_flood_during_a_reply():
    app = Pages()
    app.size = 12000
    up(app)
    app.server = znet.http_listen(80)
    phone(0)
    phone(1)
    ep = listen(4210)
    listen(4211)
    listen(4212)
    c.pools(True)
    check(dial(0, 0), "the player's connection opens")
    c.send(0, BIG, 0, 0)
    ms = 0
    while not c.conn(0)[1] and ms < 3000:
        for port in (4210, 4211, 4212):
            for k in range(4):
                c.udp(1, 5000, port, LONG)
        pump()
        ms += 1
    check(c.conn(0)[1] and len(c.received(0)) > app.size, "the reply arrives during the flood")
    check(c.join(2), "a third phone associates during the flood")
    c.lease(2)
    ms = 0
    while c.phone(2)[1] != 3 and ms < 3000:
        for port in (4210, 4211, 4212):
            c.udp(1, 5000, port, LONG)
        pump()
        ms += 1
    check(c.phone(2)[1] == 3, "it gets a lease during the flood")
    check(pool("receive")[3] == 0 and pool("heap")[3] == 0 and pool("udp")[3] == 0, "nothing ran out")
    check(recv(ep)[0] == LONG, "the endpoint has its own two")


@scenario()
def udp_sends_while_core0_drains():
    app = game()
    ep = listen(4210)
    who = (addr(0), 5000)
    check(send(ep, b"first", who) and got(0)[2] == b"first", "the phone is known")
    app.enter()
    ep.sendto(b"0", who)
    added = [0]

    def more():
        added[0] += 1
        if added[0] < 20:
            # Two, so that one lands in an entry that the pass has not been to.
            ep.sendto(b"x", who)
            ep.sendto(b"y", who)
            c.hook("udp-drain", more)

    c.hook("udp-drain", more)
    svc.poll()
    check(added[0] == 1, "one pass takes only what was queued")
    c.hook("none", more)
    check(got(0)[2] == b"0" and got(0)[2] == b"x", "the next step takes the rest")


@scenario()
def udp_close_during_a_step():
    app = game()
    ep = listen(4210)
    who = (addr(0), 5000)
    check(send(ep, b"first", who) and got(0)[2] == b"first", "the phone is known")

    def late():
        ep.sendto(b"late", who)
        ep.close()

    app.enter()
    c.hook("udp-sent", late)
    svc.poll()
    check(got(0) == (4210, 5000, b"late"), "a datagram sent before close() goes out")
    pump()
    check(c.ports() == [], "and the port is free")


@scenario()
def udp_end_during_a_copy():
    app = game()
    ep, other = listen(4210), listen(4211)
    who = (addr(0), 5000)
    check(send(ep, b"first", who) and got(0)[2] == b"first", "the phone is known")

    def step():
        pump()
        check(c.got(0) is None, "half an entry is not sent")

    app.enter()
    c.hook("udp-fill", step)
    check(ep.sendto(b"whole", who) is True, "sendto after a step in its copy")
    check(got(0)[2] == b"whole", "and it arrives")
    app.enter()
    c.hook("udp-fill", ep.close)
    check(errno(ep.sendto, b"gone", who) == EBADF, "closed while sendto copies: EBADF")
    pump(3)
    check(c.got(0) is None, "nothing of it is sent")
    app.enter()
    check([other.sendto(b"%d" % k, who) for k in range(4)] == [True] * 4, "its entry is free")
    pump()
    for _ in range(4):
        got(0)
    c.udp(0, 5000, 4211, b"in")
    pump()
    app.enter()
    c.hook("udp-copy", other.close)
    check(errno(other.recvfrom) == EBADF, "closed while recvfrom copies: EBADF")


@scenario()
def udp_without_memory():
    app = game()
    ep = listen(4210)
    who = (addr(0), 5000)
    check(send(ep, b"first", who) and got(0)[2] == b"first", "the phone is known")
    c.short(True)
    app.enter()
    check([ep.sendto(b"old", who) for _ in range(4)] == [True] * 4, "four wait")
    pump(20)
    check(send(ep, b"more", who) is False, "no room while they wait")
    pump(120)
    c.short(False)
    check(send(ep, b"after", who) is True, "a queue without memory is dropped in the end")
    check(got(0)[2] == b"after", "and nothing old arrives")


@scenario()
def udp_with_readers_that_stop():
    """Five stalled readers and three endpoints: the heap, DHCP and the sends."""
    app = Pages()
    up(app)
    app.server = znet.http_listen(80)
    for i in range(3):
        phone(i)
    eps = [listen(p) for p in (4210, 4211, 4212)]
    for k in range(5):
        check(dial(k, k % 3), "connection %d opens" % k)
        c.send(k, BIG, 0, 0)
        until(lambda: len(c.received(k)) > 2000, "reader %d reads" % k)
        c.deaf(k, True)
    pump(40)
    c.pools(True)
    for n, ep in enumerate(eps):
        check(send(ep, LONG, (addr(n), 5000)) is True, "sendto %d" % n)
    for n in range(3):
        d = got(n)
        check(d is not None and d[2] == LONG, "reply %d arrives beside stalled readers" % n)
    show("5 readers stopped and three replies")
    print("     refused heap allocations: %d" % pool("heap")[3])
    check(pool("udp")[3] == 0, "no PCB was refused")
    phone(3)


# ---- interrupts and resets ----------------------------------------------------------------

@scenario(cases=[(k,) for k in range(1, 7)])
def ctrl_c_in_a_start(k):
    """A Ctrl-C while the driver waits in a start."""
    app = App()
    app.claim()
    n.interrupt_in_wait(k)
    try:
        core1(app.radio.hotspot, NAME, key=KEY, channel=9)
        for _ in range(100):
            pass
    except KeyboardInterrupt:
        pass
    c.core(0, None)
    n.interrupt_in_wait(0)
    for _ in range(5):
        try:
            pump()
        except KeyboardInterrupt:
            pass
    app.end()
    pump(3)
    if c.radio()[ENGAGEMENTS]:
        verified_down("Ctrl-C")
    up(App(gen=8))


@scenario(cases=[(end_soft_reset,), (end_sleep,)])
def many_restarts(cause):
    global svc, fs
    for k in range(5):
        app = App(gen=20 + k)
        up(app)
        phone(0)
        cause(app)
        if app in apps:
            apps.remove(app)
        svc = None
        new_service(cause)
    pump(50)
    check(c.chip()[AP_UPS] == 5 and not c.chip()[POWER], "five games, and none starts by itself")
    check(c.radio()[BOOTS] == 1 and c.radio()[RESUMES] == 5, "the runtime started once and went on five times")

# ---- the memory of the connections (item 14 of docs/ctf-network.md) ---------------

LONG = bytes(i & 255 for i in range(512))


class Pages(App):
    """Answers /big with size bytes, in pieces, and everything else at once, or
    not at all while hold is set."""
    hold = False
    size = 30000

    def __init__(self, gen=7):
        super().__init__(gen)
        self.open = []

    def events(self):
        self.enter()
        for e in znet.events(self.handle):
            if e.kind != znet.REQUEST:
                continue
            self.requests += 1
            if e.value.path == "/big":
                try:
                    e.value.reply(200, length=self.size)
                    self.open.append([e.value, self.size])
                except OSError:
                    pass
            elif not self.hold:
                e.value.reply(200, b"score 7", content_type="text/plain")
        for item in self.open[:]:
            try:
                while item[1]:
                    done = item[0].write(LONG[:min(512, item[1])])
                    if not done:
                        break
                    item[1] -= done
                if not item[1]:
                    item[0].close()
                    self.open.remove(item)
            except OSError:
                self.open.remove(item)


GET = b"GET /state HTTP/1.1\r\nHost: 192.168.4.1\r\n\r\n"
BIG = b"GET /big HTTP/1.1\r\nHost: 192.168.4.1\r\n\r\n"


def dial(k, i, tries=8, wait=200):
    """A phone's connection: it repeats its SYN after a second."""
    for _ in range(tries):
        c.connect(k, i, 80, 6400)
        for _ in range(wait):
            if c.conn(k)[0]:
                return True
            pump()
    return False


def pool(name, reset=False):
    return c.pools(reset)[name]


def show(what):
    p = c.pools(False)
    print("     %s: %s" % (what, ", ".join("%s %d of %d%s" % (name, p[name][1], p[name][2],
          " (%d refused)" % p[name][3] if p[name][3] else "") for name in ("pcb", "segment", "receive", "heap"))))


def junk(k):
    """All that a connection can leave in the receive pool: small segments in order
    and out of order, and some that are longer than the badge allows."""
    for _ in range(3):
        for _ in range(12):
            c.send(k, b"x", 0, 0)
        for gap in range(2, 40, 2):
            c.send(k, b"y", gap, 0)
        pump(1)
        c.send(k, b"z" * 1400, 60, 0)
        c.send(k, b"z" * 1400, 0, 0)
        c.send(k, b"z" * 1400, 0, 0)
        pump(1)


@scenario()
def one_phone_and_the_receive_pool():
    """A phone sends all it can on one connection while the game works on its
    request. The others go on."""
    app = Pages()
    up(app)
    app.server = znet.http_listen(80)
    phone(0)
    phone(1)
    app.hold = True
    check(dial(0, 0), "the first connection opens")
    c.send(0, GET, 0, 0)
    until(lambda: app.requests == 1, "its request arrives")
    c.pools(True)
    junk(0)
    show("one connection full of junk")
    check(pool("receive")[1] < pool("receive")[2] - 10, "it holds part of the pool, not all")
    app.hold = False
    get(1, 1)
    check(pool("receive")[3] == 0, "no frame was lost for want of a buffer")


@scenario()
def fragments_and_the_receive_pool():
    app = App()
    up(app)
    phone(0)
    c.pools(True)
    c.fragments(0, 40)
    pump(2)
    check(pool("receive")[0] == 0 and pool("receive")[3] == 0, "parts of packets do not wait in the pool")


@scenario()
def every_connection_and_the_receive_pool():
    """One phone takes every connection it can get and fills them all."""
    app = Pages()
    up(app)
    app.server = znet.http_listen(80)
    phone(0)
    phone(1)
    app.hold = True
    check(dial(19, 1), "the player's connection opens")
    c.pools(True)
    opened = []
    for k in range(16):
        c.connect(k, 0, 80, 6400)
        pump(2)
        if c.conn(k)[0]:
            c.send(k, GET, 0, 0)
            pump(1)
            opened.append(k)
    for k in opened:
        junk(k)
    show("one phone with all it can open, full of junk")
    check(pool("receive")[3] == 0, "no frame was lost for want of a buffer")
    app.hold = False
    c.send(19, GET, 0, 0)
    until(lambda: c.conn(19)[1], "the player beside it is answered")
    check(c.received(19).endswith(b"score 7"), "with the page")


def flood_connections():
    """Five connections full of what the badge keeps, and new ones that are not served yet."""
    for k in range(4):
        c.connect(k, 0, 80, 6400)
        pump(2)
    for _ in range(20):
        c.send(0, b"x", 0, 0)
    for k in range(1, 4):
        c.send(k, b"z" * 1400, 0, 0)
        c.send(k, b"z" * 1400, 0, 0)
    pump(1)
    for k in range(4, 8):
        c.connect(k, 0, 80, 6400)
    pump(2)
    for k in range(4, 8):
        c.send(k, b"z" * 1400, 0, 0)
        c.send(k, b"z" * 1400, 0, 0)


def flood_pings():
    """The answers to addresses that nobody has wait for ARP, and lwIP keeps them."""
    c.pings(0, 12)
    pump(1)


def flood_both():
    flood_pings()
    flood_connections()


@scenario(cases=[(flood_connections,), (flood_pings,), (flood_both,)])
def a_full_receive_pool(flood):
    """What the size of the pool does not cover. One phone can fill it. Frames of the
    others are lost then and sent again, so the player waits and is answered."""
    app = Pages()
    up(app)
    app.server = znet.http_listen(80)
    phone(0)
    phone(1)
    app.hold = True
    check(dial(19, 1), "the player's connection opens")
    c.pools(True)
    ms = 0
    for turn in range(40):
        if turn % 10 == 0:
            flood()
        if turn == 5:
            app.hold = False
        if turn % 10 == 5:
            c.connect(18, 1, 80, 6400)
        pump(4)
    show("%s, four times" % flood.__name__)
    flood()
    c.send(19, GET, 0, 0)
    while not c.conn(19)[1] and ms < 20000:
        if ms % 100 == 0:
            c.pings(0, 12)
        pump()
        ms += 5
    check(c.received(19).endswith(b"score 7"), "the player is answered")
    print("     the player's page after %d ms" % ms)
    until(lambda: pool("receive")[0] == 0, "the pool is empty again", 8000)


@scenario()
def readers_that_stop_and_the_heap():
    """Every place of the server has a reader that stopped. Memory is left for what
    else the badge sends: an answer to the next client, a lease, a page."""
    app = Pages()
    up(app)
    app.server = znet.http_listen(80)
    for i in range(3):
        phone(i)
    c.pools(True)
    for k in range(5):
        check(dial(k, k % 3), "connection %d opens" % k)
        c.send(k, BIG, 0, 0)
        until(lambda: len(c.received(k)) > 2000, "reader %d reads" % k)
        c.deaf(k, True)
    pump(40)
    show("5 readers stopped")
    phone(3)
    check(dial(5, 3), "the next phone connects")
    c.send(5, GET, 0, 0)
    pump(100)
    check(not c.conn(5)[1] and not c.conn(5)[2], "and waits: no place is free")
    check(pool("heap")[3] == 0 and pool("segment")[3] == 0, "no allocation failed")
    # The first reader that is cut makes room, before the queue gives this
    # phone up.
    waited = 0
    while waited < 8000 and not c.received(5).endswith(b"score 7"):
        waited += 1
        pump()
    check(c.received(5).endswith(b"score 7"), "the page comes when the first reader is cut")
    print("     %d ms after the next phone asked" % (waited * 5 + 500))


@scenario()
def browsers_of_two_players_and_a_visitor():
    """Three browsers open connections at once, as for a page with its parts."""
    app = Pages()
    app.size = 3000
    up(app)
    app.server = znet.http_listen(80)
    for i in range(3):
        phone(i)
    c.pools(True)
    waiting = {k: [False, 0, 0] for k in range(12)}  # asked, next SYN, SYNs sent
    ms = 0
    done = []
    while waiting and ms < 60000:
        for k, state in list(waiting.items()):
            opened, closed, reset = c.conn(k)[:3]
            if closed and len(c.received(k)) > app.size:
                done.append(ms)
                c.send(k, b"", 0, 1)
                del waiting[k]
            elif reset or (not opened and ms >= state[1]):
                c.connect(k, k % 3, 80, 6400)
                waiting[k] = [False, ms + 1000 * (state[2] + 1), state[2] + 1]
            elif opened and not state[0]:
                c.send(k, BIG, 0, 0)
                state[0] = True
        pump()
        ms += 5
    show("12 connections of 3 browsers")
    print("     the first page after %d ms, the last after %d ms" % (done[0], done[-1]))
    check(len(done) == 12, "every page arrived")
    check(all(v[3] == 0 for v in c.pools(False).values()), "nothing ran out")


class Zeniba:
    """The timer of the instance, for a worker that runs from its own source."""

    def __init__(self):
        self.timers = []

    def after(self, ms, callback, period_ms=0):
        self.timers.append(callback)


class Bench(App):
    """The bench worker of H02 (experiment/netnative/ctf/bench), as it is."""

    def __init__(self, path, gen=7):
        super().__init__(gen)
        znet.unwatch()
        sys.modules["_zeniba"] = self.zeniba = Zeniba()
        sys.path.insert(0, path)
        sys.modules.pop("worker", None)  # each launch loads it anew
        self.module = __import__("worker")
        self.said = []
        self.module.print = lambda *words: self.said.append(" ".join(str(w) for w in words))

    def heard(self, event):
        """What the lines of one event say, as a script of the bench reads them."""
        lines = [s.split() for s in self.said]
        check(all(w[0] == "H02" and int(w[1]) >= 0 for w in lines), "each line has its time")
        pairs = [dict(p.split("=", 1) for p in w[2:]) for w in lines]
        return [p for p in pairs if p["event"] == event]

    def launch(self):
        self.enter()
        core1(self.module.start, None)
        self.events = self.tick

    def events(self):
        pass

    def tick(self):
        self.enter()
        for callback in self.zeniba.timers:
            core1(callback, None, 0)


@scenario()
def bench_worker():
    app = Bench(BENCH)
    app.launch()
    until(lambda: app.module.S["server"] is not None, "it starts the access point and listens")
    start, on = app.heard("start")[0], app.heard("up")[0]
    key = start["key"]
    check(start["channel"] == on["channel"] == "9" and on["address"] == "192.168.4.1" and on["max_clients"] == "4", "and what it is")
    check(len(key) == 16 and c.key() == key.encode(), "it says the key")
    phone(0)

    def page(k, path):
        c.connect(k, 0, 80, 6400)
        until(lambda: c.conn(k)[0], "connection %d opens" % k)
        c.send(k, b"GET %s HTTP/1.1\r\nHost: 192.168.4.1\r\n\r\n" % path, 0, 0)
    page(0, b"/")
    until(lambda: c.received(0).endswith(b"</h1>"), "/ has a page")
    page(1, b"/big")
    until(lambda: c.conn(1)[4] > 30000, "/big has 30,000 bytes")
    until(lambda: app.heard("clients")[-1:] and app.heard("clients")[-1]["n"] == "1", "it reports the client", 2000)
    page(2, b"/off")
    until(lambda: app.heard("down") == [{"event": "down", "verified": "1"}], "/off ends it")
    verified_down("/off")
    pump(300)
    check(c.holder() is None and c.chip()[AP_UPS] == 1, "and it does not start again")
    app.end()
    app = Bench(BENCH, 8)
    app.launch()
    until(is_up, "launched again")
    phone(0)
    page(3, b"/crash")
    try:
        pump(100)
        check(False, "/crash raises an error")
    except RuntimeError:
        c.core(0, None)
    app.end()
    pump(2)
    verified_down("/crash")


total = run()
print("ctf radio: ok (%d scenarios, %d checks before them)" % (total, count))
