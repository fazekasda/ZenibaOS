# SPDX-License-Identifier: Apache-2.0
"""Host-side WebSocket soak bench for the N85 laptop run.

Drives a live WebSocket endpoint from the host and checks what comes back: the
N73 example's `/ws` route, or any endpoint with the same echo contract. Only
ws:// connections to the URL given on the command line are opened. The bench
does not reach the badge's radio, flash, firmware or Wi-Fi settings.

Contract (N85 defaults):

* Each of four logical peers sends one 256-byte message per second, alternating
  text and binary, for --soak-seconds (default 600). That is 256 payload bytes
  per second per peer, sent by the host clock.
* Five 2048-byte bursts leave all healthy peers at one scheduled instant. Their
  send skew is reported.
* Every healthy message must be echoed back byte for byte, in send order, on
  the same logical connection. No message may stay unanswered longer than the
  health limit (--health-limit, default 5 s), measured from its send.
* Peer 4 is a stalled reader. It reads nothing for --stall-hold seconds (default
  60) while the others keep going. Healthy messages sent during the stall must
  still meet the health limit. The endpoint should close the stalled peer.
* A fifth connection opened one second into the stall must get HTTP 503 and
  must not evict an existing peer.
* --cycles (default 100) connect, echo and close cycles run first, each on its
  own connection.

Health is a pass/fail property of each message. Inter-echo spacing (the gap
between arrivals on one peer) is reported as information and is not a stall.
Send-to-echo latencies over --investigate-ms (default 100) are investigation
flags: they are listed separately and never change the verdict. No baseline is
compared; the threshold is absolute.

Timing is measured on the host clock. A send time is the moment the bench
starts writing the frame; an echo time is the moment its reader returns. The
figures therefore include host scheduling and the network path, and they do not
include the badge's own polling cadence, which this bench cannot see.

Server-originated messages (for example the N73 app's `tick N` text) are counted
as foreign and never fail a run.

Logical connections (WebSocket peers this bench opened) and physical
associations (Wi-Fi stations the badge serves) are reported separately. This
host cannot observe associations, so the report says so and counts only the
distinct local addresses it used.

Evidence scope: a loopback endpoint gives client and report validation only.
Backpressure (EAGAIN, the per-peer pending queue, the stall deadline) is never
verified by this bench. A stalled reader that the endpoint closes shows that
closure happened, not why. See tools/hwbench/README.md for what a real run needs.

Standard library only. The command line:

    wsbench.py ws://HOST:PORT/ws [--soak-seconds 600] [--out FILE]

Exit status: 0 when every check passes, 1 when a check fails, 2 for bad
arguments. Investigation flags do not change the exit status.
"""

import argparse
import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import struct
import sys
import threading
import time
from collections import namedtuple
from datetime import datetime, timezone
from urllib.parse import urlsplit

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
# The badge refuses messages above this size (N72); bursts use the limit.
MAX_MESSAGE = 2048
# Largest message this client accepts from the endpoint.
MAX_RECV = 64 * 1024
PEERS = 4
CYCLE_PEER = 255
CLOSE_WAIT = 5.0
REDACTED = "[redacted]"
VALID_CLOSE = set(range(1000, 1004)) | set(range(1007, 1012))
REPORT_LIMIT = 5
# N85 contract values. Any other value is recorded as off_contract.
N85_FRAME_BYTES = 256
N85_RATE_BPS = 256
DEFAULT_HEALTH_LIMIT_S = 5.0
DEFAULT_INVESTIGATE_MS = 100.0


class ProtocolError(Exception):
    """The endpoint broke RFC 6455 or the echo contract."""


class PeerClosed(Exception):
    """The endpoint sent a close frame; the bench has already replied."""

    def __init__(self, code):
        super().__init__("endpoint closed the connection")
        self.code = code


Endpoint = namedtuple("Endpoint", "host port path")


def _host_header(ep):
    return ep.host if ep.port == 80 else "%s:%d" % (ep.host, ep.port)


def parse_endpoint(url):
    parts = urlsplit(url)
    if parts.scheme != "ws":
        raise ValueError("endpoint must be ws:// (plain WebSocket; wss is not supported)")
    if not parts.hostname:
        raise ValueError("endpoint needs a host")
    path = parts.path or "/ws"
    if parts.query:
        path += "?" + parts.query
    return Endpoint(parts.hostname, parts.port or 80, path)


def is_loopback(host):
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# -- RFC 6455 framing -------------------------------------------------------

def accept_key(key):
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + GUID).digest()).decode("ascii")


def _mask(data, key):
    return bytes(b ^ key[i & 3] for i, b in enumerate(data))


def encode_frame(opcode, payload=b"", *, fin=True, mask_key=None):
    """One frame. Client frames pass a four-byte mask_key; server frames pass None."""
    b0 = (0x80 if fin else 0) | opcode
    n = len(payload)
    mbit = 0x80 if mask_key is not None else 0
    if n < 126:
        head = struct.pack("!BB", b0, mbit | n)
    elif n < 65536:
        head = struct.pack("!BBH", b0, mbit | 126, n)
    else:
        head = struct.pack("!BBQ", b0, mbit | 127, n)
    if mask_key is None:
        return head + bytes(payload)
    return head + bytes(mask_key) + _mask(payload, mask_key)


def parse_frame(buf):
    """Parse one frame from the start of buf.

    Returns (fin, opcode, masked, payload, consumed), or None when buf holds
    only part of a frame. Raises ProtocolError on a malformed header, before
    any payload is buffered.
    """
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    if b0 & 0x70:
        raise ProtocolError("reserved bits set")
    opcode = b0 & 0x0F
    if opcode in (3, 4, 5, 6, 7) or opcode in (11, 12, 13, 14, 15):
        raise ProtocolError("reserved opcode %d" % opcode)
    fin = bool(b0 & 0x80)
    masked = bool(b1 & 0x80)
    n = b1 & 0x7F
    pos = 2
    if n == 126:
        if len(buf) < 4:
            return None
        n = struct.unpack_from("!H", buf, 2)[0]
        pos = 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n = struct.unpack_from("!Q", buf, 2)[0]
        pos = 10
        if n >> 63:
            raise ProtocolError("64-bit length has its top bit set")
    if opcode >= 8:
        if not fin:
            raise ProtocolError("fragmented control frame")
        if n > 125:
            raise ProtocolError("control frame longer than 125 bytes")
    if n > MAX_RECV:
        raise ProtocolError("frame of %d bytes exceeds %d" % (n, MAX_RECV))
    key_end = pos + 4 if masked else pos
    if len(buf) < key_end + n:
        return None
    key = bytes(buf[pos:key_end]) if masked else None
    payload = bytes(buf[key_end:key_end + n])
    if masked:
        payload = _mask(payload, key)
    return fin, opcode, masked, payload, key_end + n


def _close_code(payload):
    if not payload:
        return None
    if len(payload) < 2:
        raise ProtocolError("close frame with a single byte")
    code = struct.unpack("!H", payload[:2])[0]
    if code not in VALID_CLOSE and not 3000 <= code <= 4999:
        raise ProtocolError("invalid close code %d" % code)
    try:
        payload[2:].decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError("close reason is not UTF-8")
    return code


class Session:
    """An open WebSocket on a socket the handshake has already upgraded."""

    def __init__(self, sock, leftover=b"", local=""):
        self.sock = sock
        self.local = local
        self.buf = bytearray(leftover)
        self.close_sent = False
        self._lock = threading.Lock()
        self._frag_op = None
        self._frag = bytearray()

    def send_frame(self, opcode, payload=b""):
        data = encode_frame(opcode, payload, mask_key=os.urandom(4))
        with self._lock:
            self.sock.sendall(data)

    def send_close(self, code=1000):
        if self.close_sent:
            return
        self.close_sent = True
        self.send_frame(OP_CLOSE, struct.pack("!H", code))

    def _next_frame(self):
        while True:
            parsed = parse_frame(self.buf)
            if parsed is not None:
                _fin, op, masked, payload, used = parsed
                del self.buf[:used]
                if masked:
                    raise ProtocolError("masked frame from the endpoint")
                return _fin, op, payload
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("connection closed")
            self.buf.extend(chunk)

    def read_message(self):
        """Return (opcode, payload) for the next data message.

        Pings are answered here. A close frame is answered once and raises
        PeerClosed. Socket timeouts propagate to the caller.
        """
        while True:
            fin, op, payload = self._next_frame()
            if op == OP_PING:
                self.send_frame(OP_PONG, payload)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                code = _close_code(payload)
                self.send_close(code or 1000)
                raise PeerClosed(code)
            if op in (OP_TEXT, OP_BIN):
                if self._frag_op is not None:
                    raise ProtocolError("new message inside a fragmented message")
                if fin:
                    return _checked(op, payload)
                self._frag_op, self._frag = op, bytearray(payload)
                continue
            if op == OP_CONT:
                if self._frag_op is None:
                    raise ProtocolError("continuation without a message")
                self._frag.extend(payload)
                if len(self._frag) > MAX_RECV:
                    raise ProtocolError("message exceeds %d bytes" % MAX_RECV)
                if not fin:
                    continue
                op0, msg = self._frag_op, bytes(self._frag)
                self._frag_op, self._frag = None, bytearray()
                return _checked(op0, msg)
            raise ProtocolError("unexpected opcode %d" % op)


def _checked(op, payload):
    if op == OP_TEXT:
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            raise ProtocolError("text message is not UTF-8")
    return op, payload


# -- Handshake ------------------------------------------------------------

def handshake_request(ep, key):
    return (
        "GET %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Origin: http://%s\r\n\r\n" % (ep.path, _host_header(ep), key, _host_header(ep))
    ).encode("ascii")


def _read_head(sock, buf):
    while b"\r\n\r\n" not in buf:
        if len(buf) > 16384:
            raise ProtocolError("response head too large")
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("connection closed during the handshake")
        buf.extend(chunk)
    end = buf.index(b"\r\n\r\n") + 4
    head = bytes(buf[:end])
    del buf[:end]
    lines = head.decode("latin-1").split("\r\n")
    match = re.match(r"HTTP/1\.[01] (\d{3})", lines[0])
    if not match:
        raise ProtocolError("malformed status line")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
    return int(match.group(1)), headers


def open_ws(ep, *, rcvbuf=None, timeout=10.0, io_timeout=2.0):
    """Connect and upgrade. Returns (status, session_or_None, headers, seconds).

    The session is set only for a 101 whose Sec-WebSocket-Accept matches. Any
    other status is returned with None, and the socket is already closed.
    """
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    family, stype, proto, _canon, addr = socket.getaddrinfo(
        ep.host, ep.port, type=socket.SOCK_STREAM)[0]
    sock = socket.socket(family, stype, proto)
    keep = False
    try:
        if rcvbuf:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        sock.settimeout(timeout)
        started = time.monotonic()
        sock.connect(addr)
        sock.sendall(handshake_request(ep, key))
        buf = bytearray()
        status, headers = _read_head(sock, buf)
        seconds = time.monotonic() - started
        if status == 101:
            if headers.get("sec-websocket-accept") != accept_key(key):
                raise ProtocolError("Sec-WebSocket-Accept does not match the key")
            if headers.get("upgrade", "").lower() != "websocket":
                raise ProtocolError("101 without Upgrade: websocket")
            sock.settimeout(io_timeout)
            keep = True
            return 101, Session(sock, bytes(buf), sock.getsockname()[0]), headers, seconds
        return status, None, headers, seconds
    finally:
        if not keep:
            sock.close()


# -- Messages -------------------------------------------------------------

def make_message(opcode, pid, seq, size):
    """The exact bytes of a message, derived from its identity alone."""
    if opcode == OP_TEXT:
        head = ("zb1 P%d S%08d " % (pid, seq)).encode("ascii")
        if size < len(head):
            raise ValueError("message size %d is below the %d-byte header" % (size, len(head)))
        return head + bytes(97 + (seq + i) % 26 for i in range(size - len(head)))
    head = b"ZB" + bytes((pid & 0xFF,)) + struct.pack(">I", seq)
    if size < len(head):
        raise ValueError("message size %d is below the %d-byte header" % (size, len(head)))
    return head + bytes((seq + i) & 0xFF for i in range(size - len(head)))


TEXT_HEAD = re.compile(rb"zb1 P(\d{1,3}) S(\d{8}) ")


def classify(opcode, payload):
    """(pid, seq) for a message this bench sent, or None for a foreign one."""
    if opcode == OP_TEXT:
        match = TEXT_HEAD.match(payload)
        if match:
            return int(match.group(1)), int(match.group(2))
    elif opcode == OP_BIN and len(payload) >= 7 and payload[:2] == b"ZB":
        return payload[2], struct.unpack(">I", payload[3:7])[0]
    return None


# -- Statistics -----------------------------------------------------------

def summarize(values):
    if not values:
        return {"n": 0}
    ordered = sorted(values)

    def pick(p):
        rank = max(1, math.ceil(p / 100.0 * len(ordered)))
        return round(ordered[rank - 1], 3)

    return {"n": len(ordered), "min": round(ordered[0], 3), "p50": pick(50),
            "p95": pick(95), "p99": pick(99), "max": round(ordered[-1], 3)}


# -- Logical peers --------------------------------------------------------

class Run:
    """Shared timeline for one soak."""

    def __init__(self, t0, window):
        self.t0 = t0
        self.window = window
        self.stop = threading.Event()
        self.stop_at = None


class Logical:
    """One logical WebSocket peer in the soak, with its own sender and reader."""

    def __init__(self, pid, role):
        self.pid = pid
        self.role = role
        self.sess = None
        self.open_status = None
        self.open_ms = None
        self.sent = {}
        self.send_lag = []
        self.send_error = None
        self.send_error_at = None
        self.next_expected = 0
        self.echo_log = []  # (seq, t_sent, t_echo, is_burst), in arrival order
        self.echoed = 0
        self.burst_echoed = 0
        self.bytes_sent = 0
        self.bytes_echoed = 0
        self.gaps = 0
        self.order_errors = 0
        self.corrupt = 0
        self.unknown = 0
        self.cross = 0
        self.protocol_errors = 0
        self.foreign = 0
        self.foreign_bytes = 0
        self.closed_at = None
        self.closed_kind = None
        self.closed_before_stop = False
        self.close_frame_after_stop = False
        self.close_unanswered = False
        self.notes = []

    def _note(self, text):
        if len(self.notes) < REPORT_LIMIT:
            self.notes.append(text)

    def sender(self, run, schedule):
        for offset, seq, opcode, size, burst in schedule:
            target = run.t0 + offset
            wait = target - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            payload = make_message(opcode, self.pid, seq, size)
            self.sent[seq] = (opcode, size, time.monotonic(), burst)
            try:
                self.sess.send_frame(opcode, payload)
            except OSError as exc:
                self.sent.pop(seq, None)
                self.send_error = type(exc).__name__
                self.send_error_at = time.monotonic()
                return
            self.bytes_sent += size
            self.send_lag.append((time.monotonic() - target) * 1000.0)

    def reader(self, run):
        close_started = None
        while True:
            now = time.monotonic()
            if run.stop.is_set() and close_started is None:
                close_started = now
                try:
                    self.sess.send_close(1000)
                except OSError:
                    pass
            if close_started is not None and now - close_started > CLOSE_WAIT:
                self.close_unanswered = True
                return
            if (self.role == "stalled" and run.window and not run.stop.is_set()
                    and run.window[0] <= now < run.window[1]):
                time.sleep(0.02)
                continue
            try:
                op, payload = self.sess.read_message()
            except socket.timeout:
                continue
            except PeerClosed:
                self._closed("frame", run)
                return
            except (EOFError, OSError):
                self._closed("dropped", run)
                return
            except ProtocolError as exc:
                self.protocol_errors += 1
                self._note("protocol: %s" % exc)
                return
            self._echo(op, payload, time.monotonic())

    def _closed(self, kind, run):
        now = time.monotonic()
        if self.closed_at is None:
            self.closed_at = now
            self.closed_kind = kind
        if not run.stop.is_set():
            self.closed_before_stop = True
        elif kind == "frame":
            self.close_frame_after_stop = True

    def _echo(self, op, payload, now):
        cls = classify(op, payload)
        if cls is None:
            self.foreign += 1
            self.foreign_bytes += len(payload)
            return
        pid, seq = cls
        if pid != self.pid:
            self.cross += 1
            self._note("message for peer %d arrived on peer %d" % (pid, self.pid))
            return
        rec = self.sent.get(seq)
        if rec is None:
            self.unknown += 1
            self._note("echo for message %d that was never sent" % seq)
            return
        sop, size, t_sent, burst = rec
        if op != sop or payload != make_message(sop, self.pid, seq, size):
            self.corrupt += 1
            self._note("echo %d differs from the bytes sent" % seq)
        if seq < self.next_expected:
            self.order_errors += 1
            self._note("echo %d arrived after %d" % (seq, self.next_expected - 1))
        else:
            if seq > self.next_expected:
                self.gaps += seq - self.next_expected
                self._note("missing echoes %d to %d" % (self.next_expected, seq - 1))
            self.next_expected = seq + 1
        self.echoed += 1
        self.bytes_echoed += len(payload)
        self.echo_log.append((seq, t_sent, now, burst))
        if burst:
            self.burst_echoed += 1


def build_schedule(soak, rate_bps, frame_bytes, bursts, burst_bytes):
    """Shared send timeline: (offset_s, seq, opcode, size, is_burst) per message.

    Paced frames fall on the whole seconds of the soak at rate_bps / frame_bytes
    per second (one per second at the N85 values). Bursts sit half a second
    after their nominal instant, so they never share a slot with a paced frame.
    """
    interval = frame_bytes / float(rate_bps)
    events = [(k * interval, frame_bytes, False)
              for k in range(int(soak * rate_bps / frame_bytes))]
    events += [(soak * (i + 1) / (bursts + 1) + 0.5, burst_bytes, True) for i in range(bursts)]
    events.sort(key=lambda e: (e[0], e[2]))
    return [(offset, seq, OP_TEXT if seq % 2 == 0 else OP_BIN, size, burst)
            for seq, (offset, size, burst) in enumerate(events)]


def _close_all(peers):
    for peer in peers:
        if peer.sess is not None:
            peer.sess.sock.close()


def run_soak(ep, cfg, log):
    """Four logical peers, bursts, a stalled reader and a fifth connection."""
    stalled_pid = PEERS - 1 if cfg.stall_hold > 0 else None
    peers = []
    handshake_failure = None
    for pid in range(PEERS):
        role = "stalled" if pid == stalled_pid else "healthy"
        peer = Logical(pid, role)
        peers.append(peer)
        try:
            status, sess, _headers, seconds = open_ws(
                ep, rcvbuf=cfg.rcvbuf if role == "stalled" else None,
                timeout=cfg.connect_timeout, io_timeout=cfg.io_timeout)
        except (OSError, ProtocolError, EOFError) as exc:
            handshake_failure = "peer %d: %s" % (pid, type(exc).__name__)
            break
        peer.open_status = status
        peer.open_ms = round(seconds * 1000.0, 3)
        if sess is None:
            handshake_failure = "peer %d: handshake status %d" % (pid, status)
            break
        peer.sess = sess
    if handshake_failure:
        _close_all(peers)
        return {"error": handshake_failure, "peers": peers}

    t0 = time.monotonic() + 0.5
    stall_window = ((t0 + cfg.stall_at, t0 + cfg.stall_at + cfg.stall_hold)
                    if stalled_pid is not None else None)
    run = Run(t0, stall_window)
    schedule = build_schedule(cfg.soak, cfg.rate_bps, cfg.frame_bytes,
                              cfg.bursts, cfg.burst_bytes)
    threads = []
    for peer in peers:
        threads.append(threading.Thread(target=peer.sender, args=(run, schedule), daemon=True))
        threads.append(threading.Thread(target=peer.reader, args=(run,), daemon=True))
    log("soak: %d peers, %.0f s, stalled reader %s" % (
        PEERS, cfg.soak, "pid %d for %.0f s" % (stalled_pid, cfg.stall_hold)
        if stalled_pid is not None else "off"))
    for thread in threads:
        thread.start()

    time.sleep(max(0.0, t0 + cfg.stall_at + cfg.fifth_offset - time.monotonic()))
    fifth = probe_fifth(ep, cfg, t0)
    log("fifth connection: status %s" % fifth.get("status"))

    time.sleep(max(0.0, t0 + cfg.soak + cfg.drain - time.monotonic()))
    run.stop_at = time.monotonic()
    run.stop.set()
    for thread in threads:
        thread.join(CLOSE_WAIT + cfg.io_timeout + 5.0)
    _close_all(peers)
    return {"error": None, "peers": peers, "t0": t0, "stall_window": stall_window,
            "stop_at": run.stop_at, "schedule": schedule, "fifth": fifth}


def probe_fifth(ep, cfg, t0):
    started = time.monotonic()
    try:
        status, sess, headers, _seconds = open_ws(
            ep, timeout=cfg.connect_timeout, io_timeout=cfg.io_timeout)
    except (OSError, ProtocolError, EOFError) as exc:
        return {"attempted": True, "error": type(exc).__name__, "status": None,
                "accepted": False}
    if sess is not None:
        sess.sock.close()
    return {"attempted": True, "status": status, "accepted": status == 101,
            "connection_close": headers.get("connection", "").lower() == "close",
            "latency_ms": round((time.monotonic() - started) * 1000.0, 3),
            "at_s": round(started - t0, 3), "error": None}


def run_cycles(ep, cfg, log):
    records = []
    for n in range(cfg.cycles):
        rec = {"n": n, "ok": False, "error": None}
        records.append(rec)
        sess = None
        try:
            status, sess, _headers, seconds = open_ws(
                ep, timeout=cfg.connect_timeout, io_timeout=cfg.io_timeout)
            rec["handshake_ms"] = round(seconds * 1000.0, 3)
            if sess is None:
                rec["error"] = "handshake status %d" % status
                continue
            payload = make_message(OP_TEXT, CYCLE_PEER, n, 48)
            started = time.monotonic()
            sess.send_frame(OP_TEXT, payload)
            deadline = started + cfg.io_timeout * 3
            while True:
                op, body = sess.read_message()
                if classify(op, body) == (CYCLE_PEER, n):
                    rec["echo_ms"] = round((time.monotonic() - started) * 1000.0, 3)
                    rec["echo_exact"] = body == payload and op == OP_TEXT
                    break
                if time.monotonic() > deadline:
                    raise socket.timeout("no echo")
            started = time.monotonic()
            sess.send_close(1000)
            deadline = started + cfg.io_timeout * 3
            while True:
                try:
                    sess.read_message()
                except PeerClosed:
                    rec["close_ms"] = round((time.monotonic() - started) * 1000.0, 3)
                    break
                if time.monotonic() > deadline:
                    raise socket.timeout("no close reply")
            rec["ok"] = bool(rec.get("echo_exact"))
            if not rec["ok"]:
                rec["error"] = "echo differs"
        except (OSError, ProtocolError, EOFError) as exc:
            rec["error"] = type(exc).__name__
        finally:
            if sess is not None:
                sess.sock.close()
    passed = sum(1 for r in records if r["ok"])
    log("connect cycles: %d/%d ok" % (passed, cfg.cycles))
    return records


# -- Report ---------------------------------------------------------------

def _ms(seconds):
    return round(seconds * 1000.0, 3)


def _peer_report(peer, cfg, soak):
    t0 = soak["t0"]
    window = soak["stall_window"]
    to_echo = [_ms(t_echo - t_sent) for _seq, t_sent, t_echo, _b in peer.echo_log]
    arrivals = [t_echo for _seq, _t, t_echo, _b in peer.echo_log]
    spacing = [_ms(b - a) for a, b in zip(arrivals, arrivals[1:])]
    over = [(seq, _ms(t_echo - t_sent), t_sent, burst)
            for seq, t_sent, t_echo, burst in peer.echo_log
            if _ms(t_echo - t_sent) > cfg.investigate_ms]
    entry = {
        "id": "P%d" % peer.pid,
        "role": peer.role,
        "open_status": peer.open_status,
        "open_ms": peer.open_ms,
        "sent": len(peer.sent),
        "echoed": peer.echoed,
        "burst_echoed": peer.burst_echoed,
        "bytes_sent": peer.bytes_sent,
        "bytes_echoed": peer.bytes_echoed,
        "missing_at_end": max(0, len(peer.sent) - peer.echoed),
        "gaps": peer.gaps,
        "order_errors": peer.order_errors,
        "corrupt": peer.corrupt,
        "unknown": peer.unknown,
        "cross": peer.cross,
        "protocol_errors": peer.protocol_errors,
        "foreign_messages": peer.foreign,
        "foreign_bytes": peer.foreign_bytes,
        "send_error": peer.send_error,
        "send_error_at_s": None if peer.send_error_at is None else round(peer.send_error_at - t0, 3),
        "send_to_echo_ms": summarize(to_echo),
        "max_send_to_echo_ms": max(to_echo) if to_echo else None,
        # Information only: spacing between arrivals on one peer is not a stall.
        "echo_spacing_ms": summarize(spacing),
        "send_lag_ms": summarize(peer.send_lag),
        "investigate_send_to_echo_over": len(over),
        # Counted before the examples are capped, so the aggregate never depends on REPORT_LIMIT.
        "investigate_burst_send_to_echo_over": sum(1 for _s, _m, _t, burst in over if burst),
        "investigate_examples": [
            {"seq": seq, "ms": ms, "sent_at_s": round(t_sent - t0, 3), "burst": burst}
            for seq, ms, t_sent, burst in over[:REPORT_LIMIT]],
        "closed": None if peer.closed_at is None else peer.closed_kind,
        # When the bench saw the close. A stalled reader sees it only after it
        # resumes reading, so send_error_at_s is the earlier evidence.
        "closed_observed_at_s": None if peer.closed_at is None else round(peer.closed_at - t0, 3),
        "closed_before_stop": peer.closed_before_stop,
        "close_frame_after_stop": peer.close_frame_after_stop,
        "close_unanswered": peer.close_unanswered,
        "notes": peer.notes,
    }
    if window is not None:
        if peer.role == "stalled":
            entry["sent_during_stall"] = sum(
                1 for rec in peer.sent.values() if window[0] <= rec[2] < window[1])
        else:
            during = [_ms(t_echo - t_sent) for _seq, t_sent, t_echo, _b in peer.echo_log
                      if window[0] <= t_sent < window[1]]
            entry["sent_during_stall"] = sum(
                1 for rec in peer.sent.values() if window[0] <= rec[2] < window[1])
            entry["during_stall_send_to_echo_ms"] = summarize(during)
            entry["max_during_stall_send_to_echo_ms"] = max(during) if during else None
    return entry


def evaluate(report, cfg):
    checks = []
    health_ms = cfg.health_limit * 1000.0

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    cyc = report["logical_connections"]["connect_cycles"]
    add("connect_cycles", cyc["passed"] == cfg.cycles,
        "%d/%d cycles with handshake, echo and close" % (cyc["passed"], cfg.cycles))

    peers = report["logical_connections"]["soak_peers"]
    healthy = [p for p in peers if p["role"] == "healthy"]
    stalled = [p for p in peers if p["role"] == "stalled"]
    handshakes_ok = all(p["open_status"] == 101 for p in peers) and len(peers) == PEERS
    add("soak_handshakes", handshakes_ok, "%d/%d peers upgraded" % (
        sum(1 for p in peers if p["open_status"] == 101), PEERS))

    bad = [p["id"] for p in healthy if (
        p["order_errors"] or p["corrupt"] or p["unknown"] or p["cross"]
        or p["protocol_errors"] or p["gaps"] or p["send_error"])]
    add("healthy_bytes_ordered", handshakes_ok and not bad,
        "all healthy echoes exact and in order" if not bad
        else "faults on %s" % ", ".join(bad))

    short = [p["id"] for p in healthy if p["missing_at_end"] or p["burst_echoed"] != cfg.bursts]
    add("healthy_complete", handshakes_ok and not short,
        "every sent message echoed, %d bursts each" % cfg.bursts if not short
        else "missing echoes on %s" % ", ".join(short))

    late = [p["id"] for p in healthy if p["max_send_to_echo_ms"] is None
            or p["max_send_to_echo_ms"] > health_ms]
    worst = max([p["max_send_to_echo_ms"] or 0.0 for p in healthy] + [0.0])
    add("healthy_send_to_echo_within_health_limit", handshakes_ok and not late,
        "largest send-to-echo %.0f ms (health limit %.0f ms)" % (worst, health_ms)
        if not late else "send-to-echo over the health limit on %s" % ", ".join(late))

    if cfg.stall_hold > 0 and stalled:
        during_bad = [p["id"] for p in healthy if p.get("max_during_stall_send_to_echo_ms") is None
                      or p["max_during_stall_send_to_echo_ms"] > health_ms]
        add("healthy_during_stall_within_health_limit", not during_bad,
            "healthy messages sent during the stall met the health limit"
            if not during_bad else "stall-window messages over the limit on %s"
            % ", ".join(during_bad))

    open_bad = [p["id"] for p in healthy if p["closed_before_stop"] or p["close_unanswered"]
                or not p["close_frame_after_stop"]]
    add("healthy_stay_open", not open_bad,
        "healthy peers stayed open and closed cleanly" if not open_bad
        else "unexpected close on %s" % ", ".join(open_bad))

    if cfg.stall_hold > 0 and stalled:
        s = stalled[0]
        add("stalled_peer_closed", s["closed_before_stop"],
            "endpoint closed the stalled peer (%s); send failed at %s s, close seen at %s s"
            % (s["closed"], s["send_error_at_s"], s["closed_observed_at_s"])
            if s["closed_before_stop"] else "endpoint kept the stalled peer open")
        add("stalled_bytes_ordered", not (s["order_errors"] or s["corrupt"]
                                          or s["unknown"] or s["protocol_errors"]),
            "stalled peer's echoes read so far are exact and in order")

    fifth = report["logical_connections"]["fifth_probe"]
    add("fifth_refused", fifth.get("status") == 503 and not fifth.get("accepted"),
        "fifth connection answered %s" % fifth.get("status"))
    return checks


def _investigation(peers, cfg):
    healthy = [p for p in peers if p["role"] == "healthy"]
    examples = []
    for p in healthy:
        for ex in p["investigate_examples"]:
            examples.append(dict(ex, peer=p["id"]))
    lag_over = sum(1 for p in healthy
                   if p["send_lag_ms"]["n"] and p["send_lag_ms"]["max"] > cfg.investigate_ms)
    return {
        "threshold_ms": cfg.investigate_ms,
        "verdict_effect": "none",
        "note": ("Flags for follow-up only. They do not change the verdict. No baseline is "
                 "compared: the threshold is absolute, and no V1 or earlier run is measured."),
        "healthy_send_to_echo_over": sum(p["investigate_send_to_echo_over"] for p in healthy),
        "burst_send_to_echo_over": sum(p["investigate_burst_send_to_echo_over"] for p in healthy),
        "host_send_late_peers_over": lag_over,
        "examples": examples[:REPORT_LIMIT],
    }


def scrub(text, secrets):
    for secret in secrets:
        if len(secret) >= 4:
            text = text.replace(secret, REDACTED)
    return text


def run_bench(ep, cfg, log=lambda _msg: None):
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    loopback = is_loopback(ep.host)
    cycles = run_cycles(ep, cfg, log)
    soak = run_soak(ep, cfg, log)
    cyc_failures = [{"n": r["n"], "error": r["error"]} for r in cycles if not r["ok"]][:REPORT_LIMIT]
    off_contract = []
    if cfg.frame_bytes != N85_FRAME_BYTES:
        off_contract.append("frame_bytes %d (N85: %d)" % (cfg.frame_bytes, N85_FRAME_BYTES))
    if cfg.rate_bps != N85_RATE_BPS:
        off_contract.append("rate_bps %g (N85: %d)" % (cfg.rate_bps, N85_RATE_BPS))
    report = {
        "schema": "wsbench/2",
        "started_utc": started,
        "endpoint": {"scheme": "ws", "host": REDACTED, "port": ep.port, "path": ep.path},
        "evidence_scope": {
            "kind": "loopback-client-validation" if loopback else "endpoint-run",
            "note": ("Loopback endpoint: validates the client and the report only. It is not "
                     "evidence about the badge.") if loopback else
                    "Endpoint run. The bench cannot read the endpoint's own counters.",
            "device_counters_collected": False,
        },
        "contract": {
            "frame_bytes": cfg.frame_bytes,
            "cadence": "one frame per second per peer, alternating text and binary",
            "rate_bps": cfg.rate_bps,
            "n85_settings": not off_contract,
            "off_contract": off_contract,
        },
        "parameters": {
            "soak_seconds": cfg.soak, "frame_bytes": cfg.frame_bytes, "rate_bps": cfg.rate_bps,
            "bursts": cfg.bursts, "burst_bytes": cfg.burst_bytes, "cycles": cfg.cycles,
            "stall_at_s": cfg.stall_at, "stall_hold_s": cfg.stall_hold,
            "fifth_offset_s": cfg.fifth_offset, "drain_s": cfg.drain,
            "health_limit_s": cfg.health_limit, "investigate_ms": cfg.investigate_ms,
            "rcvbuf": cfg.rcvbuf,
        },
        "timing": {
            "clock": "host monotonic clock; send is the moment the frame write starts, echo "
                     "is the moment its reader returns",
            "includes": "host scheduling and the network path",
            "excludes": "the badge's own polling cadence, which the host cannot observe",
        },
        "logical_connections": {
            "connect_cycles": {
                "attempted": cfg.cycles,
                "passed": sum(1 for r in cycles if r["ok"]),
                "handshake_ms": summarize([r["handshake_ms"] for r in cycles if "handshake_ms" in r]),
                "echo_ms": summarize([r["echo_ms"] for r in cycles if "echo_ms" in r]),
                "close_ms": summarize([r["close_ms"] for r in cycles if "close_ms" in r]),
                "failures": cyc_failures,
            },
            "soak_peers": [],
            "fifth_probe": {},
        },
        "physical_associations": {
            "observed": False,
            "distinct_local_addresses": 0,
            "note": ("Not measured. Every logical connection comes from this host, so "
                     "one local address cannot show four associations."),
        },
        "backpressure": {
            "verified": False,
            "note": ("The stalled reader stops reading. Closure afterwards is observed, but "
                     "this bench cannot attribute it to EAGAIN, the per-peer pending queue or "
                     "the stall deadline. A pause alone is not evidence of backpressure handling."),
        },
        "not_measured": [
            "reconnect and rejoin behaviour",
            "HTTP GET routes (page fetch, 404 and 405 handling)",
            "resource recovery after close and garbage collection",
            "input and display activity on the badge",
            "polling and radio gaps on the badge",
            "stack and pool peaks",
            "V1 baseline comparison",
        ],
    }
    local = set()
    if soak.get("error"):
        report["soak_error"] = soak["error"]
        for peer in soak.get("peers", []):
            if peer.sess is not None:
                local.add(peer.sess.local)
    else:
        peers = [_peer_report(p, cfg, soak) for p in soak["peers"]]
        report["logical_connections"]["soak_peers"] = peers
        report["logical_connections"]["fifth_probe"] = soak["fifth"]
        for peer in soak["peers"]:
            if peer.sess is not None:
                local.add(peer.sess.local)
        healthy_burst = [_ms(t_echo - t_sent)
                         for p in soak["peers"] if p.role == "healthy"
                         for _seq, t_sent, t_echo, burst in p.echo_log if burst]
        skews = []
        for seq, (_offset, _seq, _opcode, _size, burst) in enumerate(soak["schedule"]):
            if not burst:
                continue
            times = [p.sent[seq][2] for p in soak["peers"]
                     if p.role == "healthy" and seq in p.sent]
            if len(times) > 1:
                skews.append(_ms(max(times) - min(times)))
        report["bursts"] = {
            "count": cfg.bursts, "bytes": cfg.burst_bytes,
            "send_skew_ms": summarize(skews), "send_to_echo_ms": summarize(healthy_burst),
        }
        report["investigation"] = _investigation(peers, cfg)
    report["physical_associations"]["distinct_local_addresses"] = len(local)
    report["logical_connections"]["counts"] = {
        "soak_peers": PEERS,
        "fifth_probe": 1,
        "connect_cycles": cfg.cycles,
    }
    if soak.get("error"):
        report["checks"] = [{"name": "soak_handshakes", "ok": False, "detail": soak["error"]}]
    else:
        report["checks"] = evaluate(report, cfg)
    report["verdict"] = ("pass" if report["checks"] and all(c["ok"] for c in report["checks"])
                         else "fail")
    return report


# -- Command line ---------------------------------------------------------

def _parser():
    parser = argparse.ArgumentParser(
        prog="wsbench.py",
        description="Soak and validate a live WebSocket endpoint from the host (N85).")
    parser.add_argument("url", help="ws://HOST:PORT/PATH, for example the N73 /ws route")
    parser.add_argument("--soak-seconds", dest="soak", type=float, default=600.0)
    parser.add_argument("--cycles", type=int, default=100)
    parser.add_argument("--bursts", type=int, default=5)
    parser.add_argument("--burst-bytes", type=int, default=MAX_MESSAGE)
    parser.add_argument("--frame-bytes", dest="frame_bytes", type=int, default=N85_FRAME_BYTES,
                        help="paced frame size (N85: 256, one per second per peer)")
    parser.add_argument("--rate-bps", type=float, default=N85_RATE_BPS,
                        help="paced payload bytes per second per peer (N85: 256); with "
                             "--frame-bytes 256 this gives one frame per second")
    parser.add_argument("--stall-at", type=float, default=None,
                        help="seconds into the soak when the stalled reader stops (default 40%%)")
    parser.add_argument("--stall-hold", type=float, default=60.0,
                        help="seconds the stalled reader reads nothing; 0 turns it off")
    parser.add_argument("--fifth-offset", type=float, default=1.0,
                        help="seconds after the stall starts for the fifth connection")
    parser.add_argument("--drain", type=float, default=5.0)
    parser.add_argument("--health-limit", dest="health_limit", type=float,
                        default=DEFAULT_HEALTH_LIMIT_S,
                        help="seconds a healthy message may wait for its echo (pass/fail)")
    parser.add_argument("--investigate-ms", dest="investigate_ms", type=float,
                        default=DEFAULT_INVESTIGATE_MS,
                        help="send-to-echo milliseconds that raise an investigation flag only")
    parser.add_argument("--rcvbuf", type=int, default=4096,
                        help="receive buffer of the stalled peer, bytes")
    parser.add_argument("--connect-timeout", type=float, default=10.0)
    parser.add_argument("--io-timeout", type=float, default=2.0)
    parser.add_argument("--out", help="write the JSON report here with mode 600")
    parser.add_argument("--redact-file",
                        help="file of strings to remove from the report, one per line")
    return parser


def main(argv=None):
    parser = _parser()
    cfg = parser.parse_args(argv)
    try:
        ep = parse_endpoint(cfg.url)
    except ValueError as exc:
        parser.error(str(exc))
    if cfg.stall_at is None:
        cfg.stall_at = 0.4 * cfg.soak
    if cfg.soak <= 0:
        parser.error("--soak-seconds must be positive")
    if cfg.cycles < 0 or cfg.bursts < 0:
        parser.error("--cycles and --bursts cannot be negative")
    if not 1 <= cfg.burst_bytes <= MAX_MESSAGE:
        parser.error("--burst-bytes must be 1 to %d" % MAX_MESSAGE)
    if cfg.rate_bps <= 0 or not 24 <= cfg.frame_bytes <= MAX_MESSAGE:
        parser.error("--rate-bps must be positive and --frame-bytes 24 to %d" % MAX_MESSAGE)
    if not 0 <= cfg.stall_at < cfg.soak or cfg.stall_hold < 0:
        parser.error("--stall-at must fall inside the soak and --stall-hold cannot be negative")
    if cfg.fifth_offset < 0 or cfg.stall_at + cfg.fifth_offset >= cfg.soak:
        parser.error("the fifth connection must come inside the soak")
    if cfg.drain < 0 or cfg.rcvbuf <= 0:
        parser.error("--drain cannot be negative and --rcvbuf must be positive")
    if cfg.health_limit <= 0 or cfg.investigate_ms <= 0:
        parser.error("--health-limit and --investigate-ms must be positive")

    secrets = [ep.host]
    if cfg.redact_file:
        with open(cfg.redact_file, encoding="utf-8") as handle:
            secrets += [line.strip() for line in handle if line.strip()]

    def log(message):
        print(scrub(message, secrets), file=sys.stderr, flush=True)

    report = run_bench(ep, cfg, log)
    text = scrub(json.dumps(report, indent=2, sort_keys=True), secrets) + "\n"
    if cfg.out:
        fd = os.open(cfg.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    passed = sum(1 for c in report["checks"] if c["ok"])
    flags = report.get("investigation", {})
    log("verdict: %s (%d/%d checks); investigation flags: %d send-to-echo over %g ms, "
        "%d burst; scope: %s" % (
            report["verdict"], passed, len(report["checks"]),
            flags.get("healthy_send_to_echo_over", 0), cfg.investigate_ms,
            flags.get("burst_send_to_echo_over", 0),
            report["evidence_scope"]["kind"]))
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
