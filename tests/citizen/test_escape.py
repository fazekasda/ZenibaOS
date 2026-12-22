# SPDX-License-Identifier: Apache-2.0
"""Host tests for Escape the Model (apps/citizen/escape.py).

They need no badge and no other module of the app: cart is a stub. The same
file runs on CPython and on the MicroPython unix port:

  python3 tests/citizen/test_escape.py
  python3 -m unittest discover -s tests/citizen
  micropython -X heapsize=8m tests/citizen/test_escape.py
"""
import sys

_HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."


class Cart:
    BG, FG, GREEN, GOLD = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

    @staticmethod
    def sprite(board, x, y):
        board.sprites.append((x, y))
        board.fill(x, y, 7, 7, Cart.GREEN)


# Only escape sees the stub, so another test can load the real cart.
_real = sys.modules.get("cart")
sys.modules["cart"] = Cart
sys.path.insert(0, _HERE + "/../../apps/citizen")
import escape as e  # noqa: E402

sys.path.pop(0)
if _real is None:
    del sys.modules["cart"]
else:
    sys.modules["cart"] = _real

U, D, L, R = e.UP, e.DOWN, e.LEFT, e.RIGHT
SEEDS = 12


class Board:
    """Checks every call against the limits of _zeniba_board. It has no
    present(), so a draw() that calls it fails."""

    def __init__(self):
        self.fills = []
        self.texts = []
        self.sprites = []

    def fill(self, x, y, w, h, color):
        assert w > 0 and h > 0 and 0 <= x and x + w <= 160 and 0 <= y and y + h <= 120, (x, y, w, h)
        assert 0 <= color <= 0xFFFF
        self.fills.append((x, y, w, h, color))

    def text(self, x, y, s, scale, color):
        assert all(32 <= ord(c) < 127 for c in s), s
        assert 0 <= x and x + (6 * len(s) - 1) * scale <= 160 and 0 <= y and y + 7 * scale <= 120, s
        self.texts.append(s)


def game(rows, drones=(), par=0):
    g = e.Game(1, 0)
    g.map = e.Map(rows, drones, par)
    g.state = g.map.start
    return g


def play(g, *buttons):
    for button in buttons:
        g.press(button)
    return g


def tile(g):
    return g.state & 255


def phase(g):
    return (g.state >> 8) & 15


def shortest(m, emp=False):
    """A plain breadth-first search to check solve() against: the number of
    moves of the shortest escape, or None."""
    front, seen, moves = [m.start], {m.start}, 0
    while front:
        if any(m.escaped(s) for s in front):
            return moves
        ahead = []
        for s in front:
            for to in m.near[s & 255]:
                new = e.step(m, s, to) if to >= 0 else None
                if new is None or new < 0:
                    continue
                if not emp:
                    new &= ~m.emps
                if new not in seen:
                    seen.add(new)
                    ahead.append(new)
        front = ahead
        moves += 1
    return None


def test_walls_and_edges_take_no_turn():
    g = game(("S#X", "..."), ((2, 0, 0, 1, 2, 0),))
    before = g.state
    play(g, U, L, R)
    assert g.state == before and g.moves == 0 and g.result() is None
    play(g, D)
    assert tile(g) == 3 and g.moves == 1 and phase(g) == 1


def test_locked_door_takes_no_turn_and_a_key_opens_one_door():
    g = play(game(("KS.D.DX", "...####", "......."), ((0, 2, 1, 0, 3, 0),)), R)
    before = g.state
    play(g, R)
    assert g.state == before and g.moves == 1 and tile(g) == 2
    play(g, L, L, R, R)
    assert g.map.held_keys(g.state) == 1 and g.moves == 5
    play(g, R)
    assert tile(g) == 3 and g.map.held_keys(g.state) == 0 and g.moves == 6
    # The key is spent, the first door stays open and the second is locked.
    play(g, R, R)
    assert tile(g) == 4 and g.moves == 7
    play(g, L, L, R)
    assert tile(g) == 3 and g.moves == 10


def test_gate_needs_the_switch():
    g = play(game(("TS.GX",)), R)
    before = g.state
    play(g, R)
    assert g.state == before and g.moves == 1
    play(g, L, L, R, R, R)
    assert tile(g) == 3 and g.moves == 6
    # A second visit to the switch does not close the gate again.
    play(g, L, L, L, R, R, R, R)
    assert g.result()[0] is True


def test_other_input_is_ignored():
    g = game(("S..", "..X"))
    before = g.state
    play(g, 0, 0x04, U | D, L | R, R | 0x04, D | R, 0x1F, 0x20, -1)
    assert g.state == before and g.moves == 0 and g.result() is None


def test_crossing_a_drone_is_detected():
    # The drone walks left onto the citizen's tile as the citizen steps onto
    # its tile. Its cone points away, so only the crossing gives it away.
    g = game(("X.S...",), ((0, 0, 1, 0, 5, 5),))
    assert g.map.drones[0] == [3] and g.map.drones[1] == [2]
    assert g.map.watch[1][3] == 0 and g.watched()[3] == 1
    play(g, R)
    assert g.result() == (False, ("SPOTTED ON MOVE 1", "FRAGMENTS 0 OF 0"))


def test_same_move_without_the_crossing_is_safe():
    g = game(("X.S...",), ((0, 0, 1, 0, 5, 7),))
    assert g.map.drones[0] == [1] and g.map.drones[1] == [0]
    play(g, R)
    assert g.result() is None and g.moves == 1


def test_detection_comes_after_the_patrol_moves():
    rows = ("..S", ".#.", "..X")
    # Watched before the drone's turn, free after it.
    g = game(rows, ((0, 0, 0, 1, 3, 2),))
    assert g.map.watch[0][1] and not g.map.watch[1][1]
    play(g, L)
    assert tile(g) == 1 and phase(g) == 1 and g.result() is None
    # Free before, watched after.
    g = game(rows, ((0, 0, 0, 1, 3, 1),))
    assert not g.map.watch[0][1] and g.map.watch[1][1]
    play(g, L)
    assert g.result()[0] is False


def test_detected_exit_is_not_an_escape():
    rows = ("SX...",)
    drone = ((1, 0, 1, 0, 3, 1),)
    g = play(game(rows, drone), R)
    assert g.map.watch[1][1]
    assert tile(g) == 1 and g.result()[0] is False


def test_emp_turns_a_detected_exit_into_an_escape():
    g = play(game(("SEX...",), ((2, 0, 1, 0, 3, 0),)), R)
    assert g.map.charges(g.state) == 1 and g.result() is None
    assert g.map.watch[2][2]
    play(g, R)
    assert g.result()[0] is True and g.map.charges(g.state) == 0


def test_one_emp_stuns_every_sensor_for_one_turn():
    # Both drones see tile 2 after the second move.
    rows = ("SE....", "..X...")
    drones = ((3, 0, 1, 0, 3, 1), (3, 1, 1, 0, 3, 1))
    g = play(game(rows, drones), R)
    assert g.result() is None and g.map.charges(g.state) == 1
    assert all(e.Map(rows, (d,)).watch[2][2] for d in drones)
    play(g, R)
    assert g.result() is None and g.map.charges(g.state) == 0
    # The patrol did not stop, and the next detection has nothing to stop it.
    assert phase(g) == 2 and g.moves == 2
    assert g.watched()[3]
    play(g, R)
    assert g.result() == (False, ("SPOTTED ON MOVE 3", "FRAGMENTS 0 OF 0"))


def test_emp_taken_on_a_watched_tile_works_at_once():
    # Pickups come before detection.
    g = play(game(("SE...X",), ((1, 0, 1, 0, 3, 3),)), R)
    assert g.map.watch[1][1]
    assert g.result() is None and g.map.charges(g.state) == 0 and g.moves == 1


def test_exit_needs_every_fragment():
    g = play(game(("FSX.F",)), R)
    assert tile(g) == 2 and g.moves == 1 and g.result() is None
    play(g, L, L, R, R)
    assert g.result() is None
    play(g, R, R, L, L)
    assert g.result()[0] is True and g.moves == 9


def test_walls_block_the_view_and_doors_do_not():
    m = e.Map(("..#..", "S...X"), ((0, 0, 1, 0, 2, 0),))
    assert m.watch[0][1] and not m.watch[0][3]
    m = e.Map((".#..", "S..X"), ((0, 0, 1, 0, 2, 0),))
    assert [i for i in range(8) if m.watch[0][i]] == [0]
    for char in "DG":
        m = e.Map((".." + char + "..", "ST.KX"), ((0, 0, 1, 0, 2, 0),))
        assert m.watch[0][2] and m.watch[0][7]


def test_hatching_is_exact():
    # From every state that can be reached, a tile is hatched if and only if
    # the move onto it costs a charge or the round. Doors and switches that
    # the move itself opens change nothing.
    maps = [e.Map(*e.TEACHING), e.Map(*e.FALLBACK)] + [e.build(level, 7) for level in (2, 3, 4, 5, 6, 9)]
    for m in maps:
        g = e.Game(1, 0)
        g.map = m
        front, seen, hits = [m.start], {m.start}, 0
        while front and len(seen) < 3000:
            s = g.state = front.pop()
            watched = g.watched()
            for to in m.near[s & 255]:
                new = e.step(m, s, to) if to >= 0 else None
                if new is None:
                    continue
                caught = new < 0 or new >> 22 != s >> 22
                assert bool(watched[to]) == caught
                hits += caught
                if new >= 0 and new not in seen:
                    seen.add(new)
                    front.append(new)
        assert hits


def test_solver_matches_a_plain_search():
    found = lost = 0
    for level in range(2, 8):
        for seed in range(6):
            rng = e._Random(seed * 31 + level)
            rows, beats = e._draft(level, rng)
            drones = [d for d in [e._drone(rows, a, b, rng) for a, b in beats] if d]
            m = e.Map(rows, drones)
            for emp in (False, True):
                route, _ = e.solve(m, 100000, emp)
                want = shortest(m, emp)
                assert (route and len(route)) == want, (level, seed, emp, want)
                found += want is not None
                lost += want is None
    assert found > 5 and lost > 5, (found, lost)


def test_solver_uses_phase_inventory_and_switches():
    # Key, door, switch and gate in turn.
    route, _ = e.solve(e.Map(("K.S.D.T", "######.", "XG.....")), 1000)
    assert len(route) == 16
    assert e.solve(e.Map(("S.D.X",)), 1000)[0] is None
    assert e.solve(e.Map(("S.G.T.X",)), 1000)[0] is None
    # Only a charge gets past a drone in a corridor, so the route that spends
    # one is found on request and never counted as proof.
    rows, drones = ("SE.X", "##.#"), ((2, 0, 0, 1, 2, 0),)
    assert e.solve(e.Map(rows, drones), 1000)[0] is None
    route, _ = e.solve(e.Map(rows, drones), 1000, True)
    assert route == [R, R, R]
    g = play(game(rows, drones), *route)
    assert g.result()[0] is True and g.map.charges(g.state) == 0


def test_solver_stops_at_its_budget():
    m = e.Map(*e.FALLBACK)
    _, needed = e.solve(m, 100000)
    assert e.solve(m, needed)[0] is not None
    assert e.solve(m, needed - 1) == (None, needed - 1)
    assert e.solve(m, 0) == (None, 0)


def test_generation_stays_within_its_budget():
    real, spent = e.solve, []

    def counted(m, budget, emp=False):
        route, n = real(m, budget, emp)
        spent.append(n)
        return route, n

    e.solve = counted
    try:
        for level in (2, 4, 6, 9, 30):
            for seed in range(SEEDS):
                del spent[:]
                e.build(level, seed)
                assert sum(spent) <= e.BUDGET, (level, seed, sum(spent))
    finally:
        e.solve = real


def test_exhausted_budget_gives_the_fallback():
    want = e.Map(*e.FALLBACK)
    for budget in (0, 1, 50):
        m = e.build(9, 3, budget)
        assert m.cells == want.cells and m.par == want.par


def test_fixed_maps_have_the_stated_par():
    for data in (e.TEACHING, e.FALLBACK):
        m = e.Map(*data)
        assert m.par == len(e.solve(m, 100000)[0]) == shortest(m)
    m = e.Map(*e.FALLBACK)
    assert m.fragments and m.keys and m.doors and m.switches and m.emps


def test_first_level_is_always_the_teaching_map():
    want = e.Map(*e.TEACHING)
    for level, seed in ((1, 0), (1, 99), (0, 5)):
        g = e.Game(level, seed)
        assert g.map.cells == want.cells and g.level == 1


def test_complete_winning_routes():
    # Every level is finished with the buttons alone, with all charges that
    # were picked up unused, in exactly par.
    for level in range(1, 13):
        for seed in range(SEEDS if level > 1 else 1):
            g = e.Game(level, seed)
            route, _ = e.solve(g.map, 100000)
            assert len(route) == g.map.par, (level, seed)
            for button in route:
                assert g.result() is None
                g.press(button)
                assert 0 <= g.state < 1 << 30
            won, lines = g.result()
            assert won is True and g.moves == g.map.par
            assert g.score() == 100 + 25 * g.map.charges(g.state)
            assert lines[0] == "ESCAPED IN %d MOVES" % g.moves


def test_levels_get_harder():
    def drones(level):
        return max(len(e.build(level, seed).drones[0]) for seed in range(4))

    assert [drones(level) for level in (1, 2, 4, 9)] == [1, 1, 2, 4]
    small, large = e.build(2, 1), e.build(8, 1)
    assert large.w * large.h > small.w * small.h
    m = e.build(3, 1)
    assert m.emps and (m.doors or m.switches)
    m = e.build(5, 1)
    assert m.doors and m.switches


def test_seed_repeats_and_varies():
    def cells(level, seed):
        m = e.Game(level, seed).map
        return bytes(m.cells), m.drones

    assert cells(6, 11) == cells(6, 11)
    assert cells(6, 11) != cells(6, 12)
    assert cells(2, -5) == cells(2, -5)
    # The same maps on CPython and MicroPython.
    total = 0
    for level in range(2, 10):
        for c in cells(level, 1234)[0]:
            total = (total * 31 + c) % 1000003
    assert total == GOLDEN, total


GOLDEN = 232759


def test_score_rewards_short_routes_and_unused_charges():
    rows = ("SE.X", "....")
    best = play(game(rows, (), 3), R, R, R)
    assert best.result() == (True, ("ESCAPED IN 3 MOVES", "PAR 3, EMP LEFT 1", "SCORE 125"))
    detour = play(game(rows, (), 3), D, R, R, R, U)
    assert detour.score() == 96
    slow = game(rows, (), 3)
    play(slow, *([D, U] * 60))
    assert slow.score() == 0
    assert play(slow, R, R, R).score() == 35


def test_round_ends_once():
    g = play(game(("SX.",)), R)
    before, result = g.state, g.result()
    play(g, R, L)
    assert g.state == before and g.moves == 1 and g.result() == result
    # A new round shares nothing with the old one.
    assert e.Game(1, 0).result() is None and e.Game(1, 0).moves == 0


def test_result_lines_fit_the_result_screen():
    g = play(game(("SE.X",), (), 3), R, R, R)
    g.moves = 99999
    lost = play(game(("SX...",), ((1, 0, 1, 0, 3, 1),)), R)
    lost.moves = 99999
    for won, lines in (g.result(), lost.result()):
        assert won in (True, False) and isinstance(lines, tuple) and 0 < len(lines) <= 3
        for line in lines:
            assert len(line) <= 25 and all(32 <= ord(c) < 127 for c in line)


def test_draw():
    for level in (1, 2, 4, 6, 9):
        g = e.Game(level, 3)
        route, _ = e.solve(g.map, 100000)
        for button in [0] + route:
            g.press(button)
            before = g.state
            b = Board()
            g.draw(b)
            assert b.fills[0] == (0, 0, 160, 120, Cart.BG)
            assert g.state == before
            m = g.map
            left = (160 - 10 * m.w) // 2
            top = 12 + (92 - 10 * m.h) // 2
            at = tile(g)
            assert b.sprites == [(left + at % m.w * 10 + 1, top + at // m.w * 10 + 1)]
            assert b.texts[-3:] == ["A LEFT", "B RIGHT", "C HIDE"]
            # The outline of each drone's next tile.
            for i in m.drones[(phase(g) + 1) % m.period]:
                assert (left + i % m.w * 10, top + i // m.w * 10, 10, 1, Cart.FG) in b.fills


def test_draw_hatches_the_watched_tiles():
    g = game(("S....", "....X"), ((2, 0, 1, 0, 3, 0),))
    b = Board()
    g.draw(b)
    x, y, w, h = e._HATCH[0]
    color = e._blend(Cart.BG, Cart.FG)
    got = [i for i in range(10)
           if (55 + i % 5 * 10 + x, 48 + i // 5 * 10 + y, w, h, color) in b.fills]
    assert got == [i for i in range(10) if g.watched()[i]] and got


def test_notes_explain_a_refused_move_and_an_emp():
    def note(g):
        b = Board()
        g.draw(b)
        return b.texts[0]

    g = play(game(("SDX",)), R)
    assert note(g) == "DOOR NEEDS A KEY"
    assert note(play(game(("SGX.T",)), R)) == "GATE NEEDS THE SWITCH"
    assert note(play(game(("SXF",)), R)) == "EXIT NEEDS EVERY FRAGMENT"
    g = play(game(("SE...X",), ((1, 0, 1, 0, 3, 3),)), R)
    assert note(g) == "EMP USED, SENSORS STUNNED"
    g.level, g.moves, g._note = 12345, 12345, ""
    assert note(g) == "L99 ID0/0 KEY0 EMP0 T999"


TESTS = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_")]


def load_tests(loader, standard, pattern):
    import unittest
    return unittest.TestSuite([unittest.FunctionTestCase(f, description=name) for name, f in TESTS])


if __name__ == "__main__":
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
    sys.exit(1 if failed else 0)
