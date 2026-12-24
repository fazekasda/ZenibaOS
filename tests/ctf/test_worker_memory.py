# SPDX-License-Identifier: Apache-2.0
"""The CTF's worker (apps/ctf/worker.py) when memory runs out.

It needs no badge and no shell, only the pinned MicroPython unix port in a
build without the static buffer for exceptions, as on the badge:

  micropython -X heapsize=1M tests/ctf/test_worker_memory.py APP STORE [--time]

APP is apps/ctf and STORE the folder of zeniba_ctfstore.py. Every call of the
worker in a whole game is made with the heap filled up to a few free bytes, for
one amount after another. The worker may answer "busy" or take longer. It must
not raise, "busy" must have changed nothing, and once it has memory again the
same request has to give the reply of a game without shortage: no lost
session, award or start. The store's
own queue is used, its file work is replaced and always has memory, because
the store's tests cover the other core.

Lines that start with "figure:" differ a little from run to run: how far the
shortage was felt and what the loaded worker keeps on the heap, and with
--time how long the slowest round takes."""
import gc
import sys
import time

APP, STORE = sys.argv[1:3]
sys.path.insert(0, STORE)
sys.path.insert(0, APP)

EIO = 5
NOW = [0]
REPLIES = [None] * 8


class Zeniba:
    EXIT = object()

    @staticmethod
    def after(ms, callback, period=None):
        return 1


class Ipc:
    OK = 0

    @staticmethod
    def register(name, handler):
        return 0

    @staticmethod
    def reply(rid, value):  # as on the badge, without an allocation
        REPLIES[rid] = value
        return True


class Volumes:
    APPS_DIR = "/system/apps"


sys.modules["_zeniba"] = Zeniba
sys.modules["zeniba_ipc"] = Ipc
sys.modules["zeniba_volumes"] = Volumes

import zeniba_ctfstore as cs  # noqa: E402

import rounds  # noqa: E402 - with the worker's other modules, for the heap figure
import settings as schema  # noqa: E402

for name in ("rounds", "settings"):
    del sys.modules[name]
gc.collect()
before = gc.mem_alloc()
import worker  # noqa: E402

gc.collect()
package = gc.mem_alloc() - before

worker._ticks = lambda: NOW[0]


def document(points=10):
    return schema.dump(schema.Settings({
        "version": 1, "season": "hamburg-1", "mode": "phone", "site": "https://ctf.example.org/", "ssid": "ParcelDesk-7",
        "channel": 1, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
        "challenges": [{"id": id, "points": points} for id in schema.CHALLENGES]}))


class Disk:
    """What the store's file work would have on flash."""

    raw = document()
    rules = None
    players = {}
    fail = []  # for the next awards: None, "before" or "after" the write
    limit = None
    unread = []  # for the next reads of the settings and of the season: None or an errno


def d_settings():
    error = Disk.unread.pop(0) if Disk.unread else None
    if error:
        raise OSError(error)
    return Disk.raw, "token"


def d_save(raw, token):
    Disk.raw = raw
    return "token"


def d_season(name):
    error = Disk.unread.pop(0) if Disk.unread else None
    if error:
        raise OSError(error)
    return {"rules": Disk.rules, "players": [[n, list(ids)] for n, ids in sorted(Disk.players.items())]}


def d_award(name, rules, nick, i):
    fail = Disk.fail.pop(0) if Disk.fail else None
    if fail == "before":
        raise OSError(EIO)
    Disk.rules = rules
    ids = Disk.players.setdefault(nick, [])
    new = rules[i][0] not in ids
    if new:
        ids.append(rules[i][0])
    if fail == "after":
        raise OSError(EIO)
    return new


def d_reset(name):
    Disk.rules = None
    Disk.players.clear()


def d_limit(accept, capacity):
    Disk.limit = accept, capacity


# The mailbox's part, which the module may lack.
cs.Store.mail_limit = lambda self, *args: self._request(d_limit, *args)
cs.settings, cs.save_settings, cs.season, cs.award, cs.reset_season = d_settings, d_save, d_season, d_award, d_reset
cs._ticket[0] = "12345678"


class Shell:
    """Core 0."""

    def __init__(self):
        self.z = self
        self.events = []

    def post(self, slot, gen, kind, arg):
        self.events.append(arg)
        return 0

    def log(self, s):
        pass


# ---- the shortage ----

HOG = [None] * 4000


def fill(free):
    """Fills the heap up to one hole of about that many bytes. A collection
    makes the next search for free blocks start at the bottom, so there is one
    before the small sizes and none for every size that does not fit."""
    try:
        hole = bytearray(free) if free else None
    except MemoryError:
        gc.collect()
        low, high = 0, free  # the largest block that can still be made
        while high - low > 16:
            try:
                bytearray((low + high) // 2)
                low = (low + high) // 2
            except MemoryError:
                high = (low + high) // 2
            gc.collect()
        print("FAIL no gap of %d bytes: %d free, the largest block about %d" % (free, gc.mem_free(), low))
        raise
    gc.disable()
    n = 0
    for size in (1 << 16, 1 << 13, 1 << 10, 256, 64, 0):
        gc.collect()
        try:
            while True:  # an IndexError means that HOG is too small
                HOG[n] = bytearray(size) if size else (n,)  # one block
                n += 1
        except MemoryError:
            pass
    del hole
    gc.enable()


def rest():
    """Takes also what fill() needed for itself. This function is so small
    that its own variables are not on the heap."""
    try:
        while True:
            HOG[HOG.index(None)] = (HOG,)  # one block
    except MemoryError:
        pass


def empty():
    for i in range(len(HOG)):
        HOG[i] = None


short = [None]  # free bytes for the worker's calls, or None for all
spared = [False]  # whether requests have memory all the same


def call(fn, *args):
    if short[0] is None or spared[0] and fn is worker.on_request:
        r = fn(*args)
        if HOG[0] is not None:  # reread() filled it on the way
            empty()
        return r
    gc.collect()
    fill(short[0])
    try:
        r = fn(*args)
    finally:
        empty()
    return r


# ---- the game ----

games = [0]  # made so far
Game = worker.game.Game


def make(*args):
    g = Game(*args)
    games[0] += 1
    return g


worker.game.Game = make


def state():
    """All that a request may change and "busy" must not have: what is told to
    a client, and the counted tries. A seed that was drawn is not in it, as
    nobody has seen it yet."""
    w = worker.W
    g = w.game
    return [w.state, w.why, w.rev, w.open, w.accept, list(w.sids), list(w.names), w.scores,
            w.settings and w.settings.rules(), w.draft and schema.dump(w.draft), [j.kind for j in w.jobs if j.rid],
            g and [g._sid, sorted([(sid, s.player.name) for sid, s in g._sessions.items()]),
                   sorted([(p.name, p.live, p.points, p.done, p.waiting, sorted(p.wrong.items()))
                           for p in g._players.values() if p.live or p.done or p.wrong or p.waiting])]]


class Run:
    def __init__(self, raw=None):
        Disk.raw, Disk.rules, Disk.fail = raw or document(), None, []
        Disk.players = {}
        Disk.limit = None
        games[0] = 0
        worker.W.__init__()
        self.sh = Shell()
        self.busy = self.waits = 0
        self.store = cs.Store()
        sys.modules["zeniba_ctfstore"] = self.store
        call(worker.start, (1, 1))
        call(worker.on_event, (1, 1), cs.EV_STORE, 0)
        self.settle()

    def core0(self):
        """The shell's step, then the worker's events."""
        kept, short[0] = short[0], None
        cs.serve(self.sh, 1, self.store)
        events, self.sh.events = self.sh.events, []
        short[0] = kept
        for n in events:
            call(worker.on_event, (1, 1), cs.EV_STORE, n)

    def settle(self, rid=None):
        """Until nothing is left to do, or the request has its reply. The
        first tick is still short of memory, the others are not."""
        kept = short[0]
        for _ in range(60):
            self.core0()
            w = worker.W
            if REPLIES[rid] is not None if rid is not None else w.store and not w.jobs and not w.limits:
                short[0] = kept
                return
            NOW[0] += 1000
            self.waits += 1
            call(worker.tick, (1, 1), 1)
            short[0] = None
        raise AssertionError("the worker does not go on: %r" % (worker.W.state,))

    def ask(self, *value):
        """The reply to a request. If that is busy, it is sent again, then
        with memory."""
        value = list(value)
        kept = short[0]
        for _ in range(20):
            REPLIES[1] = None
            before = state()
            r = call(worker.on_request, (1, 1), 1, value)
            if r is Zeniba.EXIT:
                short[0] = kept
                return dict(REPLIES[1]), r
            if REPLIES[1] is None:
                self.settle(1)
            r = REPLIES[1]
            if r.get("err") != "busy":
                short[0] = kept
                return dict(r)
            self.busy += 1
            short[0] = None
            assert state() == before, "busy, but %r changed %r to %r" % (value[-2:], before, state())
            NOW[0] += 1000
            self.core0()
            worker.tick((1, 1), 1)
        raise AssertionError("busy for ever: %r" % (value,))

    def admin(self, *value):
        return self.ask("admin", "12345678", *value)


known = {}


def right(id, seed, kind):
    if (id, seed) not in known:
        n = int(seed, 16)
        answer = rounds.solve(id, rounds.make(id, n))
        known[id, seed] = {"code": rounds.code(id, n, answer), "pick": answer}
    return known[id, seed][kind]


def play():
    """A whole game. Returns every reply that has a fixed meaning."""
    numbers = [0]

    # The same number for a round however often its request failed before.
    worker.rand = lambda: rounds.mix(numbers[0])
    r = Run()
    out = []

    def note(reply):
        if type(reply) is dict:
            reply.pop("rev", None)
        out.append(reply)
        return reply

    note(r.ask("hello"))
    note(r.admin("ready"))
    note(r.admin("get"))
    note(r.admin("set", "relay", 0))
    note(r.admin("set", "ranges", 0))
    note(r.admin("set", "players", 3))  # refused, with or without memory
    note(r.admin("revert"))
    note(r.admin("revert"))  # without a draft that it would free
    note(r.admin("set", "relay", 0))
    note(r.admin("set", "ranges", 0))
    note(r.admin("save"))
    note(r.admin("reset", "hamburg-1"))
    note(r.admin("start"))
    note(r.ask("join", "Ada"))
    note(r.ask("join", "Bob"))
    note(r.ask("invite"))
    for sid in (1, 2):
        for id in rounds.PHONE:
            numbers[0] += 1
            seed = note(r.ask("round", sid, id))["seed"]
            note(r.ask("cards", sid, id, 2))
            note(r.ask("picks", sid, id, 1))
            note(r.ask("text", id, "hint"))
            if sid == 2:
                Disk.fail = {"lease": ["before"], "cache": ["after"]}.get(id, [])
            note(r.ask("code", sid, id, "XXXXXX"))
            value = right(id, seed, "code" if sid == 1 else "pick")
            reply = r.ask("code" if sid == 1 else "pick", sid, id, value)
            if Disk.fail or reply.get("err") == "store":
                r.settle()
                Disk.fail = []
                reply = r.ask("pick", sid, id, value)
            # After a write that was not acknowledged it is found, not new.
            note(reply)
    note(r.ask("list", 1))
    note(r.ask("board", 0))
    note(r.admin("open", False))
    note(r.admin("accept", False))
    note(r.admin("end", 2))
    note(r.ask("hello"))
    note(r.admin("open", True))
    note(r.ask("join", "bob"))
    r.settle()
    note(Disk.limit)
    note(sorted([(n, sorted(ids)) for n, ids in Disk.players.items()]))
    r.settle()
    w = worker.W
    assert w.jobs == [] and w.job is None and w.sids == [1, 3], (w.jobs, w.sids)
    reply, end = r.admin("stop")
    assert end is Zeniba.EXIT
    assert games[0] == 1, "%d games in one run" % games[0]
    note(reply)
    return out, r.busy, r.waits


def lose():
    """Another season turns up after an award with EIO."""
    numbers = [0]
    worker.rand = lambda: rounds.mix(numbers[0])
    r = Run()
    assert r.admin("start") == {"state": "on"}
    assert r.ask("join", "Ada")["sid"] == 1
    seed = r.ask("round", 1, "lease")["seed"]
    Disk.fail = ["before"]
    real = Disk.rules
    Disk.rules = [["lease", 99]]
    reply = r.ask("code", 1, "lease", right("lease", seed, "code"))
    # Without memory the award may still be on its way when the client asks
    # again. A game that has ended says "state".
    assert reply in ({"err": "store"}, {"err": "state"}), reply
    r.settle()
    Disk.rules = real
    w = worker.W
    assert (w.state, w.why, w.game, w.sids, w.open) == ("nostore", "other scoring rules", None, [0, 0], False), w.state
    assert r.admin("stop")[0]["sessions"] is True


def refuse():
    """A settings file with an error."""
    r = Run(document().replace(b'"id": "cache", "points": 10', b'"id": "cache", "points": 0'))
    w = worker.W
    assert (w.state, w.why, w.settings) == ("invalid", "challenges[1].points: must be 1 to 100", None), (w.state, w.why)
    assert r.admin("ready")["rows"] == [["Settings", False, "must be 1 to 100"]]


def reread():
    """The first reads fail once each, and with the error the last memory is
    gone, taken by the other core. The store gives an error only once: if the
    worker loses it, the next look says EINVAL, which would be a settings
    file that is too large."""
    real, error, taken = cs.Store.result, OSError(EIO), [0]

    def look(self, n):
        try:
            return real(self, n)
        except OSError as e:
            if e.errno != EIO:
                raise
        taken[0] += 1
        fill(0)
        return error

    def result(self, n):
        r = look(self, n)
        if r is error:
            rest()
            raise r
        return r

    cs.Store.result = result
    for errors in ([EIO], [None, EIO], [EIO, EIO, None, EIO]):
        Disk.unread, want = list(errors), taken[0] + errors.count(EIO)
        Run()
        w = worker.W
        assert taken[0] == want and (w.state, w.why) == ("off", ""), "an error of the store was lost: %r" % ((w.state, w.why),)
    cs.Store.result = real


def nothing_left():
    """A request fails with the last of the memory gone. "busy" must need none.
    The sweeps below leave that much or little by chance, so it is made here."""
    r = Run()
    real, error = worker.W.answer, MemoryError()

    def answer(rid, a):
        fill(0)
        rest()
        raise error

    worker.W.answer = answer
    REPLIES[1] = None
    value = ["hello"]
    try:
        worker.on_request((1, 1), 1, value)
    finally:
        empty()
        worker.W.answer = real
    assert REPLIES[1] == {"err": "busy"}, REPLIES[1]
    assert r.ask("hello")["state"] == "off"


def compare(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        assert x == y, "reply %d is %r and not %r" % (i, y, x)
    assert len(a) == len(b)


def full_season():
    """What a loaded worker with two sessions and a full season keeps."""
    worker.rand = lambda: rounds.mix(gc.mem_alloc())
    Disk.rules = [[id, 10] for id in schema.CHALLENGES]
    Disk.players = dict([("player number %02d" % i, list(schema.CHALLENGES)) for i in range(64)])
    worker.W.__init__()
    sys.modules.pop("zeniba_ctfstore")
    gc.collect()
    idle = gc.mem_alloc()
    season = d_season("")
    worker.W.settings = worker.W.draft = schema.Settings({
        "version": 1, "season": "hamburg-1", "mode": "phone", "site": "https://ctf.example.org/", "ssid": "ParcelDesk-7",
        "channel": 1, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
        "challenges": [{"id": id, "points": 10} for id in schema.CHALLENGES]})
    job = worker.Job("start")  # as after the season was read
    job.value = season
    worker.W.jobs.append(job)
    worker.W.job = job
    worker.W.begin(job)
    assert worker.W.state == "on" and not worker.W.jobs
    del season, job
    for nick in ("Ada", "Bob"):
        sid = worker.W.answer(1, ["join", nick])["sid"]
        for id in rounds.PHONE:
            worker.W.answer(1, ["cards", sid, id, 0])
            worker.W.answer(1, ["picks", sid, id, 0])
            worker.W.answer(1, ["code", sid, id, "X"])
    worker.W.answer(1, ["board", 0])
    gc.collect()
    return gc.mem_alloc() - idle


def slowest():
    """Milliseconds for the round that draws the longest."""
    best = []
    for id, seed in (("cache", 2340477782), ("cache", 7), ("lease", 7), ("route", 7)):
        times = []
        for _ in range(20):
            t = time.ticks_us()
            rounds.cards(id, seed)
            times.append(time.ticks_diff(time.ticks_us(), t))
        best.append("%s %d: %.2f ms" % (id, seed, min(times) / 1000))
    return ", ".join(best)


if "--time" in sys.argv:
    print("figure: rounds.cards, best of 20: " + slowest())
want, busy, waits = play()
assert busy == 0 and play() == (want, 0, waits)
lose()
refuse()
nothing_left()
reread()
# Requests and events without memory, then events alone: after a request that
# was refused, the award's own events have memory. From nothing free up to
# 1.5 KiB above the last call that failed.
for spared[0] in (False, True):
    free, last, refused, late = 0, 0, 0, 0
    while free - last < 1536:
        short[0] = free
        try:
            got, busy, ticks = play()
            lose()
            refuse()
            compare(want, got)
        except Exception:
            short[0] = None
            empty()
            print("FAIL with %d bytes free" % free)
            raise
        short[0] = None
        refused += busy
        late += ticks - waits
        if busy or ticks != waits:
            last = free
        free += 32 if free < 1024 else 96 if free < 4096 else 512  # a block of this port has 32
        assert free < 1 << 17, "never without a failure"
    assert late > 100 and (spared[0] or refused > 1000), "the shortage was not felt"
    print("figure: a game with 0 to %d bytes free%s: %d requests refused, %d ticks more, no reply differs" % (
        last, " for events" if spared[0] else "", refused, late))
kept = full_season()
print("figure: heap: %d bytes for the loaded modules, %d for a full season with two sessions" % (package, kept))
assert package + kept < 256 * 1024
print("test_worker_memory: ok")
