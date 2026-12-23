# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS CTF05 and CTF06: settings saves, scores and visitors' messages for
# the package "ctf", a shell extension frozen into the CTF badge image
# (docs/ctf-store.md). An app cannot write files, so this module writes for
# it and checks every value.
#
#   worker      Once its start() has returned, the "step" hook puts one
#               Store into that instance's module cache as "zeniba_ctfstore"
#               and posts EV_STORE (0x4230) with 0.
#   foreground  The same with one Controls as "zeniba_ctfcontrols". Its
#               ticket() proves to the worker that a request came from the
#               instance in the foreground slot.
#   settings    /system/apps/ctf/settings.json on the FAT volume, which a
#               computer also edits. Saved as zeniba_wifi saves its file:
#               temporary file, close, rename, with a read-back after each.
#   pages       /system/apps/ctf/www/, read only.
#   scores      one record a season in /zeniba/ctf/ on the private littlefs
#               volume, replaced in one commit as zeniba_settings does.
#   mail        /zeniba/mail/ on the same volume: an index and one file a
#               message (docs/ctf-mailbox.md). The worker can only append.
#               zeniba_mailbox gives the package citizen the rest.
#
# Both cores run Python at once and the file systems have no lock, while the
# shell uses them on core 0. So the worker's calls on core 1 only queue a
# request, and the "step" hook does all file work on core 0, one request a
# step. The supervisor is also called on core 0 only: controls() reads a
# value the hooks keep and never asks _zeniba.
#
# Errors: OSError(EINVAL) for a malformed argument, raised by the call
# itself, or a file over its limit. EINVAL, ESTALE, ENOSPC, EACCES, EBUSY
# and ENODEV mean nothing was written. Any failure after the first write is EIO:
# the old or the new record is there, and the caller must read again.
import binascii
import hashlib
import json
import micropython
import os

import zeniba_volumes as zv

PACKAGE = "ctf"
EV_STORE = 0x4230
FG, WORKER = 0, 1
GUEST = ("zeniba_ctfcontrols", "zeniba_ctfstore")  # by slot
LIVE = (2, 3)  # PHASE_RUNNING, PHASE_HELD
FULL = -5

SETTINGS = zv.APPS_DIR + "/ctf/settings.json"
SETTINGS_TMP = zv.APPS_DIR + "/ctf/settings.new"
SETTINGS_MAX = 2048
PAGES = zv.APPS_DIR + "/ctf/www/"
PAGE_MAX = 64 * 1024
PAGE_NAME_MAX = 64

SCORES_DIR = "/zeniba/ctf"
SCORES_TMP = SCORES_DIR + "/score.new"
SCORES_PREFIX = "s-"
RECORD_MAX = 4096  # a full season and a full index are smaller and fit one sector
# Free 4 KiB blocks an award needs at most: two new folders of two blocks
# each, the record, and what littlefs splits or moves while it commits.
SCORES_SPACE = 8
SEASONS = 8
PLAYERS = 64
CHALLENGES = 6
SEASON_MAX = 24
ID_MAX = 16
NICK_MAX = 16
POINTS_MAX = 100

MAIL_DIR = "/zeniba/mail"
MAIL_INDEX = MAIL_DIR + "/index"
MAIL_TMP = MAIL_DIR + "/index.new"
MAIL_PREFIX = "m-"
# The same for a message: two new folders, its file, the index and its copy.
MAIL_SPACE = 8
MAILS = 50
NOTE_MAX = 280  # bytes
CONTACT_MAX = 120
SUBS = 16  # submission IDs remembered after their messages are deleted
SUB_LEN = 16

READ_ATTEMPTS = 3
SCANS = 4  # of a folder: one failed read can spoil a scan, and two must agree
REQUESTS = 4

ENOENT = 2
EIO = 5
EAGAIN = 11
EACCES = 13
EBUSY = 16
EEXIST = 17
ENODEV = 19
EINVAL = 22
ENOSPC = 28
ESTALE = 116


# What a request may fail with besides EIO.
REFUSED = (EINVAL, ESTALE, ENOSPC, EACCES, ENODEV)
OTHER_RULES = "the season has other rules"  # award() returns it, result() raises it


def _without_memory():
    """The one exception object that MicroPython raises, on both cores, when
    there is no memory for a new one."""
    micropython.heap_lock()
    try:
        raise OSError
    except OSError as e:
        return e
    finally:
        micropython.heap_unlock()


# The other core can overwrite this object, its arguments included, between
# a raise and the look at it. So nothing here believes what it says.
SHARED = _without_memory()
# Raised in its place. Each belongs to one core.
FAILED = OSError(EIO)  # core 0: a failed write
NO_MEMORY = MemoryError()  # core 1: a call of the worker


def _errno(e):
    return None if e is SHARED else e.errno


def _sound(e):
    """Whether e is an object of its own and has its arguments."""
    return e is not SHARED and len(e.args) > 0


def _refuse(code, instead=NO_MEMORY):
    """Ends a call of an app. instead belongs to the caller's core."""
    e = OSError(code)
    raise e if _sound(e) else instead


def _open(path):
    """open(path, "rb"), after a first one whose answer counts for nothing:
    littlefs marks its read cache valid before it fills it. After a failed
    read, of whatever file, the next lookup may see an old folder or none.
    It loads the cache again on its way. os.stat() would not do, because it
    hides a failed read of the time stamp."""
    try:
        open(path, "rb").close()
    except OSError as e:
        if _errno(e) != ENOENT:
            raise
    return open(path, "rb")


def _read(path, limit):
    """At most limit + 1 bytes of the file, or None if there is none."""
    for attempt in range(READ_ATTEMPTS):
        try:
            with _open(path) as f:
                size = f.seek(0, 2)
                f.seek(0)
                return f.read(min(size, limit) + 1)
        except OSError as e:
            if _errno(e) == ENOENT:
                return None
            if attempt == READ_ATTEMPTS - 1:
                raise


def _write(path, data):
    with open(path, "wb") as f:
        if f.write(data) != len(data):
            raise OSError(ENOSPC)
        f.flush()


def _space(root, blocks):
    s = os.statvfs(root)
    # littlefs may count a block twice, so on a full volume the number of
    # free blocks can wrap below 0.
    if not blocks <= s[3] <= s[2]:
        raise OSError(ENOSPC)


def _commit(fn, *args):
    """Every write goes through here, after all checks. Whatever a failure
    is called, flash may have changed: it becomes EIO, also without memory.
    The second argument is for the log."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001
        e = OSError(EIO, getattr(e, "errno", None))
        raise e if _sound(e) else FAILED


def _strict(s, raw):
    """Whether raw is s in UTF-8 as others read it. The firmware's decoder
    accepts surrogates and sequences longer than they need to be."""
    n = 0
    for c in s:
        c = ord(c)
        if 0xD800 <= c < 0xE000 or c > 0x10FFFF:
            return False
        n += 1 if c < 0x80 else 2 if c < 0x800 else 3 if c < 0x10000 else 4
    return n == len(raw)


# ---- settings, on core 0 ----


def _document(raw):
    """True for UTF-8 JSON with an object at the top. A byte-order mark at
    the start is allowed."""
    try:
        s = str(raw, "utf-8")
        return _strict(s, raw) and type(json.loads(s[1:] if s[:1] == "\ufeff" else s)) is dict
    except ValueError:
        return False


def _token(data, path):
    """Names the document and which of the two files held it."""
    if data is None:
        return "none"
    return binascii.hexlify(hashlib.sha256(path.encode() + data).digest()[:8]).decode()


def _current():
    """(data or None, path it came from). The temporary file counts only
    while the real one is absent, which is how a save cut inside the rename
    leaves them. It is then complete, unless that save was the very first
    and never got to write it: such a file is no document and no record."""
    zv.require_public()
    data = _read(SETTINGS, SETTINGS_MAX)
    if data is not None:
        if len(data) > SETTINGS_MAX:
            raise OSError(EINVAL)
        return data, SETTINGS
    data = _read(SETTINGS_TMP, SETTINGS_MAX)
    if data is not None and (len(data) > SETTINGS_MAX or not _document(data)):
        data = None
    return data, SETTINGS_TMP


def settings():
    """(raw or None, token). Never writes."""
    data, path = _current()
    return data, _token(data, path)


def save_settings(raw, token):
    data, path = _current()
    if _token(data, path) != token:
        raise OSError(ESTALE)
    if data != raw or path != SETTINGS:
        _space("/system", 2)  # the document, and its folder if that has to grow
        _commit(_replace, raw, data is not None and path == SETTINGS_TMP)
    return _token(raw, SETTINGS)


def _replace(raw, promote):
    if promote:
        # The temporary file is the only record: keep it whole under the
        # real name before it is truncated.
        os.rename(SETTINGS_TMP, SETTINGS)
    _write(SETTINGS_TMP, raw)
    if _read(SETTINGS_TMP, SETTINGS_MAX) != raw:
        raise OSError(EIO)
    # FAT removes an existing SETTINGS first. A cut in between leaves the
    # checked temporary file, which _current() then reads.
    os.rename(SETTINGS_TMP, SETTINGS)
    if _read(SETTINGS, SETTINGS_MAX) != raw:
        raise OSError(EIO)


def _page_name(s):
    """One plain file name, so no path leaves the folder."""
    return type(s) is str and 0 < len(s) <= PAGE_NAME_MAX and s[0] != "." and \
        all("a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9" or c in "-_." for c in s)


def page(name):
    zv.require_public()
    data = _read(PAGES + name, PAGE_MAX)
    if data is not None and len(data) > PAGE_MAX:
        raise OSError(EINVAL)
    return data


# ---- records on the private volume, on core 0 ----


def _crc(body):
    return b"%08x" % (binascii.crc32(body) & 0xFFFFFFFF)


def _record(path, check):
    """check(content) of the record at path, or None if there is none.
    OSError(EIO) for one that is there and is not one this module wrote."""
    data = _read(path, RECORD_MAX)
    if data is None:
        return None
    try:
        if len(data) > RECORD_MAX or data[:8] != _crc(data[8:]):
            raise ValueError
        return check(json.loads(data[8:]))
    except (ValueError, TypeError):
        raise OSError(EIO)


def _put(folder, tmp, path, rec):
    body = json.dumps(rec, separators=(",", ":")).encode()
    for d in ("/zeniba", folder):
        try:
            os.mkdir(d)
        except OSError as e:
            if _errno(e) != EEXIST:
                raise
    _write(tmp, _crc(body) + body)
    # The commit point: littlefs replaces the record in one commit.
    os.rename(tmp, path)


def _names(folder, prefix):
    """The names in folder that start with prefix. A listing does not report
    a failed read: littlefs gives an entry again or leaves one out, and the
    next look at the folder may find none (_open). So two scans in a row
    must agree."""
    last = None
    for _ in range(SCANS):
        names = set()
        try:
            for e in os.ilistdir(folder):
                if e[0].startswith(prefix):
                    names.add(e[0])
        except OSError as e:
            if _errno(e) != ENOENT:
                raise
        if names == last:
            return names
        last = names
    raise OSError(EIO)


# ---- scores, on core 0 ----


def _word(s, limit):
    """A season or challenge name: a to z, 0 to 9 and "-", not first. With
    _page_name() the only guest input that reaches a path."""
    return type(s) is str and 0 < len(s) <= limit and s[0] != "-" and \
        all("a" <= c <= "z" or "0" <= c <= "9" or c == "-" for c in s)


def _rules(rules):
    """The rules as a new [[id, points], ...], or None."""
    if type(rules) not in (list, tuple) or not 0 < len(rules) <= CHALLENGES:
        return None
    out = []
    for r in rules:
        if type(r) not in (list, tuple) or len(r) != 2 or not _word(r[0], ID_MAX) or \
                type(r[1]) is not int or not 0 < r[1] <= POINTS_MAX or r[0] in [o[0] for o in out]:
            return None
        out.append([r[0], r[1]])
    return out


def _nick(nick):
    return type(nick) is str and 0 < len(nick) <= NICK_MAX and nick == nick.strip(" ") and \
        all(" " <= c <= "~" for c in nick)


def _score_file(name):
    return SCORES_DIR + "/" + SCORES_PREFIX + name + ".json"


def _season(rec):
    version, rules, players = rec
    if version != 1 or rules != _rules(rules) or not 0 < len(players) <= PLAYERS:
        raise ValueError
    keys = set()
    for nick, awards in players:
        if not _nick(nick) or type(awards) is not int or not 0 < awards < 1 << len(rules):
            raise ValueError
        keys.add(nick.lower())
    if len(keys) != len(players):
        raise ValueError
    return [rules, players]


def _load(name):
    """[rules, [[nick, awards], ...]] or None if there is no record. awards
    has bit i set for rule i."""
    zv.require_private()
    return _record(_score_file(name), _season)


def _store(name, rec):
    _put(SCORES_DIR, SCORES_TMP, _score_file(name), [1, rec[0], rec[1]])


def season(name):
    """Players in the order of their first award, ids in the order of the
    rules."""
    rec = _load(name)
    if rec is None:
        return {"rules": None, "players": []}
    rules, players = rec
    return {"rules": rules,
            "players": [[n, [r[0] for i, r in enumerate(rules) if a >> i & 1]] for n, a in players]}


def award(name, rules, nick, i):
    """i is the challenge's index in rules."""
    rec = _load(name)
    if rec is None:
        if len(_names(SCORES_DIR, SCORES_PREFIX)) >= SEASONS:
            raise OSError(ENOSPC)
        rec = [rules, []]
    elif rec[0] != rules:
        return OTHER_RULES
    key = nick.lower()
    for p in rec[1]:
        if p[0].lower() == key:
            if p[1] >> i & 1:
                return False
            p[1] |= 1 << i
            break
    else:
        if len(rec[1]) >= PLAYERS:
            raise OSError(ENOSPC)
        rec[1].append([nick, 1 << i])
    _space("/", SCORES_SPACE)
    _commit(_store, name, rec)
    return True


def reset_season(name):
    """Deletes the record, readable or not."""
    zv.require_private()
    _commit(_remove, _score_file(name))


def _remove(path):
    try:
        _open(path).close()
        os.remove(path)
    except OSError as e:
        if _errno(e) != ENOENT:
            raise


# ---- mail, on core 0 ----
#
# The index is [version, next mid, messages, subs, pin]. A message is
# [mid, 1 while unread, 1 for a note + 2 for a contact, checksum of its file,
# sub], oldest first, and a mid is never used again. subs are the last IDs of
# deleted messages. pin is None or zeniba_mailbox's [salt, hash, attempts].
# The files hold the contact, a line break and the note. A message exists
# when the index names it, so every change is one commit of the index, and a
# file without an entry is a left-over.

MIDS, MSGS, OLD, PIN = 1, 2, 3, 4
_unread = [None]  # what unread() returns, or None to count again
_swept = [False]  # no left-overs since this boot


def _index(rec):
    version, mids, msgs, old, pin = rec
    last = 0
    for mid, unread, parts, crc, sub in msgs:
        if not last < mid < mids or unread not in (0, 1) or not 0 < parts < 4 or not _sub(sub):
            raise ValueError
        last = mid
    if version != 1 or mids < 1 or len(msgs) > MAILS or len(old) > SUBS:
        raise ValueError
    if pin is not None:
        salt, digest, tries = pin
        if type(salt) is not str or type(digest) is not str or tries < 0:
            raise ValueError
    return rec


def mailbox():
    """The index, or a new one. Messages without an index are no empty
    mailbox: it is damaged."""
    zv.require_private()
    box = _record(MAIL_INDEX, _index)
    if box is None:
        if _names(MAIL_DIR, MAIL_PREFIX):
            raise OSError(EIO)
        box = [1, 1, [], [], None]
    return box


def put_mailbox(box):
    """Called inside _commit(). The count is made before the write, so that
    nothing after it needs memory."""
    n = 0
    for m in box[MSGS]:
        n += m[1]
    _unread[0] = None
    _put(MAIL_DIR, MAIL_TMP, MAIL_INDEX, box)
    _unread[0] = n


def unread():
    zv.require_private()
    if _unread[0] is None:
        _unread[0] = sum([m[1] for m in mailbox()[MSGS]])
    return _unread[0]


def mail_file(mid):
    return "%s/%s%d" % (MAIL_DIR, MAIL_PREFIX, mid)


def sweep(box):
    """Removes the files that the index does not name: of deleted messages,
    and of one whose append was cut."""
    _swept[0] = False
    keep = [MAIL_PREFIX + str(m[0]) for m in box[MSGS]]
    for name in _names(MAIL_DIR, MAIL_PREFIX):
        if name not in keep:
            _remove(MAIL_DIR + "/" + name)
    _swept[0] = True


def mail_limit(limit, accept, capacity):
    limit[0], limit[1] = accept, capacity


def mail_append(limit, note, contact, sub):
    box = mailbox()
    if sub in box[OLD] or sub in [m[4] for m in box[MSGS]]:
        return False
    if not limit[0]:
        raise OSError(EACCES)
    if len(box[MSGS]) >= limit[1]:
        raise OSError(ENOSPC)
    _space("/", MAIL_SPACE)
    _commit(_append, box, (contact + "\n" + note).encode(), bool(note) + 2 * bool(contact), sub)
    return True


def _append(box, body, parts, sub):
    if box[MIDS] == 1:
        put_mailbox(box)  # an index from here on, see mailbox()
    if not _swept[0]:
        sweep(box)
    mid = box[MIDS]
    _write(mail_file(mid), body)
    box[MSGS].append([mid, 1, parts, binascii.crc32(body) & 0xFFFFFFFF, sub])
    box[MIDS] = mid + 1
    put_mailbox(box)


# ---- what the worker gets ----


def _need(ok):
    if not ok:
        _refuse(EINVAL)


def _text(s, limit, breaks=""):
    """A str of at most limit bytes with no control character but breaks."""
    return type(s) is str and len(s) <= limit and \
        all(" " <= c <= "~" or c >= "\xa0" or c in breaks for c in s) and \
        len(s.encode()) <= limit and _strict(s, s.encode())


def _sub(s):
    return type(s) is str and len(s) == SUB_LEN and all(c in "0123456789abcdef" for c in s)


class Store:
    """One per worker instance. The queue between the cores is REQUESTS
    pairs of lists made before the worker sees them. Only the worker writes
    _ask, only core 0 writes _ans, and each writes a request's number last:

      _ask  [number asked, number taken, function, arguments]
      _ans  [number done, value, errno or 0]

    A pair is free while asked == taken, waits for core 0 while asked !=
    done, and holds a result from then until the worker takes it. Core 0
    also keeps _ran, the number it ran last, and _due, the number whose
    event is not posted yet, or 0. No exception object is in the queue:
    without memory MicroPython raises one that both cores share (SHARED)."""

    EV_STORE = EV_STORE

    def __init__(self):
        self._n = 0
        self._ask = [[0, 0, None, None] for _ in range(REQUESTS)]
        self._ans = [[0, None, None] for _ in range(REQUESTS)]
        self._ran = self._due = 0
        self._mail = [False, 0]  # core 0's: accept, capacity

    def _request(self, fn, *args):
        for q in self._ask:
            if q[0] == q[1]:
                self._n += 1
                q[2], q[3] = fn, args
                q[0] = self._n  # last: core 0 may read the pair from here on
                return q[0]
        _refuse(EBUSY)

    def result(self, n):
        """The value of request n or its error, once. OSError(EAGAIN) while
        it is not done, OSError(EINVAL) if there is no such request. After
        an error that says memory ran out the worker calls again."""
        for q, a in zip(self._ask, self._ans):
            if q[0] == n and q[1] != n:
                if a[0] != n:
                    _refuse(EAGAIN)
                value, error = a[1], a[2]
                if error:
                    error = OSError(error)
                elif value is OTHER_RULES:
                    error = ValueError(value)
                if error and not _sound(error):
                    raise NO_MEMORY  # the pair is still taken
                q[2] = q[3] = None
                q[1] = n  # last: the pair is free from here on
                if error:
                    raise error
                return value
        _refuse(EINVAL)

    def settings(self):
        return self._request(settings)

    def save_settings(self, raw, token):
        _need(type(raw) is bytes and len(raw) <= SETTINGS_MAX and type(token) is str and _document(raw))
        return self._request(save_settings, raw, token)

    def page(self, name):
        _need(_page_name(name))
        return self._request(page, name)

    def season(self, name):
        _need(_word(name, SEASON_MAX))
        return self._request(season, name)

    def award(self, name, rules, nick, id):
        rules = _rules(rules)
        nick = nick.strip(" ") if type(nick) is str else None
        _need(_word(name, SEASON_MAX) and rules is not None and _nick(nick))
        ids = [r[0] for r in rules]
        _need(type(id) is str and id in ids)
        return self._request(award, name, rules, nick, ids.index(id))

    def reset_season(self, name):
        _need(_word(name, SEASON_MAX))
        return self._request(reset_season, name)

    def mail_append(self, note, contact, sub):
        sub = sub.lower() if type(sub) is str else None
        _need(_text(note, NOTE_MAX, "\n") and _text(contact, CONTACT_MAX) and (note + contact).strip() and _sub(sub))
        return self._request(mail_append, self._mail, note, contact, sub)

    def mail_limit(self, accept, capacity):
        """Until its first mail_limit() a worker stores no message."""
        _need(type(accept) is bool and type(capacity) is int and 0 < capacity <= MAILS)
        return self._request(mail_limit, self._mail, accept, capacity)

    def controls(self, ticket):
        """At once: whether ticket belongs to the ctf instance in the
        foreground slot."""
        t = _ticket[0]
        return t is not None and type(ticket) is str and ticket == t


class Controls:
    """What the foreground gets."""

    EV_STORE = EV_STORE

    def __init__(self, ticket):
        self._t = ticket

    def ticket(self):
        return self._t


# ---- the hooks, on core 0 ----

_hand = [[0, 0, None], [0, 0, None]]  # per slot: [generation handed, generation told, object]
_ticket = [None]  # the live foreground's, written on core 0 and read by the worker


def _log(sh, text, a, b):
    """A log line is not worth a request: without memory there is none."""
    try:
        sh.log(text % (a, b))
    except Exception:  # noqa: BLE001
        pass


def serve(sh, gen, store):
    """Runs the next request, if there is one, and posts its event. It
    looks for the next number and not for the lowest one: the worker may
    add two requests during the scan, of which it would see the second
    only. Nothing runs while an event is still due, so none is lost. A
    request is done from start to end in this step: the rest of one could
    meet the load of the next worker on core 1.

    Memory may run out at any allocation, also after the work is done. From
    the moment a request counts as run, nothing between the work and its
    published result allocates, and the result is EIO until it is known to
    be something else. The event is due before it is posted."""
    if store._due:
        if sh.z.post(WORKER, gen, EV_STORE, store._due) == FULL:
            return
        store._due = 0
    n = store._ran + 1
    for q, a in zip(store._ask, store._ans):
        if q[1] == a[0]:
            a[1] = None  # taken: let go of it
        if q[0] == n:
            fn, failed = q[2], None
            a[1], a[2] = None, EIO
            store._ran = n
            try:
                a[1] = fn(*q[3])
                a[2] = 0
            except OSError as e:
                failed = e
                if _errno(e) in REFUSED:
                    a[2] = e.errno
            except Exception as e:  # noqa: BLE001 - the worker gets EIO, the shell goes on
                failed = e
            finally:
                a[0] = n  # last: the worker may take the result from here on
                store._due = n
            if sh.z.post(WORKER, gen, EV_STORE, n) != FULL:
                store._due = 0
            if failed is not None:
                _log(sh, "ctfstore: %s: %r", fn.__name__, failed)
            return


def _live(sh, slot, package):
    """The generation of the package's running instance in slot, or 0."""
    p = sh.procs[slot]
    if p is None or not sh.runtime or (p.pkg_id or "").lower() != package or \
            sh.z.occupant(slot) != p.gen or sh.z.phase(slot) not in LIVE:
        return 0
    return p.gen


def gone(sh, slot, st):
    """Whether the instance that has st's object is no longer there."""
    return st[2] is not None and (not sh.runtime or sh.z.occupant(slot) != st[0])


def hand(sh, slot, package, name, st, make):
    """Gives the package's instance in slot its object, make(), under name
    and tells it, both once. st is [generation handed, generation told,
    object]. Returns the generation, or 0 while there is none to serve."""
    gen = _live(sh, slot, package)
    if not gen:
        return 0
    if st[0] != gen:
        mods = sh.z.modules(slot)
        if mods is None:
            return 0
        st[2] = make()
        mods[name] = st[2]
        st[0] = gen
        _log(sh, "ctfstore: %s handed to generation %d", name, gen)
    if st[1] != gen:
        if sh.z.post(slot, gen, EV_STORE, 0) == FULL:
            return 0  # again on the next step
        st[1] = gen
    return gen


def _controls():
    t = binascii.hexlify(os.urandom(4)).decode()
    c = Controls(t)
    _ticket[0] = t
    return c


def expire(sh):
    """Ends the ticket and drops the requests of instances that are gone."""
    for slot in (FG, WORKER):
        st = _hand[slot]
        if gone(sh, slot, st):
            st[2] = None
            if slot == FG:
                _ticket[0] = None


def step(sh):
    expire(sh)
    hand(sh, FG, PACKAGE, GUEST[FG], _hand[FG], _controls)
    gen = hand(sh, WORKER, PACKAGE, GUEST[WORKER], _hand[WORKER], Store)
    if gen:
        serve(sh, gen, _hand[WORKER][2])


def attach(sh):
    for st in _hand:
        st[0], st[1], st[2] = 0, 0, None
    _ticket[0] = None
    # "notice" comes with every STOPPED, also inside a launch, which runs no
    # "step" hook.
    sh.on("notice", lambda n: expire(sh))
    sh.on("step", lambda: step(sh))
