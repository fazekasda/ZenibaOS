# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS network service (task P07): device-owned station association and
# per-instance HTTPS transfer handles with generation-addressed worker events.
#
# The service is system code. It runs on core 0, between the adapter's run()
# calls, and is the only code that touches the radio, lwIP sockets or TLS
# objects. Guest instances (normally the worker on core 1) call open(),
# Transfer.readinto() and Transfer.close(). Those calls only take the service
# lock and change Python state; they never touch a socket.
#
# Every transfer ends exactly once, through _finish(). The owner learns the
# outcome from one END event unless it caused the end itself (close) or no
# longer exists (stopped). The service never reconnects, resends or retries a
# request. docs/network-service.md describes the contract.
#
# Two delivery paths. Without a callback, the owner hears READABLE and END
# as supervisor events through post() (P07). With open(..., callback=cb) the
# transfer completes a P05 operation handle instead: open() takes a
# listen() handle for the calling instance, poll() completes it with
# signal(), and the runtime calls cb(ctx, handle) on the owner's dispatcher.
# The owner then reads Transfer.ended / result() and readinto(). A stale
# handle (the owner stopped or cancelled) ends the transfer silently, like a
# stale post. Completions merge, so one signal may stand for READABLE and
# END together.
#
# The module runs unchanged under MicroPython on the badge and under CPython
# in the host tests. Everything platform specific is behind `port`:
# zeniba_net_device.Port on the badge, test/host_port.py on the host.

# Terminal codes. OK is the only success.
OK = 0
ERR_CLOCK = 1  # the clock is before the minimum UTC year, no socket was opened
ERR_LINK = 2  # no association when needed, or the association was lost
ERR_DNS = 3
ERR_CONNECT = 4
ERR_CERT_CHAIN = 5  # chain does not lead to the provisioned trust anchor
ERR_CERT_NAME = 6  # certificate does not name the requested host
ERR_CERT_TIME = 7  # certificate not valid at the badge's clock
ERR_TLS = 8  # other handshake or record failure
ERR_TIMEOUT = 9  # overall deadline or idle deadline passed
ERR_PROTOCOL = 10  # malformed, ambiguous or unsupported HTTP response
ERR_HTTP = 11  # status other than 200, detail is the status
ERR_TRUNCATED = 12  # connection ended before Content-Length bytes
ERR_IO = 13  # socket error after the handshake
ERR_CANCELLED = 14  # the owner closed the transfer, no event
ERR_STOPPED = 15  # the owner instance stopped, no event
ERR_SHUTDOWN = 16  # the service shut down, no event

NAMES = (
    "ok",
    "clock",
    "link",
    "dns",
    "connect",
    "cert-chain",
    "cert-name",
    "cert-time",
    "tls",
    "timeout",
    "protocol",
    "http",
    "truncated",
    "io",
    "cancelled",
    "stopped",
    "shutdown",
)
CODES = len(NAMES)
# Ends that the owner did not cause and still exists to hear about.
SILENT = (ERR_CANCELLED, ERR_STOPPED, ERR_SHUTDOWN)

# Worker event kinds. The supervisor carries a 16-bit kind and a 32-bit arg.
# READABLE: arg is the handle id. Bytes are waiting in the handle's buffer.
# END: arg is the handle id in bits 15-0 and the terminal code in bits 23-16.
EV_READABLE = 0x4E01
EV_END = 0x4E02

# Supervisor return codes (firmware/runtime/zeniba_supervisor.h).
SV_OK = 0
SV_ERR_STALE = -3
SV_ERR_STOPPING = -4
SV_ERR_FULL = -5

# Owner of transfers that system code opens for itself. It receives no
# events and polls Transfer.result() instead.
SYSTEM = (0xFF, 0)

# Transfer phases. Every phase before END owns at most one DNS request and
# one socket.
NEW = 0
WAIT_LINK = 1
RESOLVING = 2
CONNECTING = 3
HANDSHAKE = 4  # TLS handshake and request write
HEAD = 5
BODY = 6
DRAIN = 7  # all body bytes received, waiting for the owner to read them
END = 8
PHASES = ("new", "wait-link", "resolving", "connecting", "handshake", "head", "body", "drain", "end")

# Association states.
LINK_OFF = 0
LINK_JOINING = 1
LINK_UP = 2
LINK_LOST = 3  # was up, went down; transfers that needed it ended with ERR_LINK; rejoined automatically
LINK_FAILED = 4  # join did not complete; rejoined automatically
LINK_NAMES = ("off", "joining", "up", "lost", "failed")

# HF11: from lost or failed the service joins again by itself, unless system
# code called leave() or shutdown(). Each pause is counted from the moment the
# link entered lost or failed, so from the end of the previous attempt; the
# last one repeats. The sequence restarts when the link is up again.
RETRY_PAUSES_MS = (5000, 15000, 30000, 60000)
JOIN_TIMEOUT_MS = 30000

# Why the last join ended in LINK_FAILED (Service.failure). The port reports
# the driver's status; without it a failure is FAIL_TIMEOUT or FAIL_JOIN.
# FAIL_REJECTED does not prove a wrong key: the driver reports the same
# status for other refusals during the handshake.
FAIL_TIMEOUT = "timeout"  # no answer before the join deadline
FAIL_NOT_FOUND = "not-found"  # no access point with that name answered
FAIL_REJECTED = "rejected"  # the access point refused the join; the key may be wrong
FAIL_NO_ADDRESS = "no-address"  # associated, but no address before the deadline
FAIL_JOIN = "failed"  # the driver reported a failure without a reason
FAIL_RADIO = "radio"  # the port raised while starting the join

# Limits.
MAX_TRANSFERS = 2  # total, across instances; each holds one TLS session
MAX_PER_OWNER = 2
MAX_URL = 256
MAX_HEAD = 2048  # status line plus headers
MAX_HEADERS = 16
MAX_HEADER_VALUE = 128
MIN_BUFFER = 256
MAX_BUFFER = 8192
DEFAULT_BUFFER = 2048
DEFAULT_DEADLINE_MS = 60000
DEFAULT_IDLE_MS = 15000
MAX_DEADLINE_MS = 600000
# Bytes pulled from TLS per poll step. Bounded by free buffer space.
READ_STEP = 512
# Chunked response decoding (Transfer-Encoding: chunked).
MAX_CHUNK_LINE = 64  # chunk-size line with its extensions, CRLF excluded
MAX_TRAILER = 512  # trailer section after the last chunk, CRLFs included
MAX_CHUNKED_BODY = 0x3FFFFFFF  # decoded body; stays a small int on MicroPython
# chunked decoder states
CH_SIZE = 0  # reading a chunk-size line
CH_DATA = 1  # copying chunk data
CH_DATA_END = 2  # expecting the CRLF after chunk data
CH_TRAILER = 3  # reading trailer lines after the 0 chunk
CH_DONE = 4  # the empty line after the trailer was read
# Clock check: TLS needs a set clock. The stock image resets the always-on
# timer to 2021 on every hard reset, so any year before this means unset.
MIN_UTC_YEAR = 2025
# Event delivery retries are bounded by the deadline; END is retried until it
# is accepted or the owner is gone.

# Network time (SET09A, docs/network-time.md): one SNTP query at a time, for
# system code only. The answer is not authenticated.
NTP_PORT = 123
NTP_SIZE = 48  # an SNTP message without extension fields or a MAC
TIME_DEADLINE_MS = 5000  # from query_time() to the answer, the DNS lookup included
# Smallest distance between two lookups. SNTP clients must not ask more often
# (RFC 4330, section 10). It also outlasts the 14 s that the pinned lwIP keeps
# an abandoned lookup in its four-entry table, so repeated queries cannot take
# the entries that transfers need.
TIME_INTERVAL_MS = 15000
TIME_MAX_AGE_MS = 60000  # TimeQuery.utc() answers for this long
TIME_READS = 4  # datagrams taken per poll(), the size of modlwip's queue
MIN_UTC = 1735689600  # 2025-01-01T00:00:00Z, the first second of MIN_UTC_YEAR
MAX_UTC = 4102444799  # 2099-12-31T23:59:59Z
NTP_UNIX = 2208988800  # seconds from 1900 to 1970
# Why a reply was not used. FOREIGN is ignored, because anyone can send it.
# The others answer our cookie, end the query with ERR_PROTOCOL and are its
# detail.
TIME_OK = 0
TIME_FOREIGN = 1  # not 48 bytes, or it does not echo our cookie
TIME_MODE = 2  # not a server reply
TIME_VERSION = 3  # not the version we asked with
TIME_KISS = 4  # stratum 0, kiss of death: the server refuses service
TIME_LEAP = 5  # the server says its clock is not synchronized
TIME_STRATUM = 6  # stratum above 15
TIME_ZERO = 7  # no transmit timestamp
TIME_RANGE = 8  # outside 2025 to 2099


def _end_arg(tid, code):
    return (tid & 0xFFFF) | ((code & 0xFF) << 16)


def end_code(arg):
    return (arg >> 16) & 0xFF


def end_id(arg):
    return arg & 0xFFFF


class NetError(Exception):
    pass


class Transfer:
    """One HTTPS GET owned by one instance (slot, generation).

    Guest-side methods: readinto(), close(), and the read-only properties.
    Everything else belongs to the service on core 0."""

    def __init__(self, svc, tid, owner, host, port, path, buffer, deadline_ms, idle_ms, check_clock, op=None):
        self._svc = svc
        self.id = tid
        self.owner = owner
        # The owner's operation handle (listen()), or None for event delivery.
        self.op = op
        self.host = host
        self.port = port
        self.path = path
        self.check_clock = check_clock
        self.phase = NEW
        self.code = -1
        self.detail = 0
        self.status = 0
        self.headers = {}
        self.length = -1
        self.received = 0  # body bytes taken from TLS
        self.delivered = 0  # body bytes the owner has read
        self.closed = False  # owner called close()
        self.created = svc.port.ticks_ms()
        self.deadline_ms = deadline_ms
        self.idle_ms = idle_ms
        self.progress = self.created
        # Bounded ring. head: next byte for the owner. fill: bytes waiting.
        self._ring = bytearray(buffer)
        self._head = 0
        self._fill = 0
        self._readable_posted = False
        self._end_pending = False
        self._dns = None
        self._sock = None
        self._tls = None
        self._request = None
        self._sent = 0
        self._head_buf = b""
        # Chunked decoding state. chunked stays False for Content-Length
        # bodies, where length is the whole body from the start.
        self.chunked = False
        self._chunk_state = CH_SIZE
        self._chunk_left = 0
        self._line = b""  # partial chunk-size or trailer line
        self._trailer = 0  # trailer bytes accounted, CRLFs included

    # -- guest side ---------------------------------------------------------

    @property
    def ended(self):
        return self.phase == END

    def available(self):
        with self._svc.lock:
            return self._fill

    def readinto(self, buf):
        """Copies waiting body bytes into `buf` and returns the count, 0 when
        nothing is waiting. Raises NetError after close() or when the owner
        is not the caller."""
        svc = self._svc
        svc._check_owner(self)
        with svc.lock:
            if self.closed:
                raise NetError("closed")
            n = min(len(buf), self._fill)
            if n:
                ring = self._ring
                cap = len(ring)
                first = min(n, cap - self._head)
                mv = memoryview(buf)
                mv[0:first] = ring[self._head : self._head + first]
                if first < n:
                    mv[first:n] = ring[0 : n - first]
                self._head = (self._head + n) % cap
                self._fill -= n
                self.delivered += n
            # The owner has looked. The next arrival posts READABLE again.
            self._readable_posted = False
            return n

    def close(self):
        """Ends the transfer if it is still running (code ERR_CANCELLED, no
        event) and forgets the handle. The service releases the socket at its
        next poll. Idempotent: only the first call on a handle the service
        still holds queues it, so the close queue never holds more entries
        than there are live transfers."""
        svc = self._svc
        svc._check_owner(self)
        with svc.lock:
            if self.closed:
                return
            self.closed = True
            if self in svc._transfers:
                svc._closing.append(self)
        # The owner also gives back its operation handle, which drops a
        # completion already queued for it. Only the owner can cancel it;
        # after a close from system code it ends with the instance.
        if self.op is not None and svc.sv.current() is not None:
            svc.sv.cancel(self.op)

    def result(self):
        """(code, detail) once ended, else None."""
        if self.phase != END:
            return None
        return (self.code, self.detail)

    def header(self, name):
        return self.headers.get(name.lower())


class TimeQuery:
    """One SNTP query, from Service.query_time(). System code polls result()
    and then reads utc(). Only Service changes the fields."""

    def __init__(self, svc, host, port):
        self._svc = svc
        self.host = host
        self.port = port
        self.phase = NEW  # then RESOLVING, HEAD (waiting for the reply), END
        self.code = -1
        self.detail = 0
        self.created = svc.port.ticks_ms()
        self.rtt_ms = -1  # request sent to reply read: the bound on the error of utc()
        self.ignored = 0  # datagrams that did not answer this query
        self.expired = False
        self._dns = None
        self._sock = None
        self._cookie = b""
        self._sent = 0
        self._utc = 0  # server transmit time: whole seconds, then milliseconds
        self._ms = 0
        self._read = 0  # ticks when the reply was read

    def result(self):
        """(code, detail) once ended, else None."""
        if self.phase != END:
            return None
        return (self.code, self.detail)

    def utc(self):
        """Current Unix time in whole seconds: the server's transmit time plus
        the time since the reply was read. None unless the query ended OK, and
        None once the answer is TIME_MAX_AGE_MS old, superseded by another
        query or followed by shutdown()."""
        if self.phase != END or self.code != OK or self.expired:
            return None
        port = self._svc.port
        age = port.ticks_diff(port.ticks_ms(), self._read)
        if not 0 <= age <= TIME_MAX_AGE_MS:
            return None
        return self._utc + (self._ms + age) // 1000

    def cancel(self):
        """Ends a running query with ERR_CANCELLED and releases its lookup and
        socket at once. Does nothing after the end. System code only."""
        self._svc._system_only()
        self._svc._finish_time(self, ERR_CANCELLED, 0)


class Service:
    """Device-owned association and transfer table. Construct once in system
    code with a port and the supervisor interface (`_zeniba` on the badge)."""

    def __init__(self, port, supervisor, lock=None):
        self.port = port
        self.sv = supervisor
        self.lock = lock if lock is not None else port.allocate_lock()
        self.link = LINK_OFF
        self.link_since = port.ticks_ms()
        self.join_deadline = 0
        self.join_ms = 0
        self._left = False  # leave() or shutdown() since the last join(): no automatic retry
        self._retrying = False  # the current join is an automatic retry
        self._retry_n = 0  # automatic retries since the link was last up
        # join(once=True) until the link is up: a failure leaves the radio
        # and is not retried.
        self._once = False
        # The port reported the link down since the current join started.
        # Until then a link that reads up is the previous association, not
        # this join's (the driver can report the old link and address for a
        # while after Port.leave() returns).
        self._seen_down = True
        self._after_leave = False  # port.leave() ran since the last join started
        self.failure = None  # FAIL_* of the last join that failed; None once a join starts
        self.power_save = False  # radio power saving; off unless system code turns it on
        self._config = None
        self._ca = None
        self._transfers = []
        self._closing = []
        self._next_id = 1
        self._time = None  # the last TimeQuery, running or ended
        self._time_asked = None  # ticks of its lookup, until TIME_INTERVAL_MS passed
        self.stats = {
            "opened": 0,
            "ended": [0] * CODES,
            "double_end": 0,  # must stay 0
            "events_posted": 0,
            "events_full": 0,  # retried at the next poll
            "events_stale": 0,  # owner gone: the transfer ends ERR_STOPPED
            "readable_posts": 0,
            "end_posts": 0,
            "sockets_open": 0,
            "sockets_peak": 0,
            "dns_open": 0,
            "buffer_peak": 0,  # largest fill seen in any ring
            "link_lost": 0,
            "joins": 0,
            "retries": 0,  # automatic rejoins started from lost or failed (HF11)
            "poll_max_us": 0,
            "refused": 0,  # open() calls refused synchronously
            "close_errors": 0,  # port.close() raised; the socket is released anyway
            "signals": 0,  # operation handles completed (callback delivery)
            "signals_stale": 0,  # handle already stale: the transfer ended silently
            "time_queries": 0,
            "time_ended": [0] * CODES,
        }

    # -- association ---------------------------------------------------------

    def configure(self, config, ca_der):
        """Station credentials and the DER trust anchor. Kept in memory only."""
        self._config = config
        self._ca = ca_der

    def join(self, timeout_ms=JOIN_TIMEOUT_MS, once=False):
        """Starts a station association. Returns at once; poll() tracks it.
        Only system code may call this. Running transfers keep their socket
        until poll() sees the link drop. Clears a previous leave(), so a later
        loss or failure is retried automatically.

        once: a single attempt. If this join fails or times out, the radio
        is left and nothing retries it, as after leave(). Once the link has
        been up, a later loss is retried like any other."""
        if self._config is None:
            raise NetError("not configured")
        self._left = False
        self._retrying = False
        self._retry_n = 0
        self._once = once
        self._start_join(timeout_ms)

    def _start_join(self, timeout_ms):
        self._end_time(ERR_LINK, self.link)  # it belongs to the old association
        # After a leave, a link that still reads up belongs to the network
        # just left. Read before port.join(), which in a test port can bring
        # the link up at once.
        self._seen_down = not (self._after_leave and self.port.link_up())
        self._after_leave = False
        self.failure = None
        self.port.join(self._config)
        self.stats["joins"] += 1
        self._set_link(LINK_JOINING)
        self.join_deadline = self.port.ticks_add(self.port.ticks_ms(), timeout_ms)

    def _failure(self, timed_out):
        """FAIL_* for a join that is ending now, from the driver's status if
        the port reports one."""
        status = None
        js = getattr(self.port, "join_status", None)
        if js is not None:
            try:
                status = js()
            except Exception:  # noqa: BLE001 - the reason is optional
                status = None
        if status == -3:
            return FAIL_REJECTED
        if status == -2:
            return FAIL_NOT_FOUND
        if status == -1:
            return FAIL_JOIN
        if timed_out:
            return FAIL_NO_ADDRESS if status == 2 else FAIL_TIMEOUT
        return FAIL_JOIN

    def network(self):
        """The SSID the service is configured for (joining, up or being
        retried), or None. System code only; never log it."""
        cfg = self._config
        return None if cfg is None else cfg.get("ssid")

    def details(self):
        """{"rssi", "ip"} of the association while the link is up, each None
        when the port cannot tell. Both None while the link is not up."""
        out = {"rssi": None, "ip": None}
        if self.link != LINK_UP:
            return out
        for name in ("rssi", "ip"):
            fn = getattr(self.port, name, None)
            if fn is not None:
                try:
                    out[name] = fn()
                except Exception:  # noqa: BLE001 - optional
                    pass
        return out

    def set_power_save(self, on):
        """Turns radio power saving on or off: now, if the port can, and at
        every later join. Off by default. Returns the new setting."""
        self.power_save = bool(on)
        fn = getattr(self.port, "set_power_save", None)
        if fn is not None:
            fn(self.power_save)
        return self.power_save

    def live_transfers(self):
        """Transfers that have neither ended nor been closed: what a change
        of network would interrupt."""
        with self.lock:
            return len([t for t in self._transfers if not t.closed and t.phase != END])

    def leave(self):
        """Ends the association and stops automatic rejoining until the next
        join(). Keeps the link state and the configuration. Transfers that
        are running end with ERR_LINK at the next poll(), a time query now."""
        self._left = True
        self._port_leave()

    def _port_leave(self):
        self._end_time(ERR_LINK, self.link)
        self._after_leave = True
        self.port.leave()

    def _set_link(self, state):
        if state != self.link:
            self.link = state
            self.link_since = self.port.ticks_ms()

    def _poll_link(self, now):
        port = self.port
        up = port.link_up()
        if self.link == LINK_JOINING:
            if not up:
                self._seen_down = True
            if up and self._seen_down:
                # Before _set_link(), which restarts link_since.
                self.join_ms = port.ticks_diff(now, self.link_since)
                self._retry_n = 0
                self._once = False
                self._set_link(LINK_UP)
            else:
                timed_out = port.ticks_diff(self.join_deadline, now) <= 0
                if timed_out or (not up and port.join_failed()):
                    self.failure = self._failure(timed_out)
                    # A first join leaves the radio. A retry does not, so the
                    # driver's own recovery keeps running until the next
                    # retry, which leaves right before it joins. A single
                    # attempt (once) is not retried at all.
                    if not self._retrying:
                        self._port_leave()
                    if self._once:
                        self._once = False
                        self._left = True
                    self._set_link(LINK_FAILED)
        elif self.link == LINK_UP:
            if not up:
                self.stats["link_lost"] += 1
                self._set_link(LINK_LOST)
        elif self.link == LINK_LOST or self.link == LINK_FAILED:
            if up:
                # The driver rejoined by itself. No join, no counter moves.
                self._retry_n = 0
                self._set_link(LINK_UP)
            elif self._config is not None and not self._left:
                pause = RETRY_PAUSES_MS[min(self._retry_n, len(RETRY_PAUSES_MS) - 1)]
                if port.ticks_diff(now, self.link_since) >= pause:
                    self._retry()

    def _retry(self):
        # Never raises: poll() must go on to step the transfers.
        self._retry_n += 1
        self.stats["retries"] += 1
        self._retrying = True
        try:
            self._port_leave()
            self._start_join(JOIN_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 - the attempt failed, the next pause applies
            self.failure = FAIL_RADIO
            self.link = LINK_FAILED
            self.link_since = self.port.ticks_ms()

    # -- guest API -----------------------------------------------------------

    def _check_owner(self, t):
        cur = self.sv.current()
        if cur is not None and cur != t.owner:
            raise NetError("not the owner")

    def open(self, url, buffer=DEFAULT_BUFFER, deadline_ms=DEFAULT_DEADLINE_MS, idle_ms=DEFAULT_IDLE_MS,
             owner=None, check_clock=True, callback=None):
        """Queues an HTTPS GET and returns its Transfer. The owner is the
        calling instance. System code may name an owner explicitly. Raises
        ValueError for a bad argument and NetError when no handle is free;
        neither creates a transfer. Everything after this returns through
        exactly one END event, or no event for close() and stop.

        With `callback`, the transfer reports through an operation handle
        instead of events: Transfer.op is a listen() handle of the calling
        instance, and the runtime calls callback(ctx, handle) after each
        completion. Only an instance can pass a callback."""
        cur = self.sv.current()
        if cur is None:
            if owner is None:
                raise ValueError("system code must name an owner")
            if callback is not None:
                raise ValueError("only an instance can listen")
            cur = owner
        elif owner is not None and owner != cur:
            raise ValueError("an instance cannot open for another")
        host, port, path = parse_url(url)
        if not MIN_BUFFER <= buffer <= MAX_BUFFER:
            raise ValueError("buffer")
        if not 0 < deadline_ms <= MAX_DEADLINE_MS or not 0 < idle_ms <= deadline_ms:
            raise ValueError("deadline")
        op = None
        if callback is not None:
            # Taken first, so poll() never sees this transfer without its
            # handle. RuntimeError when the instance's table is full.
            try:
                op = self.sv.listen(callback)
            except RuntimeError as e:
                self.stats["refused"] += 1
                raise NetError("no free operation handle: %s" % e)
        # Appending to _transfers publishes the transfer to poll(). Until
        # then nothing else refers to it, so any exception before that point,
        # NetError, MemoryError from the ring or the list, or anything else,
        # gives back the handle and its callback root and leaves no transfer.
        published = False
        try:
            with self.lock:
                live = [t for t in self._transfers if not t.closed]
                mine = [t for t in live if t.owner == cur]
                if len(self._transfers) >= MAX_TRANSFERS or len(mine) >= MAX_PER_OWNER:
                    self.stats["refused"] += 1
                    raise NetError("no free transfer handle")
                tid = self._allocate_id()
                t = Transfer(self, tid, cur, host, port, path, buffer, deadline_ms, idle_ms, check_clock, op)
                self._transfers.append(t)
                published = True
                self.stats["opened"] += 1
        finally:
            if not published and op is not None:
                self.sv.cancel(op)
        return t

    def transfer(self, tid):
        """The caller's transfer with id `tid`, or None."""
        cur = self.sv.current()
        with self.lock:
            for t in self._transfers:
                if t.id == tid and (cur is None or t.owner == cur) and not t.closed:
                    return t
        return None

    def _allocate_id(self):
        used = [t.id for t in self._transfers]
        while True:
            tid = self._next_id
            self._next_id = (self._next_id % 0xFFFF) + 1
            if tid not in used:
                return tid

    # -- network time --------------------------------------------------------

    def _system_only(self):
        if self.sv.current() is not None:
            raise NetError("system code only")

    def time_wait_ms(self):
        """Milliseconds until query_time() accepts another query, 0 when only
        a running query can still refuse it."""
        if self._time_asked is None:
            return 0
        port = self.port
        left = TIME_INTERVAL_MS - port.ticks_diff(port.ticks_ms(), self._time_asked)
        return max(0, left)

    def query_time(self, host, port=NTP_PORT):
        """Starts one SNTP query and returns its TimeQuery. poll() runs it:
        one lookup, one datagram, no retry. It ends within TIME_DEADLINE_MS
        and at once when the link is not up. Never sets a clock. System code
        on core 0 only. Raises ValueError for a bad host or port, NetError
        from a guest callback, while a query runs, or while time_wait_ms()
        is not 0."""
        self._system_only()
        if isinstance(host, str):
            host = host.lower()
        _check_host(host)
        if not 0 < port < 65536:
            raise ValueError("port")
        if self._time is not None and self._time.phase != END:
            raise NetError("a time query is running")
        if self.time_wait_ms():
            raise NetError("too soon after the last time query")
        q = TimeQuery(self, host, port)
        if self._time is not None:
            self._time.expired = True
        self._time = q
        self.stats["time_queries"] += 1
        return q

    def _poll_time(self):
        # time_wait_ms() and utc() compare ticks, which wrap after days. Both
        # references are dropped here long before that.
        if self._time_asked is not None and not self.time_wait_ms():
            self._time_asked = None
        q = self._time
        if q is None:
            return
        if q.phase == END:
            if q.code != OK or q.utc() is None:
                q.expired = True
                self._time = None
            return
        try:
            # Not poll()'s `now`: a TLS step may have taken long since.
            self._step_time(q, self.port.ticks_ms())
        except Exception as e:  # noqa: BLE001 - classify, never leak
            detail = e.args[0] if isinstance(e, OSError) and e.args else 0
            if isinstance(e, MemoryError):
                detail = 0xFFFF
            self._finish_time(q, ERR_DNS if q.phase == RESOLVING else ERR_IO,
                              abs(detail) if isinstance(detail, int) else 0)

    def _step_time(self, q, now):
        port = self.port
        if self.link != LINK_UP or self._left:
            self._finish_time(q, ERR_LINK, self.link)
            return
        if port.ticks_diff(now, q.created) >= TIME_DEADLINE_MS:
            self._finish_time(q, ERR_TIMEOUT, q.phase)
            return
        if q.phase == NEW:
            q.phase = RESOLVING
            q._dns = port.dns_start(q.host)
            self._count_dns(1)
            self._time_asked = now
        if q.phase == RESOLVING:
            status, addr = port.dns_poll(q._dns)
            if status == 0:
                return
            q._dns = None
            self._count_dns(-1)
            if status < 0:
                self._finish_time(q, ERR_DNS, -status)
                return
            q.phase = HEAD
            q._sock = port.udp_open(addr, q.port)
            self._count_socket(1)
            # Random bits instead of our clock. The server only copies them
            # back, and a sender that did not see the request cannot.
            q._cookie = port.random(8)
            q._sent = port.ticks_ms()
            # 0x23: leap 0, version 4, mode 3 (client).
            if port.udp_send(q._sock, b"\x23" + bytes(39) + q._cookie) != NTP_SIZE:
                self._finish_time(q, ERR_IO, 0)
                return
        for _ in range(TIME_READS):
            # One byte more than a valid reply, so a longer one shows.
            got = port.udp_recv(q._sock, NTP_SIZE + 1)
            if got is None:
                return
            data, from_server = got
            reason, utc, ms = parse_time(data, q._cookie) if from_server else (TIME_FOREIGN, 0, 0)
            if reason == TIME_FOREIGN:
                q.ignored += 1
                continue
            if reason != TIME_OK:
                self._finish_time(q, ERR_PROTOCOL, reason)
                return
            q._read = port.ticks_ms()
            q.rtt_ms = port.ticks_diff(q._read, q._sent)
            q._utc = utc
            q._ms = ms
            self._finish_time(q, OK, 0)
            return

    def _end_time(self, code, detail):
        if self._time is not None:
            self._finish_time(self._time, code, detail)

    def _finish_time(self, q, code, detail):
        """The only way a time query ends. Never raises: leave(), join() and
        shutdown() go on after it."""
        if q.phase == END:
            return
        dns, sock = q._dns, q._sock
        q._dns = None
        q._sock = None
        q.phase = END
        q.code = code
        q.detail = detail
        self.stats["time_ended"][code] += 1
        if dns is not None:
            self._count_dns(-1)
            try:
                self.port.dns_cancel(dns)
            except Exception:  # noqa: BLE001
                self.stats["close_errors"] += 1
        if sock is not None:
            self._count_socket(-1)
            try:
                self.port.close(sock)
            except Exception:  # noqa: BLE001
                self.stats["close_errors"] += 1

    # -- system side ---------------------------------------------------------

    def instance_stopped(self, slot, generation):
        """Called by system code for each stopped notice. Ends that instance's
        transfers with ERR_STOPPED and forgets them."""
        with self.lock:
            victims = [t for t in self._transfers if t.owner == (slot, generation)]
        for t in victims:
            self._finish(t, ERR_STOPPED, 0)
            self._forget(t)

    def shutdown(self):
        """Ends every transfer (ERR_SHUTDOWN, no event) and leaves the
        association. Used at the end of an experiment and before a soft reset."""
        self._end_time(ERR_SHUTDOWN, 0)
        if self._time is not None:
            self._time.expired = True  # poll() no longer ages it
        with self.lock:
            victims = list(self._transfers)
        for t in victims:
            self._finish(t, ERR_SHUTDOWN, 0)
            self._forget(t)
        self._left = True
        self._port_leave()
        self._set_link(LINK_OFF)

    def active(self):
        with self.lock:
            return len(self._transfers)

    def poll(self):
        """One non-blocking step for the link and every transfer. Call from
        system code on core 0, outside any callback, as often as possible."""
        port = self.port
        t0 = port.ticks_us()
        now = port.ticks_ms()
        self._poll_link(now)
        with self.lock:
            closing = self._closing
            self._closing = []
            transfers = list(self._transfers)
        for t in closing:
            self._finish(t, ERR_CANCELLED, 0)
            self._forget(t)
        for t in transfers:
            if t.closed:
                continue
            if not self._owner_alive(t):
                # Ends a running transfer silently, forgets an ended one.
                self._finish(t, ERR_STOPPED, 0)
                self._forget(t)
                continue
            if t.phase != END:
                try:
                    self._step(t, now)
                except Exception as e:  # noqa: BLE001 - classify, never leak
                    code, detail = port.classify(e, t.phase)
                    self._finish(t, code, detail)
            self._deliver(t)
        self._poll_time()
        took = port.ticks_diff_us(port.ticks_us(), t0)
        if took > self.stats["poll_max_us"]:
            self.stats["poll_max_us"] = took

    def _owner_alive(self, t):
        if t.owner == SYSTEM:
            return True
        slot, generation = t.owner
        return self.sv.occupant(slot) == generation

    def _forget(self, t):
        # Keeps _closing a subset of _transfers, so it holds at most
        # MAX_TRANSFERS entries whatever order close() and core 0 run in.
        with self.lock:
            if t in self._transfers:
                self._transfers.remove(t)
            if t in self._closing:
                self._closing.remove(t)

    def _timed_out(self, t, now):
        port = self.port
        if port.ticks_diff(now, t.created) >= t.deadline_ms:
            return True
        # Idle time counts only while the service waits for the network. A
        # full buffer waits for the owner and is bounded by the deadline.
        if t._fill >= len(t._ring) or t.phase == DRAIN:
            t.progress = now
            return False
        return port.ticks_diff(now, t.progress) >= t.idle_ms

    def _step(self, t, now):
        port = self.port
        if t.phase == NEW:
            if t.check_clock and port.utc_year() < MIN_UTC_YEAR:
                self._finish(t, ERR_CLOCK, port.utc_year())
                return
            t.phase = WAIT_LINK
        if self._timed_out(t, now):
            self._finish(t, ERR_TIMEOUT, t.phase)
            return
        if t.phase == WAIT_LINK:
            if self.link == LINK_UP:
                t._dns = port.dns_start(t.host)
                self._count_dns(1)
                t.phase = RESOLVING
                t.progress = now
            elif self.link != LINK_JOINING:
                self._finish(t, ERR_LINK, self.link)
                return
            else:
                return
        # From here on the transfer needs the association.
        if self.link != LINK_UP:
            self._finish(t, ERR_LINK, self.link)
            return
        if t.phase == RESOLVING:
            status, addr = port.dns_poll(t._dns)
            if status == 0:
                return
            t._dns = None
            self._count_dns(-1)
            if status < 0:
                self._finish(t, ERR_DNS, -status)
                return
            t._sock = port.connect(addr, t.port)
            self._count_socket(1)
            t.phase = CONNECTING
            t.progress = now
        if t.phase == CONNECTING:
            if not port.connected(t._sock):
                return
            # From here on a failure is a TLS failure, wrap_tls() included.
            t.phase = HANDSHAKE
            t._tls = port.wrap_tls(t._sock, t.host, self._ca)
            t._request = (
                "GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: ZenibaOS-P07\r\n"
                "Accept-Encoding: identity\r\nConnection: close\r\n\r\n" % (t.path, t.host)
            ).encode()
            t._sent = 0
            t.progress = now
        if t.phase == HANDSHAKE and t._request is not None:
            while t._sent < len(t._request):
                n = port.send(t._tls, t._request[t._sent :])
                if n is None:
                    return
                t._sent += n
                t.progress = now
            t._request = None
            t.phase = HEAD
        if t.phase == HEAD:
            if not self._read_head(t, now):
                return
        if t.phase == BODY:
            self._read_body(t, now)
        if t.phase == DRAIN:
            with self.lock:
                drained = t._fill == 0
            if drained:
                self._finish(t, OK, t.received)

    def _read_head(self, t, now):
        port = self.port
        while True:
            # Bytes after the head go to the empty ring, so never take more
            # than it holds.
            chunk = port.recv(t._tls, min(MAX_HEAD + 1 - len(t._head_buf), len(t._ring)))
            if chunk is None:
                return False
            if not chunk:
                self._finish(t, ERR_TRUNCATED, len(t._head_buf))
                return False
            t.progress = now
            t._head_buf += chunk
            end = t._head_buf.find(b"\r\n\r\n")
            if end < 0:
                if len(t._head_buf) > MAX_HEAD:
                    self._finish(t, ERR_PROTOCOL, 1)
                    return False
                continue
            head = t._head_buf[:end]
            rest = t._head_buf[end + 4 :]
            t._head_buf = b""
            code, detail = self._parse_head(t, head)
            if code != OK:
                self._finish(t, code, detail)
                return False
            t.phase = BODY
            if t.chunked:
                # The head read never takes more than the ring holds, and
                # decoding never produces more bytes than it consumes, so
                # the bytes after the head fit.
                if rest:
                    code, detail = self._feed_chunked(t, rest)
                    if code != OK:
                        self._finish(t, code, detail)
                        return False
                    if t._chunk_state == CH_DONE:
                        self._close_socket(t)
                        t.phase = DRAIN
                return True
            if rest:
                self._push(t, rest)
            if t.received >= t.length:
                self._close_socket(t)
                t.phase = DRAIN
            return True

    def _parse_head(self, t, head):
        """`head` is every byte before the first CRLF CRLF. The whole head is
        checked as octets before any field is interpreted or stored. Lines
        end only at CRLF. A lone CR or LF, another control byte or a
        non-ASCII byte anywhere in the head ends the transfer with protocol,
        because a parser that splits lines on a bare LF would see a header
        boundary, and maybe a Content-Length or Transfer-Encoding, that this
        one does not."""
        lines = head.split(b"\r\n")
        for line in lines:
            if not _is_text(line):
                return ERR_PROTOCOL, 2
        status = lines[0]
        # Only "HTTP/1.0" or "HTTP/1.1", one space, three digits, then the
        # end of the line or one space and a reason phrase.
        if status[:9] not in (b"HTTP/1.0 ", b"HTTP/1.1 "):
            return ERR_PROTOCOL, 3
        if len(status) < 12 or not _is_digits(status[9:12]) or (len(status) > 12 and status[12] != 0x20):
            return ERR_PROTOCOL, 4
        t.status = int(status[9:12])
        if t.status != 200:
            return ERR_HTTP, t.status
        # Framing comes from every header line, before the capped copy below
        # drops or shortens anything. Two framings are accepted: a single
        # Content-Length, or Transfer-Encoding: chunked alone on HTTP/1.1.
        fields = []
        length = -1
        te = 0  # Transfer-Encoding headers seen
        chunked = False
        for raw in lines[1:]:
            line = raw.decode()  # ASCII, checked above
            i = line.find(":")
            # No folded lines, and no space between the name and the colon.
            if i <= 0 or not _is_token(line[:i]):
                return ERR_PROTOCOL, 5
            name = line[:i].lower()
            value = line[i + 1 :].strip(" \t")
            if name == "transfer-encoding":
                # The decision waits for every line; only "chunked" survives.
                te += 1
                if value.lower() == "chunked":
                    chunked = True
                continue
            if name == "content-encoding" and value.lower() != "identity":
                return ERR_PROTOCOL, 7
            if name == "content-length":
                n = _parse_length(value)
                if n < 0:
                    return ERR_PROTOCOL, 9
                if length >= 0 and n != length:
                    return ERR_PROTOCOL, 10
                length = n
            fields.append((name, value))
        if te:
            # RFC 9112: chunked is the only accepted transfer coding, only
            # with HTTP/1.1 framing (a 1.0 message with Transfer-Encoding
            # has faulty framing), and never together with Content-Length
            # (section 6.3).
            if te != 1 or not chunked or not status.startswith(b"HTTP/1.1"):
                return ERR_PROTOCOL, 6
            if length >= 0:
                return ERR_PROTOCOL, 11
            t.chunked = True  # t.length stays -1 until the last chunk
        else:
            if length < 0:
                return ERR_PROTOCOL, 8
            t.length = length
        # Diagnostic copy for header(). It never decides framing.
        for name, value in fields:
            if name in t.headers or len(t.headers) < MAX_HEADERS:
                t.headers[name] = value[:MAX_HEADER_VALUE]
        return OK, 0

    def _read_body(self, t, now):
        if t.chunked:
            self._read_chunked_body(t, now)
            return
        port = self.port
        while t.received < t.length:
            with self.lock:
                free = len(t._ring) - t._fill
            if free == 0:
                return  # backpressure: leave the bytes in TLS/lwIP
            want = min(free, READ_STEP, t.length - t.received)
            chunk = port.recv(t._tls, want)
            if chunk is None:
                return
            if not chunk:
                self._finish(t, ERR_TRUNCATED, t.received)
                return
            t.progress = now
            self._push(t, chunk)
        self._close_socket(t)
        t.phase = DRAIN

    def _read_chunked_body(self, t, now):
        """The body of a chunked response: pull bounded amounts, decode, and
        push only chunk data into the ring. Ends at the terminating 0 chunk
        and its trailer; EOF before that is ERR_TRUNCATED."""
        port = self.port
        while t._chunk_state != CH_DONE:
            with self.lock:
                free = len(t._ring) - t._fill
            if free == 0:
                return  # backpressure: leave the bytes in TLS/lwIP
            want = min(free, READ_STEP)
            chunk = port.recv(t._tls, want)
            if chunk is None:
                return
            if not chunk:
                self._finish(t, ERR_TRUNCATED, t.received)
                return
            t.progress = now
            code, detail = self._feed_chunked(t, chunk)
            if code != OK:
                self._finish(t, code, detail)
                return
        self._close_socket(t)
        t.phase = DRAIN

    def _feed_chunked(self, t, data):
        """Pushes the chunk data in `data` into the ring, keeping the decoder
        state across calls. Returns (OK, 0) unless the framing is bad; bytes
        after the empty trailer line are ignored."""
        i = 0
        n = len(data)
        while i < n and t._chunk_state != CH_DONE:
            if t._chunk_state == CH_DATA:
                take = min(t._chunk_left, n - i)
                self._push(t, data[i : i + take])
                i += take
                t._chunk_left -= take
                if t._chunk_left == 0:
                    t._chunk_state = CH_DATA_END
                    t._line = b""
            elif t._chunk_state == CH_DATA_END:
                take = min(2 - len(t._line), n - i)
                t._line += data[i : i + take]
                i += take
                if not b"\r\n".startswith(t._line):
                    return ERR_PROTOCOL, 14  # not the CRLF after the chunk
                if t._line == b"\r\n":
                    t._line = b""
                    t._chunk_state = CH_SIZE
            else:
                # CH_SIZE or CH_TRAILER: accumulate to the LF.
                j = data.find(b"\n", i)
                if j < 0:
                    t._line += data[i:]
                    i = n
                    if t._chunk_state == CH_SIZE:
                        if len(t._line) > MAX_CHUNK_LINE + 1:
                            return ERR_PROTOCOL, 13
                    elif t._trailer + len(t._line) > MAX_TRAILER:
                        return ERR_PROTOCOL, 15
                    break
                t._line += data[i:j]
                i = j + 1
                line = t._line
                t._line = b""
                if not line.endswith(b"\r"):
                    # A bare LF is not a line end (RFC 9112 section 2.2).
                    return ERR_PROTOCOL, 12 if t._chunk_state == CH_SIZE else 15
                line = line[:-1]
                if t._chunk_state == CH_SIZE:
                    if len(line) > MAX_CHUNK_LINE:
                        return ERR_PROTOCOL, 13
                    if not _is_text(line):
                        return ERR_PROTOCOL, 12  # also rejects a bare CR
                    size_text = line.split(b";", 1)[0].rstrip(b" \t")
                    if not _is_hex(size_text):
                        return ERR_PROTOCOL, 12
                    size = int(size_text, 16)
                    if t.received + size > MAX_CHUNKED_BODY:
                        return ERR_PROTOCOL, 16
                    if size == 0:
                        t._chunk_state = CH_TRAILER
                        t._trailer = 0
                    else:
                        t._chunk_left = size
                        t._chunk_state = CH_DATA
                    # Extensions after ";" are ignored; only _is_text applies.
                else:
                    t._trailer += len(line) + 2
                    if t._trailer > MAX_TRAILER or not _is_text(line):
                        return ERR_PROTOCOL, 15
                    if not line:
                        # Trailer fields are ignored; the empty line ends it.
                        t._chunk_state = CH_DONE
                        t.length = t.received
        return OK, 0

    def _push(self, t, data):
        n = len(data)
        if not t.chunked and t.received + n > t.length:
            n = t.length - t.received
            data = data[:n]
        with self.lock:
            ring = t._ring
            cap = len(ring)
            if n > cap - t._fill:
                raise NetError("ring overflow")  # cannot happen, reads are bounded
            tail = (t._head + t._fill) % cap
            first = min(n, cap - tail)
            ring[tail : tail + first] = data[:first]
            if first < n:
                ring[0 : n - first] = data[first:]
            t._fill += n
            if t._fill > self.stats["buffer_peak"]:
                self.stats["buffer_peak"] = t._fill
        t.received += n

    def _deliver(self, t):
        """Posts at most one READABLE and the END event. A full queue is
        retried at the next poll. A stale owner ends the transfer silently."""
        if t.closed:
            return
        if t.owner == SYSTEM:
            t._end_pending = False
            return
        if t.phase != END:
            with self.lock:
                want = t._fill > 0 and not t._readable_posted
            if want:
                rc = self._notify(t, EV_READABLE, t.id)
                if rc == SV_OK:
                    with self.lock:
                        t._readable_posted = True
                    self.stats["readable_posts"] += 1
                elif rc in (SV_ERR_STALE, SV_ERR_STOPPING):
                    self._finish(t, ERR_STOPPED, 0)
                    self._forget(t)
            return
        if t._end_pending:
            rc = self._notify(t, EV_END, _end_arg(t.id, t.code))
            if rc == SV_OK:
                t._end_pending = False
                self.stats["end_posts"] += 1
            elif rc in (SV_ERR_STALE, SV_ERR_STOPPING):
                t._end_pending = False
                self._forget(t)

    def _notify(self, t, kind, arg):
        """Tells the owner: an event, or a completion of its operation handle.
        A completion never reports FULL: the runtime merges completions and
        retries its own post when the instance's queue is full."""
        if t.op is None:
            slot, generation = t.owner
            return self._post(slot, generation, kind, arg)
        if self.sv.signal(t.op):
            self.stats["events_posted"] += 1
            self.stats["signals"] += 1
            return SV_OK
        # The handle went stale: the owner cancelled it or stopped.
        self.stats["events_stale"] += 1
        self.stats["signals_stale"] += 1
        return SV_ERR_STALE

    def _post(self, slot, generation, kind, arg):
        rc = self.sv.post(slot, generation, kind, arg)
        if rc == SV_OK:
            self.stats["events_posted"] += 1
        elif rc == SV_ERR_FULL:
            self.stats["events_full"] += 1
        elif rc in (SV_ERR_STALE, SV_ERR_STOPPING):
            self.stats["events_stale"] += 1
        return rc

    def _count_socket(self, d):
        s = self.stats
        s["sockets_open"] += d
        if s["sockets_open"] > s["sockets_peak"]:
            s["sockets_peak"] = s["sockets_open"]

    def _count_dns(self, d):
        self.stats["dns_open"] += d

    def _close_socket(self, t):
        """Closes the TLS object, then the raw socket under it. Closing TLS
        normally closes the socket it wraps, but after a failed asynchronous
        handshake the pinned modtls has already dropped its reference to the
        socket, and its close() no longer reaches it. The service holds its
        own reference from connect() and closes it here in every case. Both
        closes are idempotent in the ports; the count drops once per socket.
        A failing close is counted and never stops the release."""
        port = self.port
        tls, sock = t._tls, t._sock
        t._tls = None
        t._sock = None
        if tls is not None:
            try:
                port.close(tls)
            except Exception:  # noqa: BLE001 - release the socket regardless
                self.stats["close_errors"] += 1
        if sock is not None:
            try:
                port.close(sock)
            except Exception:  # noqa: BLE001
                self.stats["close_errors"] += 1
            self._count_socket(-1)

    def _finish(self, t, code, detail):
        """The only way a transfer ends. Releases DNS, socket, TLS and the
        buffer, records the code and queues END unless the end is silent."""
        if t.phase == END:
            if code not in SILENT:
                self.stats["double_end"] += 1
            return
        if t._dns is not None:
            self.port.dns_cancel(t._dns)
            t._dns = None
            self._count_dns(-1)
        self._close_socket(t)
        with self.lock:
            t.phase = END
            t.code = code
            t.detail = detail
            t._fill = 0
            t._head = 0
            t._ring = bytearray(0)
            t._end_pending = code not in SILENT and not t.closed
        self.stats["ended"][code] += 1


_TCHAR = "!#$%&'*+-.^_`|~"
MAX_LENGTH_DIGITS = 10


def _is_token(name):
    """RFC 9110 token: a header name with no spaces or controls."""
    if not name:
        return False
    for c in name:
        if not (("a" <= c <= "z") or ("A" <= c <= "Z") or ("0" <= c <= "9") or c in _TCHAR):
            return False
    return True


def _is_text(line):
    """True when every byte is visible ASCII, a space or a tab. CR, LF, NUL,
    the other controls, DEL and bytes above 0x7E are not allowed."""
    for b in line:
        if b != 0x09 and not 0x20 <= b <= 0x7E:
            return False
    return True


def _is_digits(b):
    for c in b:
        if not 0x30 <= c <= 0x39:
            return False
    return True


def _is_hex(b):
    """True when b is 1 or more ASCII hex digits."""
    if not b:
        return False
    for c in b:
        if not (0x30 <= c <= 0x39 or 0x61 <= c <= 0x66 or 0x41 <= c <= 0x46):
            return False
    return True


def _parse_length(value):
    """Content-Length value -> int, or -1 unless it is 1 to 10 ASCII digits.
    Lists, signs, spaces and longer values are ambiguous and rejected."""
    if not 0 < len(value) <= MAX_LENGTH_DIGITS:
        return -1
    for c in value:
        if not "0" <= c <= "9":
            return -1
    return int(value)


def parse_time(data, cookie):
    """An SNTP reply to a request that carried `cookie` -> (reason, Unix
    seconds, milliseconds). The seconds mean something only with TIME_OK."""
    if len(data) != NTP_SIZE or data[24:32] != cookie:
        return TIME_FOREIGN, 0, 0
    if data[0] & 7 != 4:
        return TIME_MODE, 0, 0
    if (data[0] >> 3) & 7 != 4:
        return TIME_VERSION, 0, 0
    # Before the leap check: a kiss of death usually carries leap 3 too.
    if data[1] == 0:
        return TIME_KISS, 0, 0
    if data[0] >> 6 == 3:
        return TIME_LEAP, 0, 0
    if data[1] > 15:
        return TIME_STRATUM, 0, 0
    seconds = int.from_bytes(data[40:44], "big")
    fraction = int.from_bytes(data[44:48], "big")
    if seconds == 0 and fraction == 0:
        return TIME_ZERO, 0, 0
    # The 32-bit seconds wrap on 2036-02-07. 2025 to 2099 is shorter than one
    # era, so at most one era puts the value in range.
    utc = seconds - NTP_UNIX
    if utc < MIN_UTC:
        utc += 1 << 32
    if utc > MAX_UTC:
        return TIME_RANGE, 0, 0
    return TIME_OK, utc, (fraction * 1000) >> 32


def _check_host(host):
    if not isinstance(host, str) or not 0 < len(host) <= 253:
        raise ValueError("host")
    for c in host:
        if not (("a" <= c <= "z") or ("0" <= c <= "9") or c in ".-"):
            raise ValueError("host")


def parse_url(url):
    """https://host[:port]/path -> (host, port, path). Raises ValueError."""
    if not isinstance(url, str) or len(url) > MAX_URL:
        raise ValueError("url")
    prefix = "https://"
    if not url.startswith(prefix):
        raise ValueError("only https:// URLs")
    rest = url[len(prefix) :]
    i = rest.find("/")
    if i < 0:
        hostport, path = rest, "/"
    else:
        hostport, path = rest[:i], rest[i:]
    port = 443
    if hostport.startswith("["):
        raise ValueError("IPv6 literals are not supported")
    j = hostport.find(":")
    if j >= 0:
        try:
            port = int(hostport[j + 1 :])
        except ValueError:
            raise ValueError("port")
        hostport = hostport[:j]
    if not 0 < port < 65536:
        raise ValueError("port")
    host = hostport.lower()
    _check_host(host)
    for c in path:
        if ord(c) <= 0x20 or ord(c) >= 0x7F:
            raise ValueError("path")
    return host, port, path
