# SPDX-License-Identifier: Apache-2.0
"""Host tests for the CTF's game rules (apps/ctf/game.py).

They need no badge. The same file runs on CPython and on the MicroPython unix
port, from any directory. A directory given as an argument replaces apps/ctf,
and a name after it runs that test alone:

  python3 tests/ctf/test_game.py [DIRECTORY [TEST]]
  micropython -X heapsize=32M tests/ctf/test_game.py

Model says what the rules are a second time, with plain sets and a clock that
does not wrap. Every order of a few calls and many random sequences with a
failing store are compared with it."""
import gc
import sys

HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
CPYTHON = sys.implementation.name == "cpython"
APP = sys.argv[1] if __name__ == "__main__" and len(sys.argv) > 1 else HERE + "/../../apps/ctf"
sys.path.insert(0, APP)
import game  # noqa: E402
import rounds  # noqa: E402
import settings  # noqa: E402

sys.path.pop(0)

M32 = 0xFFFFFFFF
IDS = ("lease", "cache", "route", "relay", "ranges", "zones")
PHONE = IDS[:3]
POINTS = {"lease": 10, "cache": 15, "route": 20, "relay": 30, "ranges": 35, "zones": 40}
WAIT = 30000
FRESH = {"rules": None, "players": []}


class Odd:
    """Equal to everything, and without a hash."""
    __hash__ = None

    def __eq__(self, other):
        return True


JUNK = (None, True, False, -1, 0, 2.0, 1 << 70, "", "x", b"lease", (), [], [[]], {}, {"a": 1}, Odd(), Odd, object())


def rules(ids=IDS):
    return [[id, POINTS[id]] for id in ids]


def config(ids=IDS, players=2, mode="hotspot"):
    return settings.Settings({
        "version": 1, "season": "hamburg-1", "mode": mode, "site": "https://game.example/", "ssid": "ParcelDesk-7",
        "channel": 1, "maxPlayers": players, "inbox": {"acceptMessages": True, "capacity": 50},
        "challenges": [{"id": id, "points": POINTS[id]} for id in ids],
    })


class Rand:
    """A small generator, the same on both Pythons."""

    def __init__(self, state):
        self.state = state * 2654435761 + 1 & M32

    def __call__(self):
        x = self.state
        x ^= x << 13 & M32
        x ^= x >> 17
        x ^= x << 5 & M32
        self.state = x
        return x

    def below(self, n):
        return (self() >> 8) % n

    def pick(self, a):
        return a[self.below(len(a))]


def new(season=FRESH, seed=1, **options):
    return game.Game(config(**options), season, Rand(seed))


known = {}


def right(id, seed, kind):
    """The right value, from rounds.py and never from the game."""
    if id not in PHONE:
        return seed
    if (id, seed) not in known:
        answer = rounds.solve(id, rounds.make(id, seed))
        known[id, seed] = {"code": rounds.code(id, seed, answer), "pick": answer}
    return known[id, seed][kind]


def wrong(id, seed, kind="code"):
    if id not in PHONE:
        return seed + 1
    if kind == "pick":
        return right(id, seed, kind)[:-1] + [9]
    value = right(id, seed, kind)
    return ("U" if value[0] != "U" else "D") + value[1:]


def solve(g, sid, id, now=0, kind="code"):
    if id not in PHONE:
        kind = "solved"
    return g.submit(sid, id, kind, right(id, g.seed(sid, id), kind), now)


def miss(g, sid, id, now=0):
    return g.submit(sid, id, "code" if id in PHONE else "solved", wrong(id, g.seed(sid, id)), now)


def score(g, sid, *ids):
    for id in ids:
        got = solve(g, sid, id)
        assert got[0] == "award" and got[2] == id, got
        g.committed(got[1], got[2])


def points(g, sid):
    return sum([p for id, p, done in g.progress(sid) if done])


# ---- sessions ----


def test_join():
    g = new()
    assert g.join("  Ada ") == (1, "Ada", 0)
    assert g.progress(1) == [[id, p, False] for id, p in rules()]
    for nick in ("", " ", "x" * 17, " " + "x" * 17, "a\tb", "a\n", "\x7f", "caf\u00e9", "\u212a") + JUNK[:7] + JUNK[9:]:
        assert g.join(nick) == "nick", nick
    assert g.join(" " * 40 + "~ !\"#$%&'()*+,-." + " " * 40) == (2, "~ !\"#$%&'()*+,-.", 0)


def test_taken_and_full():
    g = new()
    a = g.join("Ada")[0]
    assert g.join("ADA") == "taken" and g.join(" ada") == "taken"
    b = g.join("Bob")[0]
    assert g.join("Cyd") == "full"
    assert g.join("aDA") == "taken"  # says more than "full"
    assert g.end(a) is None
    c = g.join("Cyd")[0]
    assert len({a, b, c}) == 3
    g = new(players=1)
    assert g.join("Ada") == (1, "Ada", 0)
    assert g.join("Bob") == "full" and g.join("ada") == "taken"


def test_session_ids_are_never_reused():
    g = new()
    seen = [g.join("keeper")[0]]
    for n in range(50):
        seen.append(g.join("p%d" % (n % 3))[0])
        g.end(seen[-1])
    assert sorted(set(seen)) == seen and seen[0] > 0


def test_two_sessions():
    g = new()
    a, b = g.join("Ada")[0], g.join("Bob")[0]
    assert solve(g, a, "lease") == ("award", "Ada", "lease")
    assert solve(g, b, "lease") == ("award", "Bob", "lease")
    g.committed("Bob", "lease")
    assert g.progress(a)[0] == ["lease", 10, False] and g.progress(b)[0] == ["lease", 10, True]
    g.committed("Ada", "lease")
    g.end(a)
    assert solve(g, b, "route", kind="pick") == ("award", "Bob", "route")
    g.committed("Bob", "route")
    assert g.board(0, 9) == (2, [[1, "Bob", 30], [2, "Ada", 10]])


def test_stale_sessions():
    g = new()
    a = g.join("Ada")[0]
    seed = g.seed(a, "lease")
    code = right("lease", seed, "code")
    g.end(a)
    b = g.join("Ada")[0]
    for sid in (a, 0, -1, b + 1, float(b), str(b), 1 << 70) + JUNK:
        if type(sid) is int and sid == b:
            continue
        assert g.end(sid) == "sid", sid
        assert g.seed(sid, "lease") == "sid" and g.progress(sid) == "sid", sid
        assert g.submit(sid, "lease", "code", code, 0) == ("err", "sid"), sid
    assert g.progress(b)[0] == ["lease", 10, False]
    assert g.seed(b, "lease") != seed
    # True == 1, but it is not session 1.
    g = new()
    assert g.join("Ada")[0] == 1
    assert g.progress(True) == "sid" and g.progress(1.0) == "sid" and g.end(True) == "sid"


def test_points_come_back():
    g = new()
    a = g.join("Ada")[0]
    score(g, a, "lease", "zones")
    g.end(a)
    assert g.board(0, 9) == (1, [[1, "Ada", 50]])
    a, name, total = g.join(" aDA ")
    assert (name, total) == ("Ada", 50) and points(g, a) == 50
    assert solve(g, a, "lease") == ("done",)
    # And from the store, after a restart.
    g = new({"rules": rules(), "players": [["Ada", ["lease", "zones"]], ["Bob", ["cache"]]]})
    assert g.join("ADA") == (1, "Ada", 50) and g.join("bob") == (2, "Bob", 15)
    assert solve(g, 1, "zones") == ("done",) and solve(g, 1, "cache") == ("award", "Ada", "cache")


def test_the_first_spelling_is_kept():
    g = new()
    a = g.join("Ada")[0]
    g.end(a)
    a, name, total = g.join("ADA")
    assert name == "Ada"
    assert solve(g, a, "lease") == ("award", "Ada", "lease")
    g.end(a)
    g.committed("ADA", "lease")
    assert g.board(0, 9) == (1, [[1, "Ada", 10]])


def test_idle_nicknames_are_bounded():
    g = new()
    kept = g.join("Ada")[0]
    score(g, g.join("Scorer")[0], "lease")
    g.end(2)
    waiting = g.join("Waiter")[0]
    assert solve(g, waiting, "route")[0] == "award"
    g.end(waiting)
    miss(g, kept, "cache")
    for n in range(200):
        g.end(g.join("p%d" % n)[0])
        assert len(g._players) <= 3 + 16, len(g._players)
    assert g.join("ada") == "taken" and g.progress(kept)[1] == ["cache", 15, False]
    b, name, total = g.join("scorer")
    assert (name, total) == ("Scorer", 10)
    g.end(b)
    b, name, total = g.join("waiter")
    assert name == "Waiter" and solve(g, b, "route") == ("err", "busy")


def test_what_is_forgotten():
    g = new()
    a = g.join("Ada")[0]
    for n in range(3):
        miss(g, a, "lease")
    g.end(a)
    for n in range(15):
        g.end(g.join("p%d" % n)[0])
    assert len(g._players) == 16
    a, name, total = g.join("ADA")
    assert name == "Ada" and solve(g, a, "lease") == ("wait", WAIT)
    g.end(a)
    # One new nickname more, and all of them go. One that is refused does not count.
    b, c = g.join("p0")[0], g.join("p1")[0]
    g._players["p15"] = game.Player("p15")
    g._players["p16"] = game.Player("p16")
    for nick, code in (("p17", "full"), ("P0", "taken"), (" ", "nick")):
        assert g.join(nick) == code and len(g._players) == 18, nick
    del g._players["p15"], g._players["p16"]
    g.end(b), g.end(c)
    g.end(g.join("p15")[0])
    assert list(g._players) == ["p15"]
    a, name, total = g.join("ADA")
    assert name == "ADA" and miss(g, a, "lease") == ("wrong",)


def test_a_call_that_failed():
    # A name that is gone and a class that raises stand for memory that runs
    # out while the reply or the session is made.
    def fails(fn, *args):
        try:
            fn(*args)
        except (AttributeError, KeyError, MemoryError):
            return True

    def boom(player):
        raise MemoryError

    g = new()
    g.end(g.join("Ada")[0])
    p, session = g._players["ada"], game.Session
    del p.name
    assert fails(g.join, "Ada")
    p.name = "Ada"
    game.Session = boom
    try:
        assert fails(g.join, "Ada") and fails(g.join, "Bob")
    finally:
        game.Session = session
    assert g.join("Ada") == (2, "Ada", 0) and g.join("Bob") == (3, "Bob", 0)
    g.seed(2, "lease")
    del p.name
    assert fails(solve, g, 2, "lease")
    p.name = "Ada"
    assert solve(g, 2, "lease") == ("award", "Ada", "lease")
    # An award that is not in the rules, which the store never returns.
    assert fails(g.reload, {"rules": rules(), "players": [["Eve", ["bogus"]]]})
    assert g.board(0, 9) == (0, [])


# ---- submissions ----


def test_seeds():
    g = new()
    a, b = g.join("Ada")[0], g.join("Bob")[0]
    seeds = [g.seed(sid, id) for sid in (a, b) for id in IDS]
    assert len(set(seeds)) == 12 and all([type(s) is int and 0 <= s <= M32 for s in seeds])
    assert seeds == [g.seed(sid, id) for sid in (a, b) for id in IDS]
    g.end(a)
    assert g.seed(b, "lease") == seeds[6]
    # 32 bits, whatever the caller draws.
    g = game.Game(config(), FRESH, lambda: 5 << 32 | 7)
    assert g.seed(g.join("Ada")[0], "lease") == 7
    # Only on first use.
    calls = []
    g = game.Game(config(), FRESH, lambda: calls.append(1) or 0)
    a = g.join("Ada")[0]
    assert not calls
    assert g.seed(a, "lease") == g.seed(a, "lease") == 0 and len(calls) == 1


def test_two_sessions_never_share_a_seed():
    for value in (0, 7, M32):
        g = game.Game(config(), FRESH, lambda: value)
        a, b = g.join("Ada")[0], g.join("Bob")[0]
        for id in IDS:
            pair = g.seed(a, id), g.seed(b, id)
            assert pair == (value, (value + 1) & M32), pair


def test_every_way_to_solve():
    for id in IDS:
        for kind in ("code", "pick") if id in PHONE else ("solved",):
            g = new()
            a = g.join("Ada")[0]
            assert g.submit(a, id, kind, wrong(id, g.seed(a, id), kind), 0) == ("wrong",)
            assert solve(g, a, id, 0, kind) == ("award", "Ada", id)
            assert points(g, a) == 0 and g.board(0, 9) == (0, [])
            g.committed("Ada", id)
            assert points(g, a) == POINTS[id] and g.board(0, 9) == (1, [[1, "Ada", POINTS[id]]])
    g = new()
    a = g.join("Ada")[0]
    answer = tuple(right("lease", g.seed(a, "lease"), "pick"))
    assert g.submit(a, "lease", "pick", answer, 0) == ("award", "Ada", "lease")


def test_almost_right():
    for id in PHONE:
        g = new()
        a = g.join("Ada")[0]
        code, answer = [right(id, g.seed(a, id), kind) for kind in ("code", "pick")]
        almost = [("code", v) for v in (code + "U", code + " ", " " + code, code + "\n", code.lower(), code[:-1], code[1:])]
        almost += [("pick", v) for v in (answer[:-1], answer[1:], answer + [0], [0] + answer, answer + answer, answer[:1])]
        for n, (kind, value) in enumerate(almost):
            assert g.submit(a, id, kind, value, n * WAIT) == ("wrong",), (id, kind, value)


def test_order_of_errors():
    g = new(ids=("lease",))
    a = g.join("Ada")[0]
    assert g.seed(99, "zones") == "sid" and g.submit(99, "zones", None, None, 0) == ("err", "sid")
    assert g.submit(a, "zones", None, None, 0) == ("err", "off")
    assert solve(g, a, "lease")[0] == "award"
    assert g.submit(a, "lease", "code", None, 0) == ("err", "args")  # and not "busy"
    g.committed("Ada", "lease")
    assert g.submit(a, "lease", "code", None, 0) == ("err", "args")
    assert g.submit(a, "lease", "code", "", 0) == ("done",)


def test_agrees_with_rounds():
    r = Rand(5)
    for n in range(300 if CPYTHON else 60):
        g = new(seed=n)
        a = g.join("Ada")[0]
        id = PHONE[n % 3]
        seed = g.seed(a, id)
        code = "".join(["UDAB"[r.below(4)] for _ in range(6)])
        answer = [r.below(3) for _ in range(3)]
        for kind, value, ok in (
            ("code", code, rounds.check(id, seed, code)), ("pick", answer, rounds.check_answer(id, seed, answer)),
            ("code", right(id, seed, "code"), True),
        ):
            got = g.submit(a, id, kind, value, 0)
            assert got == (("award", "Ada", id) if ok else ("wrong",)), (id, seed, kind, value, got)
            g.failed("Ada", id)
        assert rounds.check(id, seed, right(id, seed, "code"))


def test_malformed_input():
    g = new()
    a = g.join("Ada")[0]
    for id in IDS:
        for value in JUNK:
            for kind in ("code", "pick", "solved", "Code") + JUNK:
                got = g.submit(a, id, kind, value, 0)
                fits = type(kind) is str and (
                    kind == "code" and type(value) is str or kind == "pick" and value in ([], ())
                    and type(value) in (list, tuple) if id in PHONE else kind == "solved" and type(value) is int)
                if not fits:
                    assert got == ("err", "args"), (id, kind, value, got)
                else:
                    assert got == ("wrong",) or got[0] == "wait", (id, kind, value, got)
    # None of these is the right answer, although they are equal to it.
    g = game.Game(config(), FRESH, lambda: 1)
    a = g.join("Ada")[0]
    assert g.submit(a, "relay", "solved", True, 0) == ("err", "args")
    assert g.submit(a, "relay", "solved", 1.0, 0) == ("err", "args")
    answer = right("cache", 1, "pick")
    assert g.submit(a, "cache", "pick", [float(n) for n in answer], 0) == ("err", "args")
    assert g.submit(a, "cache", "pick", [bool(n) if n < 2 else n for n in answer], 0) == ("err", "args")
    assert g.submit(a, "cache", "pick", answer, 0)[0] == "award"
    # Malformed input is no attempt.
    for n in range(5):
        assert g.submit(a, "lease", "code", None, 0) == ("err", "args")
    assert solve(g, a, "lease")[0] == "award"


def test_off():
    g = new(ids=("lease", "relay"))
    a = g.join("Ada")[0]
    for id in ("cache", "zones", "nothing", "Lease") + JUNK:
        assert g.seed(a, id) == "off", id
        assert g.submit(a, id, "code", "UUUUUU", 0) == ("err", "off"), id
        g.committed("Ada", id)
        g.failed("Ada", id)
    assert g.progress(a) == [["lease", 10, False], ["relay", 30, False]]
    assert g.board(0, 9) == (0, [])
    # Live rounds need the badge's own network. Their points stay.
    season = {"rules": rules(), "players": [["Ada", ["relay"]]]}
    for mode in ("offline", "phone"):
        g = new(season, mode=mode)
        a = g.join("Ada")[0]
        assert g.seed(a, "relay") == "off" and g.submit(a, "ranges", "solved", 1, 0) == ("err", "off")
        assert g.progress(a)[3] == ["relay", 30, True] and g.board(0, 9) == (1, [[1, "Ada", 30]])
        assert solve(g, a, "lease")[0] == "award"


def test_mix_ups():
    for id in IDS:
        for kind in ("code", "pick") if id in PHONE else ("solved",):
            g = new()
            a, b = g.join("Ada")[0], g.join("Bob")[0]
            mine, other = right(id, g.seed(a, id), kind), right(id, g.seed(b, id), kind)
            assert mine != other  # so chosen by the generator's start
            assert g.submit(b, id, kind, mine, 0) == ("wrong",)
            assert g.submit(a, id, kind, other, 0) == ("wrong",)
            assert g.submit(b, id, kind, other, 0) == ("award", "Bob", id)
            assert g.submit(a, id, kind, mine, 0) == ("award", "Ada", id)
    g = new()
    a = g.join("Ada")[0]
    seeds = [g.seed(a, id) for id in IDS]
    assert g.submit(a, "cache", "code", right("route", seeds[2], "code"), 0) == ("wrong",)
    assert g.submit(a, "zones", "solved", seeds[3], 0) == ("wrong",)
    # A result from before the session ended is for the old seed.
    g.end(a)
    a = g.join("Ada")[0]
    assert g.submit(a, "relay", "solved", seeds[3], 0) == ("wrong",)


def test_repeats():
    g = new()
    a = g.join("Ada")[0]
    score(g, a, "lease")
    for n in range(5):
        assert solve(g, a, "lease") == ("done",) and miss(g, a, "lease") == ("done",)
        g.committed("Ada", "lease")
        g.reload({"rules": rules(), "players": [["ADA", ["lease"]]]})
        g.failed("Ada", "lease")
    assert points(g, a) == 10 and g.board(0, 9) == (1, [[1, "Ada", 10]])


def test_rounds_are_made_once():
    calls = []
    make = rounds.make
    game.rounds.make = lambda id, seed: calls.append((id, seed)) or make(id, seed)
    try:
        g = new()
        a, b = g.join("Ada")[0], g.join("Bob")[0]
        for n in range(4):
            g.board(0, 9), g.progress(a), g.submit(a, "cache", "code", None, 0)
        assert not calls
        for n in range(4):
            for sid in (a, b):
                for id in PHONE:
                    g.submit(sid, id, "code", "", n * WAIT), g.submit(sid, id, "pick", [], n * WAIT)
        assert sorted(calls) == sorted([(id, g.seed(sid, id)) for sid in (a, b) for id in PHONE]), calls
    finally:
        game.rounds.make = make


# ---- the store ----


def test_an_award_counts_once_committed():
    g = new()
    a = g.join("Ada")[0]
    assert solve(g, a, "lease") == ("award", "Ada", "lease")
    for n in range(5):
        assert solve(g, a, "lease") == ("err", "busy") and miss(g, a, "lease") == ("err", "busy")
    assert points(g, a) == 0 and g.board(0, 9) == (0, [])
    assert solve(g, a, "route")[0] == "award"  # another challenge goes on
    g.end(a)
    b, name, total = g.join("ada")
    assert total == 0 and solve(g, b, "lease") == ("err", "busy")
    g.committed("Ada", "lease")
    assert points(g, b) == 10 and solve(g, b, "lease") == ("done",) and solve(g, b, "route") == ("err", "busy")


def test_a_late_award_counts_without_a_session():
    g = new()
    a = g.join("Ada")[0]
    solve(g, a, "lease"), solve(g, a, "cache"), solve(g, a, "route")
    g.end(a)
    b = g.join("Bob")[0]
    g.committed("Ada", "lease")
    g.failed("Ada", "cache")
    assert g.board(0, 9) == (1, [[1, "Ada", 10]]) and points(g, b) == 0
    g.reload({"rules": rules(), "players": [["Ada", ["lease", "route"]]]})
    assert g.board(0, 9) == (1, [[1, "Ada", 30]])
    a, name, total = g.join("ada")
    assert total == 30 and [d for i, p, d in g.progress(a)] == [True, False, True, False, False, False]
    assert solve(g, a, "cache") == ("award", "Ada", "cache")
    # Also for a nickname the game has never seen.
    g.committed("Cyd", "zones")
    assert g.board(0, 1) == (2, [[1, "Cyd", 40]])


def test_a_failed_award():
    g = new()
    a = g.join("Ada")[0]
    g.failed("Ada", "lease"), g.failed("Nobody", "lease"), g.failed(None, None)
    for n in range(5):  # a store that stays full is no wrong submission
        assert solve(g, a, "lease") == ("award", "Ada", "lease")
        g.failed("ADA", "lease")
    assert g.board(0, 9) == (0, []) and points(g, a) == 0
    assert solve(g, a, "lease")[0] == "award" and solve(g, a, "route")[0] == "award"
    g.failed("Ada", "route")
    assert solve(g, a, "lease") == ("err", "busy")
    g.committed("Ada", "lease")
    g.failed("Ada", "lease")
    assert points(g, a) == 10


def test_an_uncertain_award():
    # EIO, and the season has it.
    g = new()
    a = g.join("Ada")[0]
    solve(g, a, "lease")
    g.reload({"rules": rules(), "players": [["Ada", ["lease"]]]})
    assert solve(g, a, "lease") == ("done",) and points(g, a) == 10
    # The season lacks it.
    solve(g, a, "cache")
    g.reload({"rules": rules(), "players": [["Ada", ["lease"]]]})
    assert solve(g, a, "cache") == ("err", "busy")
    g.failed("Ada", "cache")
    assert solve(g, a, "cache")[0] == "award"
    # The season cannot be read for a while. Another award goes on.
    assert solve(g, a, "cache") == ("err", "busy")
    score(g, a, "route")
    g.reload({"rules": rules(), "players": [["Ada", ["lease", "cache", "route"]]]})
    assert points(g, a) == 45
    # An older reading takes nothing back.
    g.reload(FRESH)
    assert points(g, a) == 45 and g.board(0, 9) == (1, [[1, "Ada", 45]])


def test_a_full_store():
    players = [["p%d" % n, ["lease"]] for n in range(64)]
    g = new({"rules": rules(), "players": players})
    a, b = g.join("Ada")[0], g.join("P7")[0]
    for id in IDS:
        for n in range(4):
            assert solve(g, a, id) == ("award", "Ada", id)
            g.failed("Ada", id)  # ENOSPC
        assert solve(g, b, id)[0] == ("done" if id == "lease" else "award")
        g.committed("p7", id)
    assert points(g, a) == 0 and points(g, b) == 150
    total, rows = g.board(0, 2)
    assert total == 64 and rows == [[1, "p7", 150], [2, "p0", 10]]
    g.end(a)
    assert g.join("Bob")[1:] == ("Bob", 0)


def test_frozen_rules():
    ids = ("lease", "cache")
    good = {"rules": rules(ids), "players": [["Ada", ["lease"]]]}
    g = new(good, ids=ids)
    for bad in (rules(), rules(("lease",)), [["lease", 11], ["cache", 15]], [], [["cache", 15], ["lease", 10]]):
        for call in (lambda: new({"rules": bad, "players": []}, ids=ids),
                     lambda: g.reload({"rules": bad, "players": [["Eve", ["lease"]]]})):
            try:
                call()
            except ValueError as error:
                assert error.args == ("season",), error.args
            else:
                assert False, bad
    assert g.board(0, 9) == (1, [[1, "Ada", 10]])


# ---- the wait ----


def test_three_wrong_submissions():
    g = new()
    a, b = g.join("Ada")[0], g.join("Bob")[0]
    for at in (0, 10, 5000):
        assert miss(g, a, "lease", at) == ("wrong",)
    assert solve(g, a, "lease", 5000) == ("wait", WAIT)
    assert miss(g, a, "lease", 5001) == ("wait", WAIT - 1)  # does not start it again
    assert solve(g, a, "lease", 5000 + WAIT - 1) == ("wait", 1)
    assert miss(g, a, "route", 5000) == ("wrong",) and miss(g, b, "lease", 5000) == ("wrong",)
    # Three more after it.
    for n in range(3):
        assert miss(g, a, "lease", 5000 + WAIT + n) == ("wrong",)
    assert solve(g, a, "lease", 5000 + WAIT + 2) == ("wait", WAIT)
    assert solve(g, a, "lease", 5002 + 2 * WAIT)[0] == "award"
    # A solved challenge has no wait.
    for n in range(3):
        miss(g, a, "cache", 0)
    g.committed("Ada", "cache")
    assert solve(g, a, "cache", 0) == ("done",)


def test_the_wait_over_a_wrap_of_the_clock():
    for period in (1 << 30, 1 << 32, 1 << 62):
        for start in (period - 1, period - 100, period - WAIT, period - 1 - WAIT, 0):
            g = new()
            a = g.join("Ada")[0]
            for n in range(3):
                assert miss(g, a, "lease", start) == ("wrong",)
            for gone in (0, 1, 99, 100, WAIT - 1):
                assert solve(g, a, "lease", (start + gone) % period) == ("wait", WAIT - gone), (period, start, gone)
            assert solve(g, a, "lease", (start + WAIT) % period)[0] == "award", (period, start)


def test_joining_again_does_not_end_the_wait():
    g = new()
    a = g.join("Ada")[0]
    miss(g, a, "lease", 0), miss(g, a, "lease", 0)
    g.end(a)
    a = g.join("ada")[0]
    assert miss(g, a, "lease", 0) == ("wrong",)
    g.end(a)
    a = g.join("Ada")[0]
    assert solve(g, a, "lease", 10) == ("wait", WAIT - 10)
    g.end(a)
    b = g.join("Bob")[0]
    assert solve(g, b, "lease", 10)[0] == "award"
    a = g.join("Ada")[0]
    assert solve(g, a, "lease", WAIT)[0] == "award"


# ---- the leaderboard ----


def test_ranks_with_ties():
    g = new({"rules": rules(), "players": [
        ["zoe", ["lease", "cache", "route"]], ["Bob", ["relay", "cache"]], ["adam", ["lease", "ranges"]],
        ["Carl", ["cache"]], ["Zed", ["lease", "route"]], ["amy", ["relay"]], ["dora", ["lease"]]]})
    g.join("Newcomer")
    assert g.board(0, 9) == (7, [
        [1, "adam", 45], [1, "Bob", 45], [1, "zoe", 45], [4, "amy", 30], [4, "Zed", 30], [6, "Carl", 15],
        [7, "dora", 10]])
    g.committed("dora", "ranges")
    assert g.board(0, 5)[1][:4] == [[1, "adam", 45], [1, "Bob", 45], [1, "dora", 45], [1, "zoe", 45]]


def test_board_bounds():
    g = new({"rules": rules(), "players": [["p%d" % n, ["lease"]] for n in range(7)]})
    every = [[1, "p%d" % n, 10] for n in range(7)]
    for offset in (0, 1, 6, 7, 8, 1 << 40, 1 << 70):
        for limit in (0, 1, 5, 7, 1 << 40, 1 << 70):
            assert g.board(offset, limit) == (7, every[min(offset, 7):][:min(limit, 7)]), (offset, limit)
    for bad in (-1, -(1 << 70)) + JUNK:
        if type(bad) is int and bad >= 0:
            continue
        assert g.board(bad, 5) == "args" and g.board(0, bad) == "args", bad
    g.board(0, 9)[1][0][2] = 99  # the caller's own copy
    assert g.board(0, 9) == (7, every)
    assert new().board(0, 5) == (0, [])


# ---- against the model ----


class Model:
    def __init__(self):
        self.stored = set()  # (key, id) that the game knows of
        self.waiting = set()
        self.names = {}
        self.live = {}  # sid: key
        self.wrong = {}  # (key, id): times of the wrong submissions since the last wait
        self.now = 0

    def total(self, key):
        return sum([POINTS[i] for k, i in self.stored if k == key])

    def join(self, nick, slots):
        nick = nick.strip()
        if not nick or len(nick) > 16:
            return "nick"
        if nick.lower() in self.live.values():
            return "taken"
        if len(self.live) == slots:
            return "full"
        self.names.setdefault(nick.lower(), nick)
        return self.names[nick.lower()], self.total(nick.lower())

    def submit(self, sid, id, ok):
        if sid not in self.live:
            return "err", "sid"
        at = self.live[sid], id
        if at in self.stored:
            return ("done",)
        if at in self.waiting:
            return "err", "busy"
        times = self.wrong.setdefault(at, [])
        if len(times) == 3:
            if self.now < times[2] + WAIT:
                return "wait", times[2] + WAIT - self.now
            del times[:]
        if not ok:
            times.append(self.now)
            return ("wrong",)
        self.waiting.add(at)
        return "award", self.names[at[0]], id

    def settle(self, awards):
        self.stored |= awards
        self.waiting -= awards

    def season(self, awards):
        keys = sorted(set([k for k, i in awards]))
        return {"rules": rules() if awards else None,
                "players": [[self.names[k], [i for i in IDS if (k, i) in awards]] for k in keys]}

    def board(self):
        scores = [(self.names[k], self.total(k)) for k in set([k for k, i in self.stored])]
        scores.sort(key=lambda s: (-s[1], s[0].lower()))
        return len(scores), [[1 + len([1 for s in scores if s[1] > p]), n, p] for n, p in scores]

    def compare(self, g, note):
        assert g.board(0, 99) == self.board(), (note, g.board(0, 99), self.board())
        for sid in self.live:
            want = [[i, POINTS[i], (self.live[sid], i) in self.stored] for i in IDS]
            assert g.progress(sid) == want, (note, sid, g.progress(sid))


def test_every_order():
    """All sequences of the calls that can meet around one award."""
    steps = ("submit", "wrong", "end", "join", "committed", "failed", "reload with", "reload without")
    depth = 5 if CPYTHON else 4
    award = {("ada", "relay")}
    for n in range(len(steps) ** depth):
        g, m = new(), Model()
        sid = g.join("Ada")[0]
        m.join("Ada", 2)
        m.live[sid] = "ada"
        done = []
        for _ in range(depth):
            step = steps[n % len(steps)]
            n //= len(steps)
            done.append(step)
            if step == "submit" or step == "wrong":
                seed = g.seed(sid, "relay") if sid in m.live else 0
                got = g.submit(sid, "relay", "solved", seed + (step == "wrong"), 0)
                assert got == m.submit(sid, "relay", step == "submit"), (done, got)
            elif step == "end":
                assert g.end(sid) == (None if m.live.pop(sid, None) else "sid"), done
            elif step == "join":
                got, want = g.join("ADA"), m.join("ADA", 2)
                assert got == want or got[1:] == want, (done, got, want)
                if want != "taken":
                    sid = got[0]
                    m.live[sid] = "ada"
            elif step == "committed":
                g.committed("Ada", "relay")
                m.settle(award)
            elif step == "failed":
                g.failed("Ada", "relay")
                m.waiting -= award
            else:
                seen = award if step == "reload with" else set()
                g.reload(m.season(seen))
                m.settle(seen)
        m.compare(g, done)


NICKS = ("Ada", "ADA", " ada ", "Bob", "bOB", "Cyd", "dee", "Eve", "", "x" * 17)


def play(number, steps):
    """One random game with a store that fails in every way of the contract."""
    r = Rand(number)
    pool = [r() for _ in range(3)]  # few seeds, so both sessions often draw the same
    ids = [r.pick(IDS) for _ in range(3)]
    slots = 1 + r.below(2)
    make = lambda season: game.Game(config(players=slots), season, lambda: r.pick(pool))
    g, m = make(FRESH), Model()
    period = 1 << 30
    start = r.pick((0, period - 5000, period - 60000))
    flash = set()  # what the store has
    asked = []  # awards the store has not answered
    unread = []  # awards after an EIO, while the season cannot be read
    sids = [0]
    seeds = {}
    counts = {}
    for _ in range(steps):
        step = r.below(20)
        note = (number, _, step)
        if step < 3:
            nick = r.pick(NICKS)
            got, want = g.join(nick), m.join(nick, slots)
            assert got == want or got[1:] == want, (note, nick, got, want)
            if type(want) is tuple:
                assert got[0] > max(sids), note
                sids.append(got[0])
                m.live[got[0]] = nick.strip().lower()
        elif step == 3 and r.below(2):
            sid = r.pick(sids[-4:])
            assert g.end(sid) == (None if m.live.pop(sid, None) else "sid"), note
        elif step < 14:
            sid, id = r.pick(sids[-3:]), r.pick(ids)
            kind = r.pick(("code", "pick")) if id in PHONE else "solved"
            seed = g.seed(sid, id)
            if sid not in m.live:
                assert seed == "sid", note
                seed = r.pick(pool)
            else:
                assert seeds.setdefault((sid, id), seed) == seed, note
                assert not [s for s in m.live if s != sid and seeds.get((s, id)) == seed], note
            # The right value, a wrong one, or the right one of any other
            # session, which counts only if it happens to be the same.
            source = r.below(6)
            value = wrong(id, seed, kind) if source > 2 else right(id, seed, kind)
            if source == 1:
                value = right(id, r.pick([s for (_, i), s in sorted(seeds.items()) if i == id] or [seed]), kind)
            ok = value == right(id, seed, kind)
            got = g.submit(sid, id, kind, value, (start + m.now) % period)
            assert got == m.submit(sid, id, ok), (note, got)
            counts[got[0]] = counts.get(got[0], 0) + 1
            if got[0] == "award":
                asked.append((got[1].lower(), id))
        elif step < 17:
            if asked:
                at = asked.pop(r.below(len(asked)))
                name = m.names[at[0]]
                how = r.pick(("ok", "ok", "refused", "written", "lost", "unread"))
                counts[how] = counts.get(how, 0) + 1
                if how == "ok":
                    flash.add(at)
                    g.committed(name, at[1])
                    m.settle({at})
                elif how == "refused":
                    g.failed(name, at[1])
                    m.waiting.discard(at)
                else:  # EIO
                    if how == "written" or how == "unread" and r.below(2):
                        flash.add(at)
                    if how == "unread":
                        unread.append(at)
                    else:
                        g.reload(m.season(flash))
                        m.settle(flash)
                        if at not in flash:
                            g.failed(name, at[1])
                            m.waiting.discard(at)
        elif step == 17:
            if unread and r.below(2):
                g.reload(m.season(flash))
                m.settle(flash)
                for at in unread:
                    if at not in flash:
                        g.failed(m.names[at[0]], at[1])
                        m.waiting.discard(at)
                unread = []
        else:
            m.now += r.pick((1, 500, 9000, 31000))
        m.compare(g, note)
        assert m.stored <= flash, note  # never a point the store does not have
    # A restart shows the same standings, and what an EIO left open.
    m.settle(flash)
    m.live = {}
    m.compare(make(m.season(flash)), number)
    return counts


def test_random_games():
    counts = {}
    for n in range(1000 if CPYTHON else 100):
        for name, count in play(n, 150).items():
            counts[name] = counts.get(name, 0) + count
    assert not [name for name in ("award", "wrong", "wait", "done", "err", "ok", "refused", "written", "lost", "unread")
                if counts.get(name, 0) < 20], counts
    print("random games:", sorted(counts.items()))


# ---- limits ----


def full_season():
    names = ["Player number %02d" % n for n in range(64)]
    return {"rules": rules(), "players": [[name, list(IDS)] for name in names]}


def busy_game():
    """A full season and two sessions that have used every challenge."""
    g = game.Game(config(), full_season(), Rand(1))
    for nick in ("Ada", "Bob"):
        sid = g.join(nick)[0]
        for id in IDS:
            miss(g, sid, id)
    g.board(0, 5)
    return g


def test_memory():
    # On the 64-bit port. The badge's words are half as wide.
    if CPYTHON:
        return
    kept = [busy_game()] + [None] * 8
    gc.collect()
    before = gc.mem_alloc()
    for n in range(1, 9):  # several, as a few leftovers of other tests may go
        kept[n] = busy_game()
    gc.collect()
    used = (gc.mem_alloc() - before) // 8
    print("a full season and two sessions keep %d bytes" % used)
    assert 0 < used < 40 * 1024, used
    # A view asks for a page often. Only a new award sorts again.
    g = kept[0]
    gc.disable()
    before = gc.mem_alloc()
    g.board(60, 5)
    page = gc.mem_alloc() - before
    g.committed("Ada", "lease")
    before = gc.mem_alloc()
    g.board(60, 5)
    again = gc.mem_alloc() - before
    gc.enable()
    print("a page allocates %d bytes, after an award %d" % (page, again))
    assert page < 1024 and again < 24 * 1024, (page, again)


def test_file():
    with open(APP + "/game.py", "rb") as f:
        source = f.read()
    assert len(source) < 64 * 1024 and not [c for c in source if c > 126]
    lines = [line for line in source.decode().split("\n") if line.strip().startswith(("import ", "from "))]
    assert lines == ["import rounds"], lines


TESTS = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_")]


if __name__ == "__main__":
    if len(sys.argv) > 2:
        TESTS = [test for test in TESTS if test[0] == sys.argv[2]]
    failed = 0
    for name, test in TESTS:
        try:
            test()
            print("ok  ", name)
        except Exception as error:
            failed += 1
            print("FAIL", name)
            if hasattr(sys, "print_exception"):
                sys.print_exception(error)
            else:
                import traceback
                traceback.print_exc()
    print("%d tests, %d failed" % (len(TESTS), failed))
    sys.exit(1 if failed or not TESTS else 0)
