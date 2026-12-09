# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba runtime adapter, for the U01 shell
# fixtures. It plays zeniba_runtime.c only: the dispatch loops, the
# registry, package launches and operation timers. Everything else is the
# real code:
#
#   _zsv     the Rust supervisor (host build, `vm` feature) through the
#            zeniba_sv_* functions zeniba_runtime.c calls: slots,
#            generations, ownership, stop rules, the Home latch, notices
#            and launch_pending();
#   _zltest  zeniba_loader.c: each Launch of a package creates a fresh
#            context with zl_context_new(root) and loads the entry with
#            zl_load_entry(entry), as guest_call() does.
#
# Both slots run on the calling thread; run(ms) advances a virtual
# millisecond clock (ticks_ms) and fires after() timers as operation
# events. register_package() follows the U01 rule of the C adapter: free
# before the first run(); afterwards system code only, outside run(), and
# OSError(EBUSY) while _zsv.launch_pending(). Like require_ready(), every
# system call but init() raises RuntimeError until init() has run. Guests
# import this module, _zeniba_board and zeniba_ipc from their instance's
# module cache, where launch() puts them, because the loader shows an
# instance nothing else.
#
# owner(), queued() and resume() are the U01 seam bindings: the real
# supervisor's zeniba_sv_owner, zeniba_sv_queued and
# zeniba_sv_resume_foreground, with resume() for system code only as in
# zeniba_runtime.c. Operations are entries in one table: after() timers and
# the zeniba_ipc stand-in's request and service handles (_op_open). An
# entry is posted as an OPERATION event when it is due, and retried while
# the instance's queue is full, as core 0 does. The eight-entry limit per
# instance is not modelled.
import io
import sys

import _zltest as zl
import _zsv as sv

SLOTS = 2
APPS = 8
SYSTEM = 0xFF
LAUNCH, EVENT, STOP = 1, 2, 3
CONTINUE, EXIT_STATUS, RAISED_STATUS = 0, 1, 2
OPERATION = 0x8001
EBUSY = 16
NEVER = 1 << 60

BUSY = -1
DENIED = -2
STALE = -3
STOPPING = -4
FULL = -5


class _Exit:
    pass


EXIT = _Exit()

_s = {}


def _clear():
    _s.update(now=0, registry=[None] * APPS, frozen=False, in_loop=False, cur=None, ready=False,
              instances=[None] * SLOTS, timers={}, next_op=1, inits=0, launches=[], registrations=[],
              refused=[], core1=0, board=None)


_clear()


def ticks_ms():
    return _s["now"]


def advance(ms):
    _s["now"] += ms


# ---- system calls ----


def init():
    sv.reset()
    zl.reset()
    _s["registry"] = [None] * APPS
    _s["frozen"] = False
    _s["instances"] = [None] * SLOTS
    _s["timers"] = {}
    _s["inits"] += 1
    m = _ipc()
    if m is not None:
        m._reset()


def _ready():
    # require_ready() in zeniba_runtime.c.
    if not _s["inits"]:
        raise RuntimeError("call init() first")


def _require_system(what):
    _ready()
    if _s["in_loop"] or _s["cur"] is not None:
        raise RuntimeError(what)


def register_package(app, root, entry):
    _ready()
    if _s["frozen"]:
        _require_system("register after run(): system code only")
        if sv.launch_pending():
            _s["refused"].append((app, root, entry))
            raise OSError(EBUSY)
    if not (1 <= app <= APPS) or not isinstance(root, str) or not isinstance(entry, str):
        raise ValueError("app 1..8, root and entry")
    _s["registry"][app - 1] = (root, entry)
    _s["registrations"].append((app, root, entry, _s["frozen"]))


def worker_loop():
    _ready()
    _s["ready"] = True
    _s["core1"] = 2


def worker_ready():
    return _s["ready"]


def core1_state():
    return _s["core1"]


def _requester():
    cur = _s["cur"]
    return (SYSTEM, 0) if cur is None else cur


def launch_foreground(app):
    _ready()
    if _s["cur"] is not None and _s["cur"][0] == 0:
        return DENIED
    rc, gen = sv.launch_foreground(app)
    return gen if rc == 0 else 0


def spawn_worker(app):
    _ready()
    rs, rg = _requester()
    rc, gen = sv.spawn_worker(rs, rg, app)
    return gen if rc == 0 else rc


def stop(slot, generation):
    _ready()
    rs, rg = _requester()
    return sv.stop(rs, rg, slot, generation)


def post(slot, generation, kind, arg):
    _ready()
    if not 0 <= kind < 0x8000:
        raise ValueError("event kind 0..0x7fff")
    return sv.post_event(slot, generation, kind, arg)


def occupant(slot):
    _ready()
    return sv.occupant(slot)


def phase(slot):
    _ready()
    return sv.phase(slot)


def press_home():
    _require_system("system code only")
    sv.press_home()


def take_home():
    _require_system("system code only")
    return sv.take_home()


def notices():
    _ready()
    out = []
    while True:
        n = sv.take_notice()
        if n is None:
            return out
        out.append(n)


def current():
    return _s["cur"]


def modules(slot):
    return zl.modules(slot)


def operations(slot):
    return sum(1 for t in _s["timers"].values() if t[0] == slot)


def roots():
    return tuple(i is not None for i in _s["instances"])


def owner(slot):
    _ready()
    return sv.owner(slot)


def queued(slot):
    _ready()
    return sv.queued(slot)


def resume():
    _require_system("system code only")
    return sv.resume_foreground()


def _ipc():
    return sys.modules.get("zeniba_ipc")


def stats():
    m = _ipc()
    return {"launches": len(_s["launches"]), "ipc": m._stats() if m is not None else (0,) * 16}


# ---- guest calls ----


def _bound():
    cur = _s["cur"]
    if cur is None:
        raise RuntimeError("no instance")
    return cur


def after(ms, callback, period_ms=None):
    slot, gen = _bound()
    h = _s["next_op"]
    _s["next_op"] += 1
    _s["timers"][h] = [slot, gen, _s["now"] + ms, period_ms, callback, False, False]
    return h


def _op_open(slot, gen, callback):
    """An operation entry that stays open until _op_close(): each
    _op_signal() posts it once and the dispatcher calls callback(ctx, h)."""
    h = _s["next_op"]
    _s["next_op"] += 1
    _s["timers"][h] = [slot, gen, NEVER, None, callback, False, True]
    return h


def _op_signal(h):
    t = _s["timers"].get(h)
    if t is None:
        return False
    # Due now. A signal while the entry is posted makes it due again, so
    # it is posted once more after this dispatch.
    t[2] = _s["now"]
    return True


def _op_close(h):
    return _s["timers"].pop(h, None) is not None


def _op_live(h, slot, gen):
    t = _s["timers"].get(h)
    return t is not None and (t[0], t[1]) == (slot, gen)


def cancel(handle):
    t = _s["timers"].get(handle)
    if t is None or (t[0], t[1]) != _bound():
        return False
    del _s["timers"][handle]
    return True


def read(name):
    _bound()
    return zl.read(name)


def path(name):
    _bound()
    return zl.path(name)


# ---- the dispatcher ----

_CLASSES = ((MemoryError, 2), (KeyboardInterrupt, 3), (RuntimeError, 4), (TypeError, 5), (ValueError, 6),
            (AttributeError, 7), (NameError, 8), (ImportError, 9), (OSError, 10), (LookupError, 11),
            (ArithmeticError, 12), (AssertionError, 13))


def _detail(e):
    cls = 1
    for t, c in _CLASSES:
        if isinstance(e, t):
            cls = c
            break
    buf = io.StringIO()
    sys.print_exception(e, buf)
    line = 0
    for part in buf.getvalue().split("line ")[1:]:
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        if digits:
            line = int(digits)
    return (cls << 24) | min(line, 0xFFFFFF)


def launch(slot, gen, app):
    """guest_call() for a Launch: a fresh context, the entry module as the
    app, then start(ctx)."""
    entry = _s["registry"][app - 1] if 1 <= app <= APPS else None
    if entry is None:
        raise _NoApp(app)
    root, name = entry
    _s["launches"].append((slot, gen, app, root, name))
    zl.new(slot, root)
    cache = zl.modules(slot)
    cache["_zeniba"] = sys.modules["_zeniba"]
    cache["_zeniba_board"] = sys.modules["_zeniba_board"]
    # The fixture imports the zeniba_ipc stand-in before any boot (shellkit
    # does); importing it here would go through this instance's loader.
    if _ipc() is not None:
        cache["zeniba_ipc"] = _ipc()
    m = zl.entry(slot, name)
    _s["instances"][slot] = m
    return m.start((slot, gen))


class _NoApp(Exception):
    pass


def _teardown(slot):
    # As zeniba_runtime.c: zi_stop_slot() before the slot's operations go.
    m = _ipc()
    if m is not None:
        m._stop_slot(slot)
    for h in [h for h, t in _s["timers"].items() if t[0] == slot]:
        del _s["timers"][h]
    zl.teardown(slot)
    _s["instances"][slot] = None


def _dispatch(cmd):
    kind, slot, event_kind, gen, seq, arg = cmd
    status, detail = CONTINUE, 0
    if kind == STOP:
        _teardown(slot)
    else:
        _s["cur"] = (slot, gen)
        zl.bind(slot)
        try:
            if kind == LAUNCH:
                if zl.modules(slot) is not None or any(t[0] == slot for t in _s["timers"].values()):
                    _teardown(slot)
                r = launch(slot, gen, arg)
            elif event_kind == OPERATION:
                t = _s["timers"].get(arg)
                r = None
                if t is not None and (t[0], t[1]) == (slot, gen):
                    t[5] = False
                    if t[3] is None and not t[6]:
                        del _s["timers"][arg]
                    r = t[4]((slot, gen), arg)
            else:
                m = _s["instances"][slot]
                r = m.on_event((slot, gen), event_kind, arg)
            if r is EXIT:
                status = EXIT_STATUS
        except SystemExit:
            status = EXIT_STATUS
        except _NoApp as e:
            status, detail = RAISED_STATUS, (0xF0 << 24) | e.args[0]
        except Exception as e:  # noqa: BLE001 - every guest error becomes a status
            status, detail = RAISED_STATUS, _detail(e)
        finally:
            _s["cur"] = None
            zl.bind(None)
    rc = sv.acknowledge(kind, slot, status, gen, seq, detail)
    assert rc == 0, "acknowledge rc=%d" % rc


def _fire():
    now = _s["now"]
    moved = False
    for h, t in list(_s["timers"].items()):
        if t[2] <= now and not t[5]:
            if sv.post_event(t[0], t[1], OPERATION, h) == 0:
                t[5] = True
                moved = True
                if t[3] is not None:
                    t[2] = now + t[3]
                elif t[6]:
                    t[2] = NEVER
    return moved


def _service():
    m = _ipc()
    if m is not None:
        m._poll()
    moved = True
    while moved:
        moved = _fire()
        for slot in range(SLOTS):
            cmd = sv.next_command(slot)
            if cmd is not None:
                _dispatch(cmd)
                moved = True


def run(ms):
    _ready()
    if _s["in_loop"]:
        raise RuntimeError("run() is not reentrant")
    _s["frozen"] = True
    _s["in_loop"] = True
    try:
        for _ in range(ms):
            _service()
            _s["now"] += 1
        _service()
    finally:
        _s["in_loop"] = False
