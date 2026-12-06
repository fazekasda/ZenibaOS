# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P05 experiment: per-instance loader and teardown on Tufty 2350.
#
# Runs on core 0 as system code standing in for the shell. It creates a fresh
# directory /p05-<8 hex digits> on the internal LittleFS volume and writes
# small test packages into it, starts the worker dispatcher on core 1 and
# runs six phases through `_zeniba`, printing one "P05 ..." line per event
# and check. At the end it removes the files and directories it created and
# nothing else.
# docs/instance-loader.md explains each check and the bench procedure.
#
# Guest modules keep every value that system code reads in lists they
# allocate at import, and only replace items. System code on core 0 reads
# those items while core 1 may run the worker, so no dict or list it reads
# is resized concurrently.

import gc
import os
import sys
import time

import _thread
import _zeniba as z

FG = 0
WORKER = 1
NAMES = ("foreground", "worker")
TICK = 1
REPORT = 2
STOP_TICK = 3
TICK_MS = 10
WORKER_STACK = 16 * 1024
# The fixture directory of this run, set by main().
ROOT = None

STARTED = 1
STOPPED = 2
REASONS = {
    1: "requested",
    2: "stopped-by-owner",
    3: "owner-stopped",
    4: "replaced",
    5: "exited",
    6: "start-failed",
    7: "raised",
}
REPLACED = 4
START_FAILED = 6
RAISED = 7
EXC_VALUE = 6
PHASE_RUNNING = 2

# AppRef values. The registry holds eight.
PKG_A = 1
PKG_B = 2
TREE_FG = 3
TREE_WK = 4
PAIR_FG = 5
PAIR_WK = 6
OPS = 7
BROKEN = 8

REPLACEMENTS = 20

T0 = time.ticks_ms()
results = []
notices = []


def log(text):
    print("P05 %7d ms %s" % (time.ticks_diff(time.ticks_ms(), T0), text))


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    log("CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))


# ---- test packages ----

PAIR_HELPER = """
VALUES = []
BIG = bytearray(8192)
def add(v):
    VALUES.append(v)
"""

PAIR_MAIN = """
import gc
import helper
OUT = [None, None, 0]
def start(ctx):
    helper.add(("fg", ctx[1]))
    OUT[0] = tuple(helper.VALUES)
    OUT[1] = id(helper)
def on_event(ctx, kind, arg):
    helper.add(arg)
    junk = [bytearray(48) for _ in range(12)]
    if arg % 4 == 0:
        gc.collect()
    OUT[2] = len(helper.VALUES)
"""

PAIR_WORKER = """
import gc
import _zeniba as z
import helper
OUT = [0, -1, None, None, 0]
def tick(ctx, handle):
    helper.add(len(helper.VALUES))
    junk = [bytearray(48) for _ in range(12)]
    if len(helper.VALUES) % 8 == 0:
        gc.collect()
    OUT[0] = len(helper.VALUES)
    OUT[1] = helper.VALUES[-1]
def start(ctx):
    OUT[2] = id(helper)
    z.after(10, tick, 10)
def on_event(ctx, kind, arg):
    if kind == 2:
        v = helper.VALUES
        OUT[3] = (len(v), v == list(range(len(v))), id(helper) == OUT[2])
    OUT[4] += 1
"""

NAMED_MAIN = """
import _zeniba as z
import helper
OUT = [None] * 6
def start(ctx):
    OUT[0] = helper.NAME
    OUT[1] = z.read("asset.txt")
    OUT[2] = z.path("assets/icon.bin")
    refused = 0
    for bad in ("../pkga/asset.txt", "../pkgb/asset.txt", "/p05/pkga/asset.txt", "assets/../asset.txt", ""):
        try:
            z.read(bad)
        except ValueError:
            refused += 1
    OUT[3] = refused
def on_event(ctx, kind, arg):
    OUT[4] = (helper.NAME, z.read("assets/icon.bin"))
    OUT[5] = arg
"""

BATTERY = """
import sys
def run():
    res = []
    import a
    res.append(("circular", a.f() == 2 and a.b.g() == 1))
    import b
    res.append(("partial-module", b.SEEN_X is False))
    import lib.util
    res.append(("nested-package", lib.util.VALUE == 42))
    from lib import util as u2
    res.append(("from-import", u2 is lib.util))
    from lib.sub import deep
    res.append(("deep", deep.D == 41))
    for _ in range(2):
        try:
            import broken
            res.append(("broken-raises", False))
        except ValueError:
            pass
    import counter
    res.append(("rollback-reruns", counter.TOUCHED[0] == 2))
    try:
        import syntax
        res.append(("syntax-error", False))
    except SyntaxError:
        res.append(("syntax-error", True))
    import outer
    res.append(("caught-nested-failure", outer.OK == 1 and outer.INNER is False))
    try:
        import c1
        res.append(("circular-failure", False))
    except RuntimeError:
        res.append(("circular-failure", True))
    try:
        import toprel
        res.append(("relative-beyond-top", False))
    except ImportError:
        res.append(("relative-beyond-top", True))
    for frozen in ("zeniba_p05", "badgeware"):
        try:
            __import__(frozen)
            res.append(("no-" + frozen, False))
        except ImportError:
            res.append(("no-" + frozen, True))
    import gc as g
    res.append(("builtin", hasattr(g, "collect") and not hasattr(g, "SHADOW")))
    res.append(("sys.modules-untouched", "a" not in sys.modules and "lib" not in sys.modules))
    return res
"""

TREE_ENTRY = """
import battery
OUT = [None, None]
def start(ctx):
    OUT[0] = tuple(battery.run())
def on_event(ctx, kind, arg):
    OUT[1] = arg
"""

TREE = {
    "a.py": "import b\nX = 1\ndef f():\n    return b.Y\n",
    "b.py": "import a\nSEEN_X = hasattr(a, 'X')\nY = 2\ndef g():\n    return a.X\n",
    "lib/__init__.py": "from . import util\n",
    "lib/util.py": "from .sub import deep\nfrom . import sib\nVALUE = deep.D + 1\n",
    "lib/sib.py": "S = 's'\n",
    "lib/sub/__init__.py": "",
    "lib/sub/deep.py": "D = 41\n",
    "counter.py": "TOUCHED = [0]\n",
    "broken.py": "import counter\ncounter.TOUCHED[0] += 1\nraise ValueError('broken')\n",
    "syntax.py": "def (:\n",
    "outer.py": "try:\n    import inner_broken\n    INNER = True\nexcept ImportError:\n    INNER = False\nOK = 1\n",
    "inner_broken.py": "import does_not_exist\n",
    "c1.py": "import c2\n",
    "c2.py": "import c1\nraise RuntimeError('c2')\n",
    "toprel.py": "from . import a\n",
    "gc.py": "SHADOW = True\n",
    "battery.py": BATTERY,
    "main.py": TREE_ENTRY,
    "worker.py": TREE_ENTRY,
}

OPS_MAIN = """
import _zeniba as z
OUT = [0] * 10
H = [0] * 6
def once(ctx, h):
    OUT[0] += 1
def tick(ctx, h):
    OUT[1] += 1
def first(ctx, h):
    OUT[2] += 1
    OUT[3] = 1 if z.cancel(H[1]) else 0
def second(ctx, h):
    OUT[4] += 1
def heard(ctx, h):
    OUT[5] += 1
def start(ctx):
    H[0] = z.after(0, first)
    H[1] = z.after(0, second)
    z.after(20, once)
    H[2] = z.after(10, tick, 10)
    H[3] = z.listen(heard)
    H[4] = z.after(1000000, once)
    OUT[6] = 1 if z.cancel(H[0] ^ 0x100) else 0
    try:
        z.after(-1, once)
    except ValueError:
        OUT[7] += 1
    try:
        z.after(1, 5)
    except TypeError:
        OUT[7] += 1
def on_event(ctx, kind, arg):
    if kind == 3:
        OUT[8] = 1 if z.cancel(H[2]) else 0
    OUT[9] += 1
"""

BROKEN_MAIN = "import helper\nraise ValueError('entry fails')\n"

PACKAGES = {
    "pair": {"helper.py": PAIR_HELPER, "main.py": PAIR_MAIN, "worker.py": PAIR_WORKER},
    "pkga": {
        "helper.py": "NAME = 'A'\n",
        "main.py": NAMED_MAIN,
        "asset.txt": "asset of A",
        "assets/icon.bin": "AAA",
    },
    "pkgb": {
        "helper.py": "NAME = 'B'\n",
        "main.py": NAMED_MAIN,
        "asset.txt": "asset of B",
        "assets/icon.bin": "BBB",
    },
    "tree": TREE,
    "ops": {"main.py": OPS_MAIN},
    "broken": {"main.py": BROKEN_MAIN, "helper.py": "X = 1\n"},
}


# ---- package fixture ----
#
# The packages live in a directory this run creates itself: FIXTURE_PREFIX
# plus eight random hex digits, directly under the filesystem root.
# os.mkdir() refuses a name that already exists, so the run owns the
# directory it gets, and it tries another name instead of touching an
# existing one. A run that cannot create a fresh directory refuses before
# writing anything. Cleanup removes only the files and directories this run
# created, never a whole tree, so anything else found inside stays, and so
# does every earlier run's directory, the old /p05 among them.

FIXTURE_PREFIX = "/p05-"
FIXTURE_ATTEMPTS = 8
EEXIST = 17
ENOENT = 2


def random32():
    try:
        b = os.urandom(4)
        return b[0] | b[1] << 8 | b[2] << 16 | b[3] << 24
    except (AttributeError, OSError):
        return time.ticks_us() & 0xFFFFFFFF


def errno_of(e):
    return e.args[0] if e.args else None


class Fixture:
    def __init__(self, root):
        self.root = root
        self.files = []
        # Directories this run created, in creation order, the root first.
        self.dirs = [root]

    @classmethod
    def reserve(cls, parent="", rand=random32, prefix=FIXTURE_PREFIX):
        """Creates a fresh fixture directory under `parent`. Raises OSError,
        having created nothing, if every candidate name exists or the
        filesystem refuses. P08 passes its own `prefix`."""
        for _ in range(FIXTURE_ATTEMPTS):
            root = "%s%s%08x" % (parent, prefix, rand())
            try:
                os.mkdir(root)
            except OSError as e:
                if errno_of(e) == EEXIST:
                    continue
                raise
            return cls(root)
        raise OSError(EEXIST, "no fresh fixture directory after %d names" % FIXTURE_ATTEMPTS)

    def _mkdir(self, path):
        # Inside our own root only. os.mkdir() raises if something else
        # created the path in the meantime, and the run stops there.
        if path not in self.dirs:
            os.mkdir(path)
            self.dirs.append(path)

    def write(self, packages):
        """Writes every package file and returns how many. Refuses to
        overwrite a file it did not write."""
        for pkg, contents in packages.items():
            for rel, text in contents.items():
                path = "%s/%s/%s" % (self.root, pkg, rel)
                part = self.root
                for c in ("%s/%s" % (pkg, rel)).split("/")[:-1]:
                    part += "/" + c
                    self._mkdir(part)
                try:
                    os.stat(path)
                except OSError as e:
                    if errno_of(e) != ENOENT:
                        raise
                else:
                    raise OSError(EEXIST, "fixture file exists: " + path)
                # Recorded first, so cleanup removes a partly written file.
                self.files.append(path)
                with open(path, "w") as f:
                    f.write(text)
        return len(self.files)

    def remove(self):
        """Removes what this run created and returns what it could not
        remove, such as a directory that holds a file this run did not
        write."""
        left = []
        for path in reversed(self.files):
            try:
                os.remove(path)
            except OSError as e:
                if errno_of(e) != ENOENT:
                    left.append(path)
        for path in reversed(self.dirs):
            try:
                os.rmdir(path)
            except OSError as e:
                if errno_of(e) != ENOENT:
                    left.append(path)
        self.files = []
        self.dirs = []
        return left


def earlier_fixtures(parent="", prefix=FIXTURE_PREFIX):
    """Fixture directories of earlier runs. This run leaves them alone."""
    try:
        names = os.listdir(parent or "/")
    except OSError:
        return []
    old = prefix[1:-1]
    prefix = prefix[1:]
    return sorted(n for n in names if n == old or n.startswith(prefix))


# ---- system helpers ----


def collect_notices():
    for n in z.notices():
        kind, slot, generation, reason, detail = n
        notices.append(n)
        log(
            "NOTICE %s slot=%d gen=%d reason=%s class=%d line=%d"
            % (
                "started" if kind == STARTED else "stopped",
                slot,
                generation,
                REASONS.get(reason, "-"),
                detail >> 24,
                detail & 0xFFFFFF,
            )
        )


def tick(n):
    for slot in (FG, WORKER):
        generation = z.occupant(slot)
        if generation and z.phase(slot) == PHASE_RUNNING:
            z.post(slot, generation, TICK, n)


def pump(ms, ticks=True):
    end = time.ticks_add(time.ticks_ms(), ms)
    n = 0
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        n += 1
        if ticks:
            tick(n)
        z.run(TICK_MS)
        collect_notices()


def wait_running(slot, generation, ms=2000):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        z.run(TICK_MS)
        collect_notices()
        if z.occupant(slot) == generation and z.phase(slot) == PHASE_RUNNING:
            return True
        if find_stop(slot, generation):
            return False
    return False


def wait_free(slot, ms=2000):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0 and z.occupant(slot):
        z.run(TICK_MS)
        collect_notices()
    return z.occupant(slot) == 0


def find_stop(slot, generation):
    for n in notices:
        if n[0] == STOPPED and n[1] == slot and n[2] == generation:
            return n
    return None


def launch_fg(app):
    """Launches or replaces the foreground and waits until it runs."""
    old = z.occupant(FG)
    generation = z.launch_foreground(app)
    if generation == 0:
        # Replacement: the supervisor stops the old instance first.
        end = time.ticks_add(time.ticks_ms(), 2000)
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            z.run(TICK_MS)
            collect_notices()
            generation = z.occupant(FG)
            if generation and generation != old:
                break
    return generation if wait_running(FG, generation) else 0


def spawn(app):
    generation = z.spawn_worker(app)
    return generation if generation > 0 and wait_running(WORKER, generation) else 0


def stop(slot):
    generation = z.occupant(slot)
    if generation:
        z.stop(slot, generation)
        wait_free(slot)
    return generation


def out(slot, module="main"):
    mods = z.modules(slot)
    m = mods.get(module) if mods is not None else None
    return m.OUT if m is not None else None


def post(slot, kind, arg):
    return z.post(slot, z.occupant(slot), kind, arg)


# ---- phases ----


def phase_identical_names():
    log("PHASE 1 two packages with identically named helpers and assets, on both cores")
    fg = launch_fg(PKG_A)
    wk = spawn(PKG_B)
    check("named-launch", fg and wk, "fg=%d worker=%d" % (fg, wk))
    a, b = out(FG), out(WORKER)
    check("named-helpers", a and b and a[0] == "A" and b[0] == "B", "fg=%r worker=%r" % (a and a[0], b and b[0]))
    check(
        "named-assets",
        a and b and a[1] == b"asset of A" and b[1] == b"asset of B",
        "fg=%r worker=%r" % (a and a[1], b and b[1]),
    )
    check(
        "named-paths",
        a and b and a[2] == ROOT + "/pkga/assets/icon.bin" and b[2] == ROOT + "/pkgb/assets/icon.bin",
        "fg=%r worker=%r" % (a and a[2], b and b[2]),
    )
    check("escapes-refused", a and b and a[3] == 5 and b[3] == 5, "fg=%r worker=%r" % (a and a[3], b and b[3]))
    check("distinct-modules", z.modules(FG)["helper"] is not z.modules(WORKER)["helper"])
    # Both cores read their own packages' files concurrently.
    pump(600)
    a, b = out(FG), out(WORKER)
    check(
        "concurrent-asset-reads",
        a[4] == ("A", b"AAA") and b[4] == ("B", b"BBB") and a[5] > 20 and b[5] > 20,
        "fg=%r worker=%r" % (a[4:], b[4:]),
    )
    stop(WORKER)
    stop(FG)
    check("named-released", z.roots() == (False, False) and z.modules(FG) is None and z.modules(WORKER) is None)


def phase_imports():
    log("PHASE 2 nested, circular and failing imports with rollback, foreground then worker")
    fg = launch_fg(TREE_FG)
    wk = spawn(TREE_WK)
    check("tree-launch", fg and wk, "fg=%d worker=%d" % (fg, wk))
    a, b = out(FG), out(WORKER, "worker")
    for slot, res in ((FG, a and a[0]), (WORKER, b and b[0])):
        failed = [name for name, ok in (res or ()) if not ok]
        check("imports-%s" % NAMES[slot], res and not failed, "failed=%r" % failed)
    mf, mw = z.modules(FG), z.modules(WORKER)
    gone = ("broken", "syntax", "inner_broken", "c1", "c2", "toprel")
    check(
        "rolled-back",
        all(n not in mf and n not in mw for n in gone),
        "fg=%r worker=%r" % (sorted(mf.keys()), sorted(mw.keys())),
    )
    check(
        "private-per-instance",
        mf["a"] is not mw["a"] and mf["counter"].TOUCHED is not mw["counter"].TOUCHED,
    )
    l0, l1 = z.stats()["loader"]
    check("loader-counters", l0[5] >= 5 and l1[5] >= 5 and l0[6] >= 3 and l1[6] >= 3, "fg=%r worker=%r" % (l0, l1))
    stop(WORKER)
    stop(FG)
    check("tree-released", z.roots() == (False, False))


def phase_pair():
    log("PHASE 3 same-package pair; the foreground is replaced %d times during collections" % REPLACEMENTS)
    wk = spawn(PAIR_WK)
    fg = launch_fg(PAIR_FG)
    check("pair-launch", fg and wk, "fg=%d worker=%d" % (fg, wk))
    pump(300)
    w = out(WORKER, "worker")
    f = out(FG)
    check("pair-distinct-helpers", f[1] != w[2], "fg=%r worker=%r" % (f[1], w[2]))
    gc.collect()
    heap_start = None
    fresh = 0
    worker_growing = True
    last = w[0]
    for i in range(REPLACEMENTS):
        generation = launch_fg(PAIR_FG)
        f = out(FG) if generation else None
        if f is not None and f[0] == (("fg", generation),):
            fresh += 1
        else:
            log("not fresh gen=%d out=%r" % (generation, f and f[0]))
        pump(120)
        gc.collect()
        n = out(WORKER, "worker")[0]
        if n <= last:
            worker_growing = False
        last = n
        if i == 1:
            heap_start = gc.mem_alloc()
    heap_end = gc.mem_alloc()
    check("replacement-fresh", fresh == REPLACEMENTS, "%d/%d" % (fresh, REPLACEMENTS))
    check("worker-same-instance", z.occupant(WORKER) == wk, "gen=%d" % z.occupant(WORKER))
    check("worker-kept-ticking", worker_growing and last > REPLACEMENTS * 5, "values=%d" % last)
    replaced = [n for n in notices if n[0] == STOPPED and n[1] == FG and n[3] == REPLACED]
    check("replaced-notices", len(replaced) >= REPLACEMENTS, "%d" % len(replaced))
    # Each old instance held an 8 KiB helper. Collected, the heap stays flat.
    grown = heap_end - heap_start
    check("old-instances-collected", grown < 48 * 1024, "grew %d bytes over %d replacements" % (grown, REPLACEMENTS - 2))
    return wk


def phase_operations():
    log("PHASE 4 timers, cancellation, late completions and teardown")
    st = z.stats()
    cancelled0 = st["ops_cancelled"][FG]
    stale0 = st["ops_stale"][FG]
    signals0 = st["ops"][6]
    fg = launch_fg(OPS)
    check("ops-launch", fg, "gen=%d" % fg)
    o = out(FG)
    check("ops-arguments", o[6] == 0 and o[7] == 2, "forged cancel=%d refused=%d" % (o[6], o[7]))
    pump(300, ticks=False)
    handles = list(z.modules(FG)["main"].H)
    check("listen-signal", z.signal(handles[3]), "")
    z.signal(handles[3])
    pump(100, ticks=False)
    post(FG, STOP_TICK, 0)
    pump(100, ticks=False)
    o = out(FG)
    ticks = o[1]
    pump(100, ticks=False)
    o = out(FG)
    check("one-shot-ran-once", o[0] == 1, "once=%d" % o[0])
    check("periodic-ticked", 20 <= ticks <= 70 and o[8] == 1 and o[1] == ticks, "ticks=%d after-cancel=%d" % (ticks, o[1]))
    check("cancel-queued-completion", o[2] == 1 and o[3] == 1 and o[4] == 0, "first=%d cancelled=%d second=%d" % (o[2], o[3], o[4]))
    check("listener", 1 <= o[5] <= 2, "heard=%d" % o[5])
    st = z.stats()
    check("queued-completion-dropped", st["ops_stale"][FG] - stale0 >= 1, "stale=%r" % (st["ops_stale"],))
    check("ops-live-before-stop", z.operations(FG) == 2, "%d" % z.operations(FG))
    # Replace it: the Stop cancels the listener and the long timer between
    # callbacks, and their completions can no longer reach anyone.
    fg2 = launch_fg(OPS)
    st = z.stats()
    check("stop-cancelled", st["ops_cancelled"][FG] - cancelled0 == 2, "cancelled=%r" % (st["ops_cancelled"],))
    check("late-signal-detached", not z.signal(handles[3]) and z.stats()["ops"][6] - signals0 == 1)
    try:
        z.post(FG, fg2, 0x8001, handles[2])
        forged = False
    except ValueError:
        forged = True
    check("adapter-kind-refused", forged)
    pump(200, ticks=False)
    o = out(FG)
    check("replacement-unaffected", o[5] == 0 and o[0] == 1 and o[4] == 0, "out=%r" % (o,))
    stop(FG)
    check("ops-released", z.operations(FG) == 0 and not z.roots()[FG] and z.modules(FG) is None)


def phase_broken_entry():
    log("PHASE 5 an entry module that raises at import")
    generation = z.launch_foreground(BROKEN)
    pump(300, ticks=False)
    n = find_stop(FG, generation) if generation else None
    check(
        "entry-start-failed",
        n is not None and n[3] == START_FAILED and n[4] >> 24 == EXC_VALUE,
        "notice=%r" % (n,),
    )
    check("entry-released", z.occupant(FG) == 0 and not z.roots()[FG] and z.modules(FG) is None)


def phase_worker_survived(wk):
    log("PHASE 6 the worker kept its state through every foreground change")
    post(WORKER, REPORT, 0)
    pump(100, ticks=False)
    w = out(WORKER, "worker")
    check("worker-state-intact", w[3] is not None and w[3][1] and w[3][2], "report=%r" % (w[3],))
    check("worker-generation", z.occupant(WORKER) == wk, "gen=%d" % z.occupant(WORKER))
    stop(WORKER)
    check("worker-released", z.roots() == (False, False) and z.operations(WORKER) == 0)


def report():
    st = z.stats()
    for key in sorted(st):
        log("STAT %s %r" % (key, st[key]))
    unexpected = [n for n in notices if n[0] == STOPPED and n[3] == RAISED]
    check("no-guest-raised", not unexpected, "%r" % unexpected)
    check("no-rejected-acks", st["acks_rejected"][0] == 0)
    check("no-lock-violations", st["lock_violations"] == (0, 0) and st["wrong_core"] == (0, 0))
    check("no-dropped-notices", st["notices_dropped"] == (0, 0))
    check(
        "collections-clean",
        st["gc_refused"] == (0, 0) and st["gc_timed_out"] == (0, 0) and st["gc_nested"] == (0, 0)
        and st["gc_irq_refused"] == (0, 0),
    )
    check("ops-table-never-full", st["ops"][7] == 0)
    passed = sum(1 for _, ok in results if ok)
    failed = [name for name, ok in results if not ok]
    if failed:
        log("RESULT FAIL %d/%d checks passed; failed: %s" % (passed, len(results), " ".join(failed)))
    else:
        log("RESULT PASS %d/%d checks passed" % (passed, len(results)))


def start_worker_loop():
    _thread.stack_size(WORKER_STACK)
    _thread.start_new_thread(z.worker_loop, ())
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.worker_ready() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    return z.worker_ready()


def main():
    global ROOT
    log("ZenibaOS P05 per-instance loader experiment, %s" % sys.implementation._machine)
    z.init()
    earlier = earlier_fixtures()
    if earlier:
        log("SETUP leaving earlier fixture directories alone: %s" % " ".join(earlier))
    try:
        fixture = Fixture.reserve()
    except OSError as e:
        log("SETUP refused: no fresh fixture directory (%r); nothing written" % (e,))
        check("fixture-reserved", False)
        report()
        return
    ROOT = fixture.root
    try:
        log("SETUP wrote %d package files under %s" % (fixture.write(PACKAGES), ROOT))
        z.register_package(PKG_A, ROOT + "/pkga", "main.py")
        z.register_package(PKG_B, ROOT + "/pkgb", "main.py")
        z.register_package(TREE_FG, ROOT + "/tree", "main.py")
        z.register_package(TREE_WK, ROOT + "/tree", "worker.py")
        z.register_package(PAIR_FG, ROOT + "/pair", "main.py")
        z.register_package(PAIR_WK, ROOT + "/pair", "worker.py")
        z.register_package(OPS, ROOT + "/ops", "main.py")
        z.register_package(BROKEN, ROOT + "/broken", "main.py")
        check("worker-loop-started", start_worker_loop())
        phase_identical_names()
        phase_imports()
        wk = phase_pair()
        phase_operations()
        phase_broken_entry()
        phase_worker_survived(wk)
    finally:
        stop(FG)
        stop(WORKER)
        collect_notices()
        left = fixture.remove()
        log("CLEANUP removed the fixture under %s%s" % (ROOT, "; left " + " ".join(left) if left else ""))
    check("fixture-removed", not left, " ".join(left))
    report()
