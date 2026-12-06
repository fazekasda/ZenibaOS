# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P08 lifecycle experiment on Tufty 2350: the retail lifecycle gate.
#
# System code on core 0 standing in for the shell. It brings up the board
# services (display, buttons, RTC) before the radio, writes the guest
# packages of zeniba_p08_apps.py into a fresh fixture directory, registers
# them with the P05 loader, starts the worker dispatcher on core 1, joins the
# provisioned network and runs the scenarios of the prototype evidence
# matrix (docs/prototype-plan.md#evidence-to-collect):
#
#   replace   a clock foreground, an independent worker downloading from the
#             P06 fixture, the foreground replaced after the first bytes by a
#             button-responsive one that must handle a press before the final
#             bytes; same worker, one request, matching digest, no link loss
#   raise     a foreground raises an ordinary exception during a download
#   owned     a foreground's owned worker is stopped with it mid-transfer;
#             socket and handles released, late completions detached, the
#             slot reusable
#   badboot   a worker fails at boot; the clock keeps running and another
#             worker claims the slot
#   home      Home pressed during long allocating callbacks with a full
#             event queue takes effect when the callback returns
#
# Every observation goes on one monotonic timeline as "P08 TL ..." lines
# (zeniba_p08_trace.py). Checks print as "P08 ... CHECK", followed by STAT,
# RADIO and MEM lines and one RESULT line. docs/lifecycle-gate.md has the
# provisioning, the bench procedure and how to correlate the trace with the
# fixture's log.
#
# Nothing is written to the badge except the fixture directory, which is
# removed at the end. Provisioning is read from /zeniba-net.json and its CA
# file. Only the fixture host name and ports are printed.

import binascii
import gc
import json
import os
import sys
import time

import _thread
import _zeniba as z
import _zeniba_board as board
import _zeniba_net
import machine  # noqa: F401  (frequency report)

import zeniba_net as zn
import zeniba_p05 as p05
import zeniba_p08_apps as apps
import zeniba_p08_trace as tr
from zeniba_net_device import Port

CONFIG = "/zeniba-net.json"
FIXTURE_PREFIX = "/p08-"
FG = 0
WORKER = 1
TICK_MS = 5
WORKER_STACK = 16 * 1024
STARTED = 1
STOPPED = 2
REASONS = {1: "requested", 2: "stopped-by-owner", 3: "owner-stopped", 4: "replaced", 5: "exited",
           6: "start-failed", 7: "raised"}
OWNER_STOPPED = 3
REPLACED = 4
START_FAILED = 6
RAISED = 7
EXC_VALUE = 6
PHASE_RUNNING = 2
PHASE_HELD = 3
EVENT_QUEUE = 8
SEED = "zenibaos"
# The owned scenario holds its transfer this long after the first chunk, so the
# stop lands mid-transfer. The fixture logs the abort only when it writes the
# next chunk, after this pause.
OWNED_PAUSE_MS = 120000
# After that pause the fixture writes the owned body one chunk every
# OWNED_INTERVAL_MS. Unpaced, it could hand the whole rest of the body to its
# kernel before the badge's reset arrives and log `complete`. Paced, the write
# after the reset fails and the fixture logs `aborted`.
OWNED_INTERVAL_MS = 100
# Chunk interval of the other downloads: the fixture's default, sent
# explicitly so the correlator can check it.
INTERVAL_MS = 20
# Memory samples from the system loop.
MEM_SAMPLE_US = 100000
# Service poll gaps counted above these limits, in microseconds.
GAP_LIMITS_US = (20000, 50000, 100000)

T0 = time.ticks_ms()


def log(text):
    print("P08 %7d ms %s" % (time.ticks_diff(time.ticks_ms(), T0), text))


class Clock:
    """Microseconds since the run started, on the badge's monotonic timer.
    time.ticks_us() wraps after 2**30 us, so the clock accumulates
    differences, and converts a raw ticks_us() or a 32-bit timer value
    taken in the last few minutes onto the same axis."""

    PERIOD_MASK = (1 << 30) - 1

    def __init__(self):
        self.raw = time.ticks_us()
        self.ext = 0

    def now(self):
        raw = time.ticks_us()
        self.ext += time.ticks_diff(raw, self.raw)
        self.raw = raw
        return self.ext

    def at(self, raw):
        self.now()
        return self.ext + time.ticks_diff(raw & self.PERIOD_MASK, self.raw)


class Experiment:
    def __init__(self, config, ca, run_id):
        self.clock = Clock()
        self.results = []
        self.notices = []
        self.events = []
        self.incomplete = []
        self.config = config
        p = (config or {}).get("p08", {})
        self.size = p.get("size", 65536)
        self.pause_ms = p.get("first_pause_ms", 20000)
        self.control_pause_ms = p.get("control_pause_ms", 4000)
        self.long_ms = p.get("long_callback_ms", 1500)
        self.synthetic = bool(p.get("synthetic_input", False))
        self.run_id = run_id
        self.svc = None
        if config is not None:
            self.port = Port()
            self.svc = zn.Service(self.port, z)
            self.svc.configure({"ssid": config["ssid"], "key": config.get("key", "")}, ca)
            self.host = config["host"]
            self.https_port = config.get("ports", {}).get("good", 8443)
        self.digest = None
        self.seq = 0
        self.home_enabled = False
        self.home_presses = []
        self.home_taken = []
        # Per-run samples. Everything below starts at zero with this
        # Experiment, so a soft reset starts them again. report() says which
        # other numbers carry over from earlier runs since power-on.
        self.poll_last = None
        self.polls = 0
        self.poll_gap_max = 0
        self.poll_gap_active_max = 0
        self.poll_gaps_over = [0] * len(GAP_LIMITS_US)
        # The service's view of the link at each poll, from link_up to
        # link_check of the replace scenario.
        self.link_samples = 0
        self.link_down = 0
        self.link_gap_max = 0
        self.link_last = None
        # SRAM: malloc's live bytes and arena every MEM_SAMPLE_US.
        # PSRAM: the GC heap's used bytes at every loop step.
        self.mem_due = 0
        self.sram_samples = 0
        self.sram_live = None  # [first, max, last]
        self.sram_arena = None  # [first, last]
        self.gc_samples = 0
        self.gc_used = None  # [first, max, last]
        self.wout = None
        self.wseen = {}
        self.fg_out = None
        self.fg_kind = None
        self.fg_gen = 0
        self.fg_last = None
        self.tick_every_ms = 0
        self.tick_due = 0
        self.gc_every_ms = 0
        self.gc_due = 0
        self.ticks = 0

    # ---- trace and checks ----

    def tl(self, name, t_us=None, **fields):
        t = self.clock.now() if t_us is None else t_us
        ev, line = tr.record(t, name, fields)
        self.events.append(ev)
        print(line)

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok)))
        log("CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def begin(self, name):
        self.scenario = name
        self.events = []
        log("SCENARIO %s" % name)

    def rid(self, name):
        return "%s-%s" % (self.run_id, name)

    # ---- the system loop ----

    def step(self):
        now = self.clock.now()
        if self.svc is not None:
            if self.poll_last is not None:
                gap = now - self.poll_last
                if gap > self.poll_gap_max:
                    self.poll_gap_max = gap
                if self.svc.active() and gap > self.poll_gap_active_max:
                    self.poll_gap_active_max = gap
                for i, limit in enumerate(GAP_LIMITS_US):
                    if gap > limit:
                        self.poll_gaps_over[i] += 1
            self.svc.poll()
            self.poll_last = self.clock.now()
            self.polls += 1
            self.sample_link(self.poll_last)
        self.input()
        self.pressure(now)
        z.run(TICK_MS)
        self.collect_notices()
        self.watch()
        self.sample_memory(now)

    def sample_link(self, t):
        if self.link_last is not None and t - self.link_last > self.link_gap_max:
            self.link_gap_max = t - self.link_last
        self.link_last = t
        self.link_samples += 1
        if self.svc.link != zn.LINK_UP:
            self.link_down += 1

    def sample_memory(self, now):
        used = gc.mem_alloc()
        self.gc_samples += 1
        if self.gc_used is None:
            self.gc_used = [used, used, used]
        elif used > self.gc_used[1]:
            self.gc_used[1] = used
        self.gc_used[2] = used
        if now >= self.mem_due:
            self.mem_due = now + MEM_SAMPLE_US
            live, arena = board.mem()
            self.sram_samples += 1
            if self.sram_live is None:
                self.sram_live = [live, live, live]
                self.sram_arena = [arena, arena]
            elif live > self.sram_live[1]:
                self.sram_live[1] = live
            self.sram_live[2] = live
            self.sram_arena[1] = arena

    def pump(self, ms, until=None):
        end = self.clock.now() + ms * 1000
        while self.clock.now() < end:
            self.step()
            if until is not None and until():
                return True
        return until is not None and until()

    def pressure(self, now):
        """Ticks for the foreground and system collections while a scenario
        asks for allocation pressure."""
        if self.tick_every_ms and now >= self.tick_due:
            self.tick_due = now + self.tick_every_ms * 1000
            gen = z.occupant(FG)
            if gen and z.phase(FG) == PHASE_RUNNING:
                self.ticks += 1
                z.post(FG, gen, apps.TICK, self.ticks)
        if self.gc_every_ms and now >= self.gc_due:
            self.gc_due = now + self.gc_every_ms * 1000
            gc.collect()

    def input(self):
        ev = board.poll()
        if ev is not None:
            pressed, _released, _held, edge, _now, lost, _queued = ev
            t = self.clock.at(edge)
            if lost:
                log("INPUT lost taps mask=%02x" % lost)
            if pressed & board.HOME:
                if self.home_enabled:
                    z.press_home()
                    self.home_presses.append(t)
                    self.tl("home_press", t, synthetic=0)
                else:
                    log("INPUT HOME ignored outside the home scenario")
            other = pressed & ~board.HOME
            if other:
                self.press(other, t, 0)
        h = z.take_home()
        if h is not None:
            self.home_taken.append((self.clock.now(), h))
            self.tl("home_taken", gen=h)

    def press(self, mask, t, synthetic):
        self.seq += 1
        self.tl(tr.PRESS, t, seq=self.seq, mask=mask, synthetic=synthetic)
        gen = z.occupant(FG)
        if gen and z.phase(FG) == PHASE_RUNNING:
            rc = z.post(FG, gen, apps.INPUT, (self.seq << 8) | mask)
            if rc != 0:
                log("INPUT post rc=%d" % rc)

    def collect_notices(self):
        for n in z.notices():
            kind, slot, generation, reason, detail = n
            self.notices.append(n)
            if kind == STOPPED and self.svc is not None:
                self.svc.instance_stopped(slot, generation)
            self.tl("notice", kind="started" if kind == STARTED else "stopped", slot=slot, gen=generation,
                    reason=REASONS.get(reason, "-"), cls=detail >> 24, line=detail & 0xFFFFFF)

    def watch(self):
        """Turns guest progress into timeline events at the guests' own
        timestamps."""
        o = self.wout
        if o is not None:
            seen = self.wseen
            ident = {"gen": o[apps.W_GEN], "token": o[apps.W_TOKEN]}
            if "open" not in seen and o[apps.W_OPEN_US] is not None:
                seen["open"] = True
                self.tl(tr.OPEN, self.clock.at(o[apps.W_OPEN_US]), request=o[apps.W_REQUEST], op=o[apps.W_OP],
                        **ident)
            if "first" not in seen and o[apps.W_FIRST_US] is not None:
                seen["first"] = True
                self.tl(tr.FIRST_BYTES, self.clock.at(o[apps.W_FIRST_US]), bytes=o[apps.W_FIRST_BYTES], **ident)
            if "final" not in seen and o[apps.W_FINAL_US] is not None and o[apps.W_CODE] is not None:
                seen["final"] = True
                self.tl(tr.FINAL_BYTES, self.clock.at(o[apps.W_FINAL_US]), bytes=o[apps.W_BYTES],
                        code=o[apps.W_CODE], **ident)
                self.tl(tr.DIGEST, sha=o[apps.W_SHA], ok=o[apps.W_SHA] == self.digest,
                        header_ok=o[apps.W_HEADER_OK], **ident)
            if "error" not in seen and o[apps.W_ERROR] is not None:
                seen["error"] = True
                log("WORKER open failed: %s" % o[apps.W_ERROR])
        f = self.fg_out
        if f is not None and self.fg_kind in ("buttons", "clock"):
            last = f[1] if self.fg_kind == "buttons" else f[3]
            if last is not None and last is not self.fg_last:
                self.fg_last = last
                self.tl(tr.INPUT_HANDLED, self.clock.at(last[-1]), gen=self.fg_gen, seq=last[0])

    # ---- slot helpers ----

    def find_stop(self, slot, generation):
        for n in self.notices:
            if n[0] == STOPPED and n[1] == slot and n[2] == generation:
                return n
        return None

    def wait_running(self, slot, generation, ms=3000):
        return self.pump(ms, lambda: (z.occupant(slot) == generation and z.phase(slot) == PHASE_RUNNING)
                         or self.find_stop(slot, generation) is not None) and z.occupant(slot) == generation

    def wait_free(self, slot, ms=3000):
        return self.pump(ms, lambda: z.occupant(slot) == 0)

    def out(self, slot):
        mods = z.modules(slot)
        m = mods.get("main") if mods is not None else None
        return m.OUT if m is not None else None

    def launch_fg(self, app, kind):
        old = z.occupant(FG)
        self.fg_out = None
        generation = z.launch_foreground(app)
        if generation == 0:
            self.pump(3000, lambda: z.occupant(FG) not in (0, old))
            generation = z.occupant(FG)
        if not generation or not self.wait_running(FG, generation):
            self.tl("fg_failed", app=kind)
            return 0
        self.fg_gen = generation
        self.fg_kind = kind
        self.fg_out = self.out(FG)
        self.fg_last = None
        self.tl(tr.FG_STARTED, gen=generation, app=kind)
        return generation

    def stop(self, slot):
        generation = z.occupant(slot)
        if generation:
            z.stop(slot, generation)
            self.wait_free(slot)
        if slot == WORKER:
            self.wout = None
        return generation

    def adopt_worker(self, generation, name, pause_ms, interval_ms=INTERVAL_MS):
        """Hands a running worker its network facade and starts its
        download of run_id-name."""
        request = self.rid(name)
        url = "https://%s:%d/paced/%s?size=%d&seed=%s&first_pause_ms=%d&interval_ms=%d" % (
            self.host, self.https_port, request, self.size, SEED, pause_ms, interval_ms)
        facade = apps.NetFacade(self.svc, url, request, pause_ms + 15000, pause_ms + 120000)
        # The worker has had no event yet and its start() has returned, so
        # nothing on core 1 touches its module cache now.
        z.modules(WORKER)["zeniba_net"] = facade
        self.wout = self.out(WORKER)
        self.wseen = {}
        self.tl(tr.WORKER_STARTED, gen=generation, token=self.wout[apps.W_TOKEN])
        rc = z.post(WORKER, generation, apps.START, 0)
        return rc == 0, request

    def spawn_worker(self, app=apps.WORKER):
        generation = z.spawn_worker(app)
        if generation > 0 and self.wait_running(WORKER, generation):
            return generation
        return 0

    def worker_first(self):
        return self.wout is not None and self.wout[apps.W_FIRST_US] is not None

    def worker_final(self):
        return self.wout is not None and self.wout[apps.W_CODE] is not None

    def released(self):
        s = self.svc.stats
        return self.svc.active() == 0 and s["sockets_open"] == 0 and s["dns_open"] == 0

    # ---- system-owned fixture requests ----

    def get_json(self, path):
        t = self.svc.open("https://%s:%d%s" % (self.host, self.https_port, path), owner=zn.SYSTEM)
        body = bytearray()
        buf = bytearray(256)

        def drain():
            while True:
                n = t.readinto(buf)
                if not n:
                    break
                body.extend(buf[:n])
            return t.ended

        self.pump(20000, drain)
        res = t.result()
        t.close()
        self.svc.poll()
        if res is None or res[0] != zn.OK:
            log("FIXTURE %s failed: %r" % (path.split("?")[0], res))
            return None
        return json.loads(bytes(body).decode())

    def server_count(self, request):
        doc = self.get_json("/requests/%s" % request)
        n = -1 if doc is None else doc.get("count", -1)
        self.tl(tr.SERVER_COUNT, request=request, count=n)
        return n

    def link_event(self, name):
        """The service's link counters. link_up also starts counting link
        samples; link_check reports them: how many polls looked at the link,
        how many found it down, and the longest time between two looks."""
        s = self.svc.stats
        fields = {"joins": s["joins"], "link_lost": s["link_lost"], "state": zn.LINK_NAMES[self.svc.link]}
        if name == tr.LINK_UP:
            self.link_samples = self.link_down = self.link_gap_max = 0
            self.link_last = None
        else:
            fields.update(samples=self.link_samples, down=self.link_down, gap_us=self.link_gap_max)
        self.tl(name, **fields)

    # ---- scenarios ----

    def scenario_replace(self):
        self.begin("replace")
        self.link_event(tr.LINK_UP)
        fg = self.launch_fg(apps.CLOCK, "clock")
        wk = self.spawn_worker()
        if not (fg and wk):
            self.check("replace-setup", False, "fg=%d worker=%d" % (fg, wk))
            return
        ok, request = self.adopt_worker(wk, "main", self.pause_ms)
        if not ok:
            self.check("replace-worker-adopted", False)
            return
        if not self.pump(self.pause_ms + 30000, self.worker_first):
            self.check("replace-first-bytes", False, "no first bytes")
        self.tl(tr.REPLACE, from_gen=fg, app="buttons")
        fg2 = self.launch_fg(apps.BUTTONS, "buttons")
        # Allocation pressure until the download ends.
        self.tick_every_ms, self.gc_every_ms = 20, 500
        log("ACTION press A on the badge now (the screen shows PRESS A)")
        handled = lambda: self.fg_last is not None  # noqa: E731
        if self.synthetic:
            if not self.pump(2000, handled):
                self.incomplete.append("synthetic input")
                self.press(board.A, self.clock.now(), 1)
        self.pump(self.pause_ms + 60000, lambda: self.worker_final())
        self.tick_every_ms = self.gc_every_ms = 0
        self.pump(200)
        self.server_count(request)
        self.link_event(tr.LINK_CHECK)
        for name, good, detail in tr.evaluate_replacement(
                self.events, "replace", {"digest": self.digest, "size": self.size, "request": request}):
            if name == "replace-input-physical" and self.synthetic and not good:
                # A synthetic press proves the plumbing, not the gate.
                log("CHECK SKIP %s %s" % (name, detail))
                continue
            self.check(name, good, detail)
        self.check("replace-worker-occupant", z.occupant(WORKER) == wk and fg2 != fg,
                   "worker=%d occupant=%d fg2=%d" % (wk, z.occupant(WORKER), fg2))
        self.check("replace-old-fg-replaced", any(n[1] == FG and n[2] == fg and n[3] == REPLACED for n in self.notices))
        self.stop(WORKER)
        self.pump(100)
        self.check("replace-released", self.released() and z.operations(WORKER) == 0 and not z.roots()[WORKER],
                   "active=%d sockets=%d ops=%d" % (self.svc.active(), self.svc.stats["sockets_open"],
                                                    z.operations(WORKER)))

    def scenario_raise(self):
        self.begin("raise")
        fg = self.launch_fg(apps.RAISER, "raiser")
        wk = self.spawn_worker()
        if not (fg and wk):
            self.check("raise-setup", False, "fg=%d worker=%d" % (fg, wk))
            return
        ok, request = self.adopt_worker(wk, "raise", self.control_pause_ms)
        if not ok:
            self.check("raise-worker-adopted", False)
            return
        self.pump(self.control_pause_ms + 30000, self.worker_first)
        z.post(FG, fg, apps.TICK, 1)
        self.pump(2000, lambda: self.find_stop(FG, fg) is not None)
        n = self.find_stop(FG, fg)
        self.check("raise-reaches-supervisor", n is not None and n[3] == RAISED and n[4] >> 24 == EXC_VALUE,
                   "notice=%r" % (n,))
        # The exception has to land while the transfer is in flight: after
        # the first bytes and before the final ones.
        self.check("raise-during-download", n is not None and self.worker_first() and not self.worker_final(),
                   "first=%r final=%r" % (self.worker_first(), self.worker_final()))
        self.pump(self.control_pause_ms + 60000, self.worker_final)
        o = self.wout
        self.check("raise-worker-completes",
                   o is not None and o[apps.W_CODE] == zn.OK and o[apps.W_SHA] == self.digest and o[apps.W_GEN] == wk
                   and z.occupant(WORKER) == wk,
                   "code=%r sha_ok=%r gen=%r" % (o and o[apps.W_CODE], o and o[apps.W_SHA] == self.digest,
                                                 o and o[apps.W_GEN]))
        self.check("raise-one-request", self.server_count(request) == 1)
        fg2 = self.launch_fg(apps.CLOCK, "clock")
        self.check("raise-next-foreground", fg2 != 0, "gen=%d" % fg2)
        self.stop(WORKER)

    def scenario_owned(self):
        self.begin("owned")
        self.stop(WORKER)
        fg = self.launch_fg(apps.OWNER, "owner")
        child = self.fg_out[0] if self.fg_out is not None else None
        if not fg or not isinstance(child, int) or child <= 0 or not self.wait_running(WORKER, child):
            self.check("owned-setup", False, "fg=%d child=%r error=%r" % (fg, child, self.fg_out and self.fg_out[1]))
            return
        # A long pause keeps the transfer in flight across the replacement.
        ok, request = self.adopt_worker(child, "owned", OWNED_PAUSE_MS, OWNED_INTERVAL_MS)
        if not ok:
            self.check("owned-worker-adopted", False)
            return
        self.pump(30000, self.worker_first)
        op = self.wout[apps.W_OP]
        stopped0 = self.svc.stats["ended"][zn.ERR_STOPPED]
        self.check("owned-transfer-running", self.worker_first() and self.svc.active() == 1 and z.operations(WORKER) >= 1,
                   "active=%d ops=%d" % (self.svc.active(), z.operations(WORKER)))
        self.tl(tr.REPLACE, from_gen=fg, app="clock")
        fg2 = self.launch_fg(apps.CLOCK, "clock")
        self.wait_free(WORKER)
        self.pump(100)
        n = self.find_stop(WORKER, child)
        self.check("owned-child-stopped", n is not None and n[3] == OWNER_STOPPED and fg2 != 0, "notice=%r" % (n,))
        self.check("owned-socket-released",
                   self.released() and self.svc.stats["ended"][zn.ERR_STOPPED] - stopped0 == 1,
                   "active=%d sockets=%d dns=%d stopped=%d" % (self.svc.active(), self.svc.stats["sockets_open"],
                                                               self.svc.stats["dns_open"],
                                                               self.svc.stats["ended"][zn.ERR_STOPPED] - stopped0))
        self.check("owned-handles-released", z.operations(WORKER) == 0 and not z.roots()[WORKER])
        stale0 = z.stats()["ops"][6]
        self.check("owned-late-completion-detached", not z.signal(op) and z.stats()["ops"][6] - stale0 == 1)
        self.check("owned-late-post-stale", z.post(WORKER, child, apps.START, 0) == z.STALE)
        wk = self.spawn_worker()
        if wk:
            self.tl(tr.WORKER_RECLAIMED, gen=wk)
        self.wout = self.out(WORKER) if wk else None
        self.pump(300)
        self.check("owned-slot-reclaimed", wk != 0 and wk != child and self.wout is not None
                   and self.wout[apps.W_CALLBACKS] == 0, "gen=%d" % wk)
        self.check("owned-one-request", self.server_count(request) == 1)
        self.stop(WORKER)

    def scenario_badboot(self):
        self.begin("badboot")
        fg = z.occupant(FG)
        if not fg:
            fg = self.launch_fg(apps.CLOCK, "clock")
        frames0 = self.fg_out[0] if self.fg_out is not None else 0
        generation = z.spawn_worker(apps.BADBOOT)
        self.pump(2000, lambda: generation > 0 and self.find_stop(WORKER, generation) is not None)
        n = self.find_stop(WORKER, generation) if generation > 0 else None
        self.check("badboot-start-failed", n is not None and n[3] == START_FAILED and n[4] >> 24 == EXC_VALUE,
                   "notice=%r" % (n,))
        self.pump(2500)
        frames = self.fg_out[0] if self.fg_out is not None else 0
        self.check("badboot-clock-runs", z.occupant(FG) == fg and frames >= frames0 + 2,
                   "fg=%d frames=%d->%d" % (z.occupant(FG), frames0, frames))
        wk = self.spawn_worker()
        if wk:
            self.tl(tr.WORKER_RECLAIMED, gen=wk)
        self.check("badboot-slot-reclaimed", wk != 0 and wk != generation, "gen=%d" % wk)
        self.stop(WORKER)

    def scenario_home(self):
        self.begin("home")
        fg = self.launch_fg(apps.LONG, "long")
        if not fg:
            self.check("home-setup", False)
            return
        long_out = self.fg_out
        self.fg_out = None
        rcs = [z.post(FG, fg, apps.WORK, self.long_ms) for _ in range(EVENT_QUEUE + 1)]
        self.check("home-queue-full", rcs[:EVENT_QUEUE] == [0] * EVENT_QUEUE and rcs[EVENT_QUEUE] == z.FULL,
                   "rcs=%r" % rcs)
        self.home_enabled = True
        self.home_presses = []
        self.home_taken = []
        log("ACTION press HOME once now, while the badge is busy (up to %d s)" % (EVENT_QUEUE * self.long_ms // 1000))
        if self.synthetic:
            self.pump(self.long_ms + 500, lambda: bool(self.home_presses))
            if not self.home_presses:
                self.incomplete.append("synthetic home")
                z.press_home()
                self.tl("home_press", synthetic=1)
                self.home_presses.append(None)
        self.pump(EVENT_QUEUE * self.long_ms + 5000, lambda: bool(self.home_taken))
        self.home_enabled = False
        calls = long_out[0]
        self.pump(500)
        self.check("home-taken", bool(self.home_taken) and self.home_taken[0][1] == fg and z.phase(FG) == PHASE_HELD,
                   "taken=%r phase=%d" % (self.home_taken, z.phase(FG)))
        if self.home_taken and self.home_presses and self.home_presses[0] is not None:
            press = self.home_presses[0]
            start = self.clock.at(long_out[1]) if long_out[1] is not None else None
            end = self.clock.at(long_out[2]) if long_out[2] is not None else None
            taken = self.home_taken[0][0]
            self.check("home-latched-during-callback", start is not None and start <= press <= end <= taken,
                       "callback=%r..%r press=%d taken=%d" % (start, end, press, taken))
        elif self.synthetic:
            log("CHECK SKIP home-latched-during-callback synthetic Home")
        else:
            self.check("home-latched-during-callback", False, "no physical HOME press during a callback")
        self.check("home-preempts-queue", 1 <= calls < EVENT_QUEUE and long_out[0] == calls,
                   "callbacks=%d then %d of %d queued" % (calls, long_out[0], EVENT_QUEUE))
        fg2 = self.launch_fg(apps.CLOCK, "clock")
        n = self.find_stop(FG, fg)
        self.check("home-stop-on-home", fg2 != 0 and n is not None and n[3] == REPLACED, "notice=%r" % (n,))
        self.check("home-garbage", long_out[3] >= 1 << 20, "allocated=%d" % long_out[3])

    # ---- report ----

    def report(self):
        zs = z.stats()
        bs = board.stats()
        for key in sorted(zs):
            log("STAT %s %r" % (key, zs[key]))
        for key in sorted(bs):
            log("BOARD %s=%d" % (key, bs[key]))
        if self.svc is not None:
            st = self.svc.stats
            for key in ("opened", "signals", "signals_stale", "events_stale", "readable_posts", "end_posts",
                        "sockets_peak", "buffer_peak", "link_lost", "joins", "poll_max_us", "refused",
                        "double_end"):
                log("STAT net_%s=%d" % (key, st[key]))
            log("STAT net_ended %s" % " ".join("%s=%d" % (zn.NAMES[i], n) for i, n in enumerate(st["ended"]) if n))
            log("STAT dns %r" % (_zeniba_net.dns_stats(),))
        # docs/lifecycle-gate.md#timeline-and-measurements explains every
        # field and its scope. All of them are this run's, since this
        # Experiment or since z.init(), except the two marked since_power_on.
        # Service polls: core 0 calling Service.poll(). Not radio servicing.
        if self.svc is not None:
            log("RADIO service polls=%d gap_us_max=%d gap_active_us_max=%d gaps_over_20ms=%d gaps_over_50ms=%d "
                "gaps_over_100ms=%d poll_us_max=%d join_ms=%d"
                % (self.polls, self.poll_gap_max, self.poll_gap_active_max, self.poll_gaps_over[0],
                   self.poll_gaps_over[1], self.poll_gaps_over[2], self.svc.stats["poll_max_us"], self.svc.join_ms))
        cb = zs["max_callback_us"]
        gs = zs["gc_stopped_max_us"]
        log("RADIO dispatch callback0_us_max=%d callback1_us_max=%d gc_stopped0_us_max=%d gc_stopped1_us_max=%d"
            % (cb[0], cb[1], gs[0], gs[1]))
        log("LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, "
            "not CYW43 driver servicing")
        log("LIMIT association sampled: the link is read at each service poll, a drop shorter than "
            "gap_active_us_max can go unseen")
        stack = zs["stack_peak"]
        sl = self.sram_live or [0, 0, 0]
        sa = self.sram_arena or [0, 0]
        live, arena = board.mem()
        # SRAM: static data and bss, malloc (the C heap) and core 0's stack.
        # malloc_live_* are bytes handed out now, sampled; arena_* is the
        # region malloc holds, which only grows and survives a soft reset.
        log("MEM sram power_on_run=%d samples=%d sample_ms=%d static=%d malloc_live_begin=%d malloc_live_max=%d "
            "malloc_live_end=%d arena_begin=%d arena_end=%d arena_max_since_power_on=%d heap_region=%d "
            "stack0_watermark=%d"
            % (bs["inits"], self.sram_samples, MEM_SAMPLE_US // 1000, bs["sram_static"], sl[0], max(sl[1], live),
               live, sa[0], arena, bs["sram_malloc_peak"], bs["sram_heap_limit"], stack[0]))
        # PSRAM: the GC heap, which also holds core 1's thread stack.
        # gc_used_* are this loop's samples of gc.mem_alloc() at every step;
        # runtime_gc_used_max is the runtime's own sampled maximum since
        # z.init(). Neither sees an allocation freed between two samples.
        gu = self.gc_used or [0, 0, 0]
        used_end = gc.mem_alloc()
        gc.collect()
        log("MEM psram size=%d samples=%d gc_heap=%d gc_used_begin=%d gc_used_max=%d gc_used_end=%d "
            "gc_used_after_collect=%d runtime_gc_used_max=%d stack1_watermark=%d"
            % (bs["psram_size"], self.gc_samples, zs["heap_total"], gu[0], max(gu[1], used_end), used_end,
               gc.mem_alloc(), zs["heap_peak_used"], stack[1]))
        self.check("adapter-clean", zs["acks_rejected"][0] == 0 and zs["lock_violations"] == (0, 0)
                   and zs["notices_dropped"] == (0, 0),
                   "acks_rejected=%r lock_violations=%r notices_dropped=%r"
                   % (zs["acks_rejected"], zs["lock_violations"], zs["notices_dropped"]))
        self.check("collections-clean", zs["gc_refused"] == (0, 0) and zs["gc_timed_out"] == (0, 0)
                   and zs["gc_nested"] == (0, 0) and zs["gc_irq_refused"] == (0, 0))
        self.check("ops-table-never-full", zs["ops"][7] == 0)
        if self.svc is not None:
            self.check("net-clean", self.svc.stats["double_end"] == 0 and self.released()
                       and _zeniba_net.dns_stats()[6] == 0)
        self.check("display-ok", bs["frames"] > 0 and bs["te_timeouts"] <= bs["frames"],
                   "frames=%d te_timeouts=%d" % (bs["frames"], bs["te_timeouts"]))
        passed = sum(1 for _, ok in self.results if ok)
        failed = [name for name, ok in self.results if not ok]
        if failed:
            verdict = "FAIL"
        elif self.incomplete:
            verdict = "INCOMPLETE"
        else:
            verdict = "PASS"
        log("RESULT %s %d/%d checks passed%s%s" % (
            verdict, passed, len(self.results),
            " failed: " + " ".join(failed) if failed else "",
            " incomplete: " + ", ".join(self.incomplete) if self.incomplete else ""))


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


def identify():
    u = os.uname()
    log("ZenibaOS P08 lifecycle gate, %s" % sys.implementation._machine)
    log("IMAGE release=%s version=%s" % (u.release, u.version))
    log("CLOCK sys_hz=%d" % machine.freq())


def sync_clock(st, t):
    """TLS reads the RP2350 always-on timer, which a hard reset sets to
    2021. The stock boot.py fixes that through badgeware, which this image
    does not import, so copy the PCF85063A time across when the always-on
    timer is unset and the PCF85063A holds a valid time. The PCF85063A is
    never written. docs/paced-transfer-fixture.md#setting-the-tufty-clocks
    describes both clocks."""
    if time.gmtime()[0] >= zn.MIN_UTC_YEAR:
        return "kept"
    if st != 0 or t[0] < zn.MIN_UTC_YEAR:
        return "unset"
    wd = time.gmtime(time.mktime((t[0], t[1], t[2], t[3], t[4], t[5], 0, 0)))[6]
    machine.RTC().datetime((t[0], t[1], t[2], wd, t[3], t[4], t[5], 0))
    return "copied-from-pcf85063a"


def wait_for_capture():
    """The first run after power-on starts before the host can open the USB
    console, and output written before then is lost. So that run waits for
    a press of A before its BEGIN line. It is still the cold run:
    power_on_run stays 1 and nothing resets. Soft runs (Ctrl-D) start with
    the capture already attached and do not wait."""
    if board.stats()["inits"] != 1:
        return
    try:
        white = board.rgb(255, 255, 255)
        board.fill(0, 0, board.WIDTH, board.HEIGHT, 0)
        board.text(4, 30, "COLD BOOT", 2, white)
        board.text(4, 60, "START THE CAPTURE,", 1, white)
        board.text(4, 76, "THEN PRESS A", 1, white)
        board.present()
    except OSError:
        pass
    # Not a P08 line: the capture may or may not hold it.
    print("zeniba-p08: cold boot, press A on the badge to begin")
    while True:
        ev = board.poll()
        if ev is not None and ev[0] & board.A:
            return
        time.sleep_ms(10)


def main():
    st_rtc, st_display = board.init()
    wait_for_capture()
    run_id = "p8" + binascii.hexlify(os.urandom(4)).decode()
    u = os.uname()
    # BEGIN is the run's first line and END its last, so a capture that
    # holds more than one run, or only part of one, shows it.
    # power_on_run counts runs since power-on: 1 after a cold boot.
    # version goes last because it contains spaces.
    log("BEGIN run=%s power_on_run=%d release=%s version=%s"
        % (run_id, board.stats()["inits"], u.release, u.version))
    try:
        run(run_id, st_rtc, st_display)
    finally:
        log("END run=%s" % run_id)


def run(run_id, st_rtc, st_display):
    identify()
    st, t = board.rtc()
    log("BOARD init rtc=%d display=%d rtc_now=%04d-%02d-%02dT%02d:%02d:%02d status=%d utc_year=%d"
        % (st_rtc, st_display, t[0], t[1], t[2], t[3], t[4], t[5], st, time.gmtime()[0]))
    log("CLOCK always-on timer %s utc_year=%d" % (sync_clock(st, t), time.gmtime()[0]))
    config, ca = load_config()
    x = Experiment(config, ca, run_id)
    x.check("board-init", st_rtc == 0 and st_display == 0 and st == 0 and t[0] >= zn.MIN_UTC_YEAR
            and time.gmtime()[0] >= zn.MIN_UTC_YEAR,
            "rtc=%d display=%d status=%d rtc_year=%d utc_year=%d" % (st_rtc, st_display, st, t[0], time.gmtime()[0]))
    _zeniba_net.init()
    z.init()
    earlier = p05.earlier_fixtures(prefix=FIXTURE_PREFIX)
    if earlier:
        log("SETUP leaving earlier fixture directories alone: %s" % " ".join(earlier))
    try:
        fixture = p05.Fixture.reserve(prefix=FIXTURE_PREFIX)
    except OSError as e:
        log("SETUP refused: no fresh fixture directory (%r); nothing written" % (e,))
        x.check("fixture-reserved", False)
        x.report()
        return
    left = []
    try:
        log("SETUP wrote %d package files under %s" % (fixture.write(apps.PACKAGES), fixture.root))
        for ref, pkg in apps.REGISTRY:
            z.register_package(ref, fixture.root + "/" + pkg, "main.py")
        x.check("worker-loop-started", start_worker_loop())
        if config is not None:
            log("RUN id=%s fixture=%s port=%d size=%d pause_ms=%d control_pause_ms=%d owned_pause_ms=%d "
                "interval_ms=%d owned_interval_ms=%d synthetic=%d"
                % (x.run_id, x.host, x.https_port, x.size, x.pause_ms, x.control_pause_ms, OWNED_PAUSE_MS,
                   INTERVAL_MS, OWNED_INTERVAL_MS, x.synthetic))
            x.svc.join()
            x.pump(30000, lambda: x.svc.link == zn.LINK_UP or x.svc.link == zn.LINK_FAILED)
            x.check("join", x.svc.link == zn.LINK_UP, "link=%s join_ms=%d" % (zn.LINK_NAMES[x.svc.link], x.svc.join_ms))
            doc = x.get_json("/manifest?size=%d&seed=%s" % (x.size, SEED)) if x.svc.link == zn.LINK_UP else None
            x.digest = doc and doc.get("sha256")
            log("MANIFEST size=%d sha256=%s" % (x.size, x.digest))
            # Without the manifest the network scenarios cannot run, and the
            # run must not end in PASS on the offline controls alone.
            x.check("manifest", x.digest is not None)
            if x.digest:
                x.scenario_replace()
                x.scenario_raise()
                x.scenario_owned()
        else:
            x.incomplete.append("no provisioning: network scenarios skipped")
            log("SKIP replace raise owned: no %s" % CONFIG)
        x.scenario_badboot()
        x.scenario_home()
    finally:
        x.stop(FG)
        x.stop(WORKER)
        x.collect_notices()
        if x.svc is not None:
            x.svc.shutdown()
        left = fixture.remove()
        log("CLEANUP removed the fixture under %s%s" % (fixture.root, "; left " + " ".join(left) if left else ""))
    x.check("fixture-removed", not left, " ".join(left))
    x.report()
