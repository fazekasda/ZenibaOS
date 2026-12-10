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
  rtc       print MicroPython that sets and verifies both Tufty clocks
  rtc-state compare the badge's reported clocks with the host's UTC clock
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import http.client
import json
import os
import re
import secrets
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


# State directory layout. Each `certs` run builds one complete, immutable set
# in generations/<id>/ and publishes it by atomically replacing the `current`
# symlink. Every name in CERT_OUTPUTS at the top of the state directory is a
# fixed symlink to current/<name>, so all of them switch to the new set in one
# rename. A writer holds an exclusive lock on .lock for the whole run; `serve`
# holds a shared lock while it resolves `current` and loads its key pair.
#
#   state/
#     .lock
#     current -> generations/20261205T101500Z-1a2b3c4d
#     generations/20261205T101500Z-1a2b3c4d/{ca.key, ca.crt, ..., certs.json}
#     ca.crt -> current/ca.crt    (one link per CERT_OUTPUTS name)
CERT_OUTPUTS = (
    "ca.key", "ca.crt", "ca.der", "rogue-ca.crt",
    "good.key", "good.crt", "wrong-host.key", "wrong-host.crt", "untrusted.key", "untrusted.crt",
    "certs.json",
)  # fmt: skip
CERT_KEYS = tuple(name for name in CERT_OUTPUTS if name.endswith(".key"))
CURRENT = "current"
GENERATIONS = "generations"
LOCK = ".lock"
GENERATION_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")
STAGING_PREFIX = ".staging-"
# Every name openssl and _stage_certs create in a staging directory, including
# intermediates deleted before the rename. A failed run unlinks only these.
STAGING_NAMES = frozenset(
    {*CERT_OUTPUTS, "rogue-ca.key", "ca.cnf", "rogue-ca.cnf", "ca.srl", "rogue-ca.srl"}
    | {f"{leaf}.{ext}" for leaf in VARIANTS for ext in ("ext", "csr")}
)


def _entry_kind(st: os.stat_result) -> str:
    if stat.S_ISREG(st.st_mode):
        return "file"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if stat.S_ISDIR(st.st_mode):
        return "directory"
    return "special file"


def _existing_outputs(state_dir: Path) -> dict[str, str]:
    """Map each published name already present to its kind, without following symlinks."""
    found = {}
    for name in (*CERT_OUTPUTS, CURRENT):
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
    """Refuse before any change if a published name is in the way.

    Without `force`, any existing entry refuses, including a dangling symlink.
    With `force`, regular files and symlinks (dangling or not) are replaced by
    renaming a new symlink over the name, so an old symlink's target is never
    written. A directory or special file refuses even with `force`, and so
    does a `generations` entry that is not a plain directory.
    """
    if os.path.lexists(state_dir) and not state_dir.is_dir():
        raise SystemExit(f"refusing state directory {state_dir}: it exists and is not a directory")
    if not state_dir.is_dir():
        return {}
    generations = state_dir / GENERATIONS
    if os.path.lexists(generations) and not stat.S_ISDIR(os.lstat(generations).st_mode):
        kind = _entry_kind(os.lstat(generations))
        raise SystemExit(f"refusing to use {generations} ({kind}); remove it by hand")
    existing = _existing_outputs(state_dir)
    blocking = {n: k for n, k in existing.items() if k in ("directory", "special file")}
    if blocking:
        listed = ", ".join(f"{n} ({k})" for n, k in blocking.items())
        raise SystemExit(f"refusing to replace {listed} in {state_dir}; remove them by hand")
    if existing and not force:
        listed = ", ".join(f"{n} ({k})" for n, k in existing.items())
        raise SystemExit(f"{state_dir} already holds certificate outputs: {listed}. Pass --force to replace them")
    return existing


class PublishedNotDurable(Exception):
    """`current` already names the new generation, but syncing the state directory failed.

    The new set is what readers see now. After a crash the directory may show
    the previous set again, or old and new top-level links side by side.
    """

    def __init__(self, info: dict, error: OSError):
        super().__init__(str(error))
        self.info = info
        self.error = error


@contextlib.contextmanager
def _state_lock(state_dir: Path, operation: int):
    """Hold `.lock` in `state_dir`: LOCK_EX for a `certs` run, LOCK_SH for a reader.

    Writers exclude each other and every reader. Readers only exclude writers.
    """
    path = state_dir / LOCK
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise SystemExit(f"cannot open lock file {path}: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SystemExit(f"lock file {path} is not a regular file; remove it by hand")
        fcntl.flock(fd, operation)
        yield
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _current_generation(state_dir: Path) -> str | None:
    """The generation ID `current` names, or None if it is missing or not ours."""
    try:
        target = os.readlink(state_dir / CURRENT)
    except OSError:
        return None
    parent, _, gen_id = target.partition("/")
    if parent != GENERATIONS or not GENERATION_RE.match(gen_id):
        return None
    return gen_id


def resolve_generation(state_dir: Path) -> Path:
    """Directory holding one complete certificate set.

    Readers that need more than one file (a key and its certificate, or a CA
    and certs.json) load all of them from this directory. A concurrent
    `certs --force` then cannot hand them files from two different sets. A
    state directory written by an older version of this tool has no `current`
    and its files are read in place.
    """
    if not os.path.lexists(state_dir / CURRENT):
        return state_dir
    gen_id = _current_generation(state_dir)
    if gen_id is None:
        raise SystemExit(f"{state_dir / CURRENT} does not point into {GENERATIONS}/; run `certs --force`")
    return state_dir / GENERATIONS / gen_id


def _stage_certs(work: Path, state_dir: Path, gen_id: str, hostnames: list[str], ips: list[str], days: int) -> dict:
    """Create every output in `work`. certs.json records the published paths."""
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
        "generation": gen_id,
        "generation_dir": str(state_dir / GENERATIONS / gen_id),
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
    for name in CERT_OUTPUTS:
        fd = os.open(work / name, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return info


def _replace_symlink(target: str, path: Path) -> None:
    """Point `path` at `target` with one rename, never following an old symlink."""
    tmp = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
    os.symlink(target, tmp)
    try:
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _publish_certs(state_dir: Path, gen_id: str, force: bool) -> None:
    """Make generations/<gen_id> the published set.

    First every top-level name becomes a symlink to current/<name>. Those
    links only resolve through `current`, which still names the previous set
    (or nothing, for a fresh or flat-layout directory), so a reader sees the
    old set or a missing file, never a mix. Replacing `current` is the one
    step that switches readers to the new set.

    With `force`, each name is replaced by renaming a new symlink over it.
    Without `force`, each symlink is created exclusively, which fails if
    anything took the name since preflight; the links this call created are
    then removed again.
    """
    created: list[tuple[Path, str]] = []

    def put(path: Path, target: str) -> None:
        if os.path.islink(path) and os.readlink(path) == target:
            return
        if force:
            _replace_symlink(target, path)
        else:
            os.symlink(target, path)
            created.append((path, target))

    try:
        for name in CERT_OUTPUTS:
            put(state_dir / name, f"{CURRENT}/{name}")
        put(state_dir / CURRENT, f"{GENERATIONS}/{gen_id}")
    except OSError as exc:
        for path, target in reversed(created):
            with contextlib.suppress(OSError):
                if os.readlink(path) == target:
                    path.unlink()
        raise SystemExit(
            f"could not publish certificates into {state_dir}: {exc}. "
            "`current` was not changed, so the new set is not active"
        ) from exc
    # The new set is active from here on. An OSError past this point means
    # the switch happened but may not survive a crash; the caller reports it
    # as such rather than as an ordinary failure.
    _fsync_dir(state_dir)


def _discard_own(directory: Path, names: frozenset[str]) -> None:
    """Remove a directory this invocation created, without recursing.

    Only `names` (files this run may have written there) are unlinked, then
    the directory is removed with rmdir. Anything else that appeared in it
    makes rmdir fail, and the directory stays with a warning.
    """
    for name in names:
        with contextlib.suppress(OSError):
            os.unlink(directory / name)
    try:
        directory.rmdir()
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"warning: leaving {directory} in place: {exc}", file=sys.stderr)


_RENAME_NOREPLACE = 1
_AT_FDCWD = -100


def _rename_noreplace(src: Path, dst: Path) -> None:
    """Rename `src` to `dst`, failing with FileExistsError if `dst` exists.

    A plain rename would silently replace an empty directory at `dst`.
    renameat2(RENAME_NOREPLACE) checks and renames in one step. Without it
    there is no safe way to publish: checking `dst` first and then renaming
    leaves a window where another process can create an empty directory
    that the rename replaces. So when the C library lacks renameat2, or the
    kernel or filesystem rejects RENAME_NOREPLACE, this raises instead and
    never falls back to a replacing rename.
    """
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, "the C library has no renameat2(); " + _NOREPLACE_HINT, str(src), None, str(dst))
    if renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE) == 0:
        return
    err = ctypes.get_errno()
    if err in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
        raise OSError(err, f"renameat2(RENAME_NOREPLACE) is not supported here ({os.strerror(err)}); "
                      + _NOREPLACE_HINT, str(src), None, str(dst))  # fmt: skip
    raise OSError(err, os.strerror(err), str(src), None, str(dst))


_NOREPLACE_HINT = ("certs needs an atomic no-replace rename on Linux; "
                   "put --state-dir on a local filesystem such as ext4, xfs, btrfs or tmpfs")  # fmt: skip


def _new_generation_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(4)


def _unused_generation_id(generations: Path) -> str:
    """A generation ID with nothing at generations/<id> yet."""
    for _ in range(8):
        gen_id = _new_generation_id()
        if not os.path.lexists(generations / gen_id):
            return gen_id
    raise SystemExit(f"could not find an unused generation ID in {generations}")


def generate_certs(state_dir: Path, hostnames: list[str], ips: list[str], days: int, force: bool) -> dict:
    """Build a new generation and publish it.

    Earlier generations stay under generations/; see the retention notes in
    docs/paced-transfer-fixture.md. The run removes only the staging or
    generation directory it created itself, and only while the new set is
    not active.
    """
    state_dir = check_state_dir(state_dir)
    preflight_cert_outputs(state_dir, force)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    with _state_lock(state_dir, fcntl.LOCK_EX):
        # Check again under the lock: a competing run may have published.
        preflight_cert_outputs(state_dir, force)
        generations = state_dir / GENERATIONS
        generations.mkdir(mode=0o700, exist_ok=True)
        gen_id = _unused_generation_id(generations)
        work = Path(tempfile.mkdtemp(dir=generations, prefix=STAGING_PREFIX))
        own = work  # the directory this run created, under its current name
        try:
            info = _stage_certs(work, state_dir, gen_id, hostnames, ips, days)
            # Check again in case something appeared while openssl ran.
            preflight_cert_outputs(state_dir, force)
            _fsync_dir(work)
            # Never replaces anything already at generations/<gen_id>.
            _rename_noreplace(work, generations / gen_id)
            own = generations / gen_id
            _fsync_dir(generations)
        except OSError as exc:
            _discard_own(own, STAGING_NAMES)
            raise SystemExit(
                f"could not stage certificates in {generations}: {exc}. "
                "`current` was not changed, so the new set is not active"
            ) from exc
        except BaseException:
            _discard_own(own, STAGING_NAMES)
            raise
        try:
            _publish_certs(state_dir, gen_id, force)
        except OSError as exc:
            # _publish_certs turns failures before the switch into SystemExit,
            # so this is the directory sync after `current` changed.
            raise PublishedNotDurable(info, exc) from exc
        except BaseException:
            if _current_generation(state_dir) != gen_id:
                _discard_own(own, STAGING_NAMES)
            raise
        # The new set is active and durable. Nothing past this point can fail
        # the run, so no cleanup happens here.
    return info


def cert_field(path: Path, flag: str) -> str:
    out = subprocess.run(["openssl", "x509", "-in", str(path), "-noout", flag], check=True,
                         capture_output=True, text=True).stdout.strip()  # fmt: skip
    return out.split("=", 1)[1]


def cert_fingerprint(path: Path) -> str:
    der = ssl.PEM_cert_to_DER_cert(path.read_text())
    return hashlib.sha256(der).hexdigest()


def load_server_context(state_dir: Path, variant: str) -> tuple[Path, ssl.SSLContext]:
    """Resolve `current` and load the key pair under a shared lock on `.lock`.

    While the lock is held a `certs` run cannot switch `current` or replace
    the plain files of an older layout, so the key and certificate always
    come from one set. The caller releases it
    before accepting connections, so a running server never blocks `certs`.
    """
    if not state_dir.is_dir():
        raise SystemExit(f"{state_dir} missing; run `fixture.py certs` first")
    with _state_lock(state_dir, fcntl.LOCK_SH):
        source = resolve_generation(state_dir)
        return source, _context_from(source, variant)


def server_context(state_dir: Path, variant: str) -> ssl.SSLContext:
    return load_server_context(state_dir, variant)[1]


def _context_from(source: Path, variant: str) -> ssl.SSLContext:
    """Load the key and certificate from one directory so they always match."""
    if variant not in VARIANTS:
        raise SystemExit(f"unknown certificate variant {variant!r}; choose from {', '.join(VARIANTS)}")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    cert = source / f"{variant}.crt"
    key = source / f"{variant}.key"
    if not cert.exists():
        raise SystemExit(f"{cert} missing; run `fixture.py certs` first")
    ctx.load_cert_chain(cert, key)
    return ctx


# ---------------------------------------------------------------------------
# Server


class EventLog:
    """Thread-safe JSON-lines event log with a monotonic timeline.

    Every record carries `session`, a random ID chosen when the log is
    created. `t_ms` counts from that moment, so times from two sessions
    appended to one file are not comparable. A reader keeps them apart by
    `session`."""

    def __init__(self, stream=None, path: Path | None = None):
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self.session = secrets.token_hex(8)
        self._stream = stream
        self._file = open(path, "a", buffering=1) if path else None
        self.events: list[dict] = []

    def now_ms(self) -> float:
        """The current time on this log's timeline, unrounded."""
        return (time.monotonic() - self._t0) * 1000

    def emit(self, event: str, **fields) -> dict:
        with self._lock:
            # Stamped under the lock, so the order of the lines is the order
            # of their times.
            record = {"t_ms": round((time.monotonic() - self._t0) * 1000, 1), "session": self.session,
                      "event": event, **fields}
            line = json.dumps(record, sort_keys=False)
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
    framing = query.get("framing", ["length"])[-1]
    if framing not in ("length", "chunked"):
        raise BadParameter("framing must be length or chunked")
    return {
        "size": _int_param(query, "size", DEFAULT_SIZE, 0, MAX_SIZE),
        "seed": seed,
        "chunk": _int_param(query, "chunk", DEFAULT_CHUNK, 1, MAX_CHUNK),
        "first_pause_ms": _int_param(query, "first_pause_ms", DEFAULT_FIRST_PAUSE_MS, 0, MAX_PAUSE_MS),
        "interval_ms": _int_param(query, "interval_ms", DEFAULT_INTERVAL_MS, 0, MAX_INTERVAL_MS),
        "framing": framing,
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
        if params["framing"] == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
        else:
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
                # Taken before the write: no byte of this chunk leaves the
                # server earlier. The record itself is stamped after flush().
                start_ms = self.log.now_ms()
                if params["framing"] == "chunked":
                    self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
                sent += len(chunk)
                digest.update(chunk)
                if index == 0:
                    self.log.emit("first_chunk", request_id=request_id, bytes=sent)
                if self.server.log_chunks:
                    self.log.emit("chunk", request_id=request_id, index=index, offset=sent - len(chunk),
                                  bytes=len(chunk), start_ms=round(start_ms, 1))  # fmt: skip
            if params["framing"] == "chunked":
                # Terminating zero-size chunk; its framing bytes are not
                # part of the body, so `sent` and the digest stay unchanged.
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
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

    def __init__(self, address, context: ssl.SSLContext, event_log: EventLog, log_chunks: bool = False):
        self.ssl_context = context
        self.event_log = event_log
        self.log_chunks = log_chunks
        self.counter = RequestCounter()
        super().__init__(address, FixtureHandler)

    def finish_request(self, request, client_address):
        # Run the TLS handshake on the worker thread so a slow or failing
        # client cannot stall the accept loop, and log handshake failures:
        # a device rejecting the certificate shows up here.
        request.settimeout(self.handshake_timeout)
        # Send each chunk as soon as it is written. With Nagle's algorithm the
        # first chunk waits behind the headers for the peer's delayed ACK
        # (about 40 ms on Linux), which shifts the pause seen by the client.
        try:
            request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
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


def make_server(state_dir: Path, variant: str, bind: str, port: int, event_log: EventLog,
                log_chunks: bool = False) -> FixtureServer:  # fmt: skip
    source, context = load_server_context(state_dir, variant)
    server = FixtureServer((bind, port), context, event_log, log_chunks)
    server.generation = source.name if source != state_dir else None
    return server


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
        params = {k: v for k, v in params.items() if v is not None}
        framing = params.pop("framing", "length")
        if framing not in ("length", "chunked"):
            raise ValueError(f"framing must be length or chunked, not {framing!r}")
        query = urllib.parse.urlencode(params)
        if framing == "chunked":
            query += ("&" if query else "") + "framing=chunked"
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
                "transfer_encoding": resp.getheader("Transfer-Encoding", ""),
                "expected_sha256": resp.getheader("X-Zeniba-Body-Sha256"),
                "bytes": received,
                "sha256": digest.hexdigest(),
                "timeline": timeline,
            }
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Tufty clocks: RP2350 AON timer (machine.RTC) and PCF85063A
#
# Stock Tufty 3.1.1 (pimoroni/micropython bw-1.29.0-gc, 41d1e00) has two
# clocks. mbedTLS reads the RP2350 AON timer through machine.RTC, so that one
# decides certificate validity. main.c restarts it at 2021-01-01 on every hard
# reset or wake from off. The PCF85063A keeps time across resets. At boot the
# stock badgeware/rtc.py copies the AON time into the PCF85063A when the AON
# year is 2025 or later, otherwise copies the PCF85063A into the AON timer
# when its year is 2025 or later. Setting only the PCF85063A therefore leaves
# TLS on the wrong time until a hard reset, and a soft reset can copy the stale
# AON time back over it. The snippets below set and check both.
#
# Tuple and weekday conventions in those sources:
#   machine.RTC().datetime(): (year, month, day, weekday, hour, minute, second, subsecond),
#       weekday Monday = 0 on read and ignored on write.
#   PCF85063A register 0x08: weekday 0-6, Sunday = 0 in Pimoroni's driver,
#       which converts with (dotw + 6) % 7 on read and (weekday + 1) % 7 on write.
#   pcf85063a.PCF85063A.datetime(): (year, month, day, hour, minute, second, weekday),
#       weekday Monday = 0.

RTC_I2C_ADDRESS = 0x51
RTC_CONTROL_1_REGISTER = 0x00
RTC_SECONDS_REGISTER = 0x04
RTC_CONTROL_1_STOP = 0x20
RTC_CONTROL_1_12_HOUR = 0x02
RTC_OS_FLAG = 0x80
# A pasted snippet reads the clocks back a few milliseconds after setting
# them. Allow for slow I2C and a second boundary between the two reads.
RTC_SET_TOLERANCE_S = 2


def _bcd(value: int) -> int:
    return ((value // 10) << 4) | (value % 10)


def _check_rtc_year(when: time.struct_time) -> None:
    if not 2000 <= when.tm_year <= 2099:
        raise ValueError("PCF85063A stores years 2000-2099")


def rtc_registers(when: time.struct_time) -> bytes:
    """PCF85063A registers 0x04..0x0A for a UTC time.

    Order: seconds (bit 7 OS flag cleared), minutes, hours (24-hour mode),
    days, weekdays (0 = Sunday), months, years since 2000. All BCD except
    the weekday.
    """
    _check_rtc_year(when)
    weekday = (when.tm_wday + 1) % 7  # struct_time: Monday = 0
    return bytes([
        _bcd(when.tm_sec % 60), _bcd(when.tm_min), _bcd(when.tm_hour), _bcd(when.tm_mday),
        weekday, _bcd(when.tm_mon), _bcd(when.tm_year - 2000),
    ])  # fmt: skip


def machine_rtc_tuple(when: time.struct_time) -> tuple[int, ...]:
    """machine.RTC().datetime() argument for a UTC time (weekday Monday = 0)."""
    _check_rtc_year(when)
    return (when.tm_year, when.tm_mon, when.tm_mday, when.tm_wday, when.tm_hour, when.tm_min, when.tm_sec % 60, 0)


# Shared by both snippets. Plain MicroPython: no f-strings with format specs,
# no datetime module, no time.mktime (its argument differs from CPython).
_RTC_PRELUDE = """\
import time
from machine import I2C, Pin, RTC
Pin(41, Pin.OUT, value=1)  # POWER_EN feeds the I2C devices
time.sleep_ms(10)
i2c = I2C(0, sda=Pin(4), scl=Pin(5), freq=400_000)
def _days(y, m, d):
    if m < 3:
        y -= 1
        m += 12
    return 365 * y + y // 4 - y // 100 + y // 400 + (153 * (m - 3) + 2) // 5 + d
def _secs(t):
    return ((_days(t[0], t[1], t[2]) * 24 + t[3]) * 60 + t[4]) * 60 + t[5]
def _wday(t):  # Monday = 0
    return (_days(t[0], t[1], t[2]) + 1) % 7
def _iso(t):
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % t
def _dec(b):
    return (b >> 4) * 10 + (b & 0x0F)
def _clocks():
    ctrl = i2c.readfrom_mem(0x51, 0x00, 1)[0]
    r = i2c.readfrom_mem(0x51, 0x04, 7)
    d = RTC().datetime()
    ext = (2000 + _dec(r[6]), _dec(r[5] & 0x1F), _dec(r[3] & 0x3F), _dec(r[2] & 0x3F), _dec(r[1] & 0x7F), _dec(r[0] & 0x7F))
    aon = (d[0], d[1], d[2], d[4], d[5], d[6])
    return ctrl, r, ext, aon, d[3]
"""


def rtc_snippet(when: time.struct_time) -> str:
    """MicroPython that sets both Tufty clocks to `when` (UTC) and verifies them.

    It prints `RTC_OK ...` on success and raises RuntimeError with
    `RTC_FAIL ...` otherwise.
    """
    regs = "bytes([" + ", ".join(f"0x{b:02x}" for b in rtc_registers(when)) + "])"
    target = (when.tm_year, when.tm_mon, when.tm_mday, when.tm_hour, when.tm_min, when.tm_sec % 60)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", when)
    return (
        f"# Sets both Tufty clocks to {stamp} (UTC) and checks them.\n"
        "# machine.RTC is the RP2350 AON timer that TLS reads. The PCF85063A keeps time across resets.\n"
        + _RTC_PRELUDE
        + f"TARGET = {target!r}\n"
        "ctrl = i2c.readfrom_mem(0x51, 0x00, 1)[0]\n"
        "if ctrl & 0x22:\n"
        "    raise RuntimeError('RTC_FAIL PCF85063A control_1=0x%02x: STOP or 12-hour mode set' % ctrl)\n"
        f"RTC().datetime({machine_rtc_tuple(when)!r})\n"
        f"i2c.writeto_mem(0x{RTC_I2C_ADDRESS:02x}, 0x{RTC_SECONDS_REGISTER:02x}, {regs})\n"
        "ctrl, r, ext, aon, aon_wday = _clocks()\n"
        "errors = []\n"
        "if r[0] & 0x80:\n"
        "    errors.append('PCF85063A oscillator-stop flag still set')\n"
        "if r[4] != (_wday(ext) + 1) % 7:\n"
        "    errors.append('PCF85063A weekday %d, expected %d (Sunday = 0)' % (r[4], (_wday(ext) + 1) % 7))\n"
        "if aon_wday != _wday(aon):\n"
        "    errors.append('machine.RTC weekday %d, expected %d (Monday = 0)' % (aon_wday, _wday(aon)))\n"
        "for name, t in (('machine.RTC', aon), ('PCF85063A', ext)):\n"
        "    lag = _secs(t) - _secs(TARGET)\n"
        f"    if not 0 <= lag <= {RTC_SET_TOLERANCE_S}:\n"
        "        errors.append('%s reads %s, %d s from target' % (name, _iso(t), lag))\n"
        f"if abs(_secs(aon) - _secs(ext)) > {RTC_SET_TOLERANCE_S}:\n"
        "    errors.append('clocks disagree by %d s' % (_secs(aon) - _secs(ext)))\n"
        "if errors:\n"
        "    raise RuntimeError('RTC_FAIL ' + '; '.join(errors))\n"
        "print('RTC_OK machine.RTC=%s PCF85063A=%s' % (_iso(aon), _iso(ext)))\n"
    )


def rtc_check_snippet() -> str:
    """Read-only MicroPython that reports both Tufty clocks.

    Prints one `RTC_STATE {...}` line. The badge has no reference clock, so
    the host compares the times with its own UTC clock.
    """
    return (
        "# Reads both Tufty clocks without changing them.\n"
        + _RTC_PRELUDE
        + "ctrl, r, ext, aon, aon_wday = _clocks()\n"
        "print('RTC_STATE {\"machine_rtc\": \"%s\", \"pcf85063a\": \"%s\", \"skew_s\": %d, "
        "\"os_flag\": %d, \"control_1\": %d}' % (_iso(aon), _iso(ext), _secs(aon) - _secs(ext), "
        "(r[0] >> 7) & 1, ctrl))\n"
    )


def parse_rtc_state(line: str, host_time: float | None = None) -> dict:
    """Decode an `RTC_STATE` line and compare it with the host's UTC clock.

    Positive offsets mean the badge clock is ahead of the host. `trusted`
    is true only when both clocks agree with the host within the backdate
    window and the oscillator ran continuously.
    """
    prefix = "RTC_STATE "
    start = line.find(prefix)
    if start < 0:
        raise ValueError("no RTC_STATE line")
    state = json.loads(line[start + len(prefix):].strip())
    host = time.time() if host_time is None else host_time
    for key in ("machine_rtc", "pcf85063a"):
        seconds = calendar.timegm(time.strptime(state[key], "%Y-%m-%dT%H:%M:%SZ"))
        state[f"{key}_offset_s"] = round(seconds - host, 1)
    state["stopped"] = bool(state["control_1"] & RTC_CONTROL_1_STOP)
    state["trusted"] = (
        not state["os_flag"]
        and not state["stopped"]
        and not state["control_1"] & RTC_CONTROL_1_12_HOUR
        and all(abs(state[f"{k}_offset_s"]) < BACKDATE_SECONDS for k in ("machine_rtc", "pcf85063a"))
    )
    return state



# ---------------------------------------------------------------------------
# Command line


def _add_body_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--size", type=int, default=DEFAULT_SIZE, help="body size in bytes")
    p.add_argument("--seed", default=DEFAULT_SEED, help="body seed; changes the content and digest")


# `certs` exit status when the new set is active but the directory sync failed.
# Any other failure exits 1 and leaves `current` unchanged.
EXIT_ACTIVE_NOT_DURABLE = 3


def cmd_certs(args) -> int:
    try:
        info = generate_certs(Path(args.state_dir), args.hostname, args.ip, args.days, args.force)
    except PublishedNotDurable as exc:
        print(json.dumps({**exc.info, "status": "active-not-durable"}, indent=2))
        print(
            f"warning: generation {exc.info['generation']} is ACTIVE. `current` already points at it and "
            f"readers get the new CA, but syncing {exc.info['state_dir']} failed ({exc.error}). "
            "After a crash the directory may show the old set, or old and new links mixed. "
            "Run `certs --force` again once the disk is healthy, and copy ca.der to the badge "
            "only after a run that exits 0.",
            file=sys.stderr,
        )
        return EXIT_ACTIVE_NOT_DURABLE
    print(json.dumps({**info, "status": "active"}, indent=2))
    return 0


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def cmd_serve(args) -> int:
    state_dir = check_state_dir(Path(args.state_dir))
    event_log = EventLog(stream=sys.stdout, path=Path(args.log) if args.log else None)
    server = make_server(state_dir, args.variant, args.bind, args.port, event_log, args.log_chunks)
    # Stop cleanly on SIGTERM too; a backgrounded job in a non-interactive
    # shell ignores SIGINT.
    signal.signal(signal.SIGTERM, _raise_interrupt)
    host, port = server.server_address[:2]
    event_log.emit(
        "listening",
        bind=host, port=port, variant=args.variant, state_dir=str(state_dir), generation=server.generation,
    )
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
        "framing": args.framing,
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
    if args.check:
        print(rtc_check_snippet(), end="")
        return 0
    when = time.gmtime(time.time() + args.lead) if args.at is None else time.strptime(args.at, "%Y-%m-%dT%H:%M:%SZ")
    print(rtc_snippet(when), end="")
    return 0


def cmd_rtc_state(args) -> int:
    line = args.line if args.line is not None else sys.stdin.read()
    state = parse_rtc_state(line)
    print(json.dumps(state, indent=2))
    return 0 if state["trusted"] else 1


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
    p.add_argument("--log-chunks", action="store_true",
                   help="log a `chunk` event for every body chunk, with the time its write started")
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
    p.add_argument("--framing", choices=("length", "chunked"), default="length",
                   help="response framing: Content-Length or chunked transfer coding")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("rtc", help="print MicroPython that sets and verifies both Tufty clocks in UTC")
    p.add_argument("--lead", type=float, default=0, help="seconds to add to the current time")
    p.add_argument("--at", help="explicit UTC time, YYYY-MM-DDTHH:MM:SSZ")
    p.add_argument("--check", action="store_true", help="print a read-only snippet that reports both clocks")
    p.set_defaults(func=cmd_rtc)

    p = sub.add_parser("rtc-state", help="compare an RTC_STATE line from the badge with the host clock")
    p.add_argument("line", nargs="?", help="the RTC_STATE line (default: read stdin)")
    p.set_defaults(func=cmd_rtc_state)

    p = sub.add_parser("manifest", help="print expected size and digest")
    _add_body_args(p)
    p.set_defaults(func=cmd_manifest)

    args = parser.parse_args(argv)
    if args.command == "certs" and not args.hostname:
        args.hostname = [DEFAULT_HOSTNAME]
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
