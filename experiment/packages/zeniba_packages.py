# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S04: package discovery and bounded asset loading, frozen into the
# S04 image beside the S03 volume modules.
#
# A package is a folder under zeniba_volumes.APPS_DIR (/system/apps). A lone
# main.py makes it a foreground app. An optional app.json declares the
# foreground and worker entry files, a worker's service name and the
# displays the foreground supports. docs/packages.md is the author's
# reference and states every limit.
#
# Discovery only reads. It never executes package code, never writes to
# the public volume and never raises an Exception for a bad package: each
# package carries its own status and reason, so one malformed or
# incompatible folder cannot hide its neighbours. Interrupts propagate.
#
# Names are bytes on the volume. The pinned FatFs returns long names in code
# page 437, so the folder listing uses a bytes path (a text listing raises
# UnicodeError on the first such name and hides the rest). A folder whose
# name is not UTF-8 cannot be handed to the loader, which takes str paths,
# and is reported with a readable label, left in place. FAT looks names up
# without regard to ASCII case: "Clock", "CLOCK" and "clock" are the same
# folder, and MAIN.PY is main.py. Every existence decision is a lookup
# (os.stat), never the absence of a name from a listing: the pinned
# extmod/vfs_fat.c ends a listing silently when a directory sector cannot be
# read (docs/volumes.md).
#
# Shared interface (docs/packages.md):
#   scan(display=DISPLAY)    Catalog of every folder under APPS_DIR
#   find(name, display=...)  one package by name, case-insensitive (U01's
#                            boot selection), a checked lookup
#   Package.launch(role)     (root, entry) for _zeniba.register_package
#   read_asset(pkg, rel, limit), read_asset_into(pkg, rel, buf)
#   read_shared(rel, limit), read_shared_into(rel, buf)
#   asset_path(pkg, rel), shared_path(rel)
import json
import os

import zeniba_settings
import zeniba_volumes as zv

APPS_DIR = zv.APPS_DIR
ASSETS_DIR = zv.ASSETS_DIR
MANIFEST = "app.json"
DEFAULT_ENTRY = "main.py"

FOREGROUND = "foreground"
WORKER = "worker"

# Limits. The loader's (firmware/runtime/zeniba_loader.h): a package root of
# at most 64 bytes, a source or package file of at most 64 KiB, a relative
# name of at most 96 bytes, and the rp2 port's 128-byte path buffer with 5
# bytes kept for a ".mpy" suffix.
ROOT_MAX = 64
FILE_MAX = 64 * 1024
REL_MAX = 96
PATH_MAX = 128 - 5
NAME_MAX = ROOT_MAX - len(APPS_DIR) - 1  # 51 bytes of folder name
MANIFEST_MAX = 1024
ENTRY_MAX = 32
LABEL_MAX = 32
LAYOUTS_MAX = 4
PACKAGES_MAX = 64
# Entries other than inspected packages that a Catalog names individually;
# the rest are counted.
SKIPPED_MAX = 32
ASSET_MAX = FILE_MAX
# zi_name_valid() in firmware/runtime/zeniba_ipc.c.
SERVICE_MAX = 16

# The display a Tufty 2350 foreground draws on: the 160 x 120 RGB565
# surface the board service doubles to the 320 x 240 panel.
DISPLAY = {"width": 160, "height": 120, "format": "rgb565"}
LAYOUT_KEYS = ("width", "height", "format")

# Package status, from Package.status().
OK = "ok"  # every declared role launches
PARTIAL = "partial"  # one role launches, the other does not
INVALID = "invalid"  # malformed: the author must fix the package
INCOMPATIBLE = "incompatible"  # well formed, needs something this badge lacks
UNREADABLE = "unreadable"  # I/O or memory error; may clear
MISSING = "missing"  # find(): no such folder
UNAVAILABLE = "unavailable"  # the public volume is not usable

# Catalog state.
SCANNED = "scanned"  # the whole listing was read and every package inspected
TRUNCATED = "truncated"  # the whole listing was read; packages beyond PACKAGES_MAX were not inspected

ENOENT = 2
EISDIR = 21
EAGAIN = 11
EFBIG = 27
S_IFDIR = 0x4000


class _Problem(Exception):
    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason


def _invalid(reason):
    return _Problem(INVALID, reason)


def _fold(name):
    """ASCII case folding of a bytes name, as FAT compares names."""
    return bytes(c + 32 if 65 <= c <= 90 else c for c in name)


# Code page 437, 0x80-0xFF, for labels of names that are not UTF-8.
_CP437 = ("ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐"
          "└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■ ")


def cp437(name):
    """A bytes name as text, decoding bytes 0x80-0xFF as code page 437, the
    way the pinned FatFs stored them. For labels only."""
    out = []
    for c in name:
        if c >= 0x80:
            out.append(_CP437[c - 0x80])
        elif c < 0x20 or c == 0x7F:
            out.append("?")
        else:
            out.append(chr(c))
    return "".join(out)


def _errno(e):
    return e.errno if isinstance(e, OSError) else None


def _io(e):
    """The problem for an exception raised while reading a package."""
    if isinstance(e, _Problem):
        return e
    if isinstance(e, MemoryError):
        return _Problem(UNREADABLE, "out of memory reading the package")
    return _Problem(UNREADABLE, "read error %r" % (e,))


def _stat(path):
    """os.stat, or None when the name does not exist. Other errors raise."""
    try:
        return os.stat(path)
    except OSError as e:
        if e.errno == ENOENT:
            return None
        raise


def _read_bounded(path, limit, what):
    """Reads the whole file at path, refusing it unless it has at most
    `limit` bytes. The size the file system reports is checked first, and
    the read asks for exactly that many bytes, so a stable file costs its
    own size, not `limit`. Short reads are continued. A file that holds
    more bytes than it reported, because it changed after the check, is
    refused with EAGAIN (read it again) by reading one byte past the end;
    one that shrank returns what it now holds."""
    st = _stat(path)
    if st is None:
        raise OSError(ENOENT)
    if st[0] & S_IFDIR:
        raise _invalid("%s is a folder, not a file" % what)
    size = st[6]
    if size > limit:
        raise OSError(EFBIG)
    with open(path, "rb") as f:
        data = f.read(size)
        while len(data) < size:
            more = f.read(size - len(data))
            if not more:
                break
            data += more
        if f.read(1):
            raise OSError(EAGAIN)
    return data


def _text(value, field, limit):
    if not isinstance(value, str) or not value:
        raise _invalid("%s must be a non-empty string" % field)
    if len(value.encode()) > limit:
        raise _invalid("%s is longer than %d bytes" % (field, limit))
    for c in value:
        if ord(c) < 0x20 or c == "\x7f":
            raise _invalid("%s contains a control character" % field)
    return value


def _identifier(s):
    if not s or "0" <= s[0] <= "9":
        return False
    for c in s:
        if not ("a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9" or c == "_"):
            return False
    return True


def valid_entry(entry):
    """An entry file: directly in the package folder, an ASCII identifier
    followed by .py or .mpy, at most ENTRY_MAX bytes. The loader's rule."""
    if not isinstance(entry, str) or not 0 < len(entry.encode()) <= ENTRY_MAX:
        return False
    if entry.endswith(".py"):
        stem = entry[:-3]
    elif entry.endswith(".mpy"):
        stem = entry[:-4]
    else:
        return False
    return _identifier(stem)


def _entry(m, field):
    """The declared entry for a role: None when the field is null, else the
    file name. Raises for anything that is not a plain file name."""
    value = m[field]
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid("%s must be a file name or null" % field)
    if "/" in value or "\\" in value or "\0" in value or value in (".", ".."):
        raise _invalid("%s %r is not a file directly in the package folder" % (field, value))
    if not valid_entry(value):
        raise _invalid("%s %r must be a Python identifier followed by .py or .mpy, at most %d bytes"
                       % (field, value, ENTRY_MAX))
    return value


def valid_service(name):
    """The S01 service-name rule (zi_name_valid): 1 to 16 bytes of a-z, 0-9,
    _, - and ., starting with a letter."""
    if not isinstance(name, str) or not 0 < len(name) <= SERVICE_MAX or not "a" <= name[0] <= "z":
        return False
    for c in name:
        if not ("a" <= c <= "z" or "0" <= c <= "9" or c in "_-."):
            return False
    return True


def _layouts(value):
    """The declared display layouts as a list of dicts. Unknown keys are
    kept: a layout that names a requirement this firmware does not know is
    well formed but never satisfied."""
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not 0 < len(value) <= LAYOUTS_MAX:
        raise _invalid("display must be a layout or a list of 1 to %d layouts" % LAYOUTS_MAX)
    out = []
    for lay in value:
        if not isinstance(lay, dict):
            raise _invalid("each display layout must be an object")
        for k in ("width", "height"):
            v = lay.get(k)
            if not isinstance(v, int) or isinstance(v, bool) or not 0 < v <= 4096:
                raise _invalid("display %s must be an integer from 1 to 4096" % k)
        fmt = lay.get("format")
        if not isinstance(fmt, str) or not 0 < len(fmt) <= 16:
            raise _invalid("display format must be a string of 1 to 16 characters")
        for k in lay:
            if not isinstance(k, str) or len(k) > 16:
                raise _invalid("display layout keys must be short strings")
        out.append(lay)
    return out


def _describe(lay):
    s = "%dx%d %s" % (lay["width"], lay["height"], lay["format"])
    extra = [k for k in lay if k not in LAYOUT_KEYS]
    if extra:
        s += " with " + ", ".join(sorted(extra))
    return s


def _display_ok(layouts, display):
    for lay in layouts:
        if all(k in LAYOUT_KEYS for k in lay) and all(lay[k] == display[k] for k in LAYOUT_KEYS):
            return True
    return False


_FIELDS = ("v", "name", FOREGROUND, WORKER, "service", "display")


def parse_manifest(data):
    """Decodes app.json without executing anything. Returns a dict with
    every field of _FIELDS present (absent ones are None; foreground is
    DEFAULT when absent). Raises _Problem(INVALID, reason)."""
    if len(data) > MANIFEST_MAX:
        raise _invalid("app.json is larger than %d bytes" % MANIFEST_MAX)
    if data[:3] == b"\xef\xbb\xbf":  # the UTF-8 mark some editors write
        data = data[3:]
    try:
        text = data.decode()
    except Exception:
        raise _invalid("app.json is not UTF-8 text")
    try:
        rec = json.loads(text)
    except Exception:
        raise _invalid("app.json is not valid JSON")
    if not isinstance(rec, dict):
        raise _invalid("app.json must hold a JSON object")
    for k in rec:
        if k not in _FIELDS:
            raise _invalid("unknown field %r in app.json" % (k,))
    m = {}
    for k in _FIELDS:
        m[k] = rec.get(k)
    m["foreground"] = rec.get(FOREGROUND, DEFAULT)
    v = m["v"]
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v != 1):
        raise _invalid("app.json version %r is not supported (only 1)" % (v,))
    if m["name"] is not None:
        _text(m["name"], "name", LABEL_MAX)
    if m["foreground"] is not DEFAULT:
        m["foreground"] = _entry(m, FOREGROUND)
    m["worker"] = _entry(m, WORKER)
    svc = m["service"]
    if svc is not None:
        if not valid_service(svc):
            raise _invalid("service %r must be 1 to %d characters of a-z, 0-9, _, - and ., starting with a letter"
                           % (svc, SERVICE_MAX))
        if m["worker"] is None:
            raise _invalid("service %r needs a worker entry" % (svc,))
    if m["display"] is not None:
        m["display"] = _layouts(m["display"])
    return m


# Marks a foreground field that app.json left out: main.py if it exists.
DEFAULT = object()


class Package:
    """One folder under APPS_DIR. Attributes:

      name        the folder name as stored on the volume (bytes)
      id          the same name as str, or None if it is not UTF-8; the
                  value to save as a boot selection
      label       text to show: app.json "name", else the folder name
      root        the absolute package path for the loader, or None
      manifest    True if the package has an app.json
      foreground  the declared foreground entry file, or None
      worker      the declared worker entry file, or None
      service     the declared service name, or None
      display     the declared display layouts, or None for no requirement
      problem     None, or (kind, reason) that makes the whole package
                  unusable: INVALID, INCOMPATIBLE, UNREADABLE, MISSING or
                  UNAVAILABLE
      errors      {role: (kind, reason)} for a declared role that cannot
                  launch while the package itself is readable
    """

    def __init__(self, name):
        self.name = name
        self.id = None
        self.label = cp437(name)
        self.root = None
        self.manifest = False
        self.foreground = None
        self.worker = None
        self.service = None
        self.display = None
        self.problem = None
        self.errors = {}

    def declared(self):
        """The roles the package declares, in launch order."""
        return [r for r in (WORKER, FOREGROUND) if getattr(self, r) is not None]

    def kind(self):
        """FOREGROUND, WORKER, "combined", or None when nothing is declared
        (a package that could not be read)."""
        fg, wk = self.foreground is not None, self.worker is not None
        if fg and wk:
            return "combined"
        return FOREGROUND if fg else (WORKER if wk else None)

    def can(self, role):
        return self.problem is None and getattr(self, role) is not None and role not in self.errors

    def can_foreground(self):
        return self.can(FOREGROUND)

    def can_worker(self):
        return self.can(WORKER)

    def status(self):
        if self.problem is not None:
            return self.problem[0]
        roles = self.declared()
        bad = [r for r in roles if r in self.errors]
        if not bad:
            return OK
        if len(bad) < len(roles):
            return PARTIAL
        return self.errors[bad[0]][0]

    def reason(self, role=None):
        """Why the package, or one role of it, cannot launch; "" if it can."""
        if self.problem is not None:
            return self.problem[1]
        if role is not None:
            if getattr(self, role) is None:
                return "%s has no %s entry" % (self.label, role)
            return self.errors[role][1] if role in self.errors else ""
        return "; ".join(self.errors[r][1] for r in self.declared() if r in self.errors)

    def launch(self, role):
        """(root, entry) for _zeniba.register_package(app, root, entry).
        Raises ValueError with the reason if the role cannot launch."""
        if not self.can(role):
            raise ValueError(self.reason(role))
        return (self.root, getattr(self, role))

    def __repr__(self):
        return "<Package %r %s %s>" % (self.name, self.kind(), self.status())


def _check_entry(pkg, role):
    entry = getattr(pkg, role)
    try:
        st = _stat(pkg.root + "/" + entry)
    except Exception as e:  # noqa: BLE001
        p = _io(e)
        return (p.kind, "%s entry %s: %s" % (role, entry, p.reason))
    if st is None:
        return (INVALID, "%s entry %s is missing" % (role, entry))
    if st[0] & S_IFDIR:
        return (INVALID, "%s entry %s is a folder, not a file" % (role, entry))
    if st[6] > FILE_MAX:
        return (INCOMPATIBLE, "%s entry %s has %d bytes; the loader reads at most %d"
                % (role, entry, st[6], FILE_MAX))
    return None


def _name_ok(pkg):
    """Sets id and root from the stored name, or raises the problem."""
    name = pkg.name
    try:
        text = name.decode()
    except Exception:
        raise _Problem(INCOMPATIBLE, "folder name %r is not UTF-8 on this firmware's code page 437; "
                       "rename it with ASCII letters" % (pkg.label,))
    if not zeniba_settings.valid_name(text):
        raise _invalid("folder name %r cannot be a package name" % (pkg.label,))
    pkg.id = text
    pkg.label = text
    if len(name) > NAME_MAX:
        raise _Problem(INCOMPATIBLE, "folder name %r has %d bytes; at most %d fit the loader"
                       % (text, len(name), NAME_MAX))
    pkg.root = APPS_DIR + "/" + text


def _inspect(pkg, display):
    """Fills in a Package from its folder. Never raises an Exception."""
    try:
        _name_ok(pkg)
        st = _stat(pkg.root)
        if st is None:
            raise _Problem(MISSING, "no package %r in %s" % (pkg.label, APPS_DIR))
        if not st[0] & S_IFDIR:
            raise _invalid("%s is a file, not a package folder" % (pkg.label,))
        try:
            data = _read_bounded(pkg.root + "/" + MANIFEST, MANIFEST_MAX, MANIFEST)
        except OSError as e:
            if e.errno == ENOENT:
                data = None
            elif e.errno == EFBIG:
                raise _invalid("app.json is larger than %d bytes" % MANIFEST_MAX)
            else:
                raise
        if data is None:
            m = {"foreground": DEFAULT, "worker": None, "service": None, "display": None, "name": None}
        else:
            pkg.manifest = True
            m = parse_manifest(data)
        if m["name"] is not None:
            pkg.label = m["name"]
        fg = m["foreground"]
        if fg is DEFAULT:
            # main.py, matched by lookup and so in any case (MAIN.PY).
            st = _stat(pkg.root + "/" + DEFAULT_ENTRY)
            fg = DEFAULT_ENTRY if st is not None else None
        pkg.foreground = fg
        pkg.worker = m["worker"]
        pkg.service = m["service"]
        pkg.display = m["display"]
        if fg is None and pkg.worker is None:
            if data is None:
                raise _invalid("no main.py or app.json (a stock Badgeware app is not a ZenibaOS package)")
            raise _invalid("app.json declares no entry, and there is no main.py")
        for role in pkg.declared():
            err = _check_entry(pkg, role)
            if err is not None:
                pkg.errors[role] = err
        if fg is not None and pkg.display is not None and FOREGROUND not in pkg.errors \
                and not _display_ok(pkg.display, display):
            pkg.errors[FOREGROUND] = (INCOMPATIBLE, "needs a %s display; this badge has %s"
                                      % (" or ".join(_describe(x) for x in pkg.display), _describe(display)))
    except Exception as e:  # noqa: BLE001
        p = _io(e)
        pkg.problem = (p.kind, p.reason)
        pkg.foreground = pkg.worker = None
        pkg.errors = {}
    return pkg


class Catalog:
    """The result of scan(). Attributes:

      state     SCANNED, TRUNCATED (more than PACKAGES_MAX package
                folders: the first PACKAGES_MAX in listing order were
                inspected), UNAVAILABLE (no public volume or no apps folder)
                or UNREADABLE (the listing ended with an error; what it
                returned before is kept)
      reason    "" or why
      packages  the inspected package folders, in listing order, whatever
                their status; at most PACKAGES_MAX
      skipped   [(name bytes, reason)] for the first SKIPPED_MAX entries
                that are not inspected packages
      counts    {"hidden", "files", "uninspected"}: how many entries of
                each kind were skipped, including those beyond skipped
      entries   how many entries the listing returned
    """

    def __init__(self):
        self.state = SCANNED
        self.reason = ""
        self.packages = []
        self.skipped = []
        self.counts = {"hidden": 0, "files": 0, "uninspected": 0}
        self.entries = 0

    def _skip(self, name, kind, reason):
        self.counts[kind] += 1
        if len(self.skipped) < SKIPPED_MAX:
            self.skipped.append((name, reason))

    def foreground(self):
        return [p for p in self.packages if p.can_foreground()]

    def workers(self):
        return [p for p in self.packages if p.can_worker()]

    def get(self, name):
        """The scanned package whose folder name matches name (str or
        bytes) as FAT matches names, or None."""
        key = _fold(name.encode() if isinstance(name, str) else name)
        for p in self.packages:
            if _fold(p.name) == key:
                return p
        return None


def _apps_ready():
    """None, or the reason the apps folder cannot be used."""
    if not zv.public_available():
        st = zv.public_state()
        return "public volume %s: %s" % (st[0], st[1])
    st = _stat(APPS_DIR)
    if st is None:
        return "%s does not exist" % APPS_DIR
    if not st[0] & S_IFDIR:
        return "%s is a file, not a folder" % APPS_DIR
    return None


def _matches(key):
    """(stored names whose folded spelling is key, error): from a walk of
    the whole apps listing that keeps only the matches."""
    out = []
    try:
        for entry in os.ilistdir(APPS_DIR.encode()):
            if _fold(entry[0]) == key:
                out.append(entry[0])
    except Exception as e:  # noqa: BLE001
        return out, e
    return out, None


def _dup(pkg, other):
    # FAT cannot hold two names that differ only in case; a lookup would
    # reach only one of them, so neither is offered.
    why = "folders %r and %r differ only in case" % (cp437(other), pkg.label)
    pkg.problem = (UNREADABLE, why)
    pkg.foreground = pkg.worker = None
    pkg.errors = {}
    return why


def scan(display=DISPLAY):
    """Walks the whole listing of APPS_DIR and inspects the first
    PACKAGES_MAX package folders. Memory is bounded: at most PACKAGES_MAX
    packages and SKIPPED_MAX skipped names are kept, everything else is
    counted. Reads only and raises nothing but an interrupt. display is the
    board's (DISPLAY)."""
    cat = Catalog()
    try:
        why = _apps_ready()
    except Exception as e:  # noqa: BLE001
        cat.state, cat.reason = UNREADABLE, "%s: %r" % (APPS_DIR, e)
        return cat
    if why is not None:
        cat.state, cat.reason = UNAVAILABLE, why
        return cat
    seen = {}  # folded name -> Package, for the inspected folders
    err = None
    try:
        for entry in os.ilistdir(APPS_DIR.encode()):
            cat.entries += 1
            name = entry[0]
            if name[:1] == b".":
                cat._skip(name, "hidden", "hidden")
                continue
            if not entry[1] & S_IFDIR:
                cat._skip(name, "files", "not a folder")
                continue
            key = _fold(name)
            first = seen.get(key)
            if first is not None:
                why = _dup(first, name)
                if len(cat.packages) < PACKAGES_MAX:
                    pkg = Package(name)
                    pkg.problem = (UNREADABLE, why)
                    cat.packages.append(pkg)
                else:
                    cat._skip(name, "uninspected", why)
                continue
            if len(cat.packages) >= PACKAGES_MAX:
                cat._skip(name, "uninspected", "more than %d packages; not inspected" % PACKAGES_MAX)
                continue
            pkg = Package(name)
            seen[key] = pkg
            cat.packages.append(pkg)
    except Exception as e:  # noqa: BLE001
        err = e
    # Inspect after the walk, so no lookup runs while the listing is open.
    for pkg in cat.packages:
        if pkg.problem is None:
            _inspect(pkg, display)
    if err is not None:
        cat.state, cat.reason = UNREADABLE, "listing %s failed after %d entries: %r" % (APPS_DIR, cat.entries, err)
    elif cat.counts["uninspected"]:
        cat.state = TRUNCATED
        cat.reason = "%d package folders beyond the first %d were not inspected" % (
            cat.counts["uninspected"], PACKAGES_MAX)
    return cat


# Bytes no FAT name may hold; a name ending in "." or " " is trimmed by the
# lookup, so it reaches a folder of another name.
_NOT_FAT = '"*:<>?|'


def _fat_name(name):
    """None, or why name can never be a stored FAT folder name."""
    for c in name:
        if c in _NOT_FAT:
            return "%r contains %r, which no FAT name can hold" % (name, c)
    if name[-1] in ". " or name[0] == " ":
        return "%r starts with a space or ends in a dot or space, which FAT does not store" % (name,)
    return None


def find(name, display=DISPLAY):
    """The package named `name` (a str, as zeniba_settings stores it),
    matched as FAT matches names, so a selection saved as "clock" finds a
    folder renamed "Clock". Decided by lookup, not by a listing. Returns a
    Package whose status is MISSING, UNAVAILABLE or UNREADABLE when it
    cannot be inspected. Raises nothing but an interrupt."""
    raw = name.encode() if isinstance(name, str) else b""
    pkg = Package(raw)
    try:
        if not zeniba_settings.valid_name(name) or name is None:
            raise _invalid("%r is not a package name" % (name,))
        why = _fat_name(name)
        if why is not None:
            raise _invalid(why)
        why = _apps_ready()
        if why is not None:
            raise _Problem(UNAVAILABLE, why)
        if _stat(APPS_DIR + "/" + name) is None:
            raise _Problem(MISSING, "no package %r in %s" % (name, APPS_DIR))
        # Found by lookup. The stored spelling comes from the listing.
        stored, err = _matches(_fold(raw))
        if len(stored) > 1:
            raise _Problem(UNREADABLE, "folders named %r differ only in case" % (name,))
        if not stored:
            if err is None and "~" in name:
                # FAT also answers to a long name's 8.3 alias (NNNNNN~1),
                # which no listing shows. Permanent, not an I/O error.
                raise _invalid("%r is a FAT short-name alias, not a stored folder name" % (name,))
            # A listing that does not show a name the lookup found was cut
            # short by a read error (vfs_fat ends it silently).
            raise _Problem(UNREADABLE, "%s does not list %r, which a lookup found (%r)" % (APPS_DIR, name, err))
        pkg = Package(stored[0])
    except Exception as e:  # noqa: BLE001
        p = _io(e)
        pkg.problem = (p.kind, p.reason)
        return pkg
    return _inspect(pkg, display)


# ---- assets ----

def _rel(rel, base):
    """base + "/" + rel for a relative path of plain components that fits
    the loader's limits. ValueError before any filesystem access otherwise."""
    if not isinstance(rel, str) or not rel or rel[0] == "/" or len(rel.encode()) > REL_MAX:
        raise ValueError("not a relative asset path: %r" % (rel,))
    for part in rel.split("/"):
        if part in ("", ".", "..") or "\\" in part or "\0" in part:
            raise ValueError("not a relative asset path: %r" % (rel,))
    path = base + "/" + rel
    if len(path.encode()) > PATH_MAX:
        raise ValueError("asset path longer than %d bytes: %r" % (PATH_MAX, rel))
    return path


def _base(pkg):
    if not isinstance(pkg, Package) or pkg.root is None or pkg.problem is not None:
        raise ValueError("not a usable package: %r" % (pkg,))
    return pkg.root


def asset_path(pkg, rel):
    """The absolute path of a file in the package, as _zeniba.path() gives
    it to the package itself."""
    return _rel(rel, _base(pkg))


def shared_path(rel):
    """The absolute path of a file under ASSETS_DIR."""
    return _rel(rel, ASSETS_DIR)


def _limit(limit):
    if not isinstance(limit, int) or not 0 <= limit <= ASSET_MAX:
        raise ValueError("limit must be 0 to %d" % ASSET_MAX)
    return limit


def _read(path, limit):
    zv.require_public()
    try:
        return _read_bounded(path, limit, path)
    except _Problem:
        raise OSError(EISDIR)


def _view(buf):
    """A writable byte view of buf: a bytearray, a writable memoryview of
    bytes, or an array of typecode "b" or "B". TypeError for anything else,
    before the volume is touched."""
    try:
        mv = memoryview(buf)
    except TypeError:
        raise TypeError("buffer must be a bytearray or a writable byte memoryview")
    if mv.itemsize != 1:
        raise TypeError("buffer items must be single bytes")
    try:
        mv[0:0] = b""
    except TypeError:
        raise TypeError("buffer is read-only")
    return mv


def _read_into(path, buf):
    """Reads the file at path into buf. Returns the number of bytes. Writes
    at most min(len(buf), ASSET_MAX) bytes into buf whatever the file does
    meanwhile, and refuses a file longer than that with OSError(EFBIG),
    checked from its size first and again by reading one byte past the end.
    Short reads are continued. Allocates no buffer for the data; it does
    allocate small objects: the memoryview of buf and one slice per read,
    the open file, and the 1-byte end check."""
    mv = _view(buf)
    zv.require_public()
    cap = min(len(mv), ASSET_MAX)
    st = _stat(path)
    if st is None:
        raise OSError(ENOENT)
    if st[0] & S_IFDIR:
        raise OSError(EISDIR)
    if st[6] > cap:
        raise OSError(EFBIG)
    got = 0
    with open(path, "rb") as f:
        while got < cap:
            k = f.readinto(mv[got:cap])
            if not k:
                return got
            got += k
        if f.read(1):
            raise OSError(EFBIG)
    return got


def read_asset(pkg, rel, limit=ASSET_MAX):
    """The bytes of a package file, refused with OSError(EFBIG) if the file
    has more than `limit` bytes (at most ASSET_MAX). ValueError for an
    escaping or malformed path, before the volume is touched."""
    return _read(asset_path(pkg, rel), _limit(limit))


def read_asset_into(pkg, rel, buf):
    """Reads a package file into a preallocated buffer; see _read_into."""
    return _read_into(asset_path(pkg, rel), buf)


def read_shared(rel, limit=ASSET_MAX):
    """The bytes of a file under ASSETS_DIR; as read_asset."""
    return _read(shared_path(rel), _limit(limit))


def read_shared_into(rel, buf):
    return _read_into(shared_path(rel), buf)
