# SPDX-License-Identifier: Apache-2.0
"""N45 production service smoke test on the host.

  micropython test_service_host.py <fixture directory>

Runs on the zeniba-netsvc unix port: the production zeniba_netsvc service
and its Settings binding (zeniba_wifi), handover and facade, the Rust rules,
the real network leaves, the pinned lwIP core and the pinned Mbed TLS. Only
board I/O is replaced by `_nsvctest`: the fake cyw43 driver, the recursive
port lock, the wire with a DHCP server and DNS responder, the deterministic
clock and Mbed TLS entropy. The test volume is a RAM FAT holding the saved
test network in /system/wifi.json and the N36/N40 test CA in /system/ca.der.
"""
import sys
import vfs

import _nsvctest as n
import _zpvtest as zp

FIXTURES = sys.argv[1]
ROOT = "/system"
SSID = "lab-net"
EBUSY = 16
KEY = "synthetic-key-1"
WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'

LINK_OFF, LINK_JOINING, LINK_UP, LINK_LOST, LINK_FAILED = 0, 1, 2, 3, 4
PHASE_DOWN, PHASE_STARTING, PHASE_UP = 0, 1, 2
MODE_STATION = 1
DHCP_BOUND = 2
HAS_MAC = 1
HAS_SSID = 2
HAS_BSSID = 4
HAS_RSSI = 16
HAS_ADDRESS = 32
HAS_GATEWAY = 64
HAS_DNS = 128
HAS_POWER_SAVE = 256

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
        print("service host workflow: FAILED %d of %d checks" % (len(_failed), _count))
        sys.exit(1)
    print("service host workflow: ok (%d checks)" % _count)


check(sys.implementation._build == "zeniba-netsvc", "runs on the zeniba-netsvc port")

with open(FIXTURES + "/ca.der", "rb") as f:
    CA = f.read()
assert len(CA) > 0

n.init()
zp.erase()
vfs.VfsFat.mkfs(zp.dev())
fs = vfs.VfsFat(zp.dev())
vfs.mount(fs, ROOT)
with open(ROOT + "/wifi.json", "wb") as f:
    f.write(WIFI_JSON)
with open(ROOT + "/ca.der", "wb") as f:
    f.write(CA)
with open(ROOT + "/ca.der", "rb") as f:
    check(f.read() == CA, "volume holds /system/ca.der from the test CA")
with open(ROOT + "/wifi.json", "rb") as f:
    check(f.read() == WIFI_JSON, "volume holds /system/wifi.json")

import zeniba_netsvc as zn  # noqa: E402
import zeniba_wifi as w  # noqa: E402

# The production service binds its tables for the VM on boot.
n.vm_start()

# Before the first start of the service: a scan is refused as busy, the radio
# stays alone, and a soft reset is safe. `early` scans again further down.
import zeniba_wifiscan as ws  # noqa: E402

for when in ("after a hardware reset", "after a soft reset"):
    early = ws.Scanner()
    check(early.start() is False and early.state == "failed" and early.reason == "busy"
          and early.errno is None and early.poll() == "failed" and early.results() == [],
          "Scanner refuses as busy before the service starts, " + when)
    early.cancel()
    check(n.driver()[0] == 0, "the refused scan leaves the radio alone, " + when)
    n.vm_end()
    n.vm_start()
early = ws.Scanner()
check(early.start() is False, "a boot app scans too early")
zn.attach_volume(fs)
check(zp.attached() is True, "attach_volume attached the production profile volume")
check(n.trust_load() == (0, len(CA)), "production trust reader loads /system/ca.der")
check(n.running() is False, "service is stopped before start")
check(zn.LINK_NAMES == ("off", "joining", "up", "lost", "failed"), "published link names")

# The shell's boot read loads /system/wifi.json into the Settings rules before
# the service starts.
boot = w.boot_read()
check(boot["state"] == "ok" and boot["selected"] == SSID, "Settings boot read loaded the saved network")

svc = zn.start(object())
check(n.running() is True, "zeniba_netsvc.start returned a running service")
stats = n.stats()
check(stats[1] == 1 and stats[2] == 0, "start counted once, no shutdown yet")
check(svc.link == LINK_OFF, "link starts off")

# Production Settings rules load the saved network and configure/join through
# the service's station adapter.
check(w.start() is True, "zeniba_wifi.start joins the saved test network")
drv = n.driver()
check(drv[0] == 1 and drv[2] == SSID.encode(), "fake radio joined the saved SSID")
check(drv[3] == 0x00400006, "radio joined with WPA2 mixed PSK")
check(len(drv) == 8 and drv[4] == len(KEY), "radio received the saved key length")
check(w.status()["link"] == "joining", "Settings status reports joining before polling")

# A stopped instance keeps no transfer (kernel task K04). The link is not up
# yet, so a transfer that survived would look its host up once it is.
net = n.facade()


def opened(slot, generation, host):
    n.instance(slot, generation)
    t = net.open("https://%s/x" % host)
    n.instance(-1, 0)
    return t


def held():
    return n.runtime()[6]


# One owner: open two, close the first, poll, stop the owner. Slot 0 is empty.
first = opened(0, 11, "gone.test")
second = opened(0, 11, "gone.test")
check(held() == 2, "the owner holds two transfers")
first.close()
svc.poll()
check(held() == 1, "the closed transfer left its slot")
svc.instance_stopped(0, 11)
check(held() == 0, "a stopped owner holds nothing with the first slot empty")

# Another owner in the first slot: only the stopped owner's transfer ends.
other = opened(1, 22, "other.test")
mine = opened(0, 12, "gone.test")
svc.instance_stopped(0, 12)
check(held() == 1 and not other.closed, "stopping one owner leaves the other's transfer")
svc.instance_stopped(1, 22)
check(held() == 0, "and the other owner's stop ends it")

# Another owner in the second slot, the first slot empty. A regression guard:
# the old code passed this one too.
mine = opened(0, 13, "gone.test")
other = opened(1, 23, "other.test")
mine.close()
svc.poll()
svc.instance_stopped(0, 13)
check(held() == 1 and not other.closed, "a stop with nothing to end leaves the second slot")
svc.instance_stopped(1, 23)
check(held() == 0, "a stopped owner holds nothing in the second slot either")

# Poll the service and advance the fake clock/wire until the DHCP lease is
# bound, the station machine sees Up and the published snapshot carries it.
snap = None
for _ in range(100):
    n.advance(100)
    svc.poll()
    snap = n.published()
    if svc.link == LINK_UP and snap is not None and snap[13] == PHASE_UP and (snap[2] & HAS_ADDRESS):
        break
check(svc.link == LINK_UP, "polled service link reached up")
check(zn.LINK_NAMES[svc.link] == "up", "Service.link names the connected state")
check(snap is not None, "service published a link snapshot")
check(snap[12] == MODE_STATION and snap[13] == PHASE_UP and snap[14] == 0,
      "published snapshot is station up with no cause")
check(snap[1] > 1 and snap[0] >= 1, "published epoch and sequence advanced")
valid = snap[2]
check((valid & HAS_ADDRESS) and snap[3] == bytes([10, 0, 0, 100]), "published DHCP address is 10.0.0.100")
check(snap[4] == bytes([255, 255, 255, 0]), "published netmask is /24")
check((valid & HAS_GATEWAY) and snap[5] == bytes([10, 0, 0, 1]), "published gateway is 10.0.0.1")
check((valid & HAS_DNS) and snap[6] == bytes([10, 0, 0, 53]), "published DNS server is 10.0.0.53")
check((valid & HAS_SSID) and snap[7] == SSID.encode(), "published SSID is the saved network")
check((valid & HAS_MAC) and snap[8] == bytes([0x28, 0xcd, 0xc1, 0, 0, 1]), "published radio MAC")
check((valid & HAS_BSSID) and snap[9] == bytes([2, 0, 0, 0xaa, 0xbb, 0xcc]), "published AP BSSID")
check((valid & HAS_RSSI) and snap[10] == -55, "published RSSI")
check(snap[15] == DHCP_BOUND, "published DHCP state is bound")
check((valid & HAS_POWER_SAVE) and snap[16] == 0, "published power-save reading")

status = w.status()
check(status["link"] == "up" and status["ssid"] == SSID and status["ip"] == "10.0.0.100",
      "zeniba_wifi.status reports the connected address")
check(status["source"] == "saved" and status["selected"] == SSID and status["target"] is None,
      "zeniba_wifi.status reports the saved source")
check(status["settings"] == "ok" and status["rssi"] == -55 and status["transfers"] == 0,
      "zeniba_wifi.status reports settings, signal and no transfers")

dhcp = n.dhcp()
check(dhcp[0] >= 1 and dhcp[1] >= 1 and dhcp[2] == 1, "DHCP server saw discover, offer and one ACK")

# The status shows a new signal reading within a second, and no link event is
# published for it (kernel task K07).
publishes = n.stats()[5]
for rssi in (-71, -55):
    n.set_rssi(rssi)
    for _ in range(200):
        n.advance(5)
        svc.poll()
    check(w.status()["rssi"] == rssi, "a changed RSSI reaches the status within a second")
check(n.stats()[5] == publishes, "and publishes no link event")

check(n.dns()[0] == 0, "no transfer of a stopped owner started a DNS lookup")

# Production resolver over lwIP DNS: ask for tls.test, answer from the fake
# peer and take the service's result.
check(n.dns_start("tls.test") == 0, "zns_dns_start started the tls.test lookup")
dns_result = (0, None)
for _ in range(50):
    n.advance(100)
    svc.poll()
    dns_result = n.dns_poll()
    if dns_result[0] == 1:
        break
check(dns_result == (1, bytes([10, 0, 0, 2])), "resolver returned the tls.test A answer")
dns = n.dns()
check(dns[0] >= 1 and dns[1] >= 1 and dns[2] == "tls.test", "DNS responder saw the tls.test query")

rt = n.runtime()
check(rt[0] > 0, "Mbed TLS entropy hardware poll ran")
check(rt[2] == 0 and rt[5] == 0, "no live TCP or transfer before shutdown")
check(rt[3] == 0, "no lwIP lock violation")
check(rt[4] == 0, "no dropped wire frame")

# Station scan through the production scan adapter (scan_read). The station
# is connected with its DHCP address, so the link status is TCP/IP UP, not
# the join-only status the driver keeps reporting. A scan is accepted here;
# the old wiring refused it as joining. It is the Scanner that was refused
# before the service started.
scanner = early
check(scanner.start() is True, "Scanner.start is accepted with the station up on DHCP")
check(scanner.poll() == "scanning", "the accepted scan is running in the station adapter")
scanner.cancel()

# Negative cases for the same adapter: a scan is refused as joining unless
# the link is up with a fresh address. Driver JOIN; an up link whose address
# was kept through a rejoin while DHCP is stopped and not bound (stale); an up
# link with no address (NOIP). The fault controls do not advance the clock, so
# the service does not react between them and the scan calls.
for mode, what in ((1, "driver join"), (2, "stale address, DHCP not bound"), (3, "up with no address")):
    n.link_fault(mode)
    refused = ws.Scanner()
    check(refused.start() is False and refused.reason == "joining",
          "Scanner refuses joining with " + what)

# Restore the link and DHCP, then wait for a bound lease again: the scan is
# accepted once the address is fresh.
n.link_fault(0)
for _ in range(100):
    n.advance(100)
    svc.poll()
    snap = n.published()
    if svc.link == LINK_UP and snap is not None and snap[13] == PHASE_UP and (snap[2] & HAS_ADDRESS):
        break
check(svc.link == LINK_UP, "link is up with a bound lease after the faults")
# The cancelled scan's table drains before a new one is free: refused as
# busy for about 32 s after the cancel, as the scan service documents.
n.advance(35000)
svc.poll()
restored = ws.Scanner()
check(restored.start() is True, "Scanner.start is accepted again once the lease is bound")
restored.cancel()
# This one still runs when the service stops.
n.advance(35000)
svc.poll()
running = ws.Scanner()
check(running.start() is True and running.poll() == "scanning", "a scan runs beside a worker")

# shutdown() refuses while the worker slot is occupied, and changes nothing.
n.instance(1, 31)
n.instance(-1, 0)
try:
    svc.shutdown()
    refused = None
except OSError as e:
    refused = e.errno
check(refused == EBUSY, "Service.shutdown raises EBUSY while the worker slot is occupied")
check(n.running() is True and n.stats()[2] == 0 and svc.link == LINK_UP and not n.wdt()[0],
      "the refused shutdown leaves the service, the link and the watchdog alone")
n.scan_done("net-b")
svc.poll()
check(running.poll() == "done" and [r.ssid for r in running.results()] == [b"net-b"],
      "the scan completes after the refused shutdown")
n.instance(1, 0)
n.instance(-1, 0)
check(running.start() is True and running.poll() == "scanning", "a scan runs when the service stops")

# Clean shutdown through the production service.
svc.shutdown()
check(n.running() is False, "Service.shutdown stopped the service")
stats = n.stats()
check(stats[1] == 1 and stats[2] == 1, "zns_stats: starts 1, shutdowns 1")
check(w.status()["link"] == "off", "Settings status reports off after shutdown")
down = n.published()
check(down is not None and down[13] == PHASE_DOWN, "shutdown published the down link")
check((down[2] & HAS_ADDRESS) == 0 and down[3] == b"\x00\x00\x00\x00", "down snapshot has no address")

rt = n.runtime()
check(rt[0] > 0, "Mbed TLS entropy poll count retained after shutdown")
check(rt[1] == 0, "no live Mbed TLS allocation after shutdown")
check(rt[2] == 0 and rt[5] == 0, "no live TCP or transfer after shutdown")
check(rt[3] == 0, "no lock violation after shutdown")

# Sleep and wake: the shell starts the saved worker before the network, so its
# start() asks for a scan while the service is stopped, and again while it
# starts. Both are refused, the radio stays alone, and a retry completes.
check(running.poll() == "failed" and running.reason == "cancelled", "the stop ended the running scan")
# The scan that the stop ended drains first, as after any cancel. Until then a
# scan is busy anyway, and the refusals below would show nothing.
n.advance(35000)
radio = n.scan_radio()


def refused_while_stopped(when):
    s = ws.Scanner()
    check(s.start() is False and s.reason == "busy", "Scanner refuses as busy " + when)
    s.cancel()
    check(n.scan_radio() == radio, "the refused scan leaves the radio alone " + when)


class Starting:
    """The network module while the service starts: its WLAN() is the first
    thing the start calls."""

    fail = False

    def WLAN(self, itf):
        refused_while_stopped("while the service starts")
        if self.fail:
            raise OSError(5)
        return real_network.WLAN(itf)


import network as real_network  # noqa: E402

refused_while_stopped("after a stop")
sys.modules["network"] = starting = Starting()
starting.fail = True
try:
    zn.start(object())
    check(False, "a failed driver start reaches the caller")
except OSError as e:
    check(e.errno == 5 and n.running() is False, "a failed driver start reaches the caller")
refused_while_stopped("after a start that failed")
starting.fail = False
svc = zn.start(object())
sys.modules["network"] = real_network
awake = ws.Scanner()
check(awake.start() is True and awake.poll() == "scanning", "a retry after the restart is accepted")
n.scan_done("net-a")
svc.poll()
check(awake.poll() == "done" and [r.ssid for r in awake.results()] == [b"net-a"],
      "the retry completes with its network")
awake.cancel()

# A soft reset with a worker running: core 1 is retired without a Stop, so the
# slot keeps its old occupant until the runtime's next init().
n.instance(1, 32)
n.instance(-1, 0)
n.worker_ready(False)
n.vm_end()
radio = n.scan_radio()
refused_while_stopped("after a soft reset")
n.vm_start()
svc = zn.start(object())
check(n.running() is True, "the service starts after the soft reset")
try:
    svc.shutdown()
except OSError:
    pass
check(n.running() is False, "a slot left over from before a soft reset does not refuse shutdown")
n.instance(1, 0)
n.instance(-1, 0)
n.worker_ready(True)

zn.detach_volume()
check(zp.attached() is False, "detach_volume released the profile volume")
n.vm_end()
stats = n.stats()
check(stats[1] == 1 and stats[2] == 1, "vm end does not start or shut down twice")

finish()
