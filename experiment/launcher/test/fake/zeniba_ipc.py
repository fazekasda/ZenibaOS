# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's zeniba_ipc module (task S01,
# firmware/runtime/zeniba_ipc.c and zeniba_ipc_py.c; docs/ipc.md) for the
# shell fixtures of U01 and the tasks that build on it. The same public
# names as the C module's table (test/fake_names.py checks them against
# zeniba_ipc_py.c), with its limits and statuses:
#
#   register(name, handler) -> OK or BUSY; RuntimeError on a second register
#   unregister() -> bool; unanswered requests end with PEER_GONE
#   lookup(name) -> token or None
#   request(service, value, callback[, timeout_ms]) -> rid > 0, MISSING,
#       LIMIT or BUSY; callback(ctx, rid, status, value) runs exactly once
#       unless cancelled
#   reply(rid, value) -> bool; an expired request ends with TIMEOUT
#   cancel(rid) -> bool
#
# Values are copied by value with the badge's type rules and encoded sizes:
# None/bool 1 byte, int 9 (signed 64-bit, OverflowError outside), float 9,
# str 3 + UTF-8 length, list 3 + items, dict 3 + per entry 2 + key length +
# value, str keys only. Cycles, nesting past NEST_MAX containers and more
# than MSG_MAX bytes raise ValueError; other types raise TypeError. Every
# check runs before anything is queued.
#
# Deliveries go through the _zeniba stand-in's operation table: a
# registration and each request hold an operation entry, signalled when
# a request waits or a request ends, and its callback runs on the
# instance's dispatcher like an after() callback. A held foreground's
# endings wait until it resumes. A stopped server's requests end with
# PEER_GONE; a stopped client's requests are dropped (zi_stop_slot()
# before the slot's operations go). Deadlines count on the virtual clock
# and are checked by the server's take, by reply() and by a poll on every
# run() millisecond, as zi_take_request(), zi_reply() and zi_poll() do.
#
# Not modelled: the wire encoding itself (only its size), single-precision
# floats, the 8 operation entries per instance shared with after() ("too
# many operations"), the microsecond clock and its wrap, lock contention
# between cores, _zeniba.signal() or cancel() on an IPC handle, corrupt
# messages, and the static SRAM table (records are Python objects).
import _zeniba as _z

OK = 0
MISSING = -1
BUSY = -2
LIMIT = -3
TIMEOUT = -4
PEER_GONE = -5
# Internal to zeniba_ipc.c, not in the module table.
_STALE = -6

MSG_MAX = 512
NEST_MAX = 8
OUTSTANDING = 4
QUEUE_DEPTH = 4
NAME_MAX = 16
TIMEOUT_DEFAULT_MS = 2000
TIMEOUT_MAX_MS = 60000
_RECORDS = 8

# _zeniba.stats()["ipc"] order (zi_stats_t).
(_REGISTERED, _UNREGISTERED, _REQUESTS, _TAKEN, _REPLIES, _RESULTS, _TIMEOUTS, _PEER_GONE, _MISSING, _BUSY,
 _LIMIT, _STALE_REPLIES, _ABANDONED, _QUEUE_MAX, _RECORDS_MAX, _BYTES_MAX) = range(16)

_st = {}


def _reset():
    """zi_reset(): the runtime's init()."""
    _st.update(regs={}, reqs={}, token=1, rid=1, stats=[0] * 16)


_reset()


def _stats():
    return tuple(_st["stats"])


def _count(i, n=1):
    _st["stats"][i] += n


def _high(i, v):
    if v > _st["stats"][i]:
        _st["stats"][i] = v


# ---- values ----

_INT_MIN = -(1 << 63)
_INT_MAX = (1 << 63) - 1


def _size(v, depth, stack):
    if v is None or v is True or v is False:
        return 1
    t = type(v)
    if t is int:
        if v < _INT_MIN or v > _INT_MAX:
            raise OverflowError("int outside signed 64-bit range")
        return 9
    if t is float:
        return 9
    if t is str:
        return 3 + len(v.encode())
    if t is list or t is dict:
        if depth >= NEST_MAX:
            raise ValueError("nested deeper than %d" % NEST_MAX)
        if any(x is v for x in stack):
            raise ValueError("value contains a cycle")
        stack.append(v)
        n = 3
        if t is list:
            for x in v:
                n += _size(x, depth + 1, stack)
        else:
            for k, x in v.items():
                if type(k) is not str:
                    raise TypeError("dict keys must be str")
                n += 2 + len(k.encode()) + _size(x, depth + 1, stack)
        stack.pop()
        if n > MSG_MAX:
            raise ValueError("message over %d bytes" % MSG_MAX)
        return n
    raise TypeError("can't send %s" % t.__name__)


def _encode(v):
    """The encoded size, after the badge's checks."""
    n = _size(v, 0, [])
    if n > MSG_MAX:
        raise ValueError("message over %d bytes" % MSG_MAX)
    _high(_BYTES_MAX, n)
    return n


def _copy(v):
    t = type(v)
    if t is list:
        return [_copy(x) for x in v]
    if t is dict:
        return dict((k, _copy(x)) for k, x in v.items())
    return v


# ---- the table ----


def _now():
    return _z._ticks_ms()


def _bound():
    cur = _z.current()
    if cur is None:
        raise RuntimeError("no instance")
    return cur


def _name(name):
    if type(name) is not str:
        raise TypeError("service name must be str")
    ok = 1 <= len(name) <= NAME_MAX and "a" <= name[0] <= "z"
    for ch in name:
        ok = ok and ("a" <= ch <= "z" or "0" <= ch <= "9" or ch in "_-.")
    if not ok:
        raise ValueError("service name: 1-16 of a-z 0-9 _ - ., starting with a letter")
    return name


def _live(inst):
    return _z.occupant(inst[0]) == inst[1]


def _reg_of(inst):
    for r in _st["regs"].values():
        if r["inst"] == inst:
            return r
    return None


def _records(client=None):
    return [q for q in _st["reqs"].values() if client is None or q["client"] == client]


def _end(q, status, value=None):
    """Ends a request once and signals its client."""
    if q["state"] == "done":
        return
    reg = _st["regs"].get(q["name"])
    if reg is not None and reg["token"] == q["token"] and q["rid"] in reg["queue"]:
        reg["queue"].remove(q["rid"])
    q["state"] = "done"
    q["status"] = status
    q["reply"] = value
    if status == TIMEOUT:
        _count(_TIMEOUTS)
    elif status == PEER_GONE:
        _count(_PEER_GONE)
    if not _z._op_signal(q["handle"]):
        _free(q)
        _count(_ABANDONED)


def _free(q):
    _st["reqs"].pop(q["rid"], None)


def _expired(q):
    return _now() >= q["deadline"]


def _remove(reg):
    """A registration ends: every request it has not answered ends with
    PEER_GONE."""
    if _st["regs"].get(reg["name"]) is reg:
        del _st["regs"][reg["name"]]
    for q in _records():
        if q["token"] == reg["token"] and q["state"] != "done":
            _end(q, PEER_GONE)
    _z._op_close(reg["handle"])


def _stop_slot(slot):
    """zi_stop_slot(): the slot's instance is stopping."""
    for q in _records():
        if q["client"][0] == slot:
            reg = _st["regs"].get(q["name"])
            if reg is not None and q["rid"] in reg["queue"]:
                reg["queue"].remove(q["rid"])
            _free(q)
            _count(_ABANDONED)
    for reg in list(_st["regs"].values()):
        if reg["inst"][0] == slot:
            _remove(reg)


def _poll():
    """zi_poll() on each run() pass: deadlines, lost client handles and
    registrations whose instance has gone."""
    for q in _records():
        if q["state"] != "done" and _expired(q):
            _end(q, TIMEOUT)
        elif not _z._op_live(q["handle"], q["client"][0], q["client"][1]):
            _free(q)
            _count(_ABANDONED)
    for reg in list(_st["regs"].values()):
        if not _live(reg["inst"]):
            _remove(reg)


# ---- deliveries, run as operation callbacks ----


def _serve(reg):
    def deliver(ctx, _h):
        if _st["regs"].get(reg["name"]) is not reg:
            return None
        while reg["queue"]:
            q = _st["reqs"].get(reg["queue"][0])
            if q is None or q["state"] != "queued":
                reg["queue"].pop(0)
                continue
            if _expired(q):
                _end(q, TIMEOUT)
                continue
            reg["queue"].pop(0)
            q["state"] = "serving"
            _count(_TAKEN)
            if reg["queue"]:
                _z._op_signal(reg["handle"])
            return reg["handler"](ctx, q["rid"], _copy(q["value"]))
        return None

    return deliver


def _result(rid):
    def deliver(ctx, h):
        q = _st["reqs"].get(rid)
        if q is None or q["state"] != "done" or q["client"] != tuple(ctx):
            return None
        _free(q)
        _z._op_close(h)
        _count(_RESULTS)
        return q["callback"](ctx, rid, q["status"], _copy(q["reply"]) if q["status"] == OK else None)

    return deliver


# ---- guest calls ----


def register(name, handler):
    inst = tuple(_bound())
    _name(name)
    if _reg_of(inst) is not None:
        raise RuntimeError("already registered")
    held = _st["regs"].get(name)
    if held is not None and _live(held["inst"]):
        _count(_BUSY)
        return BUSY
    if held is not None:
        _remove(held)
    reg = {"name": name, "inst": inst, "handler": handler, "token": _st["token"], "queue": []}
    _st["token"] += 1
    reg["handle"] = _z._op_open(inst[0], inst[1], _serve(reg))
    _st["regs"][name] = reg
    _count(_REGISTERED)
    return OK


def unregister():
    reg = _reg_of(tuple(_bound()))
    if reg is None:
        return False
    _remove(reg)
    _count(_UNREGISTERED)
    return True


def lookup(name):
    _bound()
    reg = _st["regs"].get(_name(name))
    return None if reg is None or not _live(reg["inst"]) else reg["token"]


def _target(service):
    if type(service) is str:
        reg = _st["regs"].get(_name(service))
    elif type(service) is int:
        reg = None
        for r in _st["regs"].values():
            if r["token"] == service:
                reg = r
    else:
        raise TypeError("service must be a name or a token")
    return reg if reg is not None and _live(reg["inst"]) else None


def request(service, value, callback, timeout_ms=TIMEOUT_DEFAULT_MS):
    client = tuple(_bound())
    if not callable(callback):
        raise TypeError("callback must be callable")
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= TIMEOUT_MAX_MS:
        raise ValueError("timeout_ms 1..%d" % TIMEOUT_MAX_MS)
    reg = _target(service)
    _encode(value)
    if reg is None:
        _count(_MISSING)
        return MISSING
    if len(_records(client)) >= OUTSTANDING:
        _count(_LIMIT)
        return LIMIT
    if len(reg["queue"]) >= QUEUE_DEPTH or len(_records()) >= _RECORDS:
        _count(_BUSY)
        return BUSY
    rid = _st["rid"]
    _st["rid"] += 1
    q = {"rid": rid, "client": client, "name": reg["name"], "token": reg["token"], "value": _copy(value),
         "callback": callback, "deadline": _now() + timeout_ms, "state": "queued", "status": None,
         "reply": None}
    q["handle"] = _z._op_open(client[0], client[1], _result(rid))
    _st["reqs"][rid] = q
    reg["queue"].append(rid)
    _count(_REQUESTS)
    _high(_QUEUE_MAX, len(reg["queue"]))
    _high(_RECORDS_MAX, len(_records()))
    _z._op_signal(reg["handle"])
    return rid


def reply(rid, value):
    inst = tuple(_bound())
    _encode(value)
    q = _st["reqs"].get(rid)
    reg = _reg_of(inst)
    if q is None or q["state"] != "serving" or reg is None or reg["token"] != q["token"]:
        _count(_STALE_REPLIES)
        return False
    if _expired(q):
        _end(q, TIMEOUT)
        return False
    _count(_REPLIES)
    _end(q, OK, _copy(value))
    return True


def cancel(rid):
    client = tuple(_bound())
    q = _st["reqs"].get(rid)
    if q is None or q["client"] != client:
        return False
    reg = _st["regs"].get(q["name"])
    if reg is not None and rid in reg["queue"]:
        reg["queue"].remove(rid)
    _free(q)
    _z._op_close(q["handle"])
    return True
