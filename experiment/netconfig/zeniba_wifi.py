# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S06: the saved network configuration.
#
# The wearer's Wi-Fi settings live in one file on the public FAT volume,
# zeniba_volumes.WIFI_FILE (/system/wifi.json), which a host edits over USB
# and this module reads and writes. Schema (docs/network-config.md):
#
#   {"v": 1, "selected": "<ssid>" or null,
#    "networks": [{"ssid": "<1-32 bytes>", "key": "<WPA2 passphrase or "">"}]}
#
# Three groups of callers:
#
#   boot     load() / boot_read() read the file once. They never write, never
#            raise for storage or content errors and never touch the radio,
#            so the boot path pays one small FAT read and nothing else.
#   wearer   save(), select(), forget() replace the file. A call that returns
#            has written the new record, closed it (FatFs syncs the file and
#            its directory entry) and read it back from the volume. A call
#            that raises, after whole sector writes, leaves a complete record
#            on the volume: the previous one or the new one. Guests reach
#            these through Facade, which system code
#            puts into an instance's module cache, as P08 does for the
#            network service: frozen modules are not importable from a
#            package. A save changes the file only. The association and
#            every transfer keep running on the settings they started with.
#   system   attach() binds the network service. start() configures it from
#            the settings read at boot and starts a join without waiting.
#            reconnect() applies the saved settings now: it ends every live
#            transfer with one ERR_LINK (detail LINK_RECONNECT), leaves the
#            association and joins the selected network. A guest's
#            Facade.reconnect() queues a numbered request; poll() applies the
#            queued requests on core 0, where the service runs, as one
#            operation whose result every one of them reports.
#
# Logs never contain a key or an SSID: describe() and every reason give
# counts and field names only.
import json
import os

import zeniba_volumes as zv

try:
    import _thread

    _lock = _thread.allocate_lock()
except ImportError:  # pragma: no cover - single-threaded builds
    class _NoLock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    _lock = _NoLock()

WIFI_FILE = zv.WIFI_FILE
# The next record is written here first and renamed over WIFI_FILE.
WIFI_TMP = zv.PUBLIC_ROOT + "/wifi.new"
VERSION = 1
MAX_BYTES = 2048
MAX_NETWORKS = 4
SSID_MAX = 32  # octets, IEEE 802.11
KEY_MIN, KEY_MAX = 8, 63  # WPA2 passphrase; 64 hex digits is a raw PSK
READ_ATTEMPTS = 3

OK = "ok"
ABSENT = "absent"  # no file: the radio stays off
MALFORMED = "malformed"
UNREADABLE = "unreadable"  # reads failed READ_ATTEMPTS times
UNAVAILABLE = "unavailable"  # the public volume is not mounted (released, corrupt, ...)

# Detail of the ERR_LINK end that reconnect() gives an interrupted transfer.
# P07's link states use 0 to 4.
LINK_RECONNECT = 5

ENOENT = 2
EIO = 5
ENODEV = 19

_BOM = b"\xef\xbb\xbf"
_HEX = "0123456789abcdefABCDEF"

# The record read at boot or by the last load(), with keys. Only this module
# and system code use it; summaries leave the keys out.
# Reconnect requests: "issued" is the last request number handed out,
# "applied" the last one an operation has served, "ops" the results of the
# last HISTORY operations as (first request, last request, state,
# interrupted transfers, reason).
_s = {"record": None, "summary": None, "svc": None, "ca": None, "issued": 0, "applied": 0, "ops": []}

# Reconnect outcomes.
JOINING = "joining"  # left the old association, joining the selected network
OFF = "off"  # no network selected: left the association, radio off
REFUSED = "refused"  # settings unusable or not callable here; nothing changed
FAILED = "failed"  # the service or radio raised; transfers were ended, link failed
EXPIRED = "expired"  # the request is older than the kept results
HISTORY = 4


class WifiError(Exception):
    """reconnect() did not join. `state` is REFUSED (the saved settings are
    not usable; the association and every transfer are unchanged) or FAILED
    (the service or radio raised after the transfers had ended; the link is
    left failed and another reconnect may be tried). The message is redacted:
    no SSID, no key."""

    state = REFUSED
    interrupted = 0


def _failed(reason, interrupted):
    e = WifiError(reason)
    e.state = FAILED
    e.interrupted = interrupted
    return e


# ---- validation -------------------------------------------------------------


def _ssid_problem(ssid):
    if not isinstance(ssid, str):
        return "ssid is not a string"
    n = len(ssid.encode())
    if not 0 < n <= SSID_MAX:
        return "ssid is not 1 to %d bytes" % SSID_MAX
    for c in ssid:
        if ord(c) < 0x20 or ord(c) == 0x7F:
            return "ssid contains a control character"
    return None


def _key_problem(key):
    if not isinstance(key, str):
        return "key is not a string"
    if key == "":
        return None  # open network
    if len(key) == 64 and all(c in _HEX for c in key):
        return None
    if not KEY_MIN <= len(key) <= KEY_MAX:
        return "key is not empty, %d to %d printable ASCII characters or 64 hex digits" % (KEY_MIN, KEY_MAX)
    for c in key:
        if not 0x20 <= ord(c) <= 0x7E:
            return "key is not empty, %d to %d printable ASCII characters or 64 hex digits" % (KEY_MIN, KEY_MAX)
    return None


def valid_ssid(ssid):
    return _ssid_problem(ssid) is None


def valid_key(key):
    return _key_problem(key) is None


def _decode(data):
    """(record, "") or (None, reason). The reason names fields and
    positions, never a value."""
    if data.startswith(_BOM):
        data = data[len(_BOM):]
    try:
        doc = json.loads(data)
    except Exception:
        return None, "not JSON"
    if not isinstance(doc, dict):
        return None, "not a JSON object"
    for k in doc:
        if k not in ("v", "selected", "networks"):
            return None, "unknown top-level field (allowed: v, selected, networks)"
    if doc.get("v") != VERSION:
        return None, "v is not %d" % VERSION
    nets = doc.get("networks", [])
    if not isinstance(nets, list):
        return None, "networks is not a list"
    if len(nets) > MAX_NETWORKS:
        return None, "more than %d networks" % MAX_NETWORKS
    out = []
    seen = []
    for i, n in enumerate(nets):
        where = "network %d: " % (i + 1)
        if not isinstance(n, dict):
            return None, where + "not an object"
        for k in n:
            if k not in ("ssid", "key"):
                return None, where + "unknown field (allowed: ssid, key)"
        ssid, key = n.get("ssid"), n.get("key", "")
        why = _ssid_problem(ssid) or _key_problem(key)
        if why:
            return None, where + why
        if ssid in seen:
            return None, where + "ssid repeats an earlier network"
        seen.append(ssid)
        out.append((ssid, key))
    sel = doc.get("selected")
    if sel is not None and sel not in seen:
        return None, "selected does not name a saved network"
    return {"selected": sel, "networks": out}, ""


def _encode(rec):
    doc = {"v": VERSION, "selected": rec["selected"],
           "networks": [{"ssid": s, "key": k} for s, k in rec["networks"]]}
    data = json.dumps(doc).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("record larger than %d bytes" % MAX_BYTES)
    return data


# ---- reading ----------------------------------------------------------------


def _read(path):
    with open(path, "rb") as f:
        return f.read(MAX_BYTES + 1)


def _read_retry(path):
    """(data, None), (None, ENOENT) or (None, error)."""
    err = None
    for _ in range(READ_ATTEMPTS):
        try:
            return _read(path), None
        except OSError as e:
            if e.errno == ENOENT:
                return None, ENOENT
            if e.errno == ENODEV:
                return None, e
            err = e
        except MemoryError as e:
            err = e
    return None, err


def _summary(state, reason, rec, source):
    nets = rec["networks"] if rec else []
    sel = rec["selected"] if rec else None
    return {
        "state": state,
        "reason": reason,
        "source": source,
        "selected": sel,
        "networks": [{"ssid": s, "secured": k != ""} for s, k in nets],
    }


def _load():
    """(record or None, summary). Never writes."""
    if not zv.public_available():
        st = zv.public_state()
        return None, _summary(UNAVAILABLE, "public volume %s" % st[0], None, None)
    data, err = _read_retry(WIFI_FILE)
    source = "wifi.json"
    if err == ENOENT:
        # A save interrupted between removing the old file and renaming the
        # new one leaves only WIFI_TMP, complete and closed.
        data, err = _read_retry(WIFI_TMP)
        source = "wifi.new"
        if err == ENOENT:
            return None, _summary(ABSENT, "no %s" % WIFI_FILE, None, None)
    if data is None:
        if isinstance(err, OSError) and err.errno == ENODEV:
            return None, _summary(UNAVAILABLE, "public volume not mounted", None, None)
        return None, _summary(UNREADABLE, "%s unreadable after %d attempts (%s)"
                              % (source, READ_ATTEMPTS, type(err).__name__), None, source)
    if len(data) > MAX_BYTES:
        return None, _summary(MALFORMED, "%s larger than %d bytes" % (source, MAX_BYTES), None, source)
    rec, why = _decode(data)
    if rec is None:
        return None, _summary(MALFORMED, "%s: %s" % (source, why), None, source)
    reason = "" if source == "wifi.json" else "an interrupted save left only wifi.new"
    return rec, _summary(OK, reason, rec, source)


def load():
    """Reads WIFI_FILE and returns a summary dict: state, reason, source,
    selected SSID and the saved networks without their keys. Never writes,
    never raises for storage or content errors."""
    with _lock:
        rec, summ = _load()
        _s["record"], _s["summary"] = rec, summ
        return summ


def describe(summ=None):
    """One log line for a summary, with counts only: no SSID, no key."""
    summ = summ or _s["summary"] or load()
    n = len(summ["networks"])
    if summ["state"] == OK:
        if summ["selected"] is None:
            sel = "none selected"
        else:
            secured = [x["secured"] for x in summ["networks"] if x["ssid"] == summ["selected"]][0]
            sel = "one selected (%s)" % ("secured" if secured else "open")
        text = "ok, %d network%s saved, %s" % (n, "" if n == 1 else "s", sel)
    else:
        text = summ["state"]
    if summ["reason"]:
        text += ": " + summ["reason"]
    return "ZenibaOS: Wi-Fi settings " + text


def boot_read(log=print):
    """The boot reader: load() and one describe() line. Reads one file of at
    most MAX_BYTES and returns; joining is start()'s job, after the
    foreground is running. Never raises an Exception."""
    try:
        summ = load()
    except Exception as e:  # noqa: BLE001 - the boot must go on offline
        summ = _summary(UNREADABLE, "boot read failed (%s)" % type(e).__name__, None, None)
        _s["record"], _s["summary"] = None, summ
    try:
        log(describe(summ))
    except Exception:  # noqa: BLE001
        pass
    return summ


def current():
    """The summary last loaded or saved."""
    return _s["summary"] or load()


def selected_config():
    """{"ssid", "key"} of the selected network from the last load or save,
    or None. System code only: it carries the key."""
    rec = _s["record"]
    if not rec or rec["selected"] is None:
        return None
    for s, k in rec["networks"]:
        if s == rec["selected"]:
            return {"ssid": s, "key": k}
    return None


# ---- writing ----------------------------------------------------------------


def _write(rec, promote):
    """Writes rec to WIFI_TMP, closes it, renames it over WIFI_FILE and
    reads it back. Raises OSError on any failure.

    promote: WIFI_FILE is absent and WIFI_TMP holds the only complete record
    (a save was cut between removing WIFI_FILE and the rename). Renaming it
    to WIFI_FILE first, a rename onto a free name, keeps that record whole
    before WIFI_TMP is truncated for the new one.

    In the S06 image a failed close() leaves the file closed (the
    vfs-fat-close-invalidates patch), so a writer that fails here never
    writes again: not from its finaliser, a later collection or the
    soft-reset sweep, on either core, after the volume was released and
    remounted."""
    data = _encode(rec)
    zv.require_public()
    if promote:
        os.rename(WIFI_TMP, WIFI_FILE)
    with open(WIFI_TMP, "wb") as f:
        n = f.write(data)
        if n is not None and n != len(data):
            raise OSError(EIO)
        f.flush()
    # Closing synced the file. The FAT rename removes an existing WIFI_FILE
    # first (vfs_fat.c), and FatFs syncs the volume after each step, so a
    # cut in between leaves WIFI_TMP complete and load() reads it.
    os.rename(WIFI_TMP, WIFI_FILE)
    if _read(WIFI_FILE) != data:
        raise OSError(EIO)


def _base():
    """(record to modify, promote): the current record, or an empty one when
    the file is absent or malformed, and whether it was read from WIFI_TMP
    alone. Refuses to overwrite a file it cannot read."""
    zv.require_public()
    rec, summ = _load()
    if summ["state"] == OK:
        return {"selected": rec["selected"], "networks": list(rec["networks"]),
                "promote": summ["source"] == "wifi.new"}
    if summ["state"] in (ABSENT, MALFORMED):
        return {"selected": None, "networks": [], "promote": False}
    if summ["state"] == UNAVAILABLE:
        raise OSError(ENODEV)
    raise OSError(EIO)


def _commit(rec):
    promote = rec.pop("promote")
    _write(rec, promote)
    _s["record"] = rec
    _s["summary"] = _summary(OK, "", rec, "wifi.json")
    return _s["summary"]


def save(ssid, key="", select=True):
    """Adds the network, or replaces the key of a saved one with the same
    SSID, and selects it unless select is False. Raises ValueError for an
    invalid SSID or key or when MAX_NETWORKS are saved, OSError(ENODEV)
    while the public volume is not mounted (released for USB disk mode,
    corrupt) and OSError for a failed write. Returns the new summary. Takes
    effect at the next reconnect() or boot."""
    why = _ssid_problem(ssid) or _key_problem(key)
    if why:
        raise ValueError(why)
    with _lock:
        rec = _base()
        nets = rec["networks"]
        for i, (s, _k) in enumerate(nets):
            if s == ssid:
                nets[i] = (ssid, key)
                break
        else:
            if len(nets) >= MAX_NETWORKS:
                raise ValueError("%d networks saved; forget one first" % MAX_NETWORKS)
            nets.append((ssid, key))
        if select:
            rec["selected"] = ssid
        return _commit(rec)


def select(ssid):
    """Selects a saved network, or None for no network (radio off)."""
    with _lock:
        rec = _base()
        if ssid is not None and ssid not in [s for s, _k in rec["networks"]]:
            raise ValueError("not a saved network")
        rec["selected"] = ssid
        return _commit(rec)


def forget(ssid):
    """Removes a saved network. Forgetting the selected one selects none."""
    with _lock:
        rec = _base()
        nets = [n for n in rec["networks"] if n[0] != ssid]
        if len(nets) == len(rec["networks"]):
            raise ValueError("not a saved network")
        rec["networks"] = nets
        if rec["selected"] == ssid:
            rec["selected"] = None
        return _commit(rec)


# ---- network service ----------------------------------------------------------


def attach(svc, ca_der=None):
    """Binds the network service (zeniba_net.Service) and the trust anchor
    passed to its configure(). System code, once."""
    _s["svc"] = svc
    _s["ca"] = ca_der


def _configure(svc, cfg):
    svc.configure(cfg, _s["ca"])


def start():
    """Configures the attached service from the settings last read and
    starts a join if a network is selected. Returns at once; the service's
    poll() tracks the join. Returns True if a join started. System code,
    after the foreground app is running (U01)."""
    svc = _s["svc"]
    if svc is None:
        raise WifiError("no network service attached")
    cfg = selected_config()
    if cfg is None:
        return False
    _configure(svc, cfg)
    svc.join()
    return True


def _redact(step, e):
    """An exception as a reason without its message, which a port could
    have filled with an SSID."""
    no = getattr(e, "errno", None) if isinstance(e, OSError) else None
    return "%s raised %s%s" % (step, type(e).__name__, "" if not isinstance(no, int) else " errno %d" % no)


def _interrupt(svc, zn, count):
    """Ends every live transfer once: ERR_LINK with LINK_RECONNECT for a
    live owner (one END event at the next poll, to that exact instance),
    silently for an owner that has stopped. Closed transfers are left to
    poll(), which cancels them. count[0] counts the ERR_LINK ends."""
    with svc.lock:
        live = [t for t in svc._transfers if not t.closed and t.phase != zn.END]
    for t in live:
        if svc._owner_alive(t):
            svc._finish(t, zn.ERR_LINK, LINK_RECONNECT)
            count[0] += 1
        else:
            svc._finish(t, zn.ERR_STOPPED, 0)
            svc._forget(t)


def _apply():
    """One reconnect on core 0. Returns (JOINING | OFF, interrupted, "") or
    raises WifiError with state REFUSED or FAILED."""
    import zeniba_net as zn

    svc = _s["svc"]
    if svc is None:
        raise WifiError("no network service attached")
    if svc.sv.current() is not None:
        raise WifiError("reconnect runs in system code")
    summ = load()
    if summ["state"] not in (OK, ABSENT):
        raise WifiError("saved settings %s: %s" % (summ["state"], summ["reason"]))
    cfg = selected_config()
    count = [0]
    step = "ending transfers"
    try:
        _interrupt(svc, zn, count)
        step = "leave"
        svc.leave()
        if cfg is None:
            svc._set_link(zn.LINK_OFF)
            return (OFF, count[0], "")
        step = "configure"
        _configure(svc, cfg)
        step = "join"
        svc.join()
    except Exception as e:  # noqa: BLE001 - the core 0 loop must go on
        # Transfers already ended keep their one END, which poll() delivers.
        # Any transfer not reached ends with ERR_LINK at the next poll(),
        # because the link is no longer up. Leave the radio and mark the link
        # failed, so another reconnect starts from a known state.
        try:
            svc.leave()
        except Exception:  # noqa: BLE001
            pass
        svc._set_link(zn.LINK_FAILED)
        raise _failed(_redact(step, e), count[0])
    return (JOINING, count[0], "")


def reconnect():
    """Applies the saved settings. From system code it runs now: every live
    transfer ends with one ERR_LINK (detail LINK_RECONNECT), the association
    is left and the selected network joined (none selected: the radio stays
    off). Returns (JOINING or OFF, interrupted transfers, ""). Raises
    WifiError: state REFUSED changes nothing; state FAILED means the
    transfers were ended and the link is left failed."""
    return _apply()


def _run():
    try:
        return _apply()
    except WifiError as e:
        return (e.state, e.interrupted, str(e))
    except Exception as e:  # noqa: BLE001 - e.g. load() machinery
        return (FAILED, 0, _redact("reconnect", e))


def poll():
    """Applies the reconnect requests guests queued since the last poll, as
    one operation. Call from the system loop on core 0 beside the service's
    poll(). Never raises an Exception. Returns (first request, last request,
    state, interrupted, reason) or None when nothing was queued."""
    with _lock:
        if _s["issued"] == _s["applied"]:
            return None
        first, last = _s["applied"] + 1, _s["issued"]
        _s["applied"] = last
    op = (first, last) + _run()
    with _lock:
        ops = _s["ops"]
        ops.append(op)
        if len(ops) > HISTORY:
            ops.pop(0)
    return op


def _request():
    with _lock:
        _s["issued"] += 1
        return _s["issued"]


def _result(n):
    with _lock:
        if not isinstance(n, int) or not 0 < n <= _s["issued"]:
            raise ValueError("no such reconnect request")
        if n > _s["applied"]:
            return None
        for op in _s["ops"]:
            if op[0] <= n <= op[1]:
                return op[2:]
        return (EXPIRED, 0, "")


class Facade:
    """What a guest sees of the saved network configuration. System code
    puts it into an instance's module cache (`_zeniba.modules(slot)`)
    before the instance's first event, as zeniba_wifi. Every call returns
    or raises in the calling callback; none touches the radio."""

    def saved(self):
        """The summary last loaded or saved, without keys."""
        return current()

    def reload(self):
        return load()

    def save(self, ssid, key="", select=True):
        return save(ssid, key, select)

    def select(self, ssid):
        return select(ssid)

    def forget(self, ssid):
        return forget(ssid)

    def reconnect(self):
        """Asks system code to apply the saved settings. Returns a request
        number; result(n) reports its outcome. Requests queued before core 0
        next polls are served by one operation and report its result. Every
        transfer running then, this instance's included, ends with ERR_LINK."""
        return _request()

    def result(self, n):
        """None while request n waits, then (state, interrupted, reason) of
        the operation that served it: JOINING, OFF, REFUSED (nothing
        changed), FAILED (transfers ended, link failed). EXPIRED once n is
        older than the last HISTORY operations. ValueError for a number
        never handed out."""
        return _result(n)

    def link(self):
        import zeniba_net as zn

        svc = _s["svc"]
        return "off" if svc is None else zn.LINK_NAMES[svc.link]


_FACADE = Facade()


def facade():
    return _FACADE
