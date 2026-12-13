# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET01: the wearer's device preferences, one file in the private
# littlefs volume, beside the S03 boot selection and separate from it and
# from the Wi-Fi file on the public volume (docs/display-settings.md).
#
#   /zeniba/device.json   {"v": 1, "display": {"level": 128, ...}, ...}
#
# Each settings page owns one section and declares its fields with a default
# and what is valid:
#
#   _PREFS = zeniba_device.Section("display", {"level": (128, (48, 96, 128))})
#   _PREFS.load()               at attach; never raises, never writes
#   _PREFS.get("level")
#   _PREFS.save(level=96)       True if written, False if nothing changed
#   _PREFS.reset()              back to the defaults
#
# A missing, unreadable or malformed file, an unknown version and a field
# that is missing or not valid all read as the defaults; Section.reason says
# why, and the file stays as it was. A save keeps every section and field it
# does not know, so pages, and firmware versions, do not erase each other's
# settings. It replaces a malformed file or one of another version, but
# raises if the file is there and cannot be read: what it holds is unknown.
#
# A save is atomic, as in zeniba_settings: the whole record goes to
# DEVICE_TMP, which is closed and renamed over DEVICE_FILE in one littlefs
# commit. A save that raises left the previous file and the values in use
# unchanged, and can be repeated.
import json
import os

import zeniba_volumes as zv

DEVICE_DIR = "/zeniba"
DEVICE_FILE = DEVICE_DIR + "/device.json"
DEVICE_TMP = DEVICE_DIR + "/device.new"
VERSION = 1
MAX_BYTES = 2048
READ_ATTEMPTS = 3

ENOENT = 2
EEXIST = 17


def _read():
    """(record, reason): the record is {} when the file is missing or cannot
    be used. Raises OSError or MemoryError if it is there and cannot be
    read."""
    for attempt in range(READ_ATTEMPTS):
        try:
            with open(DEVICE_FILE, "rb") as f:
                data = f.read(MAX_BYTES + 1)
            break
        except OSError as e:
            if e.errno == ENOENT:
                return {}, "no saved preferences"
            if attempt == READ_ATTEMPTS - 1:
                raise
        except MemoryError:
            if attempt == READ_ATTEMPTS - 1:
                raise
    if len(data) > MAX_BYTES:
        return {}, "preferences larger than %d bytes" % MAX_BYTES
    try:
        rec = json.loads(data)
    except Exception:  # noqa: BLE001 - whatever the parser makes of bad bytes
        return {}, "preferences malformed: not JSON"
    if not isinstance(rec, dict):
        return {}, "preferences malformed: not a JSON object"
    v = rec.get("v")
    if type(v) is not int or v != VERSION:
        return {}, "preferences have unsupported version %r" % (v,)
    return rec, ""


def _write(rec):
    rec["v"] = VERSION
    data = json.dumps(rec)
    if len(data.encode()) > MAX_BYTES:
        raise ValueError("preferences larger than %d bytes" % MAX_BYTES)
    try:
        os.mkdir(DEVICE_DIR)
    except OSError as e:
        if e.errno != EEXIST:
            raise
    with open(DEVICE_TMP, "w") as f:
        f.write(data)
    # The commit point: littlefs replaces DEVICE_FILE in one commit.
    os.rename(DEVICE_TMP, DEVICE_FILE)


class Section:
    """One page's fields: {name: (default, valid)}. valid is a tuple of the
    allowed values, compared with their type (True is not 1), or a function
    valid(value) -> bool for a field with no fixed choices."""

    def __init__(self, name, fields):
        if name == "v":
            raise ValueError("section name")
        self.name = name
        self.fields = fields
        self.reason = ""
        self.values = self.defaults()

    def defaults(self):
        return dict((k, f[0]) for k, f in self.fields.items())

    def valid(self, field, value):
        ok = self.fields[field][1]
        if callable(ok):
            return bool(ok(value))
        return any(type(value) is type(c) and value == c for c in ok)

    def get(self, field):
        return self.values[field]

    def load(self):
        """Reads the section. A field that is missing or not valid has its
        default. Never raises for storage or content, and never writes."""
        values = self.defaults()
        if not zv.private_available():
            rec, self.reason = {}, "private volume not mounted"
        else:
            try:
                rec, self.reason = _read()
            except (OSError, MemoryError) as e:
                rec, self.reason = {}, "preferences unreadable: %r" % (e,)
        sec = rec.get(self.name)
        if isinstance(sec, dict):
            bad = []
            for field in values:
                if field in sec:
                    if self.valid(field, sec[field]):
                        values[field] = sec[field]
                    else:
                        bad.append(field)
            if bad:
                self.reason = "not valid, default used: " + ", ".join(sorted(bad))
        elif sec is not None:
            self.reason = "not a section: " + self.name
        self.values = values
        return values

    def save(self, **changes):
        """Stores the values in use with changes applied. True if the file
        was written, False if it already says so. Raises ValueError for an
        unknown field or a value that is not valid, and OSError if the
        private volume cannot be read or written."""
        new = dict(self.values)
        for field, value in changes.items():
            if field not in self.fields or not self.valid(field, value):
                raise ValueError("%s.%s" % (self.name, field))
            new[field] = value
        zv.require_private()
        rec, _why = _read()
        old = rec.get(self.name)
        sec = dict(old) if isinstance(old, dict) else {}
        sec.update(new)
        # No section reads as the defaults: saving those adds nothing.
        written = sec != old and not (old is None and new == self.defaults())
        if written:
            rec[self.name] = sec
            _write(rec)
        self.values = new
        self.reason = ""
        return written

    def reset(self):
        """Removes this section's fields from the file, so each has its
        default, now and after an update that changes one. The other
        sections stay. Returns and raises like save()."""
        zv.require_private()
        rec, _why = _read()
        old = rec.get(self.name)
        if old is not None:
            kept = dict((k, v) for k, v in old.items() if k not in self.fields) if isinstance(old, dict) else {}
            if kept:
                rec[self.name] = kept
            else:
                del rec[self.name]
            if kept != old:
                _write(rec)
        self.values = self.defaults()
        self.reason = ""
        return old is not None
