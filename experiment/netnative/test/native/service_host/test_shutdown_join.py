# SPDX-License-Identifier: Apache-2.0
"""Shutdown while the Wi-Fi joins, the watchdog cover, and a Ctrl-C in a
driver wait, on the production service.

  micropython test_shutdown_join.py

Runs on the zeniba-netsvc unix port like test_service_host.py. The fake
cyw43 driver waits like cyw43_delay_ms(): with the port lock held, running
the production zeniba_cyw43_event_hook(). The cover's watchdog registers are
plain memory (shutdown_cover/fakehw).

1. A KeyboardInterrupt becomes pending in the radio's power-up wait inside
   zeniba_wifi.start(), as a Ctrl-C from the USB console does. The call
   completes, the interrupt is raised after it returned, the port lock is
   free, and the soft reset that follows finishes (the bench's freeze).
2. The same in the join's wait, then Service.shutdown() and a VM end.
3. Service.shutdown(), the VM end alone and the soft reset while the station
   is joining, before association completes its DHCP and with DHCP under
   way: the cover is armed in the radio leave with ZNC_COVER_MS and the step
   recorded, and ends after; the service starts and joins again after each.
4. A guest's machine.WDT armed before a shutdown keeps its protection and is
   enabled again after it, with its own time, longer or shorter than the
   cover's.
5. A watchdog reset with a recorded step is reported once: the serial line
   at the next VM start and zeniba_netsvc.shutdown_hang(), whether the boot
   chain began with a power-on (powman HAD_POR) or a RESET press
   (HAD_RUN_LOW). A RESET press with an old record reports nothing.
6. A guest's words in watchdog scratch 0 and 1 (machine.mem_backup) are
   put back after a shutdown and kept by an ordinary boot.
7. A stop with the radio driver down (cyw43_poll NULL) never powers the
   radio: the leave skips the driver, and the service publishes the same
   offline link as after a stop with the radio up.
8. After each boot the badge showed (machine.reset(), the USB disk eject's
   delayed reboot, a guest's expired machine.WDT, the cover's own reboot) the
   watchdog may be spent: ENABLE with TIME 0. The first soft reset, two
   Service.shutdown() in a row and a VM end each hold the full 12 s cover
   and leave the watchdog disabled; a hang there is reported once with
   earlier False; a guest's machine.WDT armed after such a boot keeps its
   earlier deadline.
"""
import sys
import vfs

import _nsvctest as n
import _zpvtest as zp

ROOT = "/system"
WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'
LINK_UP = 2
COVER_US = 12000000
NON_REBOOT_MAGIC = 0x6AB73121
STEP_LEAVE = 9
WAIT_TURNS = 3
PHASE_DOWN = 0
HAS_SSID = 2
HAS_ADDRESS = 32
GUEST0 = 0x11223344
GUEST1 = 0x55667788

_failed = []
_count = 0


def check(cond, name):
    global _count
    _count += 1
    if not cond:
        _failed.append(name)
        print("FAIL " + name)


def finish():
    if _failed or not _count:
        print("shutdown during join: FAILED %d of %d checks" % (len(_failed), _count))
        sys.exit(1)
    print("shutdown during join: ok (%d checks)" % _count)


def stop_if_locked(what):
    # A lock left held by an unwound driver call makes the next shutdown
    # spin forever (the bench's freeze). Fail here instead of hanging.
    if n.waits()[2] != 0:
        check(False, "the port lock is free after " + what)
        finish()


check(sys.implementation._build == "zeniba-netsvc", "runs on the zeniba-netsvc port")

n.init()
zp.erase()
vfs.VfsFat.mkfs(zp.dev())
fs = vfs.VfsFat(zp.dev())
vfs.mount(fs, ROOT)
with open(ROOT + "/wifi.json", "wb") as f:
    f.write(WIFI_JSON)

import zeniba_netsvc as zn  # noqa: E402
import zeniba_wifi as w  # noqa: E402


def vm_begin():
    n.vm_start()
    zn.attach_volume(fs)
    boot = w.boot_read()
    return boot["state"] == "ok"


def start_interrupted(turn):
    """zeniba_wifi.start() with a KeyboardInterrupt made pending in the given
    driver wait turn. Returns where it was raised."""
    n.interrupt_in_wait(turn)
    where = ["inside the call"]
    try:
        w.start()
        where[0] = "after the call"
        for _ in range(3):
            pass
        where[0] = "never"
    except KeyboardInterrupt:
        pass
    n.interrupt_in_wait(0)
    return where[0]


check(vm_begin(), "the Settings boot read loaded the saved network")
wdt = n.wdt()
check(wdt[0] is False and wdt[1] is False and wdt[3] == 0, "no cover and no watchdog at boot")
check(zn.shutdown_hang() is None, "no hang reported after a power-on")

# ---- 1. Ctrl-C in the radio's power-up wait, then the soft reset ------------

svc = zn.start(object())
turns = n.waits()[0]
where = start_interrupted(2)
waits = n.waits()
check(where == "after the call", "the interrupt in the power-up wait is raised after zeniba_wifi.start() returned")
check(waits[0] - turns == 2 * WAIT_TURNS, "the first start waited in the power-up and the join")
check(waits[1] >= 1, "the driver waited with the port lock held")
stop_if_locked("an interrupt in the power-up wait")
check(n.driver()[0] == 1, "the join the interrupted start asked for reached the radio")
check(w.status()["link"] == "joining", "the station is joining after the interrupted start")
n.soft_reset()
check(n.running() is False, "the soft reset after the interrupted start stopped the service")
cover = n.leave_cover()
check(cover is not None and cover[0] and cover[1], "the soft reset's cover is armed in the radio leave")
check(cover is not None and cover[2] == COVER_US and cover[3] == STEP_LEAVE and cover[4],
      "the soft reset's cover loads ZNC_COVER_MS and records the leave")
wdt = n.wdt()
check(not wdt[0] and not wdt[1] and wdt[3] == 0 and wdt[4] == 0, "the soft reset's cover ended, scratch 0 and 1 put back")
check(n.waits()[2] == 0, "the port lock is free after the soft reset")

# ---- 2. Ctrl-C in the join's wait, then Service.shutdown and the VM end -----

check(vm_begin(), "the next VM reads the Settings again")
svc = zn.start(object())
turns = n.waits()[0]
where = start_interrupted(2)
check(where == "after the call", "the interrupt in the join's wait is raised after zeniba_wifi.start() returned")
check(n.waits()[0] - turns == WAIT_TURNS, "a later start waits in the join only")
stop_if_locked("an interrupt in the join's wait")
svc.shutdown()
check(n.running() is False, "Service.shutdown after the interrupted start stopped the service")
cover = n.leave_cover()
check(cover is not None and cover[0] and cover[1] and cover[3] == STEP_LEAVE,
      "Service.shutdown's cover is armed in the radio leave")
n.vm_end()
check(n.waits()[2] == 0 and not n.wdt()[0], "the VM end after it finished, lock free, cover ended")

# ---- 3. Shutdown while joining, at two points, by each caller ----------------


def join_to(point):
    svc = zn.start(object())
    check(w.start() is True, "zeniba_wifi.start joins (%s)" % point)
    if point == "dhcp":
        # Associated, the DHCP client discovering, no offer yet.
        n.dhcp_hold(True)
        discovers = n.dhcp()[0]
        n.advance(500)
        svc.poll()
        n.dhcp_hold(False)
        check(n.dhcp()[0] > discovers, "the DHCP client is discovering (%s)" % point)
    return svc


for point in ("radio", "dhcp"):
    for caller in ("shutdown", "vm end", "soft reset"):
        name = "%s while joining (%s)" % (caller, point)
        check(vm_begin(), name + ": VM started")
        svc = join_to(point)
        check(svc.link != LINK_UP and w.status()["link"] == "joining", name + ": the station is still joining")
        before = n.driver()
        if caller == "shutdown":
            svc.shutdown()
        elif caller == "vm end":
            n.vm_end()
        else:
            n.soft_reset()
        check(n.running() is False, name + ": the service stopped")
        cover = n.leave_cover()
        check(cover is not None, name + ": the radio left the network")
        if cover is not None:
            check(cover[0] and cover[1], name + ": the cover is armed and the watchdog enabled in the leave")
            check(cover[2] == COVER_US, name + ": the watchdog is loaded with ZNC_COVER_MS")
            check(cover[3] == STEP_LEAVE and cover[4], name + ": the leave step is recorded with its check word")
            check(cover[5] == NON_REBOOT_MAGIC, name + ": scratch 4 holds the SDK's non-reboot magic")
        wdt = n.wdt()
        check(not wdt[0] and not wdt[1], name + ": the cover ended and the watchdog is off again")
        check(wdt[3] == 0 and wdt[4] == 0 and wdt[5] == 0, name + ": scratch 0, 1 and 4 put back")
        check(n.waits()[2] == 0, name + ": the port lock is free")
        if caller == "shutdown":
            # A second shutdown, then the VM end: nothing left to stop.
            svc.shutdown()
            check(n.leave_cover() is None and not n.wdt()[1], name + ": a second shutdown is harmless")
            n.vm_end()
        elif caller == "vm end":
            n.vm_end()
            check(n.leave_cover() is None and not n.wdt()[1], name + ": a second VM end is harmless")

# The service starts and connects after all of that.
check(vm_begin(), "a VM after the shutdowns starts")
svc = join_to("radio")
for _ in range(100):
    n.advance(100)
    svc.poll()
    if svc.link == LINK_UP:
        break
check(svc.link == LINK_UP, "the service connects again after the shutdowns while joining")

# ---- 4. A guest's watchdog keeps its protection ------------------------------

n.wdt_guest(15000000)
svc.shutdown()
cover = n.leave_cover()
check(cover is not None and cover[0] and cover[2] == COVER_US,
      "a longer guest watchdog: the cover's shorter deadline is loaded during the shutdown")
wdt = n.wdt()
check(not wdt[0] and wdt[1] and wdt[2] == 15000000 and wdt[5] == NON_REBOOT_MAGIC,
      "a longer guest watchdog is enabled again with its time and magic after the shutdown")

svc = join_to("radio")
n.wdt_guest(1000000)
svc.shutdown()
cover = n.leave_cover()
check(cover is not None and cover[0] and cover[2] == 1000000,
      "a shorter guest watchdog keeps its earlier deadline during the shutdown")
wdt = n.wdt()
check(not wdt[0] and wdt[1] and wdt[2] == 1000000, "a shorter guest watchdog is enabled again after the shutdown")
n.wdt_guest(0)
n.vm_end()

# ---- 5. A hang's record is reported once on the next boot ---------------------

check(vm_begin(), "a VM for the hang record starts")
svc = join_to("radio")
svc.shutdown()
cover = n.leave_cover()
check(cover is not None and cover[3] == STEP_LEAVE, "the shutdown recorded the leave")
# What a stop with the radio up publishes, for section 7.
pub_up = n.published()
check(pub_up is not None and pub_up[13] == PHASE_DOWN, "the stop published the offline link")
n.vm_end()
# Had the radio never returned from the leave, the watchdog's timer would
# have reset the chip with the scratch registers the cover wrote there.
n.hw_reset(True)
n.restore_leave_record()
print("-- boot after a hang --")
check(vm_begin(), "the VM after the hang starts")
check(zn.shutdown_hang() == ("shutdown", "leave", False),
      "shutdown_hang() names the caller and the step, with HAD_POR of the power-on still set")
wdt = n.wdt()
check(wdt[3] == 0 and wdt[4] == 0, "the record is cleared at the boot that reported it")
n.vm_end()
check(vm_begin(), "a soft reset in the same boot")
check(zn.shutdown_hang() == ("shutdown", "leave", False), "shutdown_hang() keeps its value for the boot")
n.vm_end()
n.hw_reset(False)
n.restore_leave_record()
check(vm_begin(), "the boot after a RESET press starts")
check(zn.shutdown_hang() is None, "nothing is reported after a reset that was not the watchdog's")
check(n.wdt()[3] == 0 and n.wdt()[4] == 0, "the old record is cleared at that boot")
n.vm_end()

# The boot chain began with that RESET press; now a shutdown hangs.
check(vm_begin(), "a VM for a hang after a RESET press starts")
svc = join_to("radio")
n.soft_reset()
cover = n.leave_cover()
check(cover is not None and cover[3] == STEP_LEAVE, "the soft reset recorded the leave")
n.hw_reset(True)
n.restore_leave_record()
print("-- boot after a hang, chain started by RESET --")
check(vm_begin(), "the VM after that hang starts")
check(zn.shutdown_hang() == ("soft reset", "leave", False),
      "a hang is reported with HAD_RUN_LOW of the RESET press still set")
n.vm_end()

# ---- 6. A guest's words in scratch 0 and 1 ------------------------------------

check(vm_begin(), "a VM for the guest's scratch words starts")
n.guest_scratch(GUEST0, GUEST1)
svc = join_to("radio")
svc.shutdown()
cover = n.leave_cover()
check(cover is not None and cover[3] == STEP_LEAVE and cover[4], "the record replaces the guest's words in the leave")
wdt = n.wdt()
check(wdt[3] == GUEST0 and wdt[4] == GUEST1, "Service.shutdown puts the guest's scratch 0 and 1 back")
svc = join_to("radio")
n.soft_reset()
wdt = n.wdt()
check(wdt[3] == GUEST0 and wdt[4] == GUEST1, "the soft reset's nested cover puts them back")
n.hw_reset(False)
check(vm_begin(), "an ordinary boot with the guest's words starts")
wdt = n.wdt()
check(zn.shutdown_hang() is None and wdt[3] == GUEST0 and wdt[4] == GUEST1,
      "an ordinary boot reports nothing and keeps the guest's words")
n.vm_end()
n.hw_reset(True)
check(vm_begin(), "a guest's own watchdog timeout with its words starts")
wdt = n.wdt()
check(zn.shutdown_hang() is None and wdt[3] == GUEST0 and wdt[4] == GUEST1,
      "a watchdog timeout without a record reports nothing and keeps the words")
n.vm_end()
n.guest_scratch(0, 0)

# ---- 7. A stop with the radio driver down -------------------------------------


def radio_down_stop(caller, joined):
    name = "%s with the radio down (%s)" % (caller, "after a join" if joined else "never joined")
    check(vm_begin(), name + ": VM started")
    if joined:
        svc = join_to("radio")
    else:
        svc = zn.start(object())
    # cyw43_deinit(): the driver is down until the next power-up.
    n.radio_down()
    n.leave_cover()
    ups = n.radio()[2]
    turns = n.waits()[0]
    leaves = n.driver()[1]
    if caller == "shutdown":
        svc.shutdown()
    else:
        n.soft_reset()
    check(n.running() is False, name + ": the service stopped")
    radio = n.radio()
    check(not radio[0] and not radio[1] and radio[2] == ups, name + ": the radio is not powered up")
    check(n.driver()[1] == leaves and n.leave_cover() is None, name + ": the driver's leave is skipped")
    check(n.waits()[0] == turns, name + ": the stop waits on no driver call")
    if caller == "shutdown":
        # The soft reset forgets the published link right after (znb_reset).
        check(w.status()["link"] == "off", name + ": Settings reports off")
        pub = n.published()
        check(pub is not None and pub[13] == PHASE_DOWN and pub[12:15] == pub_up[12:15],
              name + ": the offline link is published as after a stop with the radio up")
        check(pub is not None and (pub[2] & (HAS_ADDRESS | HAS_SSID)) == 0 and pub[3] == b"\x00\x00\x00\x00"
              and pub[7] == b"", name + ": no address and no network in it")
    wdt = n.wdt()
    check(not wdt[0] and not wdt[1] and wdt[3] == 0, name + ": the cover ended")
    if caller == "shutdown":
        n.vm_end()


for caller in ("shutdown", "soft reset"):
    for joined in (False, True):
        radio_down_stop(caller, joined)

# The radio comes back with the next join.
check(vm_begin(), "a VM after the radio-down stops starts")
ups = n.radio()[2]
svc = join_to("radio")
check(n.radio()[0] and n.radio()[2] == ups + 1, "the next join powers the radio once")
svc.shutdown()
check(n.leave_cover() is not None, "a stop with the radio up leaves through the driver again")
n.vm_end()

# ---- 8. After a watchdog reset the watchdog is spent --------------------------

FORCE = 2
BOOTS = ("machine.reset()", "USB disk eject", "guest WDT expiry", "cover reboot")


def boot(kind):
    """The chip reset of one boot kind, with the VM ended before it."""
    if kind == "machine.reset()":
        n.wdt_guest(0)
        n.hw_reset(FORCE)
    elif kind == "USB disk eject":
        n.wdt_reboot(10000)
        n.hw_reset(True)
    elif kind == "guest WDT expiry":
        n.wdt_guest(2000000)
        n.hw_reset(True)
    else:
        # A shutdown that never returned from the leave.
        check(vm_begin(), kind + ": the VM before the hang starts")
        svc = join_to("radio")
        svc.shutdown()
        n.vm_end()
        n.restore_leave_record()
        n.hw_reset(True)


def full_cover(name):
    cover = n.leave_cover()
    check(cover is not None and cover[0] and cover[1] and cover[2] == COVER_US and cover[4],
          name + ": the full 12 s cover is armed in the leave")
    wdt = n.wdt()
    check(not wdt[0] and not wdt[1] and not n.wdt_fires(0xFFFFFF),
          name + ": the watchdog is disabled after and cannot fire")
    check(n.running() is False, name + ": the service stopped without a reset")


for kind in BOOTS:
    boot(kind)
    check(vm_begin(), kind + ": the VM starts")
    wdt = n.wdt()
    check(wdt[1] == (kind != "machine.reset()") and not n.wdt_fires(0xFFFFFF),
          kind + ": the watchdog is spent after the boot, and does not fire")
    expect = ("shutdown", "leave", False) if kind == "cover reboot" else None
    check(zn.shutdown_hang() == expect, kind + ": a hang is reported only after the cover's own reboot")
    # The first soft reset.
    join_to("radio")
    n.soft_reset()
    full_cover(kind + ", first soft reset")
    # Two Service.shutdown() in a row, each after a join.
    check(vm_begin(), kind + ": the next VM starts")
    for i in (1, 2):
        svc = join_to("radio")
        svc.shutdown()
        full_cover("%s, shutdown %d" % (kind, i))
    n.vm_end()
    # The VM end with the service running.
    check(vm_begin(), kind + ": a VM for the VM end starts")
    join_to("radio")
    n.vm_end()
    full_cover(kind + ", VM end")
    # A guest's machine.WDT armed after such a boot keeps its deadline.
    check(vm_begin(), kind + ": a VM for the guest watchdog starts")
    svc = join_to("radio")
    n.wdt_guest(1000000)
    svc.shutdown()
    cover = n.leave_cover()
    check(cover is not None and cover[2] == 1000000, kind + ", guest WDT: its earlier deadline is kept")
    wdt = n.wdt()
    check(wdt[1] and 0 < wdt[2] <= 1000000, kind + ", guest WDT: enabled again with the rest of its time")
    n.wdt_guest(0)
    n.vm_end()
    # A hang in the first stop after such a boot is reported once, not as
    # an earlier deadline.
    boot(kind)
    check(vm_begin(), kind + ": a VM for the stall starts")
    zn.shutdown_hang()
    svc = join_to("radio")
    svc.shutdown()
    cover = n.leave_cover()
    check(cover is not None and cover[2] == COVER_US, kind + ", stall: the full cover is armed")
    n.vm_end()
    n.restore_leave_record()
    n.hw_reset(True)
    check(vm_begin(), kind + ", stall: the VM after the hang starts")
    check(zn.shutdown_hang() == ("shutdown", "leave", False), kind + ", stall: reported with earlier False")
    n.vm_end()
    n.hw_reset(FORCE)
    check(vm_begin(), kind + ", stall: the boot after starts")
    check(zn.shutdown_hang() is None, kind + ", stall: reported once")
    n.vm_end()

finish()
