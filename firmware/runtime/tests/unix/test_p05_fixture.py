# SPDX-License-Identifier: Apache-2.0
#
# Host test of the P05 experiment's package fixture
# (experiment/tufty2350/zeniba_p05.py) on the same unix port as test_loader.py.
#
#   micropython test_p05_fixture.py <empty scratch directory> <dir holding zeniba_p05.py>
#
# The experiment must never delete or overwrite anything it did not create:
# not an old /p05, not a directory with a colliding name, and not a file
# someone else put inside its own directory. Prints "host_p05_fixture: ok"
# when every check passes.

import os
import sys

failures = []


def check(name, ok, detail=""):
    if not ok:
        failures.append(name)
        print("FAIL", name, detail)


BASE = sys.argv[1]
sys.path.insert(0, sys.argv[2])


class Stub:
    pass


# The experiment imports the badge-only modules at the top. Only the fixture
# is exercised here.
sys.modules["_zeniba"] = Stub()
sys.modules["_thread"] = Stub()
import zeniba_p05 as p  # noqa: E402


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def listing(path):
    out = []
    for name in sorted(os.listdir(path)):
        full = path + "/" + name
        if os.stat(full)[0] & 0x4000:
            out.append(name + "/")
            out.extend(name + "/" + n for n in listing(full))
        else:
            out.append(name)
    return out


def names(*values):
    it = iter(values)
    return lambda: next(it)


# What someone else left on the volume: an old /p05 with user files, and a
# directory whose name the first random draw will collide with.
os.mkdir(BASE + "/p05")
os.mkdir(BASE + "/p05/pkga")
write(BASE + "/p05/pkga/main.py", "user file\n")
write(BASE + "/p05/notes.txt", "keep me\n")
os.mkdir(BASE + "/p05-deadbeef")
write(BASE + "/p05-deadbeef/main.py", "colliding name\n")
before = listing(BASE)


def untouched(tag):
    now = [n for n in listing(BASE) if not n.startswith("p05-0000")]
    check(tag + ": foreign entries untouched", now == before, repr(now))
    check(tag + ": foreign contents", read(BASE + "/p05/notes.txt") == "keep me\n"
          and read(BASE + "/p05/pkga/main.py") == "user file\n"
          and read(BASE + "/p05-deadbeef/main.py") == "colliding name\n")


# 1. A collision is skipped, a fresh directory is created and filled.
fx = p.Fixture.reserve(BASE, names(0xDEADBEEF, 0x00000001))
check("fresh root", fx.root == BASE + "/p05-00000001", fx.root)
n = fx.write(p.PACKAGES)
expected = sum(len(c) for c in p.PACKAGES.values())
check("all files written", n == expected and len(fx.files) == expected, "%d/%d" % (n, expected))
check("package file", read(fx.root + "/tree/a.py") == p.PACKAGES["tree"]["a.py"])
untouched("after write")
check("earlier fixtures listed", p.earlier_fixtures(BASE) == ["p05", "p05-00000001", "p05-deadbeef"],
      repr(p.earlier_fixtures(BASE)))

# 2. Cleanup removes exactly what the run created.
left = fx.remove()
check("clean removal", left == [] and not exists(BASE + "/p05-00000001"), repr(left))
untouched("after cleanup")

# 3. A file someone else put inside the run's directory survives cleanup,
# with the directories leading to it.
fx = p.Fixture.reserve(BASE, names(0x00000002))
fx.write(p.PACKAGES)
write(fx.root + "/pair/user.txt", "not ours\n")
left = fx.remove()
check("foreign file kept", read(fx.root + "/pair/user.txt") == "not ours\n")
check("only its directories left", left == [fx.root + "/pair", fx.root], repr(left))
check("own files gone", listing(fx.root) == ["pair/", "pair/user.txt"], repr(listing(fx.root)))
untouched("foreign file inside")
os.remove(fx.root + "/pair/user.txt")
os.rmdir(fx.root + "/pair")
os.rmdir(fx.root)

# 4. A run that fails part way, then a retry: the failed run's cleanup
# removes what it wrote, and the retry gets a new directory.
fx = p.Fixture.reserve(BASE, names(0x00000003))
broken = {"pkga": {"main.py": "x = 1\n"}, "pkgb": {"main.py": 5}}
try:
    fx.write(broken)
    check("bad write raises", False)
except TypeError:
    pass
left = fx.remove()
check("failed run cleaned", left == [] and not exists(BASE + "/p05-00000003"), repr(left))
fx = p.Fixture.reserve(BASE, names(0x00000003))
check("retry reserved", fx.root == BASE + "/p05-00000003")
fx.write(p.PACKAGES)
check("retry cleaned", fx.remove() == [])
untouched("after retry")

# 5. Refusals change nothing: every name taken, or a filesystem error.
try:
    p.Fixture.reserve(BASE, names(*([0xDEADBEEF] * p.FIXTURE_ATTEMPTS)))
    check("all names taken refused", False)
except OSError as e:
    check("all names taken errno", p.errno_of(e) == p.EEXIST, repr(e))
try:
    p.Fixture.reserve(BASE + "/missing", names(0x00000004))
    check("missing parent refused", False)
except OSError as e:
    check("missing parent errno", p.errno_of(e) == p.ENOENT, repr(e))
untouched("after refusals")

# 6. An existing file at a fixture path is never overwritten.
fx = p.Fixture.reserve(BASE, names(0x00000005))
os.mkdir(fx.root + "/pkga")
write(fx.root + "/pkga/helper.py", "not ours\n")
try:
    fx.write({"pkga": {"helper.py": "ours\n"}})
    check("existing directory refused", False)
except OSError:
    pass
check("existing file kept", read(fx.root + "/pkga/helper.py") == "not ours\n")
left = fx.remove()
check("refused run leaves foreign entries", left == [fx.root] and exists(fx.root + "/pkga/helper.py"), repr(left))
os.remove(fx.root + "/pkga/helper.py")
os.rmdir(fx.root + "/pkga")
os.rmdir(fx.root)
untouched("final")

# 7. P08 reuses the fixture with its own prefix and its own packages
# (experiment/lifecycle/zeniba_p08_apps.py, in the same directory when the
# check provides it). Earlier P05 and P08 directories stay as they were.
os.mkdir(BASE + "/p08-deadbeef")
write(BASE + "/p08-deadbeef/keep.txt", "earlier P08 run\n")
before = listing(BASE)
try:
    import zeniba_p08_apps as apps
except ImportError:
    apps = None
packages = apps.PACKAGES if apps is not None else p.PACKAGES
check("p08 earlier listed", p.earlier_fixtures(BASE, prefix="/p08-") == ["p08-deadbeef"],
      repr(p.earlier_fixtures(BASE, prefix="/p08-")))
fx = p.Fixture.reserve(BASE, names(0xDEADBEEF, 0x00000007), prefix="/p08-")
check("p08 fresh root", fx.root == BASE + "/p08-00000007", fx.root)
n = fx.write(packages)
check("p08 files written", n == sum(len(c) for c in packages.values()), "%d" % n)
if apps is not None:
    for ref, pkg in apps.REGISTRY:
        check("p08 entry %d" % ref, exists("%s/%s/main.py" % (fx.root, pkg)))
left = fx.remove()
check("p08 removed", left == [] and not exists(fx.root), repr(left))
check("p08 foreign entries untouched", listing(BASE) == before and read(BASE + "/p08-deadbeef/keep.txt") == "earlier P08 run\n")
print("host_p05_fixture: p08 packages %s" % ("checked" if apps is not None else "not provided"))

if failures:
    print("host_p05_fixture: %d failures" % len(failures))
    sys.exit(1)
print("host_p05_fixture: ok")
