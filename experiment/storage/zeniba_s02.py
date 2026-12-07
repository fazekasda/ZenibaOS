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
# settings commit uses, and presents frames between steps. Core 1 runs an
# allocation loop with collections. The P07 network service downloads a
# paced fixture response at the same time and checks its SHA-256 against the
# fixture's manifest. Every line starts with "S02 "; the last is RESULT.
#
# Each save runs in a measured window: the network is drained and a frame is
# started first, and the window closes when the save returns and the network
# is drained again. One WINDOW line per save records what happened inside
# it: flash units the service ran, core 1 loop iterations and collections,
# frames that finished, and network bytes that arrived. Inside a flash unit
# both cores are held by design, so this is progress between the units of
# the save, not during a unit.
#
# RESULT PASS needs all of: every save read back, the last one intact, no
# verify error from the service, core 1 progress inside every window, a
# collection inside at least one window, a frame finished inside at least
# one window, a download whose size and SHA-256 match the fixture's
# manifest, and at least one window with flash units, core 1 progress, a
# finished frame and newly arrived network bytes all at once. Without
# /zeniba-net.json (the P08 provisioning) the result is INCOMPLETE, never
# PASS.
#
# It writes only /zeniba-s02-settings.json and its .tmp, and removes both at
# the end. tests: experiment/storage/test/bench.py runs main() on the host
# with stand-ins for the board, the flash service, core 1 and the network.
import gc
import hashlib
import json
import os
import time

SETTINGS = "/zeniba-s02-settings.json"
TMP = SETTINGS + ".tmp"
CONFIG = "/zeniba-net.json"
SEED = "s02"


def log(text):
    print("S02 " + text)


class Alloc:
    """Core 1: allocate, drop, collect. Records the longest gap between two
    loop iterations, which includes every flash unit that parked core 1."""

    def __init__(self, gc_every=200):
        self.gc_every = gc_every
        self.stop = False
        self.started = False
        self.done = False
        self.loops = 0
        self.collections = 0
        self.gap_max_us = 0

    def run(self):
        keep = []
        last = time.ticks_us()
        self.started = True
        try:
            while not self.stop:
                keep.append(bytearray(512))
                if len(keep) > 64:
                    keep = []
                self.loops += 1
                if self.gc_every and self.loops % self.gc_every == 0:
                    gc.collect()
                    self.collections += 1
                now = time.ticks_us()
                gap = time.ticks_diff(now, last)
                last = now
                if gap > self.gap_max_us:
                    self.gap_max_us = gap
        finally:
            self.done = True


class P07Net:
    """The P07 network service with the P08 provisioning."""

    def __init__(self, config, ca):
        import _zeniba as z
        import _zeniba_net
        import zeniba_net as zn
        from zeniba_net_device import Port

        self.zn = zn
        _zeniba_net.init()
        z.init()
        self.svc = zn.Service(Port(), z)
        self.svc.configure({"ssid": config["ssid"], "key": config.get("key", "")}, ca)
        self.svc.join()
        self.base = "https://%s:%d" % (config["host"], config.get("ports", {}).get("good", 8443))

    def poll(self):
        self.svc.poll()

    def link_up(self):
        return self.svc.link == self.zn.LINK_UP

    def link_failed(self):
        return self.svc.link == self.zn.LINK_FAILED

    def open(self, path):
        return self.svc.open(self.base + path, owner=self.zn.SYSTEM)

    def ok(self, result):
        return result is not None and result[0] == self.zn.OK


class Download:
    """One manifest request, then the paced response it describes, read
    while the saves run and hashed as it arrives."""

    IDLE, MANIFEST, BODY, DONE = range(4)

    def __init__(self, net, size, interval_ms):
        self.net = net
        self.size = size
        self.interval_ms = interval_ms
        self.state = self.IDLE
        self.t = None
        self.body = bytearray()
        self.buf = bytearray(1024)
        self.expected = None
        self.bytes = 0
        self.hash = hashlib.sha256()
        self.digest = None
        self.ok = False
        self.error = None
        self.first_us = None   # when the first body bytes were read
        self.end_us = None     # when the body ended

    def active(self):
        return self.state == self.BODY and self.bytes > 0

    def drain(self):
        """Polls the service once and reads everything the paced response
        has delivered so far. Returns the bytes read now."""
        before = self.bytes
        self.step()
        return self.bytes - before

    def _finish(self, error):
        self.state = self.DONE
        self.error = error
        if self.t is not None:
            self.t.close()
            self.t = None

    def step(self):
        if self.state == self.DONE:
            return
        self.net.poll()
        if self.state == self.IDLE:
            if self.net.link_failed():
                self._finish("link failed")
            elif self.net.link_up():
                self.t = self.net.open("/manifest?size=%d&seed=%s" % (self.size, SEED))
                self.state = self.MANIFEST
            return
        while True:
            n = self.t.readinto(self.buf)
            if not n:
                break
            if self.state == self.MANIFEST:
                self.body.extend(self.buf[:n])
            else:
                if self.first_us is None:
                    self.first_us = time.ticks_us()
                self.bytes += n
                self.hash.update(bytes(self.buf[:n]))
        if not self.t.ended:
            return
        result = self.t.result()
        self.t.close()
        self.t = None
        if not self.net.ok(result):
            self._finish("transfer failed: %r" % (result,))
        elif self.state == self.MANIFEST:
            try:
                self.expected = json.loads(bytes(self.body).decode())["sha256"]
            except (ValueError, KeyError) as e:
                self._finish("manifest unreadable: %r" % (e,))
                return
            self.t = self.net.open("/paced/%s-%d?size=%d&seed=%s&interval_ms=%d" % (
                SEED, time.ticks_ms() & 0xFFFF, self.size, SEED, self.interval_ms))
            self.state = self.BODY
            log("DOWNLOAD started size=%d sha256=%s" % (self.size, self.expected))
        else:
            self.end_us = time.ticks_us()
            self.digest = "".join("%02x" % b for b in self.hash.digest())
            self.ok = self.bytes == self.size and self.digest == self.expected
            self._finish(None if self.ok else "size or digest mismatch")
            log("DOWNLOAD ended bytes=%d sha256=%s match=%s" % (self.bytes, self.digest, self.ok))


def load_net():
    try:
        with open(CONFIG) as f:
            config = json.load(f)
        with open(config.get("ca", "/zeniba-ca.der"), "rb") as f:
            ca = f.read()
    except (OSError, ValueError) as e:
        log("DOWNLOAD not configured: %s unreadable (%r)" % (CONFIG, e))
        return None, None
    return P07Net(config, ca), config.get("s02", {})


def settings_text(n):
    return json.dumps({"foreground": "apps/clock", "worker": "apps/w%d" % n, "seq": n,
                       "pad": "x" * (200 + (n * 2731) % 9000)})


def main(saves=50, board=None, flash=None, net=None, net_config=None, thread=None, pump_ms=20000, gc_every=200):
    if board is None:
        import _zeniba_board as board
    if flash is None:
        import _zeniba_flash as flash
    if thread is None:
        import _thread as thread
    if net is None:
        net, net_config = load_net()
    net_config = net_config or {}

    st_rtc, st_display = board.init()
    log("BEGIN saves=%d display=%d partitions=%r" % (saves, st_display, flash.partitions()))
    flash.reset_stats()

    def frame(n):
        board.fill(0, 0, board.WIDTH, board.HEIGHT, board.rgb(0, 0, (n * 8) & 0xFF))
        board.text(4, 40, "S02 SAVE %d" % n, 2, board.rgb(255, 255, 255))
        board.present()

    alloc = Alloc(gc_every)
    thread.start_new_thread(alloc.run, ())
    dl = None
    if net is not None:
        dl = Download(net, net_config.get("size", 262144), net_config.get("interval_ms", 20))
        # Start the body before the first save, so the saves overlap it.
        end = time.ticks_add(time.ticks_ms(), pump_ms)
        while dl.state not in (Download.BODY, Download.DONE) and time.ticks_diff(end, time.ticks_ms()) > 0:
            dl.step()
    worst_ms = 0
    failures = 0
    text = ""
    # One record per save: what happened between t0, taken after the network
    # was drained and a frame started, and t1, taken when the save returned
    # and the network was drained again. Progress inside the window is load
    # that overlapped the save. During each flash unit inside it, both cores
    # are held on purpose, so progress shows up between units.
    windows = []
    try:
        for n in range(saves):
            text = settings_text(n)
            if dl is not None:
                dl.drain()
            frame(n)
            f0 = board.stats()["frames"]
            l0, c0 = alloc.loops, alloc.collections
            u0 = flash.stats()["critical_sections"]
            t0 = time.ticks_us()
            ok = True
            try:
                with open(TMP, "w") as f:
                    f.write(text)
                os.rename(TMP, SETTINGS)
            except OSError as e:
                ok = False
                failures += 1
                log("SAVE %d failed %r stats=%r" % (n, e, flash.stats()))
            t1 = time.ticks_us()
            units = flash.stats()["critical_sections"] - u0
            loops, gcs = alloc.loops - l0, alloc.collections - c0
            frames_done = board.stats()["frames"] - f0
            net_bytes = dl.drain() if dl is not None and dl.state == Download.BODY else 0
            took = time.ticks_diff(t1, t0)
            worst_ms = max(worst_ms, took // 1000)
            if ok:
                with open(SETTINGS) as f:
                    if f.read() != text:
                        failures += 1
                        ok = False
                        log("SAVE %d read back differs" % n)
            windows.append((n, took, units, loops, gcs, frames_done, net_bytes, t0, t1))
            log("WINDOW save=%d us=%d flash_units=%d core1_loops=%d core1_gc=%d frames_done=%d net_bytes=%d"
                % (n, took, units, loops, gcs, frames_done, net_bytes))
            for _ in range(20):
                if dl is not None:
                    dl.step()
                if board.ready():
                    frame(n)
        if dl is not None:
            end = time.ticks_add(time.ticks_ms(), pump_ms)
            while dl.state != Download.DONE and time.ticks_diff(end, time.ticks_ms()) > 0:
                dl.step()
            if dl.state != Download.DONE:
                dl._finish("timed out")
    finally:
        alloc.stop = True
        end = time.ticks_add(time.ticks_ms(), 2000)
        while not alloc.done and alloc.started and time.ticks_diff(end, time.ticks_ms()) > 0:
            time.sleep_ms(1)
    with open(SETTINGS) as f:
        last_ok = f.read() == text
    s = flash.stats()
    b = board.stats()
    # A window shows overlapping load when, inside it, the flash service ran
    # units, core 1 progressed, a frame finished and network bytes arrived.
    # The network part needs the paced transfer in flight across the whole
    # window (first bytes before it, end after it) and the window at least
    # one pacing interval long, so the fixture sent during it; then the
    # bytes drained right after it arrived inside it.
    interval_us = net_config.get("interval_ms", 20) * 1000

    def in_flight(w):
        return (dl is not None and dl.first_us is not None and time.ticks_diff(w[7], dl.first_us) > 0
                and (dl.end_us is None or time.ticks_diff(dl.end_us, w[8]) > 0) and w[1] >= interval_us)

    full = [w for w in windows if w[2] > 0 and w[3] > 0 and w[5] > 0 and w[6] > 0 and in_flight(w)]
    core1_idle = [w[0] for w in windows if w[3] == 0]
    gc_windows = [w[0] for w in windows if w[4] > 0]
    log("FLASH %s" % " ".join("%s=%d" % (k, s[k]) for k in sorted(s)))
    log("LOAD core1_loops=%d core1_collections=%d core1_gap_max_us=%d frame_us_max=%d download_bytes=%d "
        "windows=%d full_overlap=%d core1_idle_windows=%d gc_windows=%d"
        % (alloc.loops, alloc.collections, alloc.gap_max_us, b["frame_us_max"], dl.bytes if dl else 0,
           len(windows), len(full), len(core1_idle), len(gc_windows)))
    for p in (TMP, SETTINGS):
        try:
            os.remove(p)
        except OSError:
            pass
    problems = []
    if failures:
        problems.append("%d failed saves" % failures)
    if not last_ok:
        problems.append("last save lost")
    if s["err_EVERIFY"]:
        problems.append("verify errors")
    if not alloc.started or core1_idle:
        problems.append("core 1 made no progress during saves %r" % (core1_idle[:5],))
    if not gc_windows:
        problems.append("no collection ran during a save")
    if not [w for w in windows if w[5] > 0]:
        problems.append("no frame finished during a save")
    if dl is not None and not dl.ok:
        problems.append("download: %s" % dl.error)
    if dl is not None and not full:
        problems.append("no save window had flash units, core 1 progress, a finished frame and network bytes at once")
    verdict = "FAIL" if problems else ("INCOMPLETE" if dl is None else "PASS")
    if dl is None and not problems:
        problems.append("no download configured")
    log("RESULT %s saves=%d failures=%d worst_save_ms=%d stall_max_us=%d%s" % (
        verdict, saves, failures, worst_ms, s["stall_max_us"],
        (" problems: " + "; ".join(problems)) if problems else ""))
    return verdict
