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
# What the badge measures, on its own clock (an unwrapped ticks_us):
#   WINDOW  per save: the flash units the service ran, core 1 loop
#           iterations and collections, and frames that finished, each the
#           difference of a counter sampled before and after the save. t0 is
#           read before the first of those samples and t1 after the last, so
#           every counted event happened inside [t0, t1]; save_t0 and save_t1
#           bracket the save call itself, inside that window. The rest of the
#           window, a few counter reads, is logged as sample_us: an event
#           counted for a window may have happened there rather than during
#           the save. Inside a flash unit both cores are held by design, so
#           this is progress between the units of the save.
#   NET     the body request: when open() was called, the request ID, bytes,
#           the SHA-256 of what was read and whether it matches the manifest.
#   READS   when body bytes were read from the service, with the running
#           byte count. A read shows the bytes were on the badge by then; it
#           says nothing about when they arrived.
#
# The badge cannot see when network bytes arrived, so it does not claim
# that the transfer overlapped a save. experiment/storage/correlate_s02.py
# decides that from these lines and the fixture's event log (serve
# --log-chunks): it bounds the offset between the two clocks from causally
# ordered pairs (the request was sent after open(), a chunk was read after
# the fixture started writing it) and checks whether the fixture provably
# wrote a chunk inside a save window while the digest-verified transfer ran.
#
# A counter sampled before t0 or after t1 would count events from outside
# the window: a frame that finished, or a core 1 iteration, just before the
# save started or just after it returned. test/bench.py drives main() on a
# logical clock with events between every two reads and checks that each
# window counts only events inside it, and all events inside the save.
#
# RESULT here covers the local checks: every save read back, the last one
# intact, no verify error from the service, the service's DMA ownership
# guard in place, core 1 progress inside every
# window, a collection inside at least one window, a frame finished inside
# at least one window, one window with flash units, core 1 progress and a
# finished frame at once, and a download whose size and SHA-256 match the
# manifest. FAIL if any fails. INCOMPLETE without /zeniba-net.json (the P08
# provisioning). Otherwise INCONCLUSIVE: the local checks passed and the
# network overlap is for correlate_s02.py to decide. Never PASS.
#
# The last saves are long ones (long_saves of long_bytes each), so some
# windows outlast the clock-offset uncertainty, which on the badge is about
# one TLS handshake: open() is the latest badge time known to precede the
# request.
#
# It writes only /zeniba-s02-settings.json and its .tmp, and removes both at
# the end. tests: experiment/storage/test/bench.py runs main() on the host
# with stand-ins; test/test_bench_net.py runs it over the real P07 service
# and the P06 fixture on loopback and correlates the logs.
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


class Clock:
    """Microseconds since the bench started, unwrapped from ticks_us. Called
    at least every few seconds, far inside the ticks period."""

    def __init__(self):
        self.last = time.ticks_us()
        self.us = 0

    def now(self):
        t = time.ticks_us()
        self.us += time.ticks_diff(t, self.last)
        self.last = t
        return self.us


class P07Net:
    """The P07 network service: zeniba_net.Service, its device port and the
    P08 provisioning. The host test passes a service it built itself."""

    def __init__(self, svc, zn, base):
        self.svc = svc
        self.zn = zn
        self.base = base

    @classmethod
    def device(cls, config, ca):
        import _zeniba as z
        import _zeniba_net
        import zeniba_net as zn
        from zeniba_net_device import Port

        _zeniba_net.init()
        z.init()
        svc = zn.Service(Port(), z)
        svc.configure({"ssid": config["ssid"], "key": config.get("key", "")}, ca)
        svc.join()
        return cls(svc, zn, "https://%s:%d" % (config["host"], config.get("ports", {}).get("good", 8443)))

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
    and hashed as it is read. Records when body bytes were read (READS)."""

    IDLE, MANIFEST, BODY, DONE = range(4)
    MAX_READS = 4096

    def __init__(self, net, clock, size, interval_ms, first_pause_ms=0, chunk=1024):
        self.net = net
        self.clock = clock
        self.size = size
        self.interval_ms = interval_ms
        self.first_pause_ms = first_pause_ms
        self.chunk = chunk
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
        self.request_id = None
        self.open_us = None    # just before open() of the body request
        self.reads = []        # (badge us after the read, body bytes read so far)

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
                self.bytes += n
                self.hash.update(bytes(self.buf[:n]))
                if len(self.reads) < self.MAX_READS:
                    self.reads.append((self.clock.now(), self.bytes))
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
            self.request_id = "%s-%d" % (SEED, time.ticks_ms() & 0xFFFFFF)
            self.open_us = self.clock.now()
            self.t = self.net.open("/paced/%s?size=%d&seed=%s&interval_ms=%d&first_pause_ms=%d&chunk=%d" % (
                self.request_id, self.size, SEED, self.interval_ms, self.first_pause_ms, self.chunk))
            self.state = self.BODY
            log("DOWNLOAD started request_id=%s size=%d sha256=%s" % (self.request_id, self.size, self.expected))
        else:
            self.digest = "".join("%02x" % b for b in self.hash.digest())
            self.ok = self.bytes == self.size and self.digest == self.expected
            self._finish(None if self.ok else "size or digest mismatch")
            log("DOWNLOAD ended bytes=%d sha256=%s match=%s" % (self.bytes, self.digest, self.ok))

    def report(self):
        log("NET request_id=%s open_us=%s bytes=%d size=%d sha256=%s expected=%s match=%d interval_ms=%d "
            "first_pause_ms=%d chunk=%d reads=%d error=%s"
            % (self.request_id, self.open_us, self.bytes, self.size, self.digest, self.expected, self.ok,
               self.interval_ms, self.first_pause_ms, self.chunk, len(self.reads),
               (self.error or "none").replace(" ", "_")))
        for i in range(0, len(self.reads), 32):
            log("READS " + " ".join("%d:%d" % r for r in self.reads[i:i + 32]))


def load_net():
    try:
        with open(CONFIG) as f:
            config = json.load(f)
        with open(config.get("ca", "/zeniba-ca.der"), "rb") as f:
            ca = f.read()
    except (OSError, ValueError) as e:
        log("DOWNLOAD not configured: %s unreadable (%r)" % (CONFIG, e))
        return None, None
    return P07Net.device(config, ca), config.get("s02", {})


def settings_text(n, pad=None):
    if pad is None:
        pad = 200 + (n * 2731) % 9000
    return json.dumps({"foreground": "apps/clock", "worker": "apps/w%d" % n, "seq": n, "pad": "x" * pad})


def main(saves=50, board=None, flash=None, net=None, net_config=None, thread=None, pump_ms=20000, gc_every=200,
         long_saves=3, long_bytes=131072, clock=None, alloc=None, core1_start_ms=500):
    if board is None:
        import _zeniba_board as board
    if flash is None:
        import _zeniba_flash as flash
    if thread is None:
        import _thread as thread
    if net is None:
        net, net_config = load_net()
    net_config = net_config or {}
    if clock is None:
        clock = Clock()

    st_rtc, st_display = board.init()
    log("BEGIN saves=%d long_saves=%d long_bytes=%d display=%d partitions=%r"
        % (saves, long_saves, long_bytes, st_display, flash.partitions()))
    flash.reset_stats()

    def frame(n):
        board.fill(0, 0, board.WIDTH, board.HEIGHT, board.rgb(0, 0, (n * 8) & 0xFF))
        board.text(4, 40, "S02 SAVE %d" % n, 2, board.rgb(255, 255, 255))
        board.present()

    if alloc is None:
        alloc = Alloc(gc_every)
    thread.start_new_thread(alloc.run, ())
    # A save window opened before core 1 runs measures nothing. On the badge
    # core 1 starts within microseconds; a host thread may wait for a busy
    # scheduler. A core 1 that never starts still fails below.
    end = time.ticks_add(time.ticks_ms(), core1_start_ms)
    while not alloc.loops and not alloc.done and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    dl = None
    if net is not None:
        dl = Download(net, clock, net_config.get("size", 1048576), net_config.get("interval_ms", 20),
                      net_config.get("first_pause_ms", 0), net_config.get("chunk", 1024))
        # Start the body before the first save.
        end = time.ticks_add(time.ticks_ms(), pump_ms)
        while dl.state not in (Download.BODY, Download.DONE) and time.ticks_diff(end, time.ticks_ms()) > 0:
            dl.step()
    worst_ms = 0
    failures = 0
    text = ""
    windows = []
    try:
        for n in range(saves + long_saves):
            text = settings_text(n, long_bytes if n >= saves else None)
            if dl is not None:
                dl.step()
            frame(n)
            # The window [t0, t1] encloses every counter sample, so the
            # counted events all happened inside it.
            t0 = clock.now()
            f0 = board.stats()["frames"]
            l0, c0 = alloc.loops, alloc.collections
            u0 = flash.stats()["critical_sections"]
            ts = clock.now()
            ok = True
            error = None
            try:
                with open(TMP, "w") as f:
                    f.write(text)
                os.rename(TMP, SETTINGS)
            except OSError as e:
                ok = False
                error = e
            te = clock.now()
            u1 = flash.stats()["critical_sections"]
            l1, c1 = alloc.loops, alloc.collections
            f1 = board.stats()["frames"]
            t1 = clock.now()
            units, loops, gcs, frames_done = u1 - u0, l1 - l0, c1 - c0, f1 - f0
            if error is not None:
                failures += 1
                log("SAVE %d failed %r stats=%r" % (n, error, flash.stats()))
            took = te - ts
            worst_ms = max(worst_ms, took // 1000)
            if ok:
                with open(SETTINGS) as f:
                    if f.read() != text:
                        failures += 1
                        ok = False
                        log("SAVE %d read back differs" % n)
            windows.append((n, took, units, loops, gcs, frames_done))
            log("WINDOW save=%d t0_us=%d t1_us=%d save_t0_us=%d save_t1_us=%d us=%d sample_us=%d bytes=%d "
                "flash_units=%d core1_loops=%d core1_gc=%d frames_done=%d ok=%d"
                % (n, t0, t1, ts, te, took, (t1 - t0) - took, len(text), units, loops, gcs, frames_done, ok))
            for _ in range(20):
                if dl is not None:
                    dl.step()
                if board.ready():
                    frame(n)
        if dl is not None:
            end = time.ticks_add(time.ticks_ms(), pump_ms)
            while dl.state != Download.DONE and time.ticks_diff(end, time.ticks_ms()) > 0:
                dl.step()
                clock.now()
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
    full = [w for w in windows if w[2] > 0 and w[3] > 0 and w[5] > 0]
    core1_idle = [w[0] for w in windows if w[3] == 0]
    gc_windows = [w[0] for w in windows if w[4] > 0]
    log("FLASH %s" % " ".join("%s=%d" % (k, s[k]) for k in sorted(s)))
    log("LOAD core1_loops=%d core1_collections=%d core1_gap_max_us=%d frame_us_max=%d download_bytes=%d "
        "windows=%d local_overlap=%d core1_idle_windows=%d gc_windows=%d"
        % (alloc.loops, alloc.collections, alloc.gap_max_us, b["frame_us_max"], dl.bytes if dl else 0,
           len(windows), len(full), len(core1_idle), len(gc_windows)))
    if dl is not None:
        dl.report()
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
    if not s["dma_guarded"]:
        problems.append("the DMA ownership guard is not in place (ACCESSCTRL_DMA.DMA set)")
    if not alloc.started or core1_idle:
        problems.append("core 1 made no progress during saves %r" % (core1_idle[:5],))
    if not gc_windows:
        problems.append("no collection ran during a save")
    if not [w for w in windows if w[5] > 0]:
        problems.append("no frame finished during a save")
    if not full:
        problems.append("no save window had flash units, core 1 progress and a finished frame at once")
    if dl is not None and not dl.ok:
        problems.append("download: %s" % dl.error)
    if problems:
        verdict = "FAIL"
    elif dl is None:
        verdict = "INCOMPLETE"
        problems.append("no download configured")
    else:
        verdict = "INCONCLUSIVE"
        problems.append("local checks passed; whether the transfer overlapped a save needs correlate_s02.py "
                        "and the fixture log")
    log("RESULT %s saves=%d long_saves=%d failures=%d worst_save_ms=%d stall_max_us=%d problems: %s" % (
        verdict, saves, long_saves, failures, worst_ms, s["stall_max_us"], "; ".join(problems)))
    return verdict
