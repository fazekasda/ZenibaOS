# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P07 experiment: the network service on Tufty 2350 against the P06
# paced HTTPS fixture. Runs on core 0 as system code. It starts the P04
# worker dispatcher on core 1, joins the provisioned network, and runs the
# cases in zeniba_net_cases.py with a real worker instance. Prints one
# "P07 ..." line per check and ends with RESULT. docs/network-service.md has
# the bench procedure.
#
# Test provisioning is private and never part of the image. The experiment
# reads it from the badge's filesystem:
#
#   /zeniba-net.json  {"ssid": ..., "key": ..., "host": ...,
#                      "ports": {"good": 8443, "wrong-host": 8444,
#                                "untrusted": 8445},
#                      "ca": "/zeniba-ca.der"}
#
# Nothing from it is printed except the fixture host name and ports.
import binascii
import gc
import json
import os
import time

import _thread
import _zeniba as z
import _zeniba_net
import machine

import zeniba_net as zn
import zeniba_net_cases as cases
from zeniba_net_device import Port

CONFIG = "/zeniba-net.json"
WORKER_STACK = 16 * 1024

T0 = time.ticks_ms()


def log(text):
    print("P07 %7d ms %s" % (time.ticks_diff(time.ticks_ms(), T0), text))


class DeviceRig:
    tls_reads_clock = True

    def __init__(self, config, ca):
        self.sv = z
        self.port = Port()
        self.svc = zn.Service(self.port, z)
        self.svc.configure({"ssid": config["ssid"], "key": config.get("key", "")}, ca)
        host = config["host"]
        ports = config.get("ports", {})
        self.endpoint = {
            "good": (host, ports.get("good", 8443)),
            "wrong-host": (host, ports.get("wrong-host", 8444)),
            "untrusted": (host, ports.get("untrusted", 8445)),
        }
        self.run_id = "d" + binascii.hexlify(os.urandom(4)).decode()
        self.results = []
        self.ticks_ms = time.ticks_ms
        self.ticks_add = time.ticks_add
        self.ticks_diff = time.ticks_diff
        self._saved = None

    def log(self, text):
        log(text)

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok)))
        log("CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def set_clock_unset(self):
        """Sets the always-on timer to the stock reset value, 2021-01-01, and
        remembers where it was. The PCF85063A is not touched."""
        rtc = machine.RTC()
        self._saved = (time.time(), time.ticks_ms())
        rtc.datetime((2021, 1, 1, 4, 0, 0, 0, 0))
        log("CLOCK unset year=%d" % time.gmtime()[0])

    def restore_clock(self):
        if self._saved is None:
            return
        then, ticks = self._saved
        now = then + (time.ticks_diff(time.ticks_ms(), ticks) + 500) // 1000
        y, mo, d, h, mi, s, wd, _yd = time.gmtime(now)
        machine.RTC().datetime((y, mo, d, wd, h, mi, s, 0))
        self._saved = None
        log("CLOCK restored year=%d" % time.gmtime()[0])

    def drop_link(self):
        log("LINK leave")
        self.svc.leave()

    def rejoin(self):
        log("LINK join")
        self.svc.join()


def load_config():
    try:
        with open(CONFIG) as f:
            config = json.load(f)
        with open(config.get("ca", "/zeniba-ca.der"), "rb") as f:
            ca = f.read()
    except (OSError, ValueError) as e:
        log("CONFIG missing or unreadable: %s %r" % (CONFIG, e))
        return None, None
    for key in ("ssid", "host"):
        if key not in config:
            log("CONFIG lacks %s" % key)
            return None, None
    return config, ca


def start_worker_loop():
    _thread.stack_size(WORKER_STACK)
    _thread.start_new_thread(z.worker_loop, ())
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.worker_ready() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    return z.worker_ready()


def report(rig):
    st = rig.svc.stats
    log("STAT ended %s" % " ".join("%s=%d" % (zn.NAMES[i], n) for i, n in enumerate(st["ended"]) if n))
    for key in ("opened", "events_posted", "events_full", "events_stale", "readable_posts", "end_posts",
                "sockets_peak", "buffer_peak", "link_lost", "joins", "poll_max_us", "refused", "double_end"):
        log("STAT %s=%d" % (key, st[key]))
    log("STAT join_ms=%d" % rig.svc.join_ms)
    log("STAT dns started=%d resolved=%d failed=%d cancelled=%d late=%d busy=%d in_use=%d" % _zeniba_net.dns_stats())
    zs = z.stats()
    for key in ("max_callback_us", "acks_rejected", "lock_violations", "notices_dropped", "gc_max_us",
                "gc_stopped_max_us", "heap_total", "heap_peak_used", "stack_peak"):
        log("STAT %s=%r" % (key, zs.get(key)))
    gc.collect()
    log("STAT mem_free=%d mem_alloc=%d" % (gc.mem_free(), gc.mem_alloc()))


def main():
    import sys

    log("ZenibaOS P07 network service experiment, %s" % sys.implementation._machine)
    config, ca = load_config()
    if config is None:
        log("RESULT SKIP no provisioning, see docs/network-service.md")
        return
    _zeniba_net.init()
    z.init()
    cases.register(z)
    rig = DeviceRig(config, ca)
    log("RUN id=%s fixture=%s ports=%r" % (rig.run_id, config["host"], [rig.endpoint[v][1] for v in ("good", "wrong-host", "untrusted")]))
    if not start_worker_loop():
        log("RESULT FAIL worker loop did not start")
        return
    rig.svc.join()
    try:
        cases.Cases(rig).run()
        dns = _zeniba_net.dns_stats()
        rig.check("dns-released", dns[6] == 0, "in_use=%d late=%d" % (dns[6], dns[4]))
        zs = z.stats()
        rig.check("adapter-clean", zs["acks_rejected"][0] == 0 and zs["lock_violations"] == (0, 0),
                  "acks_rejected=%r lock_violations=%r" % (zs["acks_rejected"], zs["lock_violations"]))
    finally:
        rig.restore_clock()
        # Leaves the association. The worker loop stays idle on core 1, and
        # a soft reset retires it as in P04.
        rig.svc.shutdown()
    report(rig)
    failed = [name for name, ok in rig.results if not ok]
    log("RESULT %s %d/%d checks passed%s" % (
        "PASS" if not failed else "FAIL",
        len(rig.results) - len(failed),
        len(rig.results),
        "" if not failed else " failed: " + " ".join(failed),
    ))
