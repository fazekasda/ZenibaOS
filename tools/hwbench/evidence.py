# SPDX-License-Identifier: Apache-2.0
"""The session directory: identity, step records and attachments.

A session is a directory outside the repository holding the records of one
hardware bench session: `session.json` (identity and metadata),
`steps.jsonl` (one JSON record per step, appended) and `attachments/`
(files captured during the run). The directory is created with mode 0o700
and must never contain credentials; `set_redactions` lists secret strings
that `record`, `update_info` and `attach` refuse to store.
"""

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

VERDICTS = ("pass", "fail", "skip", "info")


class SessionError(Exception):
    """Raised when a session directory cannot be created or opened, or
    when data that must not enter the session is refused."""


def _atomic_write_json(path, obj, mode=0o600):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.chmod(path, mode)


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _walk_strings(obj):
    """Yield every str inside obj, including dict keys and nested items."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _walk_strings(key)
            yield from _walk_strings(value)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _walk_strings(item)


class Session:
    """One hardware bench session: the records kept in its directory."""

    def __init__(self, path, info):
        self.path = Path(path)
        self.info = info
        self._redactions = []

    # -- creation and opening ------------------------------------------

    @classmethod
    def create(cls, path, *, info):
        path = Path(path)
        if path.exists():
            if not path.is_dir() or any(path.iterdir()):
                raise SessionError(f"session path exists and is not empty: {path}")
        else:
            os.makedirs(path)
        os.chmod(path, 0o700)
        attachments = path / "attachments"
        os.makedirs(attachments, exist_ok=True)
        os.chmod(attachments, 0o700)
        full = dict(info)
        full["schema"] = 1
        full["created"] = _utc_now()
        _atomic_write_json(path / "session.json", full)
        return cls.open(path)

    @classmethod
    def open(cls, path):
        path = Path(path)
        session_json = path / "session.json"
        if not session_json.exists():
            raise SessionError(f"not a session directory (no session.json): {path}")
        mode = os.stat(path).st_mode & 0o077
        if mode != 0:
            raise SessionError(f"session directory is too open (mode {oct(0o777 & os.stat(path).st_mode)}): {path}")
        with open(session_json, encoding="utf-8") as fh:
            info = json.load(fh)
        return cls(path, info)

    # -- redaction -------------------------------------------------------

    def set_redactions(self, values):
        self._redactions = [str(v) for v in values if len(str(v)) >= 4]

    def add_redactions(self, values):
        self.set_redactions(list(self._redactions) + [v for v in values if v not in self._redactions])

    def mask(self, text):
        """`text` with every remembered secret replaced, for printing."""
        for secret in self._redactions:
            text = text.replace(secret, "[redacted]")
        return text

    def leaks(self):
        """Names of the session's files that hold a remembered secret. The
        serial, fixture and mux logs are written without going through
        record() or attach(), so this is what checks them."""
        out = []
        for p in sorted(self.path.rglob("*")):
            if p.is_file() and not p.is_symlink():
                data = p.read_bytes()
                forms = [f for s in self._redactions for f in (s, json.dumps(s)[1:-1])]
                if any(f.encode("utf-8") in data for f in forms):
                    out.append(str(p.relative_to(self.path)))
        return out

    def _check_redacted(self, obj):
        for text in _walk_strings(obj):
            for secret in self._redactions:
                if secret in text:
                    raise SessionError(
                        "refusing to store a secret: a remembered redaction value occurs in this data"
                    )

    # -- session.json ----------------------------------------------------

    def update_info(self, **fields):
        new_info = dict(self.info)
        new_info.update(fields)
        self._check_redacted(new_info)
        _atomic_write_json(self.path / "session.json", new_info)
        self.info = new_info

    # -- step records ----------------------------------------------------

    def record(self, step_id, *, phase, title, kind, verdict, expected="",
               observed="", checks=(), data=None, attachments=(),
               started=None, finished=None, gates=()):
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
        rec = {
            "step": step_id,
            "phase": phase,
            "title": title,
            "kind": kind,
            "verdict": verdict,
            "expected": expected,
            "observed": observed,
            "checks": list(checks),
            "data": data or {},
            "attachments": list(attachments),
            "gates": list(gates),
            "started": started,
            "finished": finished,
            "recorded": time.time(),
        }
        self._check_redacted(rec)
        line = json.dumps(rec, ensure_ascii=False, sort_keys=False)
        path = self.path / "steps.jsonl"
        new_file = not path.exists()
        with open(path, "a", encoding="utf-8") as fh:
            if new_file:
                os.chmod(path, 0o600)
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return rec

    def steps(self):
        path = self.path / "steps.jsonl"
        if not path.exists():
            return []
        out = []
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def latest(self):
        by_step = {}
        for rec in self.steps():
            by_step[rec["step"]] = rec
        return by_step

    # -- attachments -------------------------------------------------------

    def attach(self, src, name=None):
        src = Path(src)
        data = src.read_bytes()
        text = data.decode("utf-8", errors="replace")
        self._check_redacted([text])
        if name is None:
            name = src.name
        final = name
        candidate = self.path / "attachments" / final
        if candidate.exists():
            stem, dot, ext = name.partition(".")
            counter = 1
            while candidate.exists():
                if ext:
                    final = f"{stem}-{counter}.{ext}"
                else:
                    final = f"{stem}-{counter}"
                candidate = self.path / "attachments" / final
                counter += 1
        target = self.path / "attachments" / final
        shutil.copyfile(src, target)
        os.chmod(target, 0o600)
        return {
            "name": final,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }

    # -- state.json ---------------------------------------------------------

    def get_state(self):
        path = self.path / "state.json"
        if not path.exists():
            return {}
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def set_state(self, state):
        self._check_redacted(state)
        _atomic_write_json(self.path / "state.json", state)