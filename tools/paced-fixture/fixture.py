#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Paced HTTPS transfer fixture for the ZenibaOS V1 lifecycle experiment.

The server streams a deterministic body of known size and SHA-256 digest,
pauses after the first chunk, and counts requests per caller-chosen request
ID so a repeated request is visible on the server. Test certificates are
generated with the openssl CLI into a state directory outside the repository.

Subcommands:
  certs     create a test CA and server certificates in the state directory
  serve     run the paced HTTPS server
  fetch     download from the server with certificate verification
  manifest  print the expected size and digest for a body
  rtc       print a MicroPython snippet that sets the Tufty RTC
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BODY_DOMAIN = b"zenibaos-paced-v1:"
DEFAULT_SEED = "zenibaos"
DEFAULT_SIZE = 64 * 1024
DEFAULT_CHUNK = 1024
DEFAULT_FIRST_PAUSE_MS = 5000
DEFAULT_INTERVAL_MS = 20
DEFAULT_HOSTNAME = "zeniba-fixture.test"
DEFAULT_PORT = 8443

MAX_SIZE = 16 * 1024 * 1024
MAX_CHUNK = 64 * 1024
MAX_PAUSE_MS = 600_000
MAX_INTERVAL_MS = 10_000
BACKDATE_SECONDS = 3600

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SEED_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Certificate variants served by `serve --variant`. Every variant has its own
# key and certificate. Only `good` passes verification against the test CA.
VARIANTS = ("good", "wrong-host", "untrusted")


# ---------------------------------------------------------------------------
# Deterministic body


def body_blocks(size: int, seed: str):
    """Yield the body as 32-byte SHA-256 blocks, truncated to `size` bytes."""
    seed_bytes = seed.encode()
    remaining = size
    index = 0
    while remaining > 0:
        block = hashlib.sha256(BODY_DOMAIN + seed_bytes + b":" + index.to_bytes(8, "big")).digest()
        yield block[:remaining]
        remaining -= len(block)
        index += 1


def body_chunks(size: int, seed: str, chunk: int):
    """Yield the body in chunks of exactly `chunk` bytes (the last may be short)."""
    buf = bytearray()
    for block in body_blocks(size, seed):
        buf += block
        while len(buf) >= chunk:
            yield bytes(buf[:chunk])
            del buf[:chunk]
    if buf:
        yield bytes(buf)


def manifest(size: int, seed: str) -> dict:
    digest = hashlib.sha256()
    for block in body_blocks(size, seed):
        digest.update(block)
    return {"size": size, "seed": seed, "sha256": digest.hexdigest()}


# ---------------------------------------------------------------------------
# State directory and certificates


def find_git_root(path: Path) -> Path | None:
    for parent in [path, *path.parents]:
        if (parent / ".git").exists():
            return parent
    return None


def default_state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(Path.home(), ".local", "state")
    return Path(base) / "zenibaos" / "paced-fixture"


def check_state_dir(state_dir: Path) -> Path:
    """Refuse a state directory inside a Git checkout so keys never get committed."""
    resolved = state_dir.expanduser().resolve()
    root = find_git_root(resolved)
    if root is not None:
        raise SystemExit(
            f"refusing state directory {resolved}: it is inside the Git checkout {root}. "
            "Keep keys outside the repository (default: $XDG_STATE_HOME/zenibaos/paced-fixture)."
        )
    return resolved


def _openssl(*args: str, cwd: Path) -> None:
    openssl = shutil.which("openssl")
    if openssl is None:
        raise SystemExit("openssl not found on PATH; run inside `nix develop`")
    result = subprocess.run([openssl, *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"openssl {args[0]} failed:\n{result.stderr.strip()}")


def _new_key(name: str, cwd: Path) -> None:
    _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", name, cwd=cwd)
    os.chmod(cwd / name, 0o600)


def _validity(days: int) -> list[str]:
    """Backdate notBefore by an hour so a badge RTC running slightly slow still verifies."""
    start = int(time.time()) - BACKDATE_SECONDS
    fmt = "%Y%m%d%H%M%SZ"
    return [
        "-not_before", time.strftime(fmt, time.gmtime(start)),
        "-not_after", time.strftime(fmt, time.gmtime(start + BACKDATE_SECONDS + days * 86400)),
    ]  # fmt: skip


def _new_ca(prefix: str, subject: str, days: int, cwd: Path) -> None:
    _new_key(f"{prefix}.key", cwd)
    config = cwd / f"{prefix}.cnf"
    config.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "[dn]\n"
        "[v3_ca]\n"
        "basicConstraints=critical,CA:TRUE,pathlen:0\n"
        "keyUsage=critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier=hash\n"
    )
    _openssl(
        "req", "-x509", "-new", "-key", f"{prefix}.key", "-sha256", *_validity(days),
        "-subj", subject, "-config", config.name, "-extensions", "v3_ca",
        "-out", f"{prefix}.crt", cwd=cwd,
    )  # fmt: skip
    config.unlink()


def _new_leaf(name: str, ca: str, hostnames: list[str], ips: list[str], days: int, cwd: Path) -> None:
    _new_key(f"{name}.key", cwd)
    san = ",".join([f"DNS:{h}" for h in hostnames] + [f"IP:{ip}" for ip in ips])
    ext = cwd / f"{name}.ext"
    ext.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "[dn]\n"
        "[v3_leaf]\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n"
        f"subjectAltName={san}\n"
    )
    _openssl("req", "-new", "-key", f"{name}.key", "-subj", f"/CN={hostnames[0]}", "-config", ext.name,
             "-out", f"{name}.csr", cwd=cwd)  # fmt: skip
    _openssl(
        "x509", "-req", "-in", f"{name}.csr", "-CA", f"{ca}.crt", "-CAkey", f"{ca}.key",
        "-CAcreateserial", "-sha256", *_validity(days), "-extfile", ext.name, "-extensions", "v3_leaf",
        "-out", f"{name}.crt", cwd=cwd,
    )  # fmt: skip
    ext.unlink()
    (cwd / f"{name}.csr").unlink()


# Every entry `certs` writes into the state directory. Preflight checks all of
# them, and publishing touches nothing else. certs.json goes last so its
# presence means the rest of the set is in place.
CERT_OUTPUTS = (
    "ca.key", "ca.crt", "ca.der", "rogue-ca.crt",
    "good.key", "good.crt", "wrong-host.key", "wrong-host.crt", "untrusted.key", "untrusted.crt",
    "certs.json",
)  # fmt: skip
CERT_KEYS = tuple(name for name in CERT_OUTPUTS if name.endswith(".key"))


def _entry_kind(st: os.stat_result) -> str:
    if stat.S_ISREG(st.st_mode):
        return "file"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if stat.S_ISDIR(st.st_mode):
        return "directory"
    return "special file"


def _existing_outputs(state_dir: Path) -> dict[str, str]:
    """Map each output name already present to its kind, without following symlinks."""
    found = {}
    for name in CERT_OUTPUTS:
        try:
            st = os.lstat(state_dir / name)
        except FileNotFoundError:
            continue
        kind = _entry_kind(st)
        if kind == "symlink" and not (state_dir / name).exists():
            kind = "dangling symlink"
        found[name] = kind
    return found


def preflight_cert_outputs(state_dir: Path, force: bool) -> dict[str, str]:
    """Refuse before any change if an output entry is in the way.

    Without `force`, any existing entry refuses, including a dangling symlink.
    With `force`, regular files and symlinks (dangling or not) are replaced by
    renaming over the name, so a symlink's target is never written. A
    directory or special file refuses even with `force`.
    """
    if os.path.lexists(state_dir) and not state_dir.is_dir():
        raise SystemExit(f"refusing state directory {state_dir}: it exists and is not a directory")
    existing = _existing_outputs(state_dir) if state_dir.is_dir() else {}
    blocking = {n: k for n, k in existing.items() if k in ("directory", "special file")}
    if blocking:
        listed = ", ".join(f"{n} ({k})" for n, k in blocking.items())
        raise SystemExit(f"refusing to replace {listed} in {state_dir}; remove them by hand")
    if existing and not force:
        listed = ", ".join(f"{n} ({k})" for n, k in existing.items())
        raise SystemExit(f"{state_dir} already holds certificate outputs: {listed}. Pass --force to replace them")
    return existing


def _stage_certs(work: Path, state_dir: Path, hostnames: list[str], ips: list[str], days: int) -> dict:
    """Create every output in `work`. certs.json records the final paths."""
    _new_ca("ca", "/CN=ZenibaOS paced fixture test CA", days, work)
    _new_ca("rogue-ca", "/CN=ZenibaOS paced fixture untrusted CA", days, work)
    _new_leaf("good", "ca", hostnames, ips, days, work)
    _new_leaf("wrong-host", "ca", ["wrong-host.invalid"], [], days, work)
    _new_leaf("untrusted", "rogue-ca", hostnames, ips, days, work)
    _openssl("x509", "-in", "ca.crt", "-outform", "DER", "-out", "ca.der", cwd=work)
    for leftover in work.glob("*.srl"):
        leftover.unlink()
    # The rogue CA key is not needed after signing.
    (work / "rogue-ca.key").unlink()
    info = {
        "state_dir": str(state_dir),
        "hostnames": hostnames,
        "ips": ips,
        "days": days,
        "trust_anchor_pem": str(state_dir / "ca.crt"),
        "trust_anchor_der": str(state_dir / "ca.der"),
        "ca_sha256": cert_fingerprint(work / "ca.crt"),
        "not_before": cert_field(work / "good.crt", "-startdate"),
        "not_after": cert_field(work / "good.crt", "-enddate"),
    }
    fd = os.open(work / "certs.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(info, indent=2) + "\n")
    staged = sorted(p.name for p in work.iterdir())
    if staged != sorted(CERT_OUTPUTS):
        raise SystemExit(f"internal error: staged {staged}, expected {sorted(CERT_OUTPUTS)}")
    for name in CERT_KEYS:
        os.chmod(work / name, 0o600)
    return info


def _publish_certs(work: Path, state_dir: Path, force: bool) -> None:
    """Move staged outputs into the state directory by renaming over each name.

    With `force`, os.replace swaps the directory entry, so an old symlink is
    replaced and its target left alone. Without `force`, each output is
    hard-linked to its final name, which fails if anything appeared there
    since preflight. A failure removes the entries this call already created.
    """
    created: list[Path] = []
    try:
        for name in CERT_OUTPUTS:
            src, dst = work / name, state_dir / name
            if force:
                os.replace(src, dst)
            else:
                os.link(src, dst, follow_symlinks=False)
                created.append(dst)
    except OSError as exc:
        for dst in created:
            src = work / dst.name
            try:
                if os.path.samestat(os.lstat(dst), os.lstat(src)):
                    dst.unlink()
            except OSError:
                pass
        raise SystemExit(f"could not publish certificates into {state_dir}: {exc}") from exc


def generate_certs(state_dir: Path, hostnames: list[str], ips: list[str], days: int, force: bool) -> dict:
    state_dir = check_state_dir(state_dir)
    preflight_cert_outputs(state_dir, force)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    with tempfile.TemporaryDirectory(dir=state_dir, prefix=".certs-") as tmp:
        work = Path(tmp)
        info = _stage_certs(work, state_dir, hostnames, ips, days)
        # Check again in case something appeared while openssl ran.
        preflight_cert_outputs(state_dir, force)
        _publish_certs(work, state_dir, force)
    return info


def cert_field(path: Path, flag: str) -> str:
    out = subprocess.run(["openssl", "x509", "-in", str(path), "-noout", flag], check=True,
                         capture_output=True, text=True).stdout.strip()  # fmt: skip
    return out.split("=", 1)[1]


def cert_fingerprint(path: Path) -> str:
    der = ssl.PEM_cert_to_DER_cert(path.read_text())
    return hashlib.sha256(der).hexdigest()


def server_context(state_dir: Path, variant: str) -> ssl.SSLContext:
    if variant not in VARIANTS:
        raise SystemExit(f"unknown certificate variant {variant!r}; choose from {', '.join(VARIANTS)}")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    cert = state_dir / f"{variant}.crt"
    key = state_dir / f"{variant}.key"
    if not cert.exists():
        raise SystemExit(f"{cert} missing; run `fixture.py certs` first")
    ctx.load_cert_chain(cert, key)
    return ctx


# ---------------------------------------------------------------------------
# Server


class EventLog:
    """Thread-safe JSON-lines event log with a monotonic timeline."""

    def __init__(self, stream=None, path: Path | None = None):
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._stream = stream
        self._file = open(path, "a", buffering=1) if path else None
        self.events: list[dict] = []

    def emit(self, event: str, **fields) -> dict:
        record = {"t_ms": round((time.monotonic() - self._t0) * 1000, 1), "event": event, **fields}
        line = json.dumps(record, sort_keys=False)
        with self._lock:
            self.events.append(record)
            for out in (self._stream, self._file):
                if out is not None:
                    out.write(line + "\n")
                    out.flush()
        return record

    def close(self) -> None:
        if self._file:
            self._file.close()


class RequestCounter:
    def __init__(self):
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def increment(self, request_id: str) -> int:
        with self._lock:
            count = self._counts.get(request_id, 0) + 1
            self._counts[request_id] = count
            return count

    def get(self, request_id: str) -> int:
        with self._lock:
            return self._counts.get(request_id, 0)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class BadParameter(ValueError):
    pass


def _int_param(query: dict, name: str, default: int, low: int, high: int) -> int:
    values = query.get(name)
    if not values:
        return default
    try:
        value = int(values[-1])
    except ValueError:
        raise BadParameter(f"{name} must be an integer") from None
    if not low <= value <= high:
        raise BadParameter(f"{name} must be between {low} and {high}")
    return value


def parse_body_params(query: dict) -> dict:
    seed = query.get("seed", [DEFAULT_SEED])[-1]
    if not SEED_RE.match(seed):
        raise BadParameter("seed must match [A-Za-z0-9._-]{1,64}")
    return {
        "size": _int_param(query, "size", DEFAULT_SIZE, 0, MAX_SIZE),
        "seed": seed,
        "chunk": _int_param(query, "chunk", DEFAULT_CHUNK, 1, MAX_CHUNK),
        "first_pause_ms": _int_param(query, "first_pause_ms", DEFAULT_FIRST_PAUSE_MS, 0, MAX_PAUSE_MS),
        "interval_ms": _int_param(query, "interval_ms", DEFAULT_INTERVAL_MS, 0, MAX_INTERVAL_MS),
    }


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ZenibaPacedFixture/1"
    sys_version = ""

    # Silence the default stderr access log; the event log replaces it.
    def log_message(self, format, *args):  # noqa: A002
        pass

    @property
    def log(self) -> EventLog:
        return self.server.event_log

    def _send_json(self, status: int, payload: dict) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):  # noqa: N802
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
        try:
            if len(parts) == 2 and parts[0] == "paced":
                self._paced(parts[1], query)
            elif parts == ["manifest"]:
                params = parse_body_params(query)
                self._send_json(200, manifest(params["size"], params["seed"]))
            elif len(parts) == 2 and parts[0] == "requests":
                self._send_json(200, {"request_id": parts[1], "count": self.server.counter.get(parts[1])})
            elif parts == ["requests"]:
                self._send_json(200, {"counts": self.server.counter.snapshot()})
            else:
                self._send_json(404, {"error": "not found"})
        except BadParameter as err:
            self._send_json(400, {"error": str(err)})

    def _paced(self, request_id: str, query: dict) -> None:
        if not REQUEST_ID_RE.match(request_id):
            raise BadParameter("request ID must match [A-Za-z0-9._-]{1,64}")
        params = parse_body_params(query)
        count = self.server.counter.increment(request_id)
        peer = self.client_address[0]
        self.log.emit("request", request_id=request_id, count=count, repeat=count > 1, peer=peer, **params)
        if count > 1:
            self.log.emit("repeat_detected", request_id=request_id, count=count, peer=peer)

        expected = manifest(params["size"], params["seed"])
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(params["size"]))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Zeniba-Request-Id", request_id)
        self.send_header("X-Zeniba-Request-Count", str(count))
        self.send_header("X-Zeniba-Body-Sha256", expected["sha256"])
        self.end_headers()
        self.close_connection = True

        digest = hashlib.sha256()
        sent = 0
        started = time.monotonic()
        try:
            for index, chunk in enumerate(body_chunks(params["size"], params["seed"], params["chunk"])):
                if index == 1 and params["first_pause_ms"]:
                    self.log.emit("pause", request_id=request_id, ms=params["first_pause_ms"])
                    time.sleep(params["first_pause_ms"] / 1000)
                elif index > 1 and params["interval_ms"]:
                    time.sleep(params["interval_ms"] / 1000)
                self.wfile.write(chunk)
                self.wfile.flush()
                sent += len(chunk)
                digest.update(chunk)
                if index == 0:
                    self.log.emit("first_chunk", request_id=request_id, bytes=sent)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError) as err:
            self.log.emit("aborted", request_id=request_id, count=count, bytes=sent,
                          error=type(err).__name__)  # fmt: skip
            return
        self.log.emit(
            "complete", request_id=request_id, count=count, bytes=sent, sha256=digest.hexdigest(),
            duration_ms=round((time.monotonic() - started) * 1000, 1),
        )  # fmt: skip


class FixtureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    handshake_timeout = 30.0

    def __init__(self, address, context: ssl.SSLContext, event_log: EventLog):
        self.ssl_context = context
        self.event_log = event_log
        self.counter = RequestCounter()
        super().__init__(address, FixtureHandler)

    def finish_request(self, request, client_address):
        # Run the TLS handshake on the worker thread so a slow or failing
        # client cannot stall the accept loop, and log handshake failures:
        # a device rejecting the certificate shows up here.
        request.settimeout(self.handshake_timeout)
        try:
            tls = self.ssl_context.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError) as err:
            self.event_log.emit("tls_error", peer=client_address[0], error=str(err))
            return
        tls.settimeout(None)
        try:
            super().finish_request(tls, client_address)
        finally:
            try:
                tls.close()
            except OSError:
                pass


def make_server(state_dir: Path, variant: str, bind: str, port: int, event_log: EventLog) -> FixtureServer:
    context = server_context(state_dir, variant)
    return FixtureServer((bind, port), context, event_log)


# ---------------------------------------------------------------------------
# Client


class Fetcher:
    """Verifying HTTPS client that can connect to one address but verify another name."""

    def __init__(self, ca: Path | None, hostname: str, port: int, connect: str | None = None, timeout=60.0):
        self.context = ssl.create_default_context(cafile=str(ca) if ca else None)
        self.hostname = hostname
        self.port = port
        self.connect = connect or hostname
        self.timeout = timeout

    def _connection(self) -> http.client.HTTPConnection:
        raw = socket.create_connection((self.connect, self.port), timeout=self.timeout)
        tls = self.context.wrap_socket(raw, server_hostname=self.hostname)
        conn = http.client.HTTPConnection(self.hostname, self.port, timeout=self.timeout)
        conn.sock = tls
        return conn

    def get_json(self, path: str) -> dict:
        conn = self._connection()
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            payload = json.loads(resp.read())
            if resp.status != 200:
                raise RuntimeError(f"GET {path}: HTTP {resp.status}: {payload}")
            return payload
        finally:
            conn.close()

    def fetch(self, request_id: str, params: dict, read_size: int = 4096, stop_after: int | None = None) -> dict:
        """Stream /paced/<request_id>, hashing incrementally. Returns a result record."""
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        path = f"/paced/{urllib.parse.quote(request_id)}" + (f"?{query}" if query else "")
        t0 = time.monotonic()

        def ms() -> float:
            return round((time.monotonic() - t0) * 1000, 1)

        timeline = []
        conn = self._connection()
        timeline.append({"t_ms": ms(), "event": "tls_established"})
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            timeline.append({"t_ms": ms(), "event": "headers", "status": resp.status})
            if resp.status != 200:
                raise RuntimeError(f"GET {path}: HTTP {resp.status}: {resp.read()[:200]!r}")
            digest = hashlib.sha256()
            received = 0
            while True:
                data = resp.read1(read_size)
                if not data:
                    break
                if received == 0:
                    timeline.append({"t_ms": ms(), "event": "first_bytes", "bytes": len(data)})
                received += len(data)
                digest.update(data)
                if stop_after is not None and received >= stop_after:
                    timeline.append({"t_ms": ms(), "event": "client_abort", "bytes": received})
                    break
            if stop_after is None:
                timeline.append({"t_ms": ms(), "event": "final_bytes", "bytes": received})
            return {
                "request_id": request_id,
                "server_request_id": resp.getheader("X-Zeniba-Request-Id"),
                "server_count": int(resp.getheader("X-Zeniba-Request-Count", "0")),
                "content_length": int(resp.getheader("Content-Length", "-1")),
                "expected_sha256": resp.getheader("X-Zeniba-Body-Sha256"),
                "bytes": received,
                "sha256": digest.hexdigest(),
                "timeline": timeline,
            }
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Tufty RTC (PCF85063A) time registers

RTC_I2C_ADDRESS = 0x51
RTC_SECONDS_REGISTER = 0x04


def _bcd(value: int) -> int:
    return ((value // 10) << 4) | (value % 10)


def rtc_registers(when: time.struct_time) -> bytes:
    """PCF85063A registers 0x04..0x0A for a UTC time.

    Order: seconds (bit 7 OS flag cleared), minutes, hours (24-hour mode),
    days, weekdays (0 = Sunday), months, years since 2000. All BCD except
    the weekday.
    """
    if not 2000 <= when.tm_year <= 2099:
        raise ValueError("PCF85063A stores years 2000-2099")
    weekday = (when.tm_wday + 1) % 7  # struct_time: Monday = 0
    return bytes([
        _bcd(when.tm_sec % 60), _bcd(when.tm_min), _bcd(when.tm_hour), _bcd(when.tm_mday),
        weekday, _bcd(when.tm_mon), _bcd(when.tm_year - 2000),
    ])  # fmt: skip


def rtc_snippet(when: time.struct_time) -> str:
    regs = "bytes([" + ", ".join(f"0x{b:02x}" for b in rtc_registers(when)) + "])"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", when)
    return (
        f"# Sets the Tufty PCF85063A to {stamp} (UTC).\n"
        "from machine import I2C, Pin\n"
        "Pin(41, Pin.OUT, value=1)  # POWER_EN feeds the I2C devices\n"
        "i2c = I2C(0, sda=Pin(4), scl=Pin(5), freq=400_000)\n"
        f"i2c.writeto_mem(0x{RTC_I2C_ADDRESS:02x}, 0x{RTC_SECONDS_REGISTER:02x}, {regs})\n"
        f"print(i2c.readfrom_mem(0x{RTC_I2C_ADDRESS:02x}, 0x{RTC_SECONDS_REGISTER:02x}, 7))\n"
    )


# ---------------------------------------------------------------------------
# Command line


def _add_body_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--size", type=int, default=DEFAULT_SIZE, help="body size in bytes")
    p.add_argument("--seed", default=DEFAULT_SEED, help="body seed; changes the content and digest")


def cmd_certs(args) -> int:
    info = generate_certs(Path(args.state_dir), args.hostname, args.ip, args.days, args.force)
    print(json.dumps(info, indent=2))
    return 0


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def cmd_serve(args) -> int:
    state_dir = check_state_dir(Path(args.state_dir))
    event_log = EventLog(stream=sys.stdout, path=Path(args.log) if args.log else None)
    server = make_server(state_dir, args.variant, args.bind, args.port, event_log)
    # Stop cleanly on SIGTERM too; a backgrounded job in a non-interactive
    # shell ignores SIGINT.
    signal.signal(signal.SIGTERM, _raise_interrupt)
    host, port = server.server_address[:2]
    event_log.emit("listening", bind=host, port=port, variant=args.variant, state_dir=str(state_dir))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        event_log.emit("stopped", counts=server.counter.snapshot())
        event_log.close()
    return 0


def cmd_fetch(args) -> int:
    ca = Path(args.ca) if args.ca else check_state_dir(Path(args.state_dir)) / "ca.crt"
    fetcher = Fetcher(ca, args.hostname, args.port, args.connect)
    params = {
        "size": args.size,
        "seed": args.seed,
        "chunk": args.chunk,
        "first_pause_ms": args.first_pause_ms,
        "interval_ms": args.interval_ms,
    }
    request_id = args.id or f"host-{os.getpid()}-{int(time.time())}"
    result = fetcher.fetch(request_id, params)
    expected = manifest(args.size, args.seed)
    result["manifest_sha256"] = expected["sha256"]
    result["digest_ok"] = result["sha256"] == expected["sha256"] and result["bytes"] == expected["size"]
    result["repeat"] = result["server_count"] > 1
    print(json.dumps(result, indent=2))
    if not result["digest_ok"]:
        print("digest or size mismatch", file=sys.stderr)
        return 1
    if result["repeat"]:
        print(f"server saw request {request_id} {result['server_count']} times", file=sys.stderr)
        return 3
    return 0


def cmd_rtc(args) -> int:
    when = time.gmtime(time.time() + args.lead) if args.at is None else time.strptime(args.at, "%Y-%m-%dT%H:%M:%SZ")
    print(rtc_snippet(when), end="")
    return 0


def cmd_manifest(args) -> int:
    print(json.dumps(manifest(args.size, args.seed), indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("certs", help="create test CA and server certificates")
    p.add_argument("--state-dir", default=default_state_dir())
    p.add_argument("--hostname", action="append", help=f"DNS name for the server (default {DEFAULT_HOSTNAME})")
    p.add_argument("--ip", action="append", default=[], help="IP address SAN, repeatable")
    p.add_argument("--days", type=int, default=30, help="certificate validity in days")
    p.add_argument("--force", action="store_true", help="replace existing certificates")
    p.set_defaults(func=cmd_certs)

    p = sub.add_parser("serve", help="run the paced HTTPS server")
    p.add_argument("--state-dir", default=default_state_dir())
    p.add_argument("--variant", choices=VARIANTS, default="good", help="certificate the server presents")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--log", help="append JSON-lines events to this file as well as stdout")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("fetch", help="download from the fixture and verify the digest")
    p.add_argument("--state-dir", default=default_state_dir())
    p.add_argument("--ca", help="trust anchor PEM (default: <state-dir>/ca.crt)")
    p.add_argument("--hostname", default=DEFAULT_HOSTNAME, help="name to verify and send as SNI")
    p.add_argument("--connect", help="address to connect to (default: --hostname)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--id", help="request ID (default: generated)")
    _add_body_args(p)
    p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK)
    p.add_argument("--first-pause-ms", type=int, default=DEFAULT_FIRST_PAUSE_MS)
    p.add_argument("--interval-ms", type=int, default=DEFAULT_INTERVAL_MS)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("rtc", help="print a MicroPython snippet that sets the Tufty RTC to UTC")
    p.add_argument("--lead", type=float, default=0, help="seconds to add to the current time")
    p.add_argument("--at", help="explicit UTC time, YYYY-MM-DDTHH:MM:SSZ")
    p.set_defaults(func=cmd_rtc)

    p = sub.add_parser("manifest", help="print expected size and digest")
    _add_body_args(p)
    p.set_defaults(func=cmd_manifest)

    args = parser.parse_args(argv)
    if args.command == "certs" and not args.hostname:
        args.hostname = [DEFAULT_HOSTNAME]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
