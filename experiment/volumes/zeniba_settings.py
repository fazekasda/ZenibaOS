# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S03: the boot selections, the default foreground app and the
# optional default worker, stored in the private littlefs volume.
#
# A save writes the whole record to SELECTION_TMP, closes it, which commits
# the file, and renames it over SELECTION_FILE. littlefs replaces the old
# file in one metadata commit, so after an interrupted save, at any erase or
# program, a mount sees either the previous record or the new one. Every
# other outcome is reported, not repaired:
#
#   load() never writes. A missing, unreadable, oversized or malformed record
#   gives the defaults (no foreground, no worker) with the reason, and the
#   file stays as it was for the wearer to inspect or replace.
#   save() raises OSError if the private volume is not mounted (ENODEV) or a
#   write fails (EIO, or EBUSY from the flash service); the previous record
#   stays readable and the call can be repeated. A save that returns has been
#   committed: the flash service reports each erase and program only after
#   verifying it (S02), and the rename's commit is the last of them.
#
# Selections name package folders under zeniba_volumes.APPS_DIR. S04 decides
# what such a folder must contain; this module stores the names only.
import json
import os

import zeniba_volumes as zv

SELECTION_DIR = "/zeniba"
SELECTION_FILE = SELECTION_DIR + "/selection.json"
SELECTION_TMP = SELECTION_DIR + "/selection.new"
VERSION = 1
MAX_BYTES = 512
NAME_MAX = 64
READ_ATTEMPTS = 3

SAVED = "saved"
DEFAULT = "default"

ENOENT = 2
EEXIST = 17

_cache = [None]


def valid_name(name):
    """A package folder name: one path component, 1 to NAME_MAX bytes,
    without "/", "\\", NUL or control characters, not "." or "..". None is
    valid and means no selection."""
    if name is None:
        return True
    if not isinstance(name, str) or name in (".", ".."):
        return False
    if not 0 < len(name.encode()) <= NAME_MAX:
        return False
    for c in name:
        if c in "/\\" or ord(c) < 0x20:
            return False
    return True


def _selection(fg, wk, source, reason):
    return {"foreground": fg, "worker": wk, "source": source, "reason": reason}


def _decode(data):
    try:
        rec = json.loads(data)
    except Exception:
        return None, "not JSON"
    if not isinstance(rec, dict):
        return None, "not a JSON object"
    if rec.get("v") != VERSION:
        return None, "unsupported version %r" % (rec.get("v"),)
    fg, wk = rec.get("foreground"), rec.get("worker")
    if not valid_name(fg) or not valid_name(wk):
        return None, "invalid package name"
    return (fg, wk), ""


def _encode(fg, wk):
    return json.dumps({"v": VERSION, "foreground": fg, "worker": wk})


def _read(path):
    with open(path, "rb") as f:
        return f.read(MAX_BYTES + 1)


def load():
    """Returns the boot selection as a dict: foreground and worker (a folder
    name or None), source (SAVED or DEFAULT) and reason. Never writes and
    never raises for storage or content errors."""
    if not zv.private_available():
        sel = _selection(None, None, DEFAULT, "private volume not mounted")
        _cache[0] = sel
        return sel
    data = None
    err = None
    for attempt in range(READ_ATTEMPTS):
        try:
            data = _read(SELECTION_FILE)
            err = None
            break
        except OSError as e:
            err = e
            if e.errno == ENOENT:
                break
        except MemoryError as e:
            err = e
    if data is None:
        if isinstance(err, OSError) and err.errno == ENOENT:
            sel = _selection(None, None, DEFAULT, "no saved selection")
        else:
            sel = _selection(None, None, DEFAULT, "selection unreadable after %d attempts: %r"
                             % (READ_ATTEMPTS, err))
    elif len(data) > MAX_BYTES:
        sel = _selection(None, None, DEFAULT, "selection larger than %d bytes" % MAX_BYTES)
    else:
        rec, why = _decode(data)
        if rec is None:
            sel = _selection(None, None, DEFAULT, "selection malformed: " + why)
        else:
            sel = _selection(rec[0], rec[1], SAVED, "")
    _cache[0] = sel
    return sel


def current():
    """The selection last loaded or saved, loading it on first use."""
    return _cache[0] if _cache[0] is not None else load()


def save(foreground, worker=None):
    """Atomically replaces the boot selection. foreground and worker are
    package folder names or None (worker None: boot without a worker).
    Raises ValueError for an invalid name, OSError(ENODEV) if the private
    volume is not mounted, and OSError for a failed write, in which case the
    previous selection is still in place. Returns the new selection."""
    if not valid_name(foreground) or not valid_name(worker):
        raise ValueError("invalid package name")
    data = _encode(foreground, worker)
    zv.require_private()
    try:
        os.mkdir(SELECTION_DIR)
    except OSError as e:
        if e.errno != EEXIST:
            raise
    with open(SELECTION_TMP, "w") as f:
        f.write(data)
    # The commit point: littlefs replaces SELECTION_FILE in one commit.
    os.rename(SELECTION_TMP, SELECTION_FILE)
    sel = _selection(foreground, worker, SAVED, "")
    _cache[0] = sel
    return sel
