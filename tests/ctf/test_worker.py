# SPDX-License-Identifier: Apache-2.0
#
# The CTF's worker (apps/ctf/worker.py, docs/ctf-worker.md) under the shell of
# the CTF image, with the real rules, rounds, settings and store on the
# fake flash. experiment/launcher/test/run.py starts it:
#
#   micropython -X heapsize=96M test_worker.py <src> <fakes> <volumes test dir>
#
# A stand-in for Controls and one for Citizen send the requests. Only one of
# them is in the foreground at a time, as on the badge, so the two players
# share one client and have requests under way together.
#
# Both volumes are mounted through layers which note every call that the worker
# makes on them after its start() has returned: an import, a stat or an open,
# found or not. Every case ends with the check that there was none.
# The clock is virtual. After the three arguments, names of cases run only
# those. Prints "test_worker: ok".
import os
import sys

SRC = sys.argv[1]
APP = SRC + "/apps/ctf/"


def _read(path):
    with open(path, "rb") as f:
        return f.read()


# Read and imported now, while the host root is still mounted.
FILES = dict([("apps/ctf/" + n, _read(APP + n)) for n in ("app.json", "game.py", "live.py", "ranges.py", "relay.py", "rounds.py",
                                               "settings.py", "web.py", "worker.py", "zones.py")])
VOLUME = dict([("apps/ctf/www/" + n, _read(APP + "www/" + n)) for n in os.listdir(APP + "www")])  # for test_web.py
sys.path.insert(0, APP[:-1])
import rounds  # noqa: E402
import settings as schema  # noqa: E402

sys.path.pop(0)
for name in ("rounds", "settings"):
    del sys.modules[name]

import shellkit as k  # noqa: E402
from shellkit import A, B, FG, HOME, WK, check, h, press, rp2, run, select, volume, z, zdc  # noqa: E402

import vfs  # noqa: E402
import zeniba_ipc as ipc  # noqa: E402

k.EXTRA = k.EXTRA + ("zeniba_procman", "zeniba_ctfstore")
EIO, ENODEV, EINVAL, ENOSPC, ESTALE = 5, 19, 22, 28, 116
FULL = -5
IDS = schema.CHALLENGES
PHONE = rounds.PHONE
JSON = "apps/ctf/settings.json"
STOPPED = {"sessions": True, "listeners": True, "radio": True}

# ---- the client ----

# Sends what the fixture puts in TODO: [service, value, timeout, answer].
CLIENT = b"""import _zeniba as z
import zeniba_ipc as ipc
TODO = []
WAITS = {}


def reply(ctx, rid, status, value):
    WAITS.pop(rid)[3] = (status, value)


def pump(ctx, handle):
    while TODO:
        q = TODO.pop(0)
        rid = ipc.request(q[0], q[1], reply, q[2])
        if rid < 0:
            q[3] = (rid, None)
        else:
            WAITS[rid] = q


def start(ctx):
    z.after(5, pump, 5)


def on_event(ctx, kind, arg):
    pass
"""


def document(**changes):
    d = {"version": 1, "season": "hamburg-1", "mode": "offline", "site": "https://ctf.example.org/play/",
         "ssid": "ParcelDesk-7", "channel": 1, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
         "challenges": [{"id": "lease", "points": 10}, {"id": "cache", "points": 15}, {"id": "route", "points": 20},
                        {"id": "relay", "points": 30}]}
    d.update(changes)
    return schema.dump(schema.Settings(d))


APPS = dict(k.BASE)
APPS.update(FILES)
APPS.update(VOLUME)
APPS.update({"apps/ctf/main.py": CLIENT, "apps/citizen/main.py": CLIENT, "apps/citizen/app.json": b'{"name": "Citizen"}',
             JSON: document()})

# ---- the volumes ----

looks = []
loaded = [0]  # the generation of the worker whose start() has returned


class Fat:
    """The public volume, and who uses it."""

    def __init__(self, bdev):
        self._fs = vfs.VfsFat(bdev)

    @staticmethod
    def mkfs(bdev):
        vfs.VfsFat.mkfs(bdev)


class Lfs:
    """The same for the private volume."""

    def __init__(self, bdev, **options):
        self._fs = vfs.VfsLfs2(bdev, **options)

    @staticmethod
    def mkfs(bdev, **options):
        vfs.VfsLfs2.mkfs(bdev, **options)


def _through(name):
    def call(self, *args):
        cur = z.current()
        if cur is not None and cur[0] == WK and cur[1] == loaded[0]:
            looks.append((name,) + args[:1])
        return getattr(self._fs, name)(*args)

    return call


for name in ("mount", "umount", "open", "stat", "ilistdir", "statvfs", "mkdir", "rmdir", "remove", "rename", "chdir",
             "getcwd"):
    setattr(Fat, name, _through(name))
    setattr(Lfs, name, _through(name))


class Vfs:
    VfsFat = Fat
    VfsLfs2 = Lfs
    mount = staticmethod(vfs.mount)
    umount = staticmethod(vfs.umount)


class Os:
    """The store's os. Its tickets are the same in every run, so the logs are."""

    n = 0

    def __getattr__(self, name):
        return getattr(os, name)

    def urandom(self, n):
        Os.n += 1
        return rounds.mix(1000 + Os.n).to_bytes(4, "big")


_fresh = k._fresh


def fresh(b):
    b.zv.vfs = b.zs.vfs = Vfs
    _fresh(b)
    sys.modules["zeniba_ctfstore"].os = Os()


k._fresh = fresh


class Rand:
    """The worker's random numbers, the same in every run."""

    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return rounds.mix(self.n)


rand = Rand()
_launch = z._launch
runs = [0]  # starts of a worker
draws = []  # the worker's own rand()
printed = []  # by the package, which would be on the console
games = []  # the run of each Game made


def launch(slot, gen, app):
    if slot == WK:
        loaded[0] = 0
        runs[0] += 1
    r = _launch(slot, gen, app)
    mods = z.modules(slot)
    if slot == WK and "worker" in mods and hasattr(mods["worker"], "W"):
        w = mods["worker"]
        w._ticks = z._ticks_ms
        draws[:] = [w.rand]
        w.rand = rand
        for m in (w, w.game, w.rounds, w.schema):
            m.print = lambda *args, **kw: printed.append(" ".join([str(a) for a in args]))
        real = w.game.Game

        def make(*args):
            g = real(*args)
            games.append(runs[0])
            return g

        w.game.Game = make
        loaded[0] = gen
    return r


z._launch = launch

# ---- helpers ----


def worker():
    m = z.modules(WK)
    return None if m is None else m.get("worker")


def store():
    return z.modules(WK)["zeniba_ctfstore"]


def cs():
    return sys.modules["zeniba_ctfstore"]


def boot(fg="ctf", wk="ctf", ms=100, **files):
    h.make_private()
    f = dict(APPS)
    for name, data in files.items():
        f[JSON if name == "json" else name] = data
    volume(dict([(n, d) for n, d in f.items() if d is not None]), (fg, wk))
    sh = k.shell()
    run(sh, ms)
    return sh


def client():
    return z.modules(FG)["main"]


def send(value, timeout=2000, service="ctf"):
    q = [service, value, timeout, None]
    client().TODO.append(q)
    return q


def wait(sh, *qs):
    for _ in range(14000):
        if all([q[3] is not None for q in qs]):
            break
        sh.loop(1)
    return qs[0][3]


def ask(sh, *value):
    """The reply, or the IPC status."""
    status, out = wait(sh, send(list(value))) or ("no answer", None)
    return out if status == ipc.OK else status


def ticket():
    return z.modules(FG)["zeniba_ctfcontrols"].ticket()


def admin(sh, *value):
    return ask(sh, "admin", ticket(), *value)


def hello(sh):
    return ask(sh, "hello")


def state(sh):
    r = hello(sh)
    return (r["state"], r["why"]) if type(r) is dict else r


def right(id, seed, kind):
    seed = int(seed, 16)
    answer = rounds.solve(id, rounds.make(id, seed))
    return rounds.code(id, seed, answer) if kind == "code" else answer


def answer(sh, sid, id, kind="code"):
    """A request with the right answer, to send."""
    return [kind, sid, id, right(id, ask(sh, "round", sid, id)["seed"], kind)]


def solve(sh, sid, id, kind="code"):
    return ask(sh, *answer(sh, sid, id, kind))


def scores(sh):
    """The row of ready about the season."""
    return [r[1:] for r in admin(sh, "ready").get("rows", ()) if r[0] == "Scores"][0]


def begin(sh):
    """Starts the game and returns the sessions of Ada and Bob."""
    rev = hello(sh)["rev"]
    check(admin(sh, "start") == {"state": "on"}, "the game starts")
    check(hello(sh)["rev"] > rev, "a start changes rev")
    check(scores(sh) == [True, hello(sh)["season"]] and hello(sh)["why"] == "", "ready says that the scores are fine (%r)" % (scores(sh),))
    return [ask(sh, "join", n)["sid"] for n in ("Ada", "Bob")]


def open_app(sh, label, key=A):
    if sh.mode == "app":
        press(sh, HOME)
    check(select(sh, label), "%s listed" % label)
    press(sh, key)
    run(sh, 50)


def saved(sh, season="hamburg-1"):
    """What the flash says, without the worker."""
    try:
        return dict([(n, ids) for n, ids in cs().season(season)["players"]])
    except OSError as e:
        return e.errno


def done():
    """The end of every case."""
    check(looks == [], "the worker did not look at a volume (%r)" % (looks[:4],))
    del looks[:]
    check(len(games) == len(set(games)), "no run of the worker made two games (%r)" % (games,))
    h.down()


class Failing:
    """Replaces one function of the store's file work. It raises the given
    errors one after another and then works again. With "late", the work is
    done before the error."""

    def __init__(self, name, *errors, late=False):
        self.name, self.errors, self.late, self.calls = name, list(errors), late, 0
        self.real = getattr(cs(), name)
        self.__name__ = name
        setattr(cs(), name, self)

    def __call__(self, *args):
        self.calls += 1
        if self.errors:
            e = self.errors.pop(0)
            if self.late:
                self.real(*args)
            raise OSError(e) if type(e) is int else e
        return self.real(*args)

    def end(self):
        setattr(cs(), self.name, self.real)


class Short:
    """Replaces one call of the worker's Store object. It raises what the
    badge raises without memory, and then works again."""

    def __init__(self, name, *errors):
        self.errors, self.calls = list(errors), 0
        self.real = getattr(store(), name)
        setattr(store(), name, self)

    def __call__(self, *args):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.real(*args)


def no_memory():
    return MemoryError(), OSError(), ValueError()


# ---- cases ----


def case_game():
    h.case("offline: two players at once")
    sh = boot()
    check(state(sh) == ("off", ""), "after a boot the state is off (%r)" % (hello(sh),))
    r = hello(sh)
    check(r == {"v": 1, "state": "off", "why": "", "mode": "offline", "season": "hamburg-1", "open": False,
                "rev": r["rev"], "players": []}, "hello before a game (%r)" % (r,))
    for q in (["join", "Ada"], ["board", 0], ["list", 1], ["round", 1, "lease"], ["cards", 1, "lease", 0],
              ["picks", 1, "lease", 0], ["code", 1, "lease", "UUUUUU"], ["pick", 1, "lease", [0, 1, 2, 3]]):
        check(ask(sh, *q) == {"err": "state"}, "%s needs a game" % q[0])
    check(ask(sh, "invite") == {"on": False, "qr": "", "line": "no game is running"}, "no invitation without a game")
    check(admin(sh, "start") == {"state": "on"}, "start")
    r0 = hello(sh)["rev"]
    a = ask(sh, "join", "  Ada ")
    check(a == {"sid": 1, "nick": "Ada", "points": 0}, "join (%r)" % (a,))
    check(ask(sh, "join", "ADA") == {"err": "taken"} and ask(sh, "join", "") == {"err": "nick"}, "taken and nick")
    b = ask(sh, "join", "Bob")
    check(b == {"sid": 2, "nick": "Bob", "points": 0} and ask(sh, "join", "Cyd") == {"err": "full"}, "two slots")
    r = hello(sh)
    check(r["players"] == [[1, "Ada", 0], [2, "Bob", 0]] and r["open"] is True and r["rev"] > r0, "hello lists them (%r)" % (r,))
    check(ask(sh, "list", 1) == {"ch": [["lease", 10, False, True], ["cache", 15, False, True], ["route", 20, False, True],
                                       ["relay", 30, False, False]]}, "a live round is listed as not available")
    for op in (["round", 1, "relay"], ["cards", 1, "relay", 0], ["picks", 1, "relay", 0], ["code", 1, "relay", "UUUUUU"],
               ["pick", 1, "relay", [1]], ["round", 1, "zones"], ["round", 1, "nope"], ["round", 1, None]):
        check(ask(sh, *op) == {"err": "off"}, "%r is refused with off" % (op,))
    worker().W.game._hotspot = True  # the game would then allow it, the worker has no such round
    check(ask(sh, "round", 1, "relay") == {"err": "off"} and ask(sh, "code", 1, "relay", "UUUUUU") == {"err": "off"},
          "a live round is refused with off also with the hotspot")
    worker().W.game._hotspot = False
    seeds, made, cards = {}, [], worker().rounds.cards
    worker().rounds.cards = lambda *args: made.append(args[0]) or cards(*args)
    facts, make = [], worker().rounds.make
    worker().rounds.make = lambda id, seed: facts.append((id, seed)) or make(id, seed)
    for sid in (1, 2):
        for id in PHONE:
            r = ask(sh, "round", sid, id)
            check(r == {"seed": r["seed"], "done": False, "url": None} and len(r["seed"]) == 8, "round (%r)" % (r,))
            seeds[sid, id] = r["seed"]
            check(ask(sh, "round", sid, id) == r, "and the same again")
            seed = int(r["seed"], 16)
            pages = rounds.cards(id, seed)
            check([ask(sh, "cards", sid, id, i) for i in range(len(pages))] ==
                  [{"n": len(pages), "lines": p} for p in pages], "cards of %d %s" % (sid, id))
            picks = rounds.picks(id, seed)
            check([ask(sh, "picks", sid, id, i) for i in range(len(picks))] ==
                  [{"n": len(picks), "prompt": p, "labels": q} for p, q in picks], "picks of %d %s" % (sid, id))
            for bad in (-1, len(pages), 1 << 40, True, None, "0", 0.0):
                check(ask(sh, "cards", sid, id, bad) == {"err": "args"}, "no page %r" % (bad,))
            check(ask(sh, "picks", sid, id, len(picks)) == {"err": "args"}, "no pick after the last")
    check(len(set(seeds.values())) == 6, "every round has its own seed")
    check(len(made) == 6, "cards are made once for each session and challenge (%d)" % len(made))

    # Both under way together: neither waits for the other's reply.
    qa, qb = send(answer(sh, 1, "lease")), send(answer(sh, 2, "lease", "pick"))
    wait(sh, qa, qb)
    flag = qa[3][1].get("flag")
    check(qa[3][1] == {"ok": True, "new": True, "points": 10, "flag": flag} and qb[3][1] == qa[3][1],
          "a code and a pick are solved at once (%r %r)" % (qa[3], qb[3]))
    check(flag.startswith("CTF{") and flag.endswith("}") and len(flag) <= 26, "the flag (%r)" % (flag,))
    check(saved(sh) == {"Ada": ["lease"], "Bob": ["lease"]}, "both are on flash when they are reported")
    r1 = hello(sh)["rev"]
    check(r1 == r0 + 4, "an award changes rev (%d %d)" % (r0, r1))
    check(solve(sh, 1, "lease") == {"ok": True, "new": False, "points": 10, "flag": flag}, "a repeat is not new")
    check(ask(sh, "code", 1, "lease", "UUUUUU") == {"ok": True, "new": False, "points": 10, "flag": flag},
          "nor is any other code once it is solved")
    check(hello(sh)["rev"] == r1, "and does not change rev")
    check(ask(sh, "round", 1, "lease")["done"] is True and ask(sh, "round", 2, "cache")["done"] is False, "done")
    code = right("cache", seeds[2, "cache"], "code")
    check(ask(sh, "code", 1, "cache", code) == {"ok": False, "new": False, "points": 10}, "the other's code is wrong")

    # The third wrong answer starts the wait.
    for i in range(2):
        check(ask(sh, "pick", 1, "cache", [0, 0, 0]) == {"ok": False, "new": False, "points": 10}, "wrong")
    r = ask(sh, *answer(sh, 1, "cache"))
    check(r.get("err") == "wait" and 0 < r["ms"] <= 30000, "the fourth has to wait (%r)" % (r,))
    check(solve(sh, 2, "cache")["points"] == 25, "the other player does not")
    run(sh, 30000)
    check(solve(sh, 1, "cache") == {"ok": True, "new": True, "points": 25, "flag": "CTF{cached_until_the_ttl}"}, "then it counts")
    check(ask(sh, "code", 1, "route", 5) == {"err": "args"} and ask(sh, "pick", 1, "route", "UUUUUU") == {"err": "args"} and
          ask(sh, "pick", 1, "route", [1, 2, True]) == {"err": "args"}, "malformed answers")

    # A lost answer: the client gave up before the award was saved.
    want = answer(sh, 1, "route")
    cs().step, real = lambda sh: None, cs().step
    q, p = send(want, 50), send(want)
    check(wait(sh, q, p) == (ipc.TIMEOUT, None) and p[3][1] == {"err": "busy"}, "no answer, and a repeat is busy (%r)" % (p,))
    check(admin(sh, "save") == {"err": "state"}, "an award is no change under way for Controls")
    check(hello(sh)["players"][0][2] == 25 and saved(sh)["Ada"] == ["lease", "cache"], "nothing is claimed meanwhile")
    cs().step = real
    run(sh, 50)
    check(ask(sh, *want) == {"ok": True, "new": False, "points": 45, "flag": "CTF{longest_prefix_wins}"}, "the repeat finds it")

    check(len(facts) == 6 and len(set(facts)) == 6,
          "the facts of a round are made once, for its cards, picks and answers (%r)" % (sorted(facts),))
    check(ask(sh, "board", 0) == {"n": 2, "rows": [[1, "Ada", 45], [2, "Bob", 25]]}, "the board")
    check(ask(sh, "board", 1) == {"n": 2, "rows": [[2, "Bob", 25]]} and ask(sh, "board", 9) == {"n": 2, "rows": []} and
          ask(sh, "board", -1) == {"err": "args"} and ask(sh, "board", "0") == {"err": "args"}, "its pages")

    # Admissions and the end of a session.
    r1 = hello(sh)["rev"]
    check(admin(sh, "open", False) == {"open": False} and hello(sh)["open"] is False, "admissions close")
    check(hello(sh)["rev"] == r1 + 1, "open changes rev")
    check(admin(sh, "accept", False) == {"accept": False} and hello(sh)["rev"] == r1 + 2, "accept changes rev")
    check(admin(sh, "end", 2) == {"ok": True} and ask(sh, "list", 2) == {"err": "sid"} and
          admin(sh, "end", 2) == {"err": "sid"} and admin(sh, "end", True) == {"err": "sid"}, "end")
    check(hello(sh)["rev"] == r1 + 3, "end changes rev, once")
    check(ask(sh, "join", "Bob") == {"err": "state"} and ask(sh, "list", 1)["ch"][0][2] is True, "nobody joins, Ada goes on")
    check(ask(sh, "invite")["line"] == "no new players now", "no invitation either")
    check(admin(sh, "open", True) == {"open": True} and ask(sh, "join", "BOB") == {"sid": 3, "nick": "Bob", "points": 25},
          "Bob comes back with the points, under the name as first written")
    seed = ask(sh, "round", 3, "route")["seed"]
    check(ask(sh, "cards", 3, "route", 1)["lines"] == rounds.cards("route", int(seed, 16))[1], "with a new round")
    check(len(worker().W.made) == 2, "the results of an ended session are dropped (%r)" % (sorted(worker().W.made),))

    # Restart: the same board, and no session of the old game.
    board = ask(sh, "board", 0)
    q = send(["admin", ticket(), "stop"])
    old = client_token(sh)
    check(wait(sh, q) == (ipc.OK, STOPPED), "stop says what has ended (%r)" % (q[3],))
    run(sh, 50)
    check(z.occupant(WK) == 0 and "exited" in sh.worker_note, "then the worker exits (%r)" % (sh.worker_note,))
    check(hello(sh) == ipc.MISSING, "the service is gone")
    open_app(sh, "CTF Controls", B)
    open_app(sh, "CTF Controls")
    run(sh, 100)
    check(state(sh) == ("off", ""), "B in the launcher starts it again, in off")
    check(wait(sh, send(["list", 1], 2000, old)) == (ipc.MISSING, None), "the old token reaches nothing")
    check(ask(sh, "list", 1) == {"err": "state"}, "an old session is refused")
    check(admin(sh, "start") == {"state": "on"} and ask(sh, "list", 1) == {"err": "sid"}, "also in the next game")
    check(ask(sh, "board", 0) == board and ask(sh, "join", "aDa")["points"] == 45, "the board is the same")
    for i in range(3):
        check(admin(sh, "start") == {"err": "state"}, "a second start is refused")
    done()


def client_token(sh):
    """What lookup("ctf") says to the foreground."""
    z._s["cur"] = (FG, z.occupant(FG))
    try:
        return ipc.lookup("ctf")
    finally:
        z._s["cur"] = None


def case_phone():
    h.case("phone mode")
    sh = boot(json=document(mode="phone"))
    begin(sh)
    r = ask(sh, "round", 1, "lease")
    check(r["url"] == "https://ctf.example.org/play/#lease." + r["seed"], "the address of a round (%r)" % (r,))
    check(ask(sh, "invite") == {"on": True, "qr": "https://ctf.example.org/play/", "line": "ctf.example.org/play/"},
          "the invitation (%r)" % (ask(sh, "invite"),))
    check(solve(sh, 1, "lease")["new"] is True, "the page's code is accepted")
    check(admin(sh, "key") == {"err": "radio"}, "no key without the hotspot")
    done()
    long = "https://" + "a" * 50 + ".example.org/"
    sh = boot(json=document(mode="phone", site=long))
    begin(sh)
    check(ask(sh, "invite") == {"on": True, "qr": long, "line": "scan the code"}, "a long address is only in the code")
    done()
    sh = boot(json=document(mode="phone", site="https://game.example/"))
    check(admin(sh, "start") == {"err": "radio"} and state(sh) == ("off", ""), "no phone mode with a placeholder")
    check(["Mode", False, "site is a placeholder"] in admin(sh, "ready").get("rows", ()), "ready says so")
    check(admin(sh, "set", "mode", "hotspot") == {"dirty": True} and admin(sh, "save") == {"ok": True}, "hotspot can be chosen")
    check(admin(sh, "start") == {"err": "radio"} and state(sh) == ("off", ""), "but not started")
    check(["Mode", False, "hotspot not in this image"] in admin(sh, "ready").get("rows", ()), "and ready says so")
    done()


def case_texts():
    h.case("texts")
    sh = boot(json=None)
    for id in PHONE:
        check(ask(sh, "text", id, "hint") == {"text": rounds.hint(id)} and ask(sh, "text", id, "lesson") ==
              {"text": rounds.lesson(id)}, "texts of %s, in every state" % id)
    check(ask(sh, "text", "relay", "hint") == {"err": "off"} and ask(sh, "text", "lease", "code") == {"err": "args"} and
          ask(sh, "text", 1, "hint") == {"err": "args"}, "and of nothing else")
    done()


def case_settings():
    h.case("the settings file at boot")
    big = document() + b" " * 2048
    for data, why in ((None, "no settings.json"), (b"{", "not valid JSON, line 1"), (big, "larger than 2048 bytes"),
                      (b"\xff", "not valid UTF-8"),
                      (document().replace(b'"points": 15', b'"points": 0'), "challenges[1].points: must be 1 to 100")):
        sh = boot(json=data)
        r = hello(sh)
        check(r["state"] == "invalid" and r["why"] == why, "invalid: %s (%r)" % (why, r))
        check(r["mode"] is None and r["season"] is None and r["players"] == [], "without settings")
        rows = admin(sh, "ready").get("rows", ())
        check(rows == [["Settings", False, why.split(": ")[-1]]], "ready has the reason (%r)" % (rows,))
        for verb in (["get"], ["site"], ["save"], ["start"], ["set", "mode", "phone"], ["open", True], ["reset", "x"]):
            check(admin(sh, *verb) == {"err": "state"}, "%s is refused" % verb[0])
        done()
    sh = boot()
    check(admin(sh, "stop") == STOPPED, "stop works in off")
    run(sh, 50)
    check(z.occupant(WK) == 0, "and ends the worker")
    done()
    sh = boot(json=b"{")
    check(admin(sh, "stop") == STOPPED, "stop works in invalid")
    done()


def case_draft():
    h.case("the draft and its save")
    sh = boot()
    ch = [["lease", 10], ["cache", 15], ["route", 20], ["relay", 30], ["ranges", 0], ["zones", 0]]
    was = {"mode": "offline", "season": "hamburg-1", "players": 2, "ssid": "ParcelDesk-7", "channel": 1, "accept": True,
           "cap": 50, "dirty": False, "ch": ch}
    check(admin(sh, "get") == was, "get (%r)" % (admin(sh, "get"),))
    check(admin(sh, "site") == {"site": "https://ctf.example.org/play/"}, "site")
    rev = hello(sh)["rev"]
    for field, value in (("mode", "phone"), ("season", "wien-2"), ("players", 1), ("accept", False), ("lease", 99),
                         ("cache", 0), ("zones", 1)):
        check(admin(sh, "set", field, value) == {"dirty": True}, "set %s" % field)
        check(hello(sh)["rev"] > rev, "rev changes")
        rev = hello(sh)["rev"]
    now = {"mode": "phone", "season": "wien-2", "players": 1, "ssid": "ParcelDesk-7", "channel": 1, "accept": False,
           "cap": 50, "dirty": True, "ch": [["lease", 99], ["cache", 0], ["route", 20], ["relay", 30], ["ranges", 0], ["zones", 1]]}
    check(admin(sh, "get") == now, "get shows the draft (%r)" % (admin(sh, "get"),))
    for field, value in (("mode", "x"), ("mode", None), ("season", ""), ("season", 1), ("season", "A"), ("players", 3),
                         ("players", True), ("accept", 1), ("lease", 101), ("lease", -1), ("lease", False), ("lease", 0.0),
                         ("lease", "10"), ("site", "https://a.example.org/"), ("channel", 5), ("nope", 1), (None, 1),
                         (["lease"], 1), ("mode", ["offline"]), ("version", 1)):
        check(admin(sh, "set", field, value) == {"err": "args"}, "set refuses %r %r" % (field, value))
    check(admin(sh, "get") == now, "and changes nothing")
    check(hello(sh)["rev"] == rev, "a refused set does not change rev")
    check(hello(sh)["season"] == "hamburg-1" and h.read("/system/" + JSON) == document(), "the draft is only a draft")
    check(admin(sh, "start") == {"err": "dirty"}, "no start with a draft")
    check(["Changes", False, "not saved"] in admin(sh, "ready").get("rows", ()), "ready says so")
    r1 = hello(sh)["rev"]
    check(admin(sh, "revert") == {"dirty": False} and admin(sh, "get") == was, "revert")
    check(hello(sh)["rev"] == r1 + 1, "revert changes rev")
    w0 = h.writes()
    check(admin(sh, "save") == {"ok": True} and h.writes() == w0, "a save without a change writes nothing")
    with open("/system/" + JSON, "wb") as f:
        f.write(document(season="other-1"))
    check(admin(sh, "save") == {"err": "store"} and hello(sh)["season"] == "other-1", "but it sees that the file has one")
    with open("/system/" + JSON, "wb") as f:
        f.write(document())
    admin(sh, "save")
    check(admin(sh, "set", "lease", 11) == {"dirty": True} and admin(sh, "set", "lease", 10) == {"dirty": False},
          "changed and changed back is no draft")
    for id in ("lease", "cache", "route"):
        admin(sh, "set", id, 0)
    check(admin(sh, "set", "relay", 0) == {"err": "args"}, "one challenge has to stay")
    check(["Rounds", True, "3 of 4 can be played"] in admin(sh, "ready").get("rows", ()), "ready judges what is saved")
    admin(sh, "save")
    check(["Rounds", False, "0 of 1 can be played"] in admin(sh, "ready").get("rows", ()), "ready counts the rounds")
    for id in PHONE:
        admin(sh, "set", id, 5)
    admin(sh, "set", "season", "wien-2")
    admin(sh, "set", "accept", False)
    check(admin(sh, "save") == {"ok": True}, "save")
    r = admin(sh, "get")
    check(r["dirty"] is False and r["season"] == "wien-2" and r["accept"] is False and state(sh) == ("off", ""), "it is in force (%r)" % (r,))
    want = document(season="wien-2", inbox={"acceptMessages": False, "capacity": 50},
                    challenges=[{"id": i, "points": 30 if i == "relay" else 5} for i in ("lease", "cache", "route", "relay")])
    check(h.read("/system/" + JSON) == want, "and on flash")
    check(admin(sh, "set", "players", 1) == {"dirty": True} and admin(sh, "save") == {"ok": True}, "the next save has the new token")
    begin_one = admin(sh, "start")
    check(begin_one == {"state": "on"} and ask(sh, "join", "Ada")["sid"] == 1 and ask(sh, "join", "Bob") == {"err": "full"},
          "one player only")
    for verb in (["set", "mode", "phone"], ["save"], ["revert"], ["start"], ["reset", "wien-2"]):
        check(admin(sh, *verb) == {"err": "state"}, "%s is refused in a game" % verb[0])
    check(admin(sh, "get")["accept"] is False and admin(sh, "accept", True) == {"accept": True} and
          admin(sh, "get")["accept"] is True and admin(sh, "get")["dirty"] is False, "accept holds for this game")
    check(admin(sh, "accept", 1) == {"err": "args"} and admin(sh, "open", None) == {"err": "args"}, "only true and false")
    done()


def usb(data):
    """A computer writes settings.json behind the firmware's back."""
    vfs.mount(vfs.VfsFat(rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])), "/host")
    try:
        with open("/host/" + JSON, "wb") as f:
            f.write(data)
    finally:
        vfs.umount("/host")


def case_save_errors():
    h.case("a file that changed since it was read")
    sh = boot()
    admin(sh, "set", "lease", 11)
    with open("/system/" + JSON, "wb") as f:
        f.write(document(season="other-1"))
    check(admin(sh, "save") == {"err": "store"}, "a stale save is refused")
    r = admin(sh, "get")
    check(r["season"] == "other-1" and r["dirty"] is False and r["ch"][0] == ["lease", 10], "the file is read, the draft is gone (%r)" % (r,))
    check(h.read("/system/" + JSON) == document(season="other-1"), "and the file is as it was")
    admin(sh, "set", "lease", 11)
    with open("/system/" + JSON, "wb") as f:
        f.write(b"[]")
    check(admin(sh, "save") == {"err": "store"} and state(sh) == ("invalid", "must be an object"), "also if it became invalid")
    done()

    h.case("a save that fails")
    for error, code, kept in ((ENOSPC, "full", True), (ENODEV, "store", True), (EINVAL, "store", True), (ESTALE, "store", False),
                              (EIO, "store", False)):
        sh = boot()
        admin(sh, "set", "lease", 11)
        f = Failing("save_settings", error)
        check(admin(sh, "save") == {"err": code}, "errno %d is %s" % (error, code))
        check(admin(sh, "get")["dirty"] is kept, "the draft is %s" % ("kept" if kept else "gone"))
        f.end()
        if not kept:
            admin(sh, "set", "lease", 11)
        check(admin(sh, "save") == {"ok": True} and admin(sh, "get")["ch"][0] == ["lease", 11], "the next save works")
        done()
    sh = boot()
    admin(sh, "set", "lease", 11)
    Failing("save_settings", EIO, late=True)
    check(admin(sh, "save") == {"err": "store"} and admin(sh, "get")["ch"][0] == ["lease", 11] and
          admin(sh, "get")["dirty"] is False, "after EIO the file decides, here the new one")
    done()


def case_save_reply():
    h.case("the reply to a save")
    sh = boot()
    admin(sh, "set", "lease", 11)
    f = Failing("season", EIO)  # it is read again a second later
    q = send(["admin", ticket(), "save"])
    run(sh, 500)
    check(q[3] is None and f.calls == 1, "the reply comes after the file and the season were read (%r)" % (q,))
    check(scores(sh) == [False, "reading the scores"], "until then ready does not show the old scores (%r)" % (scores(sh),))
    check(wait(sh, q) == (ipc.OK, {"ok": True}) and f.calls == 2 and state(sh) == ("off", ""), "then it does (%r)" % (q,))
    done()


def case_busy():
    h.case("requests while a save or a reset reads again")
    for verb, name, error in (("save", "settings", EIO), ("save", "season", EIO), ("reset", "season", ENODEV)):
        sh = boot()
        if verb == "save":
            admin(sh, "set", "lease", 11)
        f = Failing(name, *[error] * 3)
        again = ["save"] if verb == "save" else ["reset", "hamburg-1"]
        q = send(["admin", ticket()] + again, 500)
        check(wait(sh, q) == (ipc.TIMEOUT, None), "the client gives up on the %s" % verb)
        for i in range(2):
            odd = [v[0] for v in (["set", "lease", 1], ["save"], ["revert"], ["start"], ["reset", "hamburg-1"])
                   if admin(sh, *v) != {"err": "busy"}]
            check(state(sh)[0] == "nostore" and odd == [], "%s: all are busy while the %s is read (%r)" % (verb, name, odd))
            run(sh, 1000)
        check(admin(sh, "get") == {"err": "state"} and admin(sh, "start", 1) == {"err": "args"}, "get is not, nor a malformed one")
        run(sh, 2000)
        check(state(sh) == ("off", "") and admin(sh, *again) == {"ok": True}, "then the %s can be sent again" % verb)
        check(admin(sh, "get")["ch"][0] == ["lease", 11 if verb == "save" else 10], "and it had been done")
        done()


def case_damaged():
    h.case("a damaged season")
    sh = boot()
    a, b = begin(sh)
    solve(sh, a, "lease")
    admin(sh, "stop")
    run(sh, 50)
    path = "/zeniba/ctf/s-hamburg-1.json"
    with open(path, "rb") as f:
        good = f.read()
    for way in ("reset", "season", "retry"):
        with open(path, "wb") as f:
            f.write(good[:-1])
        done_restart(sh)
        run(sh, 4000)
        check(state(sh) == ("off", "cannot read the scores"), "the state is off and says why (%r)" % (state(sh),))
        check(["Scores", False, "cannot read the scores"] in admin(sh, "ready").get("rows", ()) and
              admin(sh, "get").get("dirty") is False, "ready has it, and get works")
        check(admin(sh, "start") == {"err": "store"} and state(sh) == ("off", "cannot read the scores"), "start tries and fails")
        if way == "reset":
            check(admin(sh, "reset", "hamburg-1") == {"ok": True} and saved(sh) == {}, "reset deletes the record")
        elif way == "season":
            check(admin(sh, "set", "season", "wien-2") == {"dirty": True} and admin(sh, "save") == {"ok": True}, "another season")
        else:
            with open(path, "wb") as f:
                f.write(good)
        if way != "retry":  # there the start finds out
            check(state(sh) == ("off", "") and scores(sh)[0] is True, "%s: the reason is gone" % way)
        a, b = begin(sh)
        check(hello(sh)["why"] == "" and solve(sh, a, "cache")["points"] == (25 if way == "retry" else 15), "%s: and it plays" % way)
        admin(sh, "stop")
        run(sh, 50)
        with open("/system/" + JSON, "wb") as f:
            f.write(document())  # the season as before
    done()

    h.case("a season that is damaged after the boot")
    sh = boot()
    begin(sh)
    solve(sh, 1, "lease")
    admin(sh, "stop")
    done_restart(sh)
    check(state(sh) == ("off", "") and scores(sh) == [True, "hamburg-1"], "it was read")
    with open(path, "wb") as f:
        f.write(good[:-1])
    r1 = hello(sh)["rev"]
    check(admin(sh, "start") == {"err": "store"} and state(sh) == ("off", "cannot read the scores") and hello(sh)["rev"] > r1 and
          scores(sh) == [False, "cannot read the scores"], "start finds the damage and says so (%r)" % (scores(sh),))
    f = Failing("reset_season", EIO)
    q = send(["admin", ticket(), "reset", "hamburg-1"], 10000)
    r1 = hello(sh)["rev"]
    check(wait(sh, q) == (ipc.OK, {"err": "store"}), "a reset that fails is not a success after the reads (%r)" % (q[3],))
    check(state(sh) == ("off", "cannot read the scores") and hello(sh)["rev"] > r1, "and the season is still damaged")
    cs().reset_season("hamburg-1")
    cs().award("hamburg-1", [["lease", 99]], "Eve", 0)
    check(admin(sh, "start") == {"err": "season"} and state(sh) == ("off", "") and scores(sh) == [False, "other scoring rules"],
          "a start that finds other rules says that instead (%r)" % (scores(sh),))
    cs().reset_season("hamburg-1")
    begin(sh)
    done()

    h.case("a season that gets other rules after the boot")
    sh = boot()
    check(scores(sh) == [True, "hamburg-1"], "it was fine")
    cs().award("hamburg-1", [["lease", 99]], "Eve", 0)
    check(admin(sh, "start") == {"err": "season"} and scores(sh) == [False, "other scoring rules"],
          "a start that finds other rules also says so in ready (%r)" % (scores(sh),))
    done()


def case_first_reads():
    h.case("the first reads fail")
    for name, why in (("settings", "cannot read the settings"), ("season", "cannot read the scores")):
        end = "nostore" if name == "settings" else "off"
        for error in (EIO, ENODEV):
            sh = boot("ctf", "ctf", 0)
            f = Failing(name, *[error] * 3)
            run(sh, 1500)
            check(state(sh)[0] == "nostore" and state(sh)[1].startswith("reading"), "%s: it tries again (%r)" % (name, state(sh)))
            check([admin(sh, *v) for v in (["start"], ["save"], ["reset", "hamburg-1"])] == [{"err": "state"}] * 3, "no request is under way")
            run(sh, 2500)
            check(state(sh) == ("off", "") and f.calls == 4, "and works on the fourth (%d)" % f.calls)
            done()
            sh = boot("ctf", "ctf", 0)
            f = Failing(name, *[error] * 99)
            run(sh, 5000)
            check(state(sh) == (end, why), "errno %d stays: %s (%r)" % (error, why, state(sh)))
            n = f.calls
            run(sh, 20000)
            check(f.calls == n == 4, "it gives up after four")
            check(admin(sh, "start") == {"err": "state" if name == "settings" else "store"} and state(sh) == (end, why) and
                  ask(sh, "join", "Ada") == {"err": "state"}, "no game")
            rows = admin(sh, "ready").get("rows", ())
            check([r[0] for r in rows if not r[1] and r[2] == why] == ["Settings" if name == "settings" else "Scores"], "ready (%r)" % (rows,))
            check(admin(sh, "stop") == STOPPED, "stop works")
            run(sh, 50)
            check(z.occupant(WK) == 0, "and ends it")
            done()

    h.case("a defect in the reader of the settings")
    sh = boot("ctf", "ctf", 0)

    def parse(raw):
        raise RuntimeError("a defect")

    worker().schema.parse = parse
    run(sh, 100)
    check(z.occupant(WK) == 0 and "RuntimeError" in sh.worker_note, "it ends the worker and is reported (%r)" % (sh.worker_note,))
    done()

    h.case("an image without the store")
    sh = boot("ctf", "ctf", 0)
    cs().step = lambda sh: None
    run(sh, 3000)
    check(state(sh) == ("nostore", "waiting for the store"), "it stays in nostore (%r)" % (state(sh),))
    for verb in list(worker().VERBS):
        check(ask(sh, "admin", "00000000", verb) == {"err": "denied"}, "%s is denied" % verb)
    done()

    h.case("four tries for each of the two reads")
    sh = boot("ctf", "ctf", 0)
    f, g = Failing("settings", *[EIO] * 3), Failing("season", *[EIO] * 3)
    run(sh, 4500)
    r1 = hello(sh)["rev"]
    check(state(sh)[0] == "nostore" and (f.calls, g.calls) == (4, 1), "the season has tries of its own (%d %d)" % (f.calls, g.calls))
    run(sh, 5000)
    check(state(sh) == ("off", "") and g.calls == 4 and hello(sh)["rev"] > r1, "and is read on the fourth (%d)" % g.calls)
    done()
    sh = boot("ctf", "ctf", 0)
    Failing("season", *[EIO] * 4)
    run(sh, 3000)
    r1 = hello(sh)["rev"]
    run(sh, 2000)
    check(state(sh) == ("off", "cannot read the scores") and hello(sh)["rev"] == r1 + 1, "giving up changes rev")
    begin(sh)  # the season can be read again
    done()


def case_start_errors():
    h.case("start and reset that fail")
    for error in (EIO, ENODEV):
        sh = boot()
        f = Failing("season", error)
        check(admin(sh, "start") == {"err": "store"} and state(sh) == ("off", "cannot read the scores"), "start with errno %d" % error)
        begin(sh)
        check(f.calls == 2, "the next start reads again")
        done()
    sh = boot()
    a, b = begin(sh)
    solve(sh, a, "lease")
    admin(sh, "stop")
    done_restart(sh)
    admin(sh, "set", "lease", 12)
    admin(sh, "save")
    check(state(sh) == ("off", "") and ["Scores", False, "other scoring rules"] in admin(sh, "ready").get("rows", ()), "ready sees the other rules")
    n, r1 = len(games), hello(sh)["rev"]
    check(admin(sh, "start") == {"err": "season"} and hello(sh)["rev"] > r1, "start refuses them, and rev changes with the reason")
    check(admin(sh, "start") == {"err": "season"} and state(sh) == ("off", "") and len(games) == n, "start refuses them")
    for name in ("", "hamburg", "Hamburg-1", None, 1, ["hamburg-1"]):
        check(admin(sh, "reset", name) == {"err": "args"}, "reset needs the season's name, not %r" % (name,))
    check(saved(sh) == {"Ada": ["lease"]}, "nothing is deleted")
    admin(sh, "set", "cache", 1)
    check(admin(sh, "reset", "wien-2") == {"err": "args"}, "the name comes before the draft")
    check(admin(sh, "reset", "hamburg-1") == {"err": "dirty"} and admin(sh, "get")["ch"][1] == ["cache", 1] and
          saved(sh) == {"Ada": ["lease"]}, "reset does not drop a draft")
    admin(sh, "revert")
    f = Failing("reset_season", ENODEV)
    check(admin(sh, "reset", "hamburg-1") == {"err": "store"} and saved(sh) == {"Ada": ["lease"]}, "a refused reset")
    f = Failing("reset_season", EIO, late=True)
    check(admin(sh, "reset", "hamburg-1") == {"err": "store"} and saved(sh) == {}, "an uncertain reset")
    check(["Scores", True, "hamburg-1"] in admin(sh, "ready").get("rows", ()), "after which the season was read again")
    check(admin(sh, "reset", "hamburg-1") == {"ok": True}, "a reset")
    check(admin(sh, "start") == {"state": "on"} and ask(sh, "board", 0) == {"n": 0, "rows": []}, "and a new board")
    done()

    h.case("a reset alone, and a stop while the store works")
    sh = boot()
    a, b = begin(sh)
    solve(sh, a, "lease")
    admin(sh, "stop")
    done_restart(sh)
    admin(sh, "set", "lease", 12)
    admin(sh, "save")
    check(admin(sh, "reset", "hamburg-1") == {"ok": True} and ["Scores", True, "hamburg-1"] in admin(sh, "ready").get("rows", ()),
          "ready shows the new season")
    a, b = begin(sh)
    cs().step, real = lambda sh: None, cs().step
    want = answer(sh, a, "lease")
    q = send(want)
    run(sh, 20)
    r = admin(sh, "stop")
    check(r == STOPPED, "stop does not wait for the store (%r)" % (r,))
    cs().step = real
    check(wait(sh, q) == (ipc.PEER_GONE, None), "the answer under way has no reply (%r)" % (q[3],))
    run(sh, 200)
    check(z.occupant(WK) == 0, "and the worker has ended")
    done()

    h.case("requests while a start is under way")
    sh = boot()
    cs().step, real = lambda sh: None, cs().step
    q = send(["admin", ticket(), "start"])
    run(sh, 20)
    for verb in (["start"], ["set", "lease", 1], ["save"], ["revert"], ["reset", "hamburg-1"]):
        check(admin(sh, *verb) == {"err": "busy"}, "%s is busy" % verb[0])
    check(state(sh) == ("off", ""), "hello is answered meanwhile")
    cs().step = real
    check(wait(sh, q) == (ipc.OK, {"state": "on"}), "then it starts")
    done()


def done_restart(sh):
    """After a stop: B on Controls, then A."""
    run(sh, 50)
    open_app(sh, "CTF Controls", B)
    open_app(sh, "CTF Controls")
    run(sh, 100)


def case_award_errors():
    h.case("an award that is refused")
    for error, code in ((ENOSPC, "full"), (ENODEV, "store"), (ESTALE, "store"), (EINVAL, "store")):
        sh = boot()
        a, b = begin(sh)
        f = Failing("award", error)
        want = answer(sh, a, "lease")
        check(ask(sh, *want) == {"err": code}, "errno %d is %s" % (error, code))
        check(hello(sh)["players"][0] == [a, "Ada", 0] and ask(sh, "round", a, "lease")["done"] is False and
              ask(sh, "board", 0)["n"] == 0, "no points")
        check(ask(sh, *want) == {"ok": True, "new": True, "points": 10, "flag": "CTF{four_messages_one_xid}"}, "and it can be sent again")
        done()
    sh = boot()
    a, b = begin(sh)
    real, cs().award = cs().award, lambda *args: cs().OTHER_RULES
    want = answer(sh, a, "lease")
    check(ask(sh, *want) == {"err": "store"}, "other rules are a refusal, too")
    cs().award = real
    check(ask(sh, *want)["new"] is True, "and leave the award open")
    done()

    h.case("an award with an uncertain end")
    for late in (False, True):
        sh = boot()
        a, b = begin(sh)
        solve(sh, b, "lease")
        want = answer(sh, a, "lease")
        f = Failing("award", EIO, late=late)
        g = Failing("season", EIO, ENODEV)
        t0 = z._ticks_ms()
        check(ask(sh, *want) == {"err": "store"}, "EIO is never a success")
        check(ask(sh, *want) == {"err": "busy"} and hello(sh)["players"][0][2] == 0, "it waits for a new look")
        check(solve(sh, b, "route")["points"] == 30, "the other player goes on")
        run(sh, 4000)
        check(ask(sh, *want) == {"err": "busy"} and g.calls == 1, "the first look failed (%d)" % g.calls)
        run(sh, 2500)
        check(ask(sh, *want) == {"err": "busy"} and g.calls == 2, "and the second, 5 s later (%d)" % g.calls)
        rev = hello(sh)["rev"]
        run(sh, 6500)
        check(g.calls == 3 and hello(sh)["rev"] > rev, "the third works (%d)" % g.calls)
        r = ask(sh, *want)
        check(r == {"ok": True, "new": not late, "points": 10, "flag": r.get("flag")} and f.calls == 2 + (not late),
              "it was %s (%r)" % ("on flash" if late else "not on flash", r))
        check(ask(sh, "board", 0).get("rows", ()) == [[1, "Bob", 30], [2, "Ada", 10]], "every award counts once")
        run(sh, 12000)
        check(g.calls == 3, "no more looks")
        done()

    h.case("a session that ends while its award is saved")
    sh = boot()
    a, b = begin(sh)
    want = answer(sh, a, "lease")
    solve(sh, a, "cache")
    cs().step, real = lambda sh: None, cs().step
    q = send(want)
    run(sh, 20)
    check(admin(sh, "end", a) == {"ok": True}, "the wearer ends it")
    cs().step = real
    check(wait(sh, q)[1] == {"ok": True, "new": True, "points": 25, "flag": "CTF{four_messages_one_xid}"}, "the award counts (%r)" % (q[3],))
    check(ask(sh, "join", "ada")["points"] == 25, "for the nickname")
    real_award, cs().award = cs().award, lambda *args: real_award(*args) and False
    check(solve(sh, b, "cache") == {"ok": True, "new": False, "points": 15, "flag": "CTF{cached_until_the_ttl}"},
          "an award that was found on flash is not new")
    cs().award = real_award
    for error in (EIO, ENOSPC):
        a = hello(sh)["players"][0][0]
        want = answer(sh, a, "route")
        Failing("award", error)
        cs().step = lambda sh: None
        q = send(want)
        run(sh, 20)
        admin(sh, "end", a)
        cs().step = real
        check(wait(sh, q)[1] == {"err": "store" if error == EIO else "full"}, "errno %d without a session" % error)
        run(sh, 100)
        a = ask(sh, "join", "Ada")["sid"]
        check(ask(sh, "code", a, "route", "x") == {"ok": False, "new": False, "points": 25}, "and the challenge is open again")
    check(solve(sh, a, "route")["points"] == 45, "it can be solved")
    done()


def case_other_season():
    h.case("a season with other rules during a game")
    sh = boot()
    a, b = begin(sh)
    solve(sh, b, "cache")
    want, more = answer(sh, a, "lease"), answer(sh, b, "lease")
    real = cs().season
    Failing("award", EIO)
    cs().season = lambda name: {"rules": [["lease", 99]], "players": []}
    q, p = send(want), send(more)
    wait(sh, q, p)
    check(q[3][1] == {"err": "store"} and p[3][1] == {"err": "store"}, "nobody has a success (%r %r)" % (q[3], p[3]))
    cs().season = real
    r = hello(sh)
    check((r["state"], r["why"], r["players"], r["open"]) == ("nostore", "other scoring rules", [], False), "the game has ended (%r)" % (r,))
    check(ask(sh, "list", b) == {"err": "state"} and ask(sh, "board", 0) == {"err": "state"}, "with its sessions")
    run(sh, 20000)
    check(state(sh)[0] == "nostore" and len(worker().W.jobs) == 0, "it stays there")
    check(["Scores", False, "other scoring rules"] in admin(sh, "ready").get("rows", ()), "ready works")
    for verb in (["start"], ["get"], ["reset", "hamburg-1"], ["save"], ["open", True]):
        check(admin(sh, *verb) == {"err": "state"}, "%s does not" % verb[0])
    check(admin(sh, "stop") == STOPPED, "stop does")
    run(sh, 50)
    check(z.occupant(WK) == 0, "and ends it")
    done()


def case_no_memory():
    h.case("the store has no memory for a moment")
    # Each call fails in each of the three ways, first when it is made and
    # then when its result is taken.
    sh = boot("ctf", "ctf", 0)
    sh.step()
    Short("settings", *no_memory())
    Short("season", *no_memory())
    Short("result", *no_memory())
    run(sh, 12000)
    check(state(sh) == ("off", ""), "the first reads (%r)" % (state(sh),))
    admin(sh, "set", "lease", 11)
    for name, verb, code in (("save_settings", ["save"], {"ok": True}), ("reset_season", ["reset", "hamburg-1"], {"ok": True}),
                             ("season", ["start"], {"state": "on"})):
        s, r = Short(name, *no_memory()), Short("result", *no_memory())
        q = send(["admin", ticket()] + verb, 60000)
        check(wait(sh, q) == (ipc.OK, code), "%s (%r)" % (verb[0], q[3]))
        check(s.errors == r.errors == [], "after every failure")
    a, b = [ask(sh, "join", n)["sid"] for n in ("Ada", "Bob")]
    f = Failing("award")
    s, r = Short("award", *no_memory()), Short("result", *no_memory())
    want = answer(sh, a, "lease")
    q = send(want, 60000)
    run(sh, 1500)
    check(q[3] is None and ask(sh, *want) == {"err": "busy"}, "an award is neither refused nor saved")
    check(wait(sh, q)[1]["new"] is True and s.errors == r.errors == [], "and then saved (%r)" % (q[3],))
    check(f.calls == 1 and saved(sh) == {"Ada": ["lease"]}, "once")
    Failing("award", EIO)
    Short("season", *no_memory())
    Short("result", *no_memory())
    want = answer(sh, a, "cache")
    q = send(want, 60000)
    check(wait(sh, q)[1] == {"err": "store"}, "EIO")
    run(sh, 12000)
    check(ask(sh, *want)["new"] is True, "and the look after it")
    for name, sid, id in (("committed", a, "route"), ("failed", b, "lease"), ("reload", b, "route")):
        g = worker().W.game
        real, errors = getattr(g, name), list(no_memory())

        def short(*args, real=real, errors=errors):
            if errors:
                raise errors.pop()
            return real(*args)

        setattr(g, name, short)
        want = answer(sh, sid, id)
        if name != "committed":
            Failing("award", EIO if name == "reload" else ENOSPC)
        q = send(want, 60000)
        wait(sh, q)
        run(sh, 5000)
        check(errors == [] and ask(sh, *want)["ok"] is True, "%s is repeated until it works" % name)
    done()


JUNK = (None, True, 7, -1, 1 << 62, 1.5, "", "x", "hello", [], [None], [7], [[]], [{}], ["nope"], [""], ["hello", 1], ["join"],
        ["join", "a", "b"], ["board"], ["list"], ["round", 1], ["cards", 1, "lease"], ["code"], ["pick", 1, "lease"],
        ["text"], ["text", "lease"], ["invite", 0], {}, {"hello": 1}, ["hello"] * 9)
VALUES = (None, True, False, 0, -1, 1 << 62, 0.5, "", "lease", "x" * 100, [], [[]], {}, {"a": [1]})


def case_junk():
    h.case("malformed requests")
    sh = boot()
    for on in (False, True):
        if on:
            begin(sh)
        bad = [v for v in JUNK if type(ask1(sh, v)) is not dict or ask1(sh, v).get("err") not in ("args", "unknown")]
        check(bad == [], "each is args or unknown (%r)" % (bad,))
        odd = []
        for op, n in (("board", 1), ("join", 1), ("list", 1), ("round", 2), ("cards", 3), ("picks", 3), ("code", 3), ("pick", 3), ("text", 2)):
            for v in VALUES:
                for at in range(n):
                    q = [op] + [1, "lease", 0][:n] if op != "text" else [op, "lease", "hint"]
                    q[1 + at] = v
                    r = ask1(sh, q)
                    if type(r) is not dict:
                        odd.append((q, r))
                if type(admin1(sh, [op, v])) is not dict:
                    odd.append(("admin", op, v))
        for verb in worker().VERBS:
            for v in VALUES:
                if verb != "stop":
                    for q in ([verb, v], [verb, v, v], [verb, v, v, v]):
                        if type(admin1(sh, q)) is not dict:
                            odd.append(q)
        check(odd == [], "no value of any type stops the worker (%r)" % (odd[:3],))
        check(admin1(sh, []) == {"err": "args"} and admin1(sh, ["nope"]) == {"err": "unknown"} and
              admin1(sh, [7]) == {"err": "unknown"} and admin1(sh, ["stop", 1]) == {"err": "args"}, "admin requests")
    check(z.occupant(WK) and state(sh)[0] == "on", "it still runs")
    done()

    h.case("tickets")
    sh = boot()
    verbs = list(worker().VERBS) + ["nope", None]
    t = ticket()
    for on in (False, True):
        if on:
            begin(sh)
        bad = []
        for x in ("%08x" % (int(t, 16) ^ 1), "", t[:7], t + "0", None, 0, [t], {}):
            for verb in verbs:
                if ask1(sh, ["admin", x, verb]) != {"err": "denied"}:
                    bad.append((x, verb))
        check(bad == [] and ask1(sh, ["admin"]) == {"err": "denied"}, "no valid ticket is denied (%r)" % (bad[:3],))
    open_app(sh, "Citizen")
    check(ask1(sh, ["admin", t, "stop"]) == {"err": "denied"} and state(sh)[0] == "on", "the ticket ends with Controls")
    done()


def ask1(sh, value):
    status, out = wait(sh, send(value))
    return out if status == ipc.OK else status


def admin1(sh, rest):
    return ask1(sh, ["admin", ticket()] + rest)


def case_life():
    h.case("clients that vanish, and a client that is held")
    sh = boot()
    a, b = begin(sh)
    want = answer(sh, a, "lease")
    cs().step, real = lambda sh: None, cs().step
    send(want)
    run(sh, 20)
    press(sh, HOME)
    check(select(sh, "clock"), "listed")
    press(sh, A)
    run(sh, 20)
    check(z.modules(FG)["main"].OUT and saved(sh) == {}, "the client was replaced with its request under way")
    cs().step = real
    run(sh, 100)
    check(z.occupant(WK) and saved(sh) == {"Ada": ["lease"]}, "the award is saved")
    open_app(sh, "Citizen")
    r = hello(sh)
    check(r["state"] == "on" and r["players"] == [[a, "Ada", 10], [b, "Bob", 0]], "the next client finds the sessions (%r)" % (r,))
    check(ask(sh, *want) == {"ok": True, "new": False, "points": 10, "flag": "CTF{four_messages_one_xid}"}, "and the award")
    q = send(answer(sh, b, "lease"))
    z.run(6)
    press(sh, HOME)
    check(z.phase(FG) == 3, "HOME holds the client")
    run(sh, 5000)
    check(saved(sh)["Bob"] == ["lease"] and q[3] is None, "the award does not wait for it")
    open_app(sh, "Citizen")
    check(wait(sh, q)[1]["new"] is True, "the answer does")
    done()

    h.case("a full event queue, and events that come twice")
    sh = boot("ctf", "ctf", 0)
    real, full = z.post, [6]

    def post(slot, gen, kind, arg):
        if kind == 0x4230 and slot == WK:
            if full[0]:
                full[0] -= 1
                return FULL
            real(slot, gen, kind, arg)
            real(slot, gen, 0x4220, 1)  # the wearer's profile, and the network
            real(slot, gen, 0x4E10, 0)
        return real(slot, gen, kind, arg)

    z.post = post
    try:
        run(sh, 200)
        check(state(sh) == ("off", ""), "the worker loads")
        w = worker().W
        a, b = begin(sh)
        full[0] = 3
        check(solve(sh, a, "lease")["new"] is True and solve(sh, b, "cache", "pick")["points"] == 15, "and plays")
        for i in range(12):
            real(WK, z.occupant(WK), 0x4230, i % 5)
        run(sh, 50)
        check(state(sh)[0] == "on" and worker().W is w and w.jobs == [], "stray events change nothing")
        check(solve(sh, a, "route")["points"] == 30, "it still plays")
    finally:
        z.post = real
    done()

    h.case("the settings change over USB")
    sh = boot()
    a, b = begin(sh)
    solve(sh, a, "lease")
    press(sh, HOME)
    check(select(sh, "USB disk mode"), "listed")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    check(looks == [], "nothing was looked at on the way (%r)" % (looks,))
    h.down()
    k.disk_boot()
    usb(document(mode="phone", challenges=[{"id": "route", "points": 1}]))
    zdc._sim_eject()
    h.down()
    sh = k.shell()
    run(sh, 100)
    r = hello(sh)
    check((r["state"], r["mode"], r["players"]) == ("off", "phone", []), "the new file is read, and no game starts by itself (%r)" % (r,))
    check(admin(sh, "start") == {"err": "season"}, "the season keeps its rules")
    run(sh, 10000)
    check(state(sh) == ("off", ""), "it stays off")
    done()

    h.case("quiesce, and what the log says")
    sh = boot()
    a, b = begin(sh)
    t = ticket()
    Failing("award", EIO)
    solve(sh, a, "lease")
    q = send(answer(sh, b, "lease"))
    check(sh.quiesce(), "the worker stops at once")
    sh.start_defaults()
    run(sh, 100)
    check(state(sh) == ("off", "") and worker().W.game is None, "and starts without a game")
    check(z.occupant(WK), "it runs")
    logged = "\n".join(sh.logged.lines + printed).lower()
    check(not [s for s in (t, "ada", "bob", "hamburg", "parceldesk", "ctf.example") if s in logged], "no nickname, ticket or setting is logged")
    check(z.operations(WK) == 2, "two operation entries: the service and one timer (%d)" % z.operations(WK))
    done()


def case_sizes():
    h.case("the largest messages")
    long = "Z" * 16
    site = "https://" + "a" * 50 + ".example.org/"
    site += "b" * (79 - len(site)) + "/"
    sh = boot(json=document(mode="phone", season="s" * 24, site=site, ssid="W" * 32,
                            challenges=[{"id": i, "points": 100} for i in IDS]))
    check(len(site) == 80, "the longest site")
    sizes = {}

    def size(kind, r):
        check(type(r) is dict and "err" not in r, "%s (%r)" % (kind, r))
        sizes[kind] = max(sizes.get(kind, 0), ipc._size(r, 0, []))
        return r

    size("get", admin(sh, "get"))
    size("site", admin(sh, "site"))
    size("ready", admin(sh, "ready"))
    size("start", admin(sh, "start"))
    a = size("join", ask(sh, "join", long))["sid"]
    b = ask(sh, "join", "Y" * 16)["sid"]
    size("list", ask(sh, "list", a))
    size("invite", ask(sh, "invite"))
    for id in PHONE:
        size("round", ask(sh, "round", a, id))
        size("text", ask(sh, "text", id, "hint"))
        size("text", ask(sh, "text", id, "lesson"))
        size("solve", solve(sh, a, id))
        solve(sh, b, id)
    worker().W.why = "w" * 52
    size("hello", hello(sh))
    worker().W.game.reload({"rules": None, "players": [["%016d" % i, ["lease"]] for i in range(9)]})
    r = size("board", ask(sh, "board", 2))
    check(len(r.get("rows", ())) == 5, "five rows")
    # The longest pages of many rounds: the worker sends them as they are.
    for seed in range(60):
        for id in PHONE:
            for lines in rounds.cards(id, seed):
                check1(len(lines) <= 8 and max([len(s) for s in lines]) <= 26, "cards")
                sizes["cards"] = max(sizes.get("cards", 0), ipc._size({"n": 3, "lines": lines}, 0, []))
            for prompt, labels in rounds.picks(id, seed):
                check1(len(prompt) <= 52 and len(labels) <= 8 and max([len(s) for s in labels]) <= 26, "picks")
                sizes["picks"] = max(sizes.get("picks", 0), ipc._size({"n": 4, "prompt": prompt, "labels": labels}, 0, []))
    # What the contract allows at most, also where this version sends less.
    sizes["cards bound"] = ipc._size({"n": 3, "lines": ["x" * 26] * 8}, 0, [])
    sizes["picks bound"] = ipc._size({"n": 4, "prompt": "x" * 52, "labels": ["x" * 26] * 8}, 0, [])
    sizes["text bound"] = ipc._size({"text": "x" * 240}, 0, [])
    sizes["ready bound"] = ipc._size({"rows": [["x" * 12, True, "x" * 26]] * 6}, 0, [])
    sizes["invite bound"] = ipc._size({"on": True, "qr": "x" * 120, "line": "x" * 52}, 0, [])
    worker().STOPPED["why"] = "w" * 52
    size("stop", admin(sh, "stop"))
    print("sizes: " + ", ".join(["%s %d" % x for x in sorted(sizes.items(), key=lambda x: -x[1])]))
    check(max(sizes.values()) <= ipc.MSG_MAX, "every reply fits %d bytes" % ipc.MSG_MAX)
    done()


def check1(ok, what):
    if not ok:
        check(False, what)


def case_mailbox():
    h.case("a store with a mailbox")
    sh = boot("ctf", "ctf", 0)
    sh.step()
    limits = []
    real = store().mail_limit

    def mail_limit(accept, capacity):
        limits.append((accept, capacity))
        return real(accept, capacity)

    store().mail_limit = mail_limit
    run(sh, 100)
    check(state(sh) == ("off", "") and limits == [], "nothing before the game")
    a, b = begin(sh)
    run(sh, 50)
    check(limits == [(True, 50)], "the limits of the settings go to it at the start (%r)" % (limits,))
    admin(sh, "accept", False)
    run(sh, 50)
    check(limits == [(True, 50), (False, 50)] and worker().W.jobs == [], "and a change of accept (%r)" % (limits,))
    check(tuple(store()._mail) == (False, 50), "the store has taken them (%r)" % (store()._mail,))
    check(solve(sh, a, "lease")["new"] is True, "the game goes on")
    done()


def case_no_mailbox():
    h.case("a store without a mailbox")
    sh = boot("ctf", "ctf", 0)
    sh.step()
    real = cs().Store.mail_limit
    del cs().Store.mail_limit
    try:
        run(sh, 100)
        a, b = begin(sh)
        run(sh, 50)
        check(solve(sh, a, "lease")["new"] is True and worker().W.jobs == [], "the game needs no mailbox")
    finally:
        cs().Store.mail_limit = real
    done()


def case_taken():
    h.case("another service has the name")
    real = ipc.register
    ipc.register = lambda name, handler: ipc.BUSY if name == "ctf" else real(name, handler)
    try:
        sh = boot()
    finally:
        ipc.register = real
    check(z.occupant(WK) == 0 and hello(sh) == ipc.MISSING, "a taken name ends the worker (%r)" % (sh.worker_note,))
    done()


def case_random():
    h.case("the seeds are random")
    boot()
    seen = [draws[0]() for _ in range(32)]
    check(len(set(seen)) == 32 and 0 <= min(seen) and 1 << 24 < max(seen) < 1 << 32, "numbers of 32 bits, all different")
    done()


def play(cases, name):
    """Runs the functions called case_, the game first."""
    only = sys.argv[4:]
    for case in sorted([n for n in cases if n.startswith("case_")], key=lambda n: (n != "case_game", n)):
        if not only or case[5:] in only:
            try:
                cases[case]()
            except Exception as e:  # noqa: BLE001 - an answer without the key, say
                sys.print_exception(e)
                check(False, "%s was cut short: %r" % (case, e))
                del looks[:]
                h.down()
    h.finish(name)


if __name__ == "__main__":  # test_web.py uses the helpers
    play(globals(), "test_worker")
