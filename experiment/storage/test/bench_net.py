# SPDX-License-Identifier: Apache-2.0
#
# Runs the S02 bench (zeniba_s02.main) over the real P07 network service:
# zeniba_net.Service with the badge's port (zeniba_net_device.Port), real
# sockets and mbedTLS, against the P06 fixture on loopback. Only the radio
# and DNS are stand-ins, as in the P07 unix-port test. The saves go to the
# private littlefs over the fake flash, with a thread for core 1.
#
#   micropython bench_net.py <storage dir> <fakes dir> <service dir> <host> <port> <ca.der> <scenario json>
#
# test_bench_net.py starts the fixture, runs this and correlates the output
# with the fixture's log.
import json
import sys
import time

import _thread
import vfs

src, fakes, service, HOST, PORT, CA, scenario = sys.argv[1:8]
PORT = int(PORT)
scenario = json.loads(scenario)
sys.path.insert(0, fakes)
sys.path.insert(0, src)
sys.path.insert(0, service)


class _Module:
    pass


class _WLAN:
    PM_NONE = 0

    def __init__(self, interface):
        self.state = 0

    def active(self, on):
        pass

    def config(self, **kw):
        pass

    def connect(self, ssid, key):
        self.state = 3

    def disconnect(self):
        self.state = 0

    def status(self):
        return self.state


network = _Module()
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network
sys.modules["_zeniba_net"] = _Module()

import rp2  # noqa: E402
import zeniba_net as zn  # noqa: E402
import zeniba_net_device as dev  # noqa: E402
import zeniba_s02  # noqa: E402
import zeniba_storage as zs  # noqa: E402
from s02_board import Board, Flash  # noqa: E402


class Port(dev.Port):
    """The badge port with the fixture name resolved to loopback."""

    def __init__(self):
        super().__init__()
        self.dns = {}
        self.next_dns = 1

    def dns_start(self, host):
        token = self.next_dns
        self.next_dns += 1
        self.dns[token] = host
        return token

    def dns_poll(self, token):
        host = self.dns.pop(token)
        return (1, "127.0.0.1") if host == HOST else (-100, None)

    def dns_cancel(self, token):
        self.dns.pop(token, None)


class Sup:
    """System code only: the bench's transfers belong to zn.SYSTEM."""

    def current(self):
        return None

    def occupant(self, slot):
        return 0


with open(CA, "rb") as f:
    ca = f.read()
svc = zn.Service(Port(), Sup())
svc.configure({"ssid": "unix"}, ca)
svc.join()
net = zeniba_s02.P07Net(svc, zn, "https://%s:%d" % (HOST, PORT))

rp2.OP_US = scenario.get("op_us", 2000)
rp2.reset()
# The fake flash waits for this core 1 stand-in to iterate (fake/rp2.py).
rp2.core1 = zeniba_s02.Alloc(50)
vfs.umount("/")
zs.mount_boot(root="/", log=lambda s: None)
try:
    verdict = zeniba_s02.main(
        saves=scenario["saves"], board=Board(), flash=Flash(), net=net, thread=_thread, alloc=rp2.core1,
        net_config=scenario["net"], pump_ms=scenario.get("pump_ms", 20000),
        long_saves=scenario.get("long_saves", 0), long_bytes=scenario.get("long_bytes", 16384))
finally:
    vfs.umount("/")
    vfs.mount(vfs.VfsPosix(), "/")
print("BENCH_NET verdict=%s service_stats=%s" % (verdict, json.dumps(
    {k: v for k, v in svc.stats.items() if k in ("opened", "buffer_peak", "poll_max_us", "double_end")})))
