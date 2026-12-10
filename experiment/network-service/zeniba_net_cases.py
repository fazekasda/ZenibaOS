# SPDX-License-Identifier: Apache-2.0
#
# P07 acceptance cases against the P06 paced HTTPS fixture. The same code
# runs on the badge (zeniba_net_experiment.py, real worker on core 1) and on
# the host (test/test_fixture_cases.py, simulated supervisor, CPython TLS).
#
# A rig supplies:
#   sv        the supervisor interface: register, spawn_worker, stop,
#             occupant, post, current, run, notices
#   svc       the zeniba_net.Service
#   endpoint  {variant: (host, port)} for "good", "wrong-host", "untrusted"
#   log(text), check(name, ok, detail)
#   set_clock_unset(), restore_clock()
#   drop_link(), rejoin()      lose and regain the association
#   tls_reads_clock            True when the TLS stack checks validity
#                              against the badge clock (the badge, not CPython)
#   ticks_ms(), ticks_add(t, ms), ticks_diff(a, b)
#   run_id                     unique per run, so server counts start at 0
import binascii
import hashlib
import json

import zeniba_net as zn

WORKER = 1
APP_NET = 21
APP_IDLE = 22
STOPPED = 2  # notice kind
TICK = 1
TICK_MS = 10

# Default fixture body: 65,536 bytes of seed "zenibaos".
BODY_SIZE = 65536
BODY_SHA256 = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"

# Plan for the next NetWorker: (url, buffer, read_size, action, idle_ms,
# check_clock). Written by system code before spawn, read in start().
PLAN = [None]
# What the current NetWorker saw. Written only by the worker, by index.
MAX_EVENTS = 64
R = [0] * 12
(
    R_GEN,
    R_EVENTS,  # number of entries in EV
    R_ENDS,  # END events received
    R_CODE,  # code of the first END
    R_BYTES,
    R_DIGEST,  # hex digest of the bytes read
    R_HEADER_DIGEST,
    R_FIRST_BYTES,  # 1 once bytes arrived
    R_OPEN_ERROR,  # repr of a synchronous open() failure
    R_CLOSED,  # 1 after close()
    R_FOREIGN,  # net events for a handle this instance does not own
    R_STATUS,
) = range(12)
EV = [None] * MAX_EVENTS


class NetWorker:
    """Opens one transfer in start() and follows PLAN's action."""

    def start(self, ctx):
        for i in range(len(R)):
            R[i] = 0
        R[R_GEN] = ctx[1]
        R[R_DIGEST] = ""
        R[R_HEADER_DIGEST] = ""
        R[R_OPEN_ERROR] = ""
        R[R_CODE] = -1
        url, buffer, read_size, action, idle_ms, check_clock = PLAN[0]
        self.action = action
        self.buf = bytearray(read_size)
        self.hash = hashlib.sha256()
        try:
            self.t = SVC[0].open(url, buffer=buffer, idle_ms=idle_ms, check_clock=check_clock)
        except Exception as e:  # noqa: BLE001
            self.t = None
            R[R_OPEN_ERROR] = repr(e)

    def on_event(self, ctx, kind, arg):
        if kind not in (zn.EV_READABLE, zn.EV_END):
            return
        n = R[R_EVENTS]
        if n < MAX_EVENTS:
            EV[n] = (kind, arg)
            R[R_EVENTS] = n + 1
        t = self.t
        tid = zn.end_id(arg) if kind == zn.EV_END else arg
        if t is None or tid != t.id:
            R[R_FOREIGN] += 1
            return
        if kind == zn.EV_READABLE:
            if self.action == "hold":
                return
            got = t.readinto(self.buf)
            if got:
                R[R_FIRST_BYTES] = 1
                self.hash.update(memoryview(self.buf)[:got])
                R[R_BYTES] += got
            if self.action == "close" and R[R_FIRST_BYTES]:
                t.close()
                R[R_CLOSED] = 1
            return
        R[R_ENDS] += 1
        if R[R_ENDS] == 1:
            R[R_CODE] = zn.end_code(arg)
            R[R_STATUS] = t.status
            R[R_HEADER_DIGEST] = t.header("x-zeniba-body-sha256") or ""
            R[R_DIGEST] = binascii.hexlify(self.hash.digest()).decode()
            t.close()
            R[R_CLOSED] = 1


# Every event an Idle worker received, for the stopped-worker case.
IDLE = [0, 0]  # net events, other events


class Idle:
    def start(self, ctx):
        IDLE[0] = 0
        IDLE[1] = 0

    def on_event(self, ctx, kind, arg):
        if kind in (zn.EV_READABLE, zn.EV_END):
            IDLE[0] += 1
        else:
            IDLE[1] += 1


# The service, set by run_cases() so the worker reaches it without a global
# import cycle.
SVC = [None]


def register(sv):
    sv.register(APP_NET, NetWorker)
    sv.register(APP_IDLE, Idle)


class Cases:
    def __init__(self, rig):
        self.rig = rig
        self.sv = rig.sv
        self.svc = rig.svc
        SVC[0] = rig.svc

    # -- plumbing ------------------------------------------------------------

    def pump(self, ms, until=None):
        """Polls the service and runs the dispatchers for up to `ms`, posting
        a tick to the worker every TICK_MS. Returns True if `until()` became
        true first."""
        rig = self.rig
        end = rig.ticks_add(rig.ticks_ms(), ms)
        n = 0
        while rig.ticks_diff(end, rig.ticks_ms()) > 0:
            self.svc.poll()
            g = self.sv.occupant(WORKER)
            if g:
                n += 1
                self.sv.post(WORKER, g, TICK, n)
            self.sv.run(TICK_MS)
            self.notices()
            if until is not None and until():
                return True
        return until is not None and until()

    def notices(self):
        for n in self.sv.notices():
            if n[0] == STOPPED:
                self.svc.instance_stopped(n[1], n[2])

    def url(self, variant, rid, size=BODY_SIZE, pause=2000, interval=5, chunk=1024, framing="length"):
        host, port = self.rig.endpoint[variant]
        url = "https://%s:%d/paced/%s-%s?size=%d&first_pause_ms=%d&interval_ms=%d&chunk=%d" % (
            host, port, self.rig.run_id, rid, size, pause, interval, chunk)
        # Only the chunked cases change the URL; every existing URL stays identical.
        return url + ("&framing=chunked" if framing == "chunked" else "")

    def rid(self, name):
        return "%s-%s" % (self.rig.run_id, name)

    def spawn(self, plan):
        PLAN[0] = plan
        g = self.sv.spawn_worker(APP_NET)
        if g <= 0:
            return 0
        self.pump(200, lambda: R[R_GEN] == g)
        return g

    def stop_worker(self):
        g = self.sv.occupant(WORKER)
        if g:
            self.sv.stop(WORKER, g)
            self.pump(3000, lambda: self.sv.occupant(WORKER) != g)

    def server_count(self, name):
        """The fixture's count for request ID run_id-name, fetched through
        the service as a system-owned transfer."""
        host, port = self.rig.endpoint["good"]
        t = self.svc.open("https://%s:%d/requests/%s" % (host, port, self.rid(name)), owner=zn.SYSTEM)
        body = bytearray()
        buf = bytearray(256)
        self.pump(15000, lambda: _drain(t, buf, body))
        res = t.result()
        t.close()
        self.svc.poll()
        if res is None or res[0] != zn.OK:
            return -1
        return json.loads(bytes(body).decode())["count"]

    def count_check(self, check_name, name, want):
        n = self.server_count(name)
        self.rig.check(check_name, n == want, "server_count=%d want=%d" % (n, want))

    def released(self):
        s = self.svc.stats
        return self.svc.active() == 0 and s["sockets_open"] == 0 and s["dns_open"] == 0

    def ends(self):
        return list(self.svc.stats["ended"])

    def ended_delta(self, before, code):
        return self.svc.stats["ended"][code] - before[code]

    def finished(self):
        return R[R_ENDS] > 0 or R[R_OPEN_ERROR] != ""

    def quiet_ends(self, ms=1000):
        """Pumps for `ms` more and returns the END count, which must stay 1."""
        self.pump(ms)
        return R[R_ENDS]

    # -- cases ---------------------------------------------------------------

    def case_join(self):
        rig, svc = self.rig, self.svc
        ok = self.pump(30000, lambda: svc.link in (zn.LINK_UP, zn.LINK_FAILED))
        rig.check("join", ok and svc.link == zn.LINK_UP, "link=%s join_ms=%d" % (zn.LINK_NAMES[svc.link], svc.join_ms))
        return svc.link == zn.LINK_UP

    def case_good(self):
        rig = self.rig
        before = self.ends()
        g = self.spawn((self.url("good", "good"), 1024, 256, "read", 15000, True))
        self.pump(60000, self.finished)
        ends = self.quiet_ends()
        rig.check(
            "good-transfer",
            R[R_GEN] == g and ends == 1 and R[R_CODE] == zn.OK and R[R_STATUS] == 200
            and R[R_BYTES] == BODY_SIZE and R[R_DIGEST] == BODY_SHA256
            and R[R_HEADER_DIGEST] == BODY_SHA256 and R[R_FOREIGN] == 0,
            "code=%s ends=%d bytes=%d digest=%s open_error=%s" % (
                _name(R[R_CODE]), ends, R[R_BYTES], R[R_DIGEST][:16], R[R_OPEN_ERROR]),
        )
        rig.check(
            "good-backpressure",
            self.svc.stats["buffer_peak"] <= 1024,
            "buffer_peak=%d readable_posts=%d" % (self.svc.stats["buffer_peak"], self.svc.stats["readable_posts"]),
        )
        self.stop_worker()
        self.svc.poll()
        rig.check("good-released", self.released() and self.ended_delta(before, zn.OK) == 1, _res(self))
        self.count_check("good-one-request", "good", 1)

    def case_chunked(self):
        """The same body over HTTP chunked framing: 100-byte chunks, smaller
        than the service's 512-byte read step, so several chunks share one
        ring fill. The default 2000 ms first pause lands between chunks."""
        rig = self.rig
        before = self.ends()
        g = self.spawn((self.url("good", "chunked", chunk=100, framing="chunked"), 1024, 256, "read", 15000, True))
        self.pump(60000, self.finished)
        ends = self.quiet_ends()
        rig.check(
            "chunked-transfer",
            R[R_GEN] == g and ends == 1 and R[R_CODE] == zn.OK and R[R_STATUS] == 200
            and R[R_BYTES] == BODY_SIZE and R[R_DIGEST] == BODY_SHA256
            and R[R_HEADER_DIGEST] == BODY_SHA256 and R[R_FOREIGN] == 0,
            "code=%s ends=%d bytes=%d digest=%s open_error=%s" % (
                _name(R[R_CODE]), ends, R[R_BYTES], R[R_DIGEST][:16], R[R_OPEN_ERROR]),
        )
        rig.check(
            "chunked-backpressure",
            self.svc.stats["buffer_peak"] <= 1024,
            "buffer_peak=%d readable_posts=%d" % (self.svc.stats["buffer_peak"], self.svc.stats["readable_posts"]),
        )
        self.stop_worker()
        self.svc.poll()
        rig.check("chunked-released", self.released() and self.ended_delta(before, zn.OK) == 1, _res(self))
        self.count_check("chunked-one-request", "chunked", 1)

    def case_clock(self):
        rig = self.rig
        before = self.ends()
        rig.set_clock_unset()
        try:
            self.spawn((self.url("good", "clock"), 1024, 256, "read", 15000, True))
            self.pump(15000, self.finished)
            ends = self.quiet_ends(500)
            rig.check("clock-unset", ends == 1 and R[R_CODE] == zn.ERR_CLOCK,
                      "code=%s ends=%d" % (_name(R[R_CODE]), ends))
            self.stop_worker()
            if rig.tls_reads_clock:
                # Without the service's own check, mbedTLS must refuse the
                # certificate on the unset clock.
                self.spawn((self.url("good", "clock-tls"), 1024, 256, "read", 15000, False))
                self.pump(30000, self.finished)
                ends = self.quiet_ends(500)
                rig.check("clock-unset-tls", ends == 1 and R[R_CODE] == zn.ERR_CERT_TIME,
                          "code=%s ends=%d" % (_name(R[R_CODE]), ends))
                self.stop_worker()
        finally:
            rig.restore_clock()
        self.svc.poll()
        rig.check("clock-released", self.released() and self.ended_delta(before, zn.ERR_CLOCK) == 1, _res(self))
        self.count_check("clock-no-request", "clock", 0)
        if rig.tls_reads_clock:
            self.count_check("clock-tls-no-request", "clock-tls", 0)

    def case_bad_cert(self, variant, code):
        rig = self.rig
        name = "cert-" + variant
        self.spawn((self.url(variant, name), 1024, 256, "read", 15000, True))
        self.pump(30000, self.finished)
        ends = self.quiet_ends(500)
        rig.check(name, ends == 1 and R[R_CODE] == code and R[R_BYTES] == 0,
                  "code=%s ends=%d" % (_name(R[R_CODE]), ends))
        self.stop_worker()
        self.svc.poll()
        rig.check(name + "-released", self.released(), _res(self))
        raw_open = getattr(rig, "raw_sockets_open", None)
        if raw_open is not None:
            # mbedTLS dropped its socket reference when the handshake failed;
            # the TCP socket itself must still be closed.
            n = raw_open()
            rig.check(name + "-tcp-closed", n == 0, "raw_open=%d" % n)
        # The handshake failed before any HTTP request reached the server.
        self.count_check(name + "-no-request", name, 0)

    def case_link_drop(self):
        rig = self.rig
        before = self.ends()
        self.spawn((self.url("good", "link", pause=4000), 1024, 256, "read", 15000, True))
        got = self.pump(20000, lambda: R[R_FIRST_BYTES] == 1)
        rig.drop_link()
        self.pump(10000, self.finished)
        ends = self.quiet_ends(1500)
        rig.check("link-drop", got and ends == 1 and R[R_CODE] == zn.ERR_LINK and R[R_BYTES] < BODY_SIZE,
                  "first_bytes=%r code=%s ends=%d bytes=%d" % (got, _name(R[R_CODE]), ends, R[R_BYTES]))
        self.stop_worker()
        self.svc.poll()
        rig.check("link-drop-released", self.released() and self.ended_delta(before, zn.ERR_LINK) == 1, _res(self))
        rig.rejoin()
        up = self.pump(30000, lambda: self.svc.link in (zn.LINK_UP, zn.LINK_FAILED))
        rig.check("link-rejoin", up and self.svc.link == zn.LINK_UP, zn.LINK_NAMES[self.svc.link])
        # No hidden retry: the server saw the request once, before the drop.
        self.count_check("link-drop-one-request", "link", 1)

    def case_stopped_worker(self):
        rig = self.rig
        before = self.ends()
        g = self.spawn((self.url("good", "stopped", pause=4000), 1024, 256, "hold", 15000, True))
        got = self.pump(20000, lambda: self.svc.stats["readable_posts"] > 0 and R[R_EVENTS] > 0)
        self.sv.stop(WORKER, g)
        self.pump(3000, lambda: self.sv.occupant(WORKER) != g)
        g2 = self.sv.spawn_worker(APP_IDLE)
        self.pump(5000)
        rig.check(
            "stopped-worker",
            got and g2 > g and IDLE[0] == 0 and IDLE[1] > 0 and R[R_ENDS] == 0
            and self.ended_delta(before, zn.ERR_STOPPED) == 1,
            "first_bytes=%r replacement_net_events=%d replacement_ticks=%d ends=%d stopped=%d" % (
                got, IDLE[0], IDLE[1], R[R_ENDS], self.ended_delta(before, zn.ERR_STOPPED)),
        )
        rig.check("stopped-worker-released", self.released(), _res(self))
        self.stop_worker()
        self.count_check("stopped-worker-one-request", "stopped", 1)

    def case_cancel(self):
        rig = self.rig
        before = self.ends()
        self.spawn((self.url("good", "cancel", pause=4000), 1024, 256, "close", 15000, True))
        got = self.pump(20000, lambda: R[R_CLOSED] == 1)
        self.pump(1500)
        rig.check(
            "cancel",
            got and R[R_ENDS] == 0 and self.ended_delta(before, zn.ERR_CANCELLED) == 1 and self.released(),
            "closed=%r ends=%d cancelled=%d %s" % (got, R[R_ENDS], self.ended_delta(before, zn.ERR_CANCELLED), _res(self)),
        )
        self.stop_worker()
        self.count_check("cancel-one-request", "cancel", 1)

    def case_idle_deadline(self):
        rig = self.rig
        self.spawn((self.url("good", "idle", pause=4000), 1024, 256, "read", 1000, True))
        self.pump(15000, self.finished)
        ends = self.quiet_ends(500)
        rig.check("idle-deadline", ends == 1 and R[R_CODE] == zn.ERR_TIMEOUT and R[R_FIRST_BYTES] == 1,
                  "code=%s ends=%d bytes=%d" % (_name(R[R_CODE]), ends, R[R_BYTES]))
        self.stop_worker()
        self.svc.poll()
        rig.check("idle-deadline-released", self.released(), _res(self))
        self.count_check("idle-deadline-one-request", "idle", 1)

    def final(self):
        s = self.svc.stats
        self.rig.check("no-double-end", s["double_end"] == 0, "double_end=%d" % s["double_end"])
        self.rig.check("all-released", self.released(), _res(self))
        raw_open = getattr(self.rig, "raw_sockets_open", None)
        if raw_open is not None:
            n = raw_open()
            self.rig.check("all-tcp-closed", n == 0, "raw_open=%d" % n)

    def run(self, join=True):
        if join and not self.case_join():
            return
        self.case_good()
        self.case_chunked()
        self.case_clock()
        self.case_bad_cert("wrong-host", zn.ERR_CERT_NAME)
        self.case_bad_cert("untrusted", zn.ERR_CERT_CHAIN)
        self.case_idle_deadline()
        self.case_cancel()
        self.case_stopped_worker()
        self.case_link_drop()
        self.final()


def _drain(t, buf, body):
    while True:
        n = t.readinto(buf)
        if not n:
            break
        body.extend(memoryview(buf)[:n])
    return t.ended


def _name(code):
    return zn.NAMES[code] if 0 <= code < zn.CODES else str(code)


def _res(cases):
    s = cases.svc.stats
    return "active=%d sockets_open=%d dns_open=%d" % (cases.svc.active(), s["sockets_open"], s["dns_open"])
