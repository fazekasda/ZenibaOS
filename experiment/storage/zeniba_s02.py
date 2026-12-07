# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S02 storage bench, frozen into the S02 image. It has not run on a
# badge yet: run it only on a backed-up retail Tufty 2350 and with the
# maintainer's approval (docs/storage.md, "Bench procedure").
#
#   import zeniba_s02; zeniba_s02.main()
#
# A live settings save under load: core 0 replaces a settings file on the
# private littlefs ("/") again and again, the same write-then-rename a
# settings commit uses, and presents a frame between steps. Core 1 runs an
# allocation loop with collections. With /zeniba-net.json present (the P08
# provisioning) the P07 network service downloads a paced fixture response
# at the same time. Every line starts with "S02 "; the last is RESULT.
#
# It writes only /zeniba-s02-settings.json and its .tmp, and removes both at
# the end.
import gc
import json
import os
import time

import _thread
import _zeniba_board as board
import _zeniba_flash as flash

SETTINGS = "/zeniba-s02-settings.json"
TMP = SETTINGS + ".tmp"
CONFIG = "/zeniba-net.json"


def log(text):
    print("S02 " + text)


class Alloc:
    """Core 1: allocate, drop, collect. Records the longest gap between two
    loop iterations, which includes every flash unit that parked core 1."""

    def __init__(self):
        self.stop = False
        self.done = False
        self.loops = 0
        self.collections = 0
        self.gap_max_us = 0

    def run(self):
        keep = []
        last = time.ticks_us()
        try:
            while not self.stop:
                keep.append(bytearray(512))
                if len(keep) > 64:
                    keep = []
                self.loops += 1
                if self.loops % 200 == 0:
                    gc.collect()
                    self.collections += 1
                now = time.ticks_us()
                gap = time.ticks_diff(now, last)
                last = now
                if gap > self.gap_max_us:
                    self.gap_max_us = gap
        finally:
            self.done = True


class Download:
    """An optional paced HTTPS download through the P07 network service."""

    def __init__(self):
        self.svc = None
        self.t = None
        self.bytes = 0
        self.result = None
        try:
            with open(CONFIG) as f:
                config = json.load(f)
            with open(config.get("ca", "/zeniba-ca.der"), "rb") as f:
                ca = f.read()
        except (OSError, ValueError) as e:
            log("DOWNLOAD skipped: %s unreadable (%r)" % (CONFIG, e))
            return
        import _zeniba as z
        import _zeniba_net
        import zeniba_net as zn
        from zeniba_net_device import Port

        self.zn = zn
        _zeniba_net.init()
        z.init()
        self.svc = zn.Service(Port(), z)
        self.svc.configure({"ssid": config["ssid"], "key": config.get("key", "")}, ca)
        self.url = "https://%s:%d/paced/s02-%d?size=%d&interval_ms=%d" % (
            config["host"], config.get("ports", {}).get("good", 8443), time.ticks_ms() & 0xFFFF,
            config.get("s02", {}).get("size", 262144), config.get("s02", {}).get("interval_ms", 20))
        self.buf = bytearray(1024)

    def step(self):
        if self.svc is None or self.result is not None:
            return
        self.svc.poll()
        if self.t is None:
            if self.svc.link == self.zn.LINK_UP:
                self.t = self.svc.open(self.url, owner=self.zn.SYSTEM)
                log("DOWNLOAD started %s" % self.url)
            return
        while True:
            n = self.t.readinto(self.buf)
            if not n:
                break
            self.bytes += n
        if self.t.ended:
            self.result = self.t.result()
            self.t.close()
            log("DOWNLOAD ended bytes=%d result=%r" % (self.bytes, self.result))


def frame(n):
    board.fill(0, 0, board.WIDTH, board.HEIGHT, board.rgb(0, 0, (n * 8) & 0xFF))
    board.text(4, 40, "S02 SAVE %d" % n, 2, board.rgb(255, 255, 255))
    board.present()


def settings_text(n):
    return json.dumps({"foreground": "apps/clock", "worker": "apps/w%d" % n, "seq": n,
                       "pad": "x" * (200 + (n * 2731) % 9000)})


def main(saves=50):
    st_rtc, st_display = board.init()
    log("BEGIN saves=%d display=%d partitions=%r" % (saves, st_display, flash.partitions()))
    flash.reset_stats()
    alloc = Alloc()
    _thread.start_new_thread(alloc.run, ())
    dl = Download()
    worst_ms = 0
    failures = 0
    text = ""
    try:
        for n in range(saves):
            text = settings_text(n)
            t0 = time.ticks_us()
            try:
                with open(TMP, "w") as f:
                    f.write(text)
                os.rename(TMP, SETTINGS)
            except OSError as e:
                failures += 1
                log("SAVE %d failed %r stats=%r" % (n, e, flash.stats()))
                continue
            took = time.ticks_diff(time.ticks_us(), t0) // 1000
            worst_ms = max(worst_ms, took)
            with open(SETTINGS) as f:
                if f.read() != text:
                    failures += 1
                    log("SAVE %d read back differs" % n)
            frame(n)
            for _ in range(20):
                dl.step()
                if board.ready():
                    frame(n)
        while dl.svc is not None and dl.result is None and dl.t is not None:
            dl.step()
    finally:
        alloc.stop = True
        while not alloc.done:
            time.sleep_ms(1)
    with open(SETTINGS) as f:
        last_ok = f.read() == text
    s = flash.stats()
    b = board.stats()
    log("FLASH %s" % " ".join("%s=%d" % (k, s[k]) for k in sorted(s)))
    log("LOAD core1_loops=%d core1_collections=%d core1_gap_max_us=%d frames=%d frame_us_max=%d download_bytes=%d"
        % (alloc.loops, alloc.collections, alloc.gap_max_us, b["frames"], b["frame_us_max"], dl.bytes))
    for p in (TMP, SETTINGS):
        try:
            os.remove(p)
        except OSError:
            pass
    ok = failures == 0 and last_ok and s["err_EVERIFY"] == 0
    log("RESULT %s saves=%d failures=%d worst_save_ms=%d stall_max_us=%d" % (
        "PASS" if ok else "FAIL", saves, failures, worst_ms, s["stall_max_us"]))
