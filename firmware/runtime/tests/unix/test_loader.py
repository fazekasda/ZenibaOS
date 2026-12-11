# SPDX-License-Identifier: Apache-2.0
#
# Host test of firmware/runtime/zeniba_loader.c on the unix port built from
# the pinned MicroPython source (see flake.nix, check runtime-host-loader).
#
#   micropython test_loader.py <empty scratch directory> [<mpy file>]
#
# _zltest.bind(slot) stands in for "a callback of this instance is running
# on this thread". Prints "host_loader: ok" when every check passes.

import gc
import os
import sys

import _zltest as zl

FG = 0
WORKER = 1
failures = []


def check(name, ok, detail=""):
    if not ok:
        failures.append(name)
        print("FAIL", name, detail)


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    except Exception as e:  # noqa: BLE001
        print("unexpected", type(e).__name__, e)
        return False
    return False


BASE = sys.argv[1]
MPY = sys.argv[2] if len(sys.argv) > 2 else None


def mkdirs(path):
    part = ""
    for c in path.split("/")[1:]:
        part += "/" + c
        try:
            os.mkdir(part)
        except OSError:
            pass


def write(rel, text, mode="w"):
    path = BASE + "/" + rel
    mkdirs(path.rsplit("/", 1)[0])
    with open(path, mode) as f:
        f.write(text)


# ---- fixtures ----

# One package, used by both slots: a helper with mutable state.
write("pair/helper.py", """
import _zltest
LOCKED_AT_IMPORT = _zltest.files_locked()
VALUES = []
BIG = bytearray(16 * 1024)
def add(v):
    VALUES.append(v)
""")
write("pair/main.py", """
import helper
def start(tag):
    helper.add(tag)
""")
write("pair/worker.py", """
import helper
def start(tag):
    helper.add(tag)
""")

# Two packages with identically named helpers and assets.
for name, value in (("pkga", "A"), ("pkgb", "B")):
    write(name + "/helper.py", "NAME = %r\n" % value)
    write(name + "/main.py", "import helper\n")
    write(name + "/asset.txt", "asset of " + value)
    write(name + "/assets/icon.bin", value * 3)

# Circular, nested and relative imports, failures and rollback.
write("tree/main.py", """
import a
import lib.util
from lib import util as util2
from lib.sub import deep
""")
write("tree/a.py", """
import b
X = 1
def f():
    return b.Y
""")
write("tree/b.py", """
import a
SEEN_X_DURING_IMPORT = hasattr(a, "X")
Y = 2
def g():
    return a.X
""")
write("tree/lib/__init__.py", """
from . import util
""")
write("tree/lib/util.py", """
from .sub import deep
from . import sib
VALUE = deep.D + 1
""")
write("tree/lib/sib.py", "S = 's'\n")
write("tree/lib/sub/__init__.py", "")
write("tree/lib/sub/deep.py", "D = 41\n")
write("tree/counter.py", "TOUCHED = [0]\n")
write("tree/broken.py", """
import counter
counter.TOUCHED[0] += 1
raise ValueError("broken at import")
""")
write("tree/syntax.py", "def (:\n")
write("tree/outer.py", """
try:
    import inner_broken
    INNER = True
except ImportError:
    INNER = False
OK = 1
""")
write("tree/inner_broken.py", "import does_not_exist\n")
write("tree/c1.py", "import c2\n")
write("tree/c2.py", "import c1\nraise RuntimeError('c2 fails')\n")
write("tree/toprel.py", "from . import a\n")
# Packages whose __init__ imports submodules and then raises on the first
# attempt only. `flag` records the attempts.
write("tree/flag.py", "FAILED = {}\n")
write("tree/pfail/__init__.py", """
from .child import VALUE
import flag
if not flag.FAILED.get("pfail"):
    flag.FAILED["pfail"] = True
    raise OSError("pfail first attempt")
""")
write("tree/pfail/child.py", "VALUE = 7\n")
# Nested and circular: qfail.sub.leaf imports its partly initialised
# ancestor, and qfail binds `own` itself, which must survive the retry.
write("tree/qfail/__init__.py", """
from .sub import leaf
from . import own
own = "bound by __init__"
import flag
if not flag.FAILED.get("qfail"):
    flag.FAILED["qfail"] = True
    raise OSError("qfail first attempt")
""")
write("tree/qfail/own.py", "O = 1\n")
write("tree/qfail/sub/__init__.py", "from . import leaf\n")
write("tree/qfail/sub/leaf.py", "import qfail\nPARENTS = [qfail]\n")
# Failed circular imports and retry. In each, a module that a failing
# module imported during the cycle stays cached and keeps its binding to the
# detached first attempt, as in CPython and MicroPython's own importer.
# `ca` raises once after `cb` bound it.
write("tree/ca.py", """
import cb
X = 1
import flag
if not flag.FAILED.get("ca"):
    flag.FAILED["ca"] = True
    raise OSError("ca first attempt")
""")
write("tree/cb.py", "import ca\ndef peer():\n    return ca\n")
# `rp` raises once after `rp.m` bound it and its function `late`, which
# imports relative to the package only when called.
write("tree/rp/__init__.py", """
def late():
    from . import n
    return n
from . import m
import flag
if not flag.FAILED.get("rp"):
    flag.FAILED["rp"] = True
    raise OSError("rp first attempt")
""")
write("tree/rp/m.py", "import rp\nPKG = rp\nLATE = rp.late\n")
write("tree/rp/n.py", "N = 5\n")
# `sp` raises once. `sp.k` holds the detached package and imports relative to
# itself only when called.
write("tree/sp/__init__.py", """
from . import m
import flag
if not flag.FAILED.get("sp"):
    flag.FAILED["sp"] = True
    raise OSError("sp first attempt")
""")
write("tree/sp/m.py", "from . import k\n")
write("tree/sp/k.py", "import sp\nPKG = sp\ndef late():\n    from . import n\n    return n\n")
write("tree/sp/n.py", "N = 6\n")
# A submodule that imports itself through its parent with `from` and then
# raises. The circular import returns the partly initialised module, which
# is never bound to the parent. `pc.child` always raises, `pd.child` once.
write("tree/pc/__init__.py", "")
write("tree/pc/child.py", """
from pc import child
import counter
counter.TOUCHED.append(child)
raise OSError("pc.child")
""")
write("tree/pd/__init__.py", "")
write("tree/pd/child.py", """
from pd import child as ME
import flag
if not flag.FAILED.get("pd"):
    flag.FAILED["pd"] = True
    raise OSError("pd.child first attempt")
""")
# Fails on every import and holds 8 KiB, and a circular pair whose failing
# half holds 8 KiB and stays reachable from the cached half.
write("tree/gbig.py", "BIG = bytearray(8192)\nraise OSError('gbig')\n")
write("tree/gca.py", "import gcb\nBIG = bytearray(8192)\nraise OSError('gca')\n")
write("tree/gcb.py", "import gca\nPEER = gca\ndef late():\n    from . import gbig\n")
write("tree/json.py", "SHADOW = True\n")
write("tree/gc.py", "SHADOW = True\n")
write("tree/entry_fails.py", "import counter\nraise KeyError('entry')\n")
write("tree/big.txt", "x" * (64 * 1024 + 1))
write("tree/exact.txt", "y" * (64 * 1024))
if MPY:
    with open(MPY, "rb") as src:
        write("tree/compiled.mpy", src.read(), "wb")

# Apps for test_events(): one without on_event (HF8), and one whose callback
# records, returns and raises.
write("quiet/main.py", "def start(ctx):\n    pass\n")
write("dynamic/main.py", "def __getattr__(name):\n    raise AttributeError(name)\n")
write("loud/main.py", "SEEN = []\ndef on_event(ctx, kind, arg):\n    SEEN.append((ctx, kind, arg))\n"
      "    if kind == 1:\n        raise AttributeError('guest')\n    return kind\n")

# A module that only the default importer can see, through sys.path.
write("syspath/outside.py", "WHERE = 'sys.path'\n")
sys.path.append(BASE + "/syspath")

# ---- tests ----


def test_same_package_pair():
    zl.reset()
    zl.new(FG, BASE + "/pair")
    zl.new(WORKER, BASE + "/pair")
    fg = zl.entry(FG, "main.py")
    wk = zl.entry(WORKER, "worker.py")
    check("pair distinct helpers", fg.helper is not wk.helper)
    fg.start("fg-1")
    wk.start("wk-1")
    wk.start("wk-2")
    check("pair fg values", fg.helper.VALUES == ["fg-1"], fg.helper.VALUES)
    check("pair worker values", wk.helper.VALUES == ["wk-1", "wk-2"], wk.helper.VALUES)
    check("files lock released during module code", fg.helper.LOCKED_AT_IMPORT is False)
    check("no sys.modules entry", "helper" not in sys.modules and "main" not in sys.modules)
    check("cache contents", sorted(zl.modules(FG).keys()) == ["helper", "main"])
    worker_helper = wk.helper
    # Replace the foreground 60 times with collections in between. Every new
    # instance starts with an empty helper; the worker keeps its list; the
    # old instances' modules (16 KiB each) are collected.
    gc.collect()
    free_before = gc.mem_free()
    fresh = True
    for i in range(60):
        zl.teardown(FG)
        zl.new(FG, BASE + "/pair")
        m = zl.entry(FG, "main.py")
        fresh = fresh and m.helper.VALUES == [] and m.helper is not worker_helper
        m.start("fg-%d" % i)
        wk.start("w%d" % i)
        if i % 4 == 0:
            gc.collect()
    m = None
    gc.collect()
    check("replacement starts fresh", fresh)
    check("worker retains state", len(worker_helper.VALUES) == 62 and worker_helper.VALUES[:2] == ["wk-1", "wk-2"])
    check("worker module unchanged", zl.modules(WORKER)["helper"] is worker_helper)
    grown = free_before - gc.mem_free()
    check("old instances collected", grown < 40 * 1024, "heap grew by %d" % grown)
    s = zl.stats(FG)
    check("contexts counted", s["contexts"] == 61 and s["teardowns"] == 60, s)
    zl.teardown(FG)
    zl.teardown(WORKER)
    check("teardown clears", zl.modules(FG) is None and zl.root(WORKER) is None)


def test_identical_names():
    zl.reset()
    zl.new(FG, BASE + "/pkga")
    zl.new(WORKER, BASE + "/pkgb")
    a = zl.entry(FG, "main.py")
    b = zl.entry(WORKER, "main.py")
    check("helper A", a.helper.NAME == "A")
    check("helper B", b.helper.NAME == "B")
    zl.bind(FG)
    check("asset A", zl.read("asset.txt") == b"asset of A")
    check("nested asset A", zl.read("assets/icon.bin") == b"AAA")
    check("path A", zl.path("assets/icon.bin") == BASE + "/pkga/assets/icon.bin")
    zl.bind(WORKER)
    check("asset B", zl.read("asset.txt") == b"asset of B")
    # Escapes and malformed names are refused before touching the disk.
    bad = ("../pkga/asset.txt", "/etc/passwd", "assets/../asset.txt", "./asset.txt",
           "assets//icon.bin", "", "assets/", "a\\b", "x" * 97)
    refused = all(raises(ValueError, zl.read, n) for n in bad)
    check("escapes refused", refused)
    check("escapes counted", zl.stats(WORKER)["paths_rejected"] == len(bad), zl.stats(WORKER))
    check("missing asset", raises(OSError, zl.read, "nope.txt"))
    zl.bind(None)
    check("unbound read refused", raises(RuntimeError, zl.read, "asset.txt"))


def test_imports():
    zl.reset()
    zl.new(FG, BASE + "/tree")
    m = zl.entry(FG, "main.py")
    mods = zl.modules(FG)
    check("circular a->b", m.a.f() == 2)
    check("circular b->a", mods["b"].g() == 1)
    check("partial module seen during cycle", mods["b"].SEEN_X_DURING_IMPORT is False)
    check("nested package", m.lib.util.VALUE == 42)
    check("from-import submodule", m.util2 is m.lib.util and m.deep is mods["lib.sub.deep"])
    check("relative sibling", mods["lib.sib"].S == "s")
    check("package __path__", mods["lib"].__path__ == BASE + "/tree/lib")
    check("module __file__", mods["a"].__file__ == BASE + "/tree/a.py")
    zl.bind(FG)
    try:
        # Rollback: a module that raises during import leaves no cache entry
        # and runs again on the next attempt.
        check("broken raises", raises(ValueError, __import__, "broken"))
        check("broken rolled back", "broken" not in mods)
        check("broken retried", raises(ValueError, __import__, "broken"))
        check("broken ran twice", mods["counter"].TOUCHED[0] == 2)
        check("syntax error rolled back", raises(SyntaxError, __import__, "syntax") and "syntax" not in mods)
        outer = __import__("outer")
        check("caught nested failure", outer.OK == 1 and outer.INNER is False)
        check("inner rolled back", "inner_broken" not in mods and "outer" in mods)
        check("circular failure", raises(RuntimeError, __import__, "c1"))
        check("circular failure rolled back", "c1" not in mods and "c2" not in mods)
        check("relative beyond top", raises(ImportError, __import__, "toprel"))
        check("toprel rolled back", "toprel" not in mods)
        # A package that fails after importing a submodule: the parent is
        # rolled back, the submodule stays, and the retried parent gets the
        # same submodule object bound to it.
        check("pfail raises", raises(OSError, __import__, "pfail"))
        check("pfail rolled back", "pfail" not in mods and "pfail.child" in mods)
        child = mods["pfail.child"]
        p = __import__("pfail.child")
        check("pfail retried", p is mods["pfail"] and p.VALUE == 7)
        check("pfail child reattached", getattr(p, "child", None) is child, repr(getattr(p, "child", None)))
        from pfail import child as child2
        check("pfail from-import", child2 is child)
        # Nested and circular, with a name the package binds itself.
        check("qfail raises", raises(OSError, __import__, "qfail"))
        check("qfail rolled back", "qfail" not in mods and "qfail.sub.leaf" in mods and "qfail.own" in mods)
        sub, leaf = mods["qfail.sub"], mods["qfail.sub.leaf"]
        old_q = leaf.PARENTS[0]
        q = __import__("qfail.sub.leaf")
        check("qfail retried", q is mods["qfail"] and q is not old_q)
        check("qfail sub reattached", getattr(q, "sub", None) is sub and q.sub.leaf is leaf)
        check("qfail own name kept", q.own == "bound by __init__")
        check("qfail leaf identity", q.leaf is leaf)
        # Failed circular imports and retry. `cb` keeps the detached `ca`.
        check("ca raises", raises(OSError, __import__, "ca"))
        check("ca rolled back", "ca" not in mods and "cb" in mods)
        cb = mods["cb"]
        old_ca = cb.peer()
        ca = __import__("ca")
        check("ca retried", ca is mods["ca"] and ca is not old_ca and ca.cb is cb)
        check("cb keeps detached ca", cb.peer() is old_ca and old_ca.X == 1)
        # Code of the detached package still imports relative to it. Before
        # the retry that reruns the package, as an absolute import would.
        check("rp raises", raises(OSError, __import__, "rp"))
        check("rp rolled back", "rp" not in mods and "rp.m" in mods)
        rm = mods["rp.m"]
        old_rp = rm.PKG
        rn = rm.LATE()
        check("detached package relative import", rn.N == 5 and rn is mods["rp.n"])
        check("detached package import reran package", "rp" in mods and mods["rp"] is not old_rp)
        check("rp retried", __import__("rp") is mods["rp"] and mods["rp"].m is rm)
        check("detached package import after retry", rm.LATE() is rn)
        # A cached submodule of the detached package imports relative to
        # itself after the retry.
        check("sp raises", raises(OSError, __import__, "sp"))
        check("sp rolled back", "sp" not in mods and "sp.m" in mods and "sp.k" in mods)
        sk = mods["sp.k"]
        sp = __import__("sp")
        check("sp retried", sp is mods["sp"] and sp is not sk.PKG and sp.m is mods["sp.m"] and sp.m.k is sk)
        check("submodule relative import after retry", sk.late().N == 6 and sk.late() is mods["sp.n"])
        # `from pc import child` inside pc.child gets the partly initialised
        # module but does not bind it to `pc`, and the failure leaves `pc`
        # without it, so the next import runs pc.child again.
        pc = __import__("pc")
        check("pc.child raises", raises(OSError, __import__, "pc.child"))
        check("pc.child rolled back", "pc.child" not in mods and mods["pc"] is pc)
        seen = mods["counter"].TOUCHED[-1]
        check("pc.child saw itself during the cycle", type(seen).__name__ == "module"
              and seen.__name__ == "pc.child")
        check("failed pc.child not bound to pc", not hasattr(pc, "child"))
        runs = len(mods["counter"].TOUCHED)

        def from_pc():
            from pc import child  # noqa: F401

        check("from pc import child reruns", raises(OSError, from_pc))
        check("pc.child ran again", len(mods["counter"].TOUCHED) == runs + 1
              and mods["counter"].TOUCHED[-1] is not seen)
        check("pc still without child", not hasattr(pc, "child") and "pc.child" not in mods)
        # pd.child succeeds on the retry, which binds the new module.
        pd = __import__("pd")
        check("pd.child raises", raises(OSError, __import__, "pd.child"))
        check("failed pd.child not bound to pd", not hasattr(pd, "child") and "pd.child" not in mods)
        from pd import child as pdc
        check("pd.child retried", pdc is mods.get("pd.child") and pd.child is pdc and pdc.ME is pdc)
        # Repeated failed imports leave nothing behind.
        gc.collect()
        free_before = gc.mem_free()
        failed = 0
        for _ in range(40):
            failed += raises(OSError, __import__, "gbig")
        gc.collect()
        grown = free_before - gc.mem_free()
        check("repeated failures raise", failed == 40 and "gbig" not in mods)
        check("repeated failures collected", grown < 16 * 1024, "heap grew by %d" % grown)
        # Built-ins: non-extensible first, then the package, then extensible.
        import gc as g  # noqa: F811
        check("non-extensible built-in wins", not hasattr(g, "SHADOW"))
        import json as j
        check("package shadows extensible built-in", getattr(j, "SHADOW", False) is True)
        import _zltest as t
        check("firmware module", t is zl)
        # Only the package and firmware are visible to an instance.
        check("sys.path refused", raises(ImportError, __import__, "outside"))
        check("missing module", raises(ImportError, __import__, "nowhere"))
        check("bad name", raises(ImportError, __import__, "a-b"))
        check("lock never left held", zl.lock_errors() == 0 and not zl.files_locked())
        if MPY:
            c = __import__("compiled")
            check("mpy module", c.VALUE == 1234 and c.f(2) == 4)
        check("read limit", raises(ValueError, zl.read, "big.txt"))
        check("read at limit", len(zl.read("exact.txt")) == 64 * 1024)
    finally:
        zl.bind(None)
    s = zl.stats(FG)
    check("rollbacks counted", s["rollbacks"] >= 7, s)
    # Unbound code uses the default importer and sys.modules.
    import outside
    check("default importer when unbound", outside.WHERE == "sys.path" and "outside" in sys.modules)
    check("instance modules stay private", "a" not in sys.modules and "lib" not in sys.modules)
    # Entry points.
    check("entry escape", raises(ValueError, zl.entry, FG, "../pair/main.py"))
    check("entry not .py", raises(ValueError, zl.entry, FG, "asset.txt"))
    check("entry missing", raises(ImportError, zl.entry, FG, "nope.py"))
    check("entry fails", raises(KeyError, zl.entry, FG, "entry_fails.py"))
    check("entry rolled back", "entry_fails" not in zl.modules(FG))
    check("entry cached", zl.entry(FG, "main.py") is m)
    check("bad root", raises(ValueError, zl.new, WORKER, "relative/root"))
    check("bad root dots", raises(ValueError, zl.new, WORKER, BASE + "/../x"))
    check("bad root slash", raises(ValueError, zl.new, WORKER, BASE + "/tree/"))
    check("no context", raises(RuntimeError, zl.entry, WORKER, "main.py"))
    # Code of another instance never imports relative to its own package in
    # the calling instance: not for another package, an instance whose root
    # is a string prefix of the package's, or another instance of the same
    # package. Both cached and detached package code are refused.
    late = zl.modules(FG)["rp"].late
    detached_late = zl.modules(FG)["rp.m"].PKG.late
    for root in (BASE + "/pkgb", BASE + "/tre", BASE + "/tree"):
        zl.new(WORKER, root)
        zl.bind(WORKER)
        try:
            name = root[len(BASE):]
            check("foreign relative import refused " + name, raises(ImportError, late))
            check("foreign detached relative import refused " + name, raises(ImportError, detached_late))
        finally:
            zl.bind(None)
        check("foreign relative import loaded nothing " + name, len(zl.modules(WORKER)) == 0,
              list(zl.modules(WORKER).keys()))
        zl.teardown(WORKER)


def test_owner():
    # A context created later in the same slot, with the same root, is a new
    # instance: relative imports of the old one's code are refused and load
    # nothing into the new cache, also after collections.
    zl.reset()
    zl.new(FG, BASE + "/tree")
    zl.bind(FG)
    try:
        check("rp raises once", raises(OSError, __import__, "rp"))
        old = zl.modules(FG)
        late = old["rp.m"].LATE  # detached package code
        cached_late = __import__("rp").late
        check("own detached relative import", late() is old["rp.n"])
    finally:
        zl.bind(None)
    zl.teardown(FG)
    old = None
    gc.collect()
    zl.new(FG, BASE + "/tree")
    gc.collect()
    zl.bind(FG)
    try:
        check("reused slot refuses detached code", raises(ImportError, late))
        check("reused slot refuses cached code", raises(ImportError, cached_late))
        check("reused slot loaded nothing", len(zl.modules(FG)) == 0, list(zl.modules(FG).keys()))
        # The new instance has its own `flag`, so its `rp` fails once too.
        check("reused slot runs its own rp", raises(OSError, __import__, "rp"))
        own = __import__("rp.n")
        check("reused slot imports its own", own is zl.modules(FG)["rp"] and own.n.N == 5)
    finally:
        zl.bind(None)
    zl.teardown(FG)
    # Contexts that each leave a detached module reachable from a cached one
    # are collected with their owner tokens once they are torn down.
    late = cached_late = own = None
    gc.collect()
    free_before = gc.mem_free()
    refused = 0
    for _ in range(30):
        zl.new(FG, BASE + "/tree")
        zl.bind(FG)
        try:
            raises(OSError, __import__, "gca")
            gcb = zl.modules(FG)["gcb"]
            refused += "gca" not in zl.modules(FG) and len(gcb.PEER.BIG) == 8192
        finally:
            zl.bind(None)
        zl.teardown(FG)
        gcb = None
        gc.collect()
    grown = free_before - gc.mem_free()
    check("detached modules of torn down contexts", refused == 30)
    check("torn down contexts collected", grown < 24 * 1024, "heap grew by %d" % grown)


def test_events():
    # on_event is optional: the shell posts events no app asked for, and one
    # that handles none keeps running (HF8).
    zl.reset()
    zl.new(FG, BASE + "/quiet")
    zl.new(WORKER, BASE + "/loud")
    quiet, loud = zl.entry(FG, "main.py"), zl.entry(WORKER, "main.py")
    check("event without on_event dropped", zl.event(quiet, (FG, 1), 0x4201, 7) is None)
    check("no on_event was added", not hasattr(quiet, "on_event"))
    # With a callback it arrives unchanged, and its result comes back.
    big = 0xFFFFFFFF
    check("event result", zl.event(loud, (WORKER, 2), 0x4202, big) == 0x4202)
    check("event arguments", loud.SEEN == [((WORKER, 2), 0x4202, big)], loud.SEEN)
    # An AttributeError of the guest's own code is not taken for a missing
    # callback.
    check("guest AttributeError raised", raises(AttributeError, zl.event, loud, (WORKER, 2), 1, 0))

    # Apps registered as factories are class instances.
    class Quiet:
        def start(self, ctx):
            pass

    class Loud(Quiet):
        def on_event(self, ctx, kind, arg):
            return (self, ctx, kind, arg)

    class Dynamic(Quiet):
        def __getattr__(self, name):
            raise AttributeError(name)

    class Broken(Quiet):
        def __getattr__(self, name):
            raise ValueError(name)

    app = Loud()
    check("instance without on_event", zl.event(Quiet(), (FG, 1), 2, 3) is None)
    check("instance event", zl.event(app, (FG, 1), 2, 3) == (app, (FG, 1), 2, 3))
    # A __getattr__ that does not know the name means no callback. Any other
    # error from it is the guest's.
    zl.teardown(FG)
    zl.new(FG, BASE + "/dynamic")
    check("module __getattr__", zl.event(zl.entry(FG, "main.py"), (FG, 1), 2, 3) is None)
    check("class __getattr__", zl.event(Dynamic(), (FG, 1), 2, 3) is None)
    check("broken __getattr__ raised", raises(ValueError, zl.event, Broken(), (FG, 1), 2, 3))
    zl.teardown(FG)
    zl.teardown(WORKER)


test_same_package_pair()
test_identical_names()
test_imports()
test_owner()
test_events()
zl.reset()
if failures:
    print("host_loader: %d failures" % len(failures))
    sys.exit(1)
print("host_loader: ok")
