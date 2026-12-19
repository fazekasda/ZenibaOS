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
# millisecond clock (_ticks_ms) and fires after() timers as operation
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
#
# The public names are exactly those of zeniba_runtime.c's module table
# (test/fake_names.py checks them against the C source). What only a
# fixture needs is private (_ticks_ms, _advance, _clear, _s), and the
# device calls the shell fixtures do not use (register, listen, signal,
# core, world_stopped, core1_reusable, retire_core1) raise
# NotImplementedError.
import gc as _gc
import io as _io
import sys as _sys

import _zltest as _zl
import _zsv as _sv

_SLOTS = 2
_APPS = 8
_SYSTEM = 0xFF
_LAUNCH, _EVENT, _STOP = 1, 2, 3
_CONTINUE, _EXIT_STATUS, _RAISED_STATUS = 0, 1, 2
_OPERATION = 0x8001
_EBUSY = 16
_NEVER = 1 << 60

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
    _s.update(now=0, registry=[None] * _APPS, frozen=False, in_loop=False, cur=None, ready=False,
              instances=[None] * _SLOTS, timers={}, next_op=1, inits=0, launches=[], registrations=[],
              refused=[], core1=0, board=None, heap=None)


_clear()


def _ticks_ms():
    return _s["now"]


def _advance(ms):
    _s["now"] += ms


def _native():
    # The native-service workflow port provides `_nsvctest`, which bridges the
    # runtime's C operation table and instance binding; other ports do not.
    m = _sys.modules.get("_nsvctest")
    if m is None:
        try:
            m = __import__("_nsvctest")
        except ImportError:
            return None
    return m if hasattr(m, "runtime_init") else None


# ---- system calls ----


def init():
    _sv.reset()
    _zl.reset()
    _s["registry"] = [None] * _APPS
    _s["frozen"] = False
    _s["instances"] = [None] * _SLOTS
    _s["timers"] = {}
    _s["inits"] += 1
    m = _ipc()
    if m is not None:
        m._reset()
    n = _native()
    if n is not None:
        n.runtime_init()


def _absent(what):
    def call(*args):
        raise NotImplementedError("_zeniba.%s is not modelled by the stand-in" % what)

    return call


register = _absent("register")
listen = _absent("listen")
signal = _absent("signal")
core = _absent("core")
world_stopped = _absent("world_stopped")
core1_reusable = _absent("core1_reusable")
retire_core1 = _absent("retire_core1")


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
        if _sv.launch_pending():
            _s["refused"].append((app, root, entry))
            raise OSError(_EBUSY)
    if not (1 <= app <= _APPS) or not isinstance(root, str) or not isinstance(entry, str):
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
    return (_SYSTEM, 0) if cur is None else cur


def launch_foreground(app):
    _ready()
    if _s["cur"] is not None and _s["cur"][0] == 0:
        return DENIED
    rc, gen = _sv.launch_foreground(app)
    return gen if rc == 0 else 0


def spawn_worker(app):
    _ready()
    rs, rg = _requester()
    rc, gen = _sv.spawn_worker(rs, rg, app)
    return gen if rc == 0 else rc


def stop(slot, generation):
    _ready()
    rs, rg = _requester()
    return _sv.stop(rs, rg, slot, generation)


def post(slot, generation, kind, arg):
    _ready()
    if not 0 <= kind < 0x8000:
        raise ValueError("event kind 0..0x7fff")
    return _sv.post_event(slot, generation, kind, arg)


def occupant(slot):
    _ready()
    return _sv.occupant(slot)


def phase(slot):
    _ready()
    return _sv.phase(slot)


def press_home():
    _require_system("system code only")
    _sv.press_home()


def take_home():
    _require_system("system code only")
    return _sv.take_home()


def notices():
    _ready()
    out = []
    while True:
        n = _sv.take_notice()
        if n is None:
            return out
        out.append(n)


def current():
    return _s["cur"]


def modules(slot):
    return _zl.modules(slot)


def operations(slot):
    return sum(1 for t in _s["timers"].values() if t[0] == slot)


def roots():
    return tuple(i is not None for i in _s["instances"])


def owner(slot):
    _ready()
    return _sv.owner(slot)


def queued(slot):
    _ready()
    return _sv.queued(slot)


def resume():
    _require_system("system code only")
    return _sv.resume_foreground()


def _ipc():
    return _sys.modules.get("zeniba_ipc")


_HEAP_SAMPLE_MS = 2000


def _sample_heap():
    """The runtime's periodic heap sample after HF14: stats() returns the
    last one, taken at most every _HEAP_SAMPLE_MS of the virtual clock, and
    does not walk the heap itself. The figures are the unix port's, and
    taking them costs no virtual time."""
    h = _s["heap"]
    if h is None or _s["now"] - h[0] >= _HEAP_SAMPLE_MS:
        used = _gc.mem_alloc()
        total = used + _gc.mem_free()
        h = _s["heap"] = (_s["now"], used, total, max(used, h[3] if h else 0))
    return h


def stats():
    m = _ipc()
    _, used, total, peak = _sample_heap()
    return {"launches": len(_s["launches"]), "ipc": m._stats() if m is not None else (0,) * 16,
            "heap_total": total, "heap_used": used, "heap_peak_used": peak}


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
    _s["timers"][h] = [slot, gen, _NEVER, None, callback, False, True]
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
    return _zl.read(name)


def path(name):
    _bound()
    return _zl.path(name)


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
    buf = _io.StringIO()
    _sys.print_exception(e, buf)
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


def _launch(slot, gen, app):
    """guest_call() for a Launch: a fresh context, the entry module as the
    app, then start(ctx)."""
    entry = _s["registry"][app - 1] if 1 <= app <= _APPS else None
    if entry is None:
        raise _NoApp(app)
    root, name = entry
    _s["launches"].append((slot, gen, app, root, name))
    _zl.new(slot, root)
    cache = _zl.modules(slot)
    cache["_zeniba"] = _sys.modules["_zeniba"]
    cache["_zeniba_board"] = _sys.modules["_zeniba_board"]
    # The fixture imports the zeniba_ipc stand-in before any boot (shellkit
    # does); importing it here would go through this instance's loader.
    if _ipc() is not None:
        cache["zeniba_ipc"] = _ipc()
    m = _zl.entry(slot, name)
    _s["instances"][slot] = m
    return m.start((slot, gen))


class _NoApp(Exception):
    pass


def _teardown(slot):
    # As zeniba_runtime.c: zi_stop_slot() before the slot's operations go.
    m = _ipc()
    if m is not None:
        m._stop_slot(slot)
    n = _native()
    if n is not None:
        n.teardown(slot)
    for h in [h for h, t in _s["timers"].items() if t[0] == slot]:
        del _s["timers"][h]
    _zl.teardown(slot)
    _s["instances"][slot] = None


def _dispatch(cmd):
    kind, slot, event_kind, gen, seq, arg = cmd
    status, detail = _CONTINUE, 0
    if kind == _STOP:
        _teardown(slot)
        n = _native()
        if n is not None:
            n.owner_stopped(slot, gen)
    else:
        _s["cur"] = (slot, gen)
        _zl.bind(slot)
        n = _native()
        if n is not None:
            n.bind(slot, gen)
        try:
            if kind == _LAUNCH:
                if _zl.modules(slot) is not None or any(t[0] == slot for t in _s["timers"].values()):
                    _teardown(slot)
                r = _launch(slot, gen, arg)
            elif event_kind == _OPERATION:
                t = _s["timers"].get(arg)
                r = None
                if t is not None and (t[0], t[1]) == (slot, gen):
                    t[5] = False
                    if t[3] is None and not t[6]:
                        del _s["timers"][arg]
                    r = t[4]((slot, gen), arg)
                elif n is not None and n.is_native_op(slot, gen, arg):
                    r = n.deliver(slot, gen, arg)
            else:
                # on_event is optional, as in zl_call_event().
                on_event = getattr(_s["instances"][slot], "on_event", None)
                r = None if on_event is None else on_event((slot, gen), event_kind, arg)
            if r is EXIT:
                status = _EXIT_STATUS
        except SystemExit:
            status = _EXIT_STATUS
        except _NoApp as e:
            status, detail = _RAISED_STATUS, (0xF0 << 24) | e.args[0]
        except Exception as e:  # noqa: BLE001 - every guest error becomes a status
            status, detail = _RAISED_STATUS, _detail(e)
        finally:
            if n is not None:
                n.bind(-1, 0)
            _s["cur"] = None
            _zl.bind(None)
    rc = _sv.acknowledge(kind, slot, status, gen, seq, detail)
    assert rc == 0, "acknowledge rc=%d" % rc


def _fire():
    now = _s["now"]
    moved = False
    for h, t in list(_s["timers"].items()):
        if t[2] <= now and not t[5]:
            if _sv.post_event(t[0], t[1], _OPERATION, h) == 0:
                t[5] = True
                moved = True
                if t[3] is not None:
                    t[2] = now + t[3]
                elif t[6]:
                    t[2] = _NEVER
    return moved


def _service():
    m = _ipc()
    if m is not None:
        m._poll()
    n = _native()
    moved = True
    while moved:
        moved = _fire()
        if n is not None and n.post_ready():
            moved = True
        for slot in range(_SLOTS):
            cmd = _sv.next_command(slot)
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
