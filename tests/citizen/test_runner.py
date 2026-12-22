# SPDX-License-Identifier: Apache-2.0
#
# Packet Runner acceptance tests. They use no unittest, so the same file runs
# on CPython and on MicroPython's unix port, from the repository root:
#   python3 tests/citizen/test_runner.py
#   micropython tests/citizen/test_runner.py
import sys


class Cart:
    BG, FG, GREEN, GOLD = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

    def __init__(self):
        self.calls = []

    def sprite(self, board, x, y):
        self.calls.append((x, y))
        board.fill(x, y, 7, 7, self.GREEN)


class Board:
    """Accepts what _zeniba_board accepts, and nothing else."""

    WIDTH, HEIGHT = 160, 120

    def __init__(self):
        self.px = [None] * (160 * 120)
        self.texts = []

    def fill(self, x, y, w, h, color):
        for v in (x, y, w, h, color):
            assert type(v) is int
        assert -32768 <= x <= 32767 and -32768 <= y <= 32767
        assert 0 <= w <= 32767 and 0 <= h <= 32767 and 0 <= color <= 0xFFFF
        for row in range(max(0, y), min(120, y + h)):
            for col in range(max(0, x), min(160, x + w)):
                self.px[row * 160 + col] = color

    def text(self, x, y, s, scale, color):
        assert type(s) is str and 1 <= scale <= 8
        for ch in s:
            assert 32 <= ord(ch) < 127
        assert x >= 0 and x + (6 * len(s) - 1) * scale <= 160, s
        assert y >= 0 and y + 7 * scale <= 120
        self.texts.append((x, y, s, color))


here = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
sys.path.insert(0, here + "/../../apps/citizen")
cart = sys.modules["cart"] = Cart()
import runner as r

E, F, C, P = r.EMPTY, r.FIREWALL, r.CORRUPT, r.BANDWIDTH
BUTTON_C = 0x04


def game(*rows, level=1):
    """A game on a hand-made course."""
    g = r.Game(level, 1)
    g.cells = bytearray([cell for row in rows for cell in row])
    g.rows = len(rows)
    return g


def until(g, done, limit=200000):
    while not done(g):
        assert limit and not g.over, "never reached"
        g.advance(1)
        limit -= 1


def state(g):
    return (g.pos, g.lane, g.row, g.inside, g.charge, g.mult, g.best, g.score, g.shield, g.boost, g.over, bytes(g.cells))


def test_lane_bounds():
    g = game((E, E, E))
    assert g.lane == 1
    for mask, lane in ((r.UP, 0), (r.UP, 0), (r.DOWN, 1), (r.DOWN, 2), (r.DOWN, 2), (r.UP, 1)):
        g.press(mask)
        assert g.lane == lane
    assert g.result() is None


def test_ambiguous_and_foreign_presses_do_nothing():
    g = game((E, E, E))
    g.charge = 9
    before = state(g)
    single = (r.UP, r.DOWN, r.A, r.B)
    for mask in range(0x40):
        if mask not in single:
            g.press(mask)
            assert state(g) == before, mask
    assert BUTTON_C not in single


def test_empty_charge():
    for charge in range(r.SHIELD_COST):
        g = game((E, F, E))
        g.charge = charge
        g.press(r.A)
        assert not g.shield and g.charge == charge
    for charge in range(r.BOOST_COST):
        g = game((E, F, E))
        g.charge = charge
        g.press(r.B)
        assert not g.boost and g.charge == charge


def test_spending_charge():
    g = game((E, E, E))
    g.charge = 9
    g.press(r.A)
    assert g.shield and g.charge == 9 - r.SHIELD_COST
    g.press(r.A)  # already shielded: nothing spent
    assert g.charge == 9 - r.SHIELD_COST
    g.press(r.B)
    left = 9 - r.SHIELD_COST - r.BOOST_COST
    assert g.boost == r.BOOST_MS and g.charge == left
    g.advance(100)
    g.press(r.B)  # already boosting: no spending, no extension
    assert g.boost == r.BOOST_MS - 100 and g.charge == left


def test_unshielded_collision_ends_the_run():
    for cell in (F, C):
        g = game((E, cell, E), (E, E, E))
        g.advance(100000)
        won, lines = g.result()
        assert won is False
        assert g.pos // 1000 == r.RUNWAY
        assert lines[0] == "DISTANCE 12 m"
        frozen = state(g)
        for mask in (r.UP, r.DOWN, r.A, r.B):
            g.press(mask)
        g.advance(5000)
        assert state(g) == frozen


def test_shield_takes_exactly_one_hit():
    g = game((E, F, E), (E, C, E), (E, E, E))
    g.charge = r.SHIELD_COST
    g.press(r.A)
    until(g, lambda g: g.inside)
    assert not g.shield and g.result() is None
    until(g, lambda g: g.row == 1)  # the same wall does not hit twice
    g.advance(100000)
    assert g.result()[0] is False and g.row == 1

    # A second obstacle in the same row is a second collision.
    g = game((F, F, E))
    g.shield = True
    until(g, lambda g: g.inside)
    g.press(r.UP)
    assert g.result()[0] is False


def test_changing_lane_into_an_obstacle_collides():
    g = game((F, E, P))
    until(g, lambda g: g.inside)
    g.press(r.UP)
    assert g.result()[0] is False
    g = game((F, E, P))
    until(g, lambda g: g.inside)
    g.press(r.DOWN)
    assert g.result() is None and g.charge == 1
    # Once the row is behind the packet the lane is clear.
    g = game((F, E, F), (E, E, E))
    until(g, lambda g: g.row == 1)
    g.press(r.UP)
    assert g.result() is None and g.lane == 0


def test_pickups_build_and_lose_the_multiplier():
    g = game((E, P, F), (E, P, F), (E, E, F), (E, P, F), (P, E, F), (E, E, F))
    seen = []
    for row in range(1, 6):
        until(g, lambda g: g.row == row)
        seen.append((g.charge, g.mult))
    # A row without bandwidth keeps the streak. Passing bandwidth ends it.
    assert seen == [(1, 2), (2, 3), (2, 3), (3, 4), (3, 1)], seen
    assert g.best == 4
    p, w = r.PICKUP_POINTS, r.ROW_POINTS
    assert g.score == p * (1 + 2 + 3) + w * (2 + 3 + 3 + 4 + 1)
    g.advance(100000)
    won, lines = g.result()
    assert won is True and lines[1] == "CHARGE 3  BEST MULT x4"

    g = game(*[(E, P, E)] * 20)
    g.advance(1000000)
    assert g.charge == r.CHARGE_MAX and g.mult == r.MULT_MAX


def test_boost_is_faster_brief_and_worth_more():
    plain, fast = game((E, P, E), (E, E, E)), game((E, P, E), (E, E, E))
    fast.charge = r.BOOST_COST
    fast.press(r.B)
    plain.advance(r.BOOST_MS)
    fast.advance(r.BOOST_MS)
    assert fast.boost == 0 and fast.pos * 2 == plain.pos * 3
    pos = fast.pos, plain.pos
    fast.advance(10)
    plain.advance(10)
    assert fast.pos - pos[0] == plain.pos - pos[1]

    plain, fast = game((E, P, E), (E, E, E)), game((E, P, E), (E, E, E))
    for g in (plain, fast):
        until(g, lambda g: g.pos >= 119000)
    fast.boost = r.BOOST_MS
    for g in (plain, fast):
        until(g, lambda g: g.row == 1)
    assert fast.score == 2 * plain.score > 0


def test_boost_collision():
    for ms in (1, 40, 7000):
        g = game((E, F, E), (E, E, E))
        g.boost = 10000
        while g.pos < 100000:
            g.advance(1)
        for _ in range(7000 // ms):
            g.advance(ms)
        assert g.result()[0] is False and g.row == 0
    g = game((E, F, E), (E, E, E))
    g.boost, g.shield = 10000, True
    g.advance(100000)
    assert g.result()[0] is True and not g.shield


def test_delayed_frame_cannot_jump_an_obstacle():
    # One late update covers the wall, all its width and the finish.
    g = game((E, F, E), (E, E, E))
    g.advance(60000)
    assert g.result()[0] is False and g.pos // 1000 == r.RUNWAY
    # The late update also collects what it passes, in order.
    g = game((E, P, E), (E, P, E), (E, F, E))
    g.advance(60000)
    assert g.result()[0] is False and g.charge == 2 and g.row == 2


def test_any_split_of_time_gives_the_same_run():
    presses = ((900, r.UP), (2300, r.DOWN), (3000, r.A), (3100, r.B), (4700, r.DOWN), (6000, r.B), (8200, r.UP))
    for seed in range(1, 25):
        runs = []
        for step in (1, 7, 33, 250, 100000):
            g = r.Game(1 + seed % 7, seed)
            g.charge, g.shield = 9, True
            now = 0
            for at, mask in presses + ((60000, 0),):
                while now < at:
                    dt = min(step, at - now)
                    g.advance(dt)
                    now += dt
                g.press(mask)
            runs.append(state(g))
        for run in runs:
            assert run == runs[0], seed


def test_no_elapsed_time_changes_nothing():
    g = r.Game(1, 5)
    g.advance(500)
    before = state(g)
    g.advance(0)
    g.advance(-20)
    assert state(g) == before


def test_every_gap_leads_to_a_reachable_gap():
    for level in range(1, 21):
        for seed in range(150):
            cells = r.make_course(level, seed)
            assert len(cells) == 3 * r.row_count(level)
            before = (0, 1, 2)
            for i in range(0, len(cells), 3):
                open_ = [n for n in range(3) if cells[i + n] in (E, P)]
                assert 1 <= len(open_) <= 2, (level, seed, i)
                assert list(cells[i:i + 3]).count(P) <= 1
                for lane in before:
                    assert [n for n in open_ if abs(n - lane) <= 1], (level, seed, i)
                before = open_


def test_time_to_change_lane_at_full_boost():
    g = r.Game(99, 1)
    g.row = g.rows
    g.boost = 1
    assert g.speed() == r.SPEED_MAX * 3 // 2
    # Clear travel between two rows, in milliseconds.
    assert (r.SPACING * 1000 - r.CROSSING) // g.speed() >= 400


def play(level, seed, boosted, late):
    """Take an arbitrary gap in each row, one press, `late` ms after the
    previous row was cleared. Returns the game and its duration."""
    g = r.Game(level, seed)
    ms = 0
    for row in range(g.rows):
        if boosted:
            g.boost = 1000000
        g.advance(late)
        ms += late
        gaps = [n for n in range(3) if g.cells[3 * row + n] in (E, P) and abs(n - g.lane) <= 1]
        lane = gaps[(seed + row) % len(gaps)]
        if lane != g.lane:
            g.press(r.DOWN if lane > g.lane else r.UP)
        while g.row == row and not g.over:
            g.advance(20)
            ms += 20
        assert not g.over, (level, seed, row)
    while not g.over:
        g.advance(20)
        ms += 20
    return g, ms


def test_generated_levels_can_be_won():
    for level in (1, 2, 3, 5, 8, 13, 40):
        for seed in range(12):
            for boosted in (False, True):
                g, ms = play(level, seed, boosted, 400)
                won, lines = g.result()
                assert won is True
                assert 20000 <= ms <= 90000, (level, boosted, ms)
                assert len(lines) <= 3
                for line in lines:
                    assert len(line) <= 25


def test_speed_rises_gradually():
    last = 0
    for level in range(1, 30):
        g = r.Game(level, 3)
        speeds = []
        for g.row in range(g.rows + 1):
            speeds.append(g.speed())
        assert speeds[0] >= last and max(speeds) <= r.SPEED_MAX
        last = speeds[0]
        for a, b in zip(speeds, speeds[1:]):
            assert 0 <= b - a <= 1


def test_courses_repeat_and_differ():
    assert r.make_course(3, 77) == r.make_course(3, 77)
    assert r.make_course(3, 77) != r.make_course(3, 78)
    assert r.make_course(3, 77) != r.make_course(4, 77)[: 3 * r.row_count(3)]
    for seed in (0, -1, 40503, 2**31, 2**64 + 5):
        r.Game(1, seed).advance(1000)
    # The badge must generate the same course as the host.
    total = 0
    for i, cell in enumerate(r.make_course(4, 1234)):
        total = (total * 5 + cell + i) % 65521
    assert total == COURSE_SUM, total


def test_longest_result_lines():
    g = r.Game(99, 1)
    g.pos, g.charge, g.best, g.score = g.finish_at(), 9, 9, 99999
    g.end(True)
    for line in g.result()[1]:
        assert type(line) is str and len(line) <= 25


def test_draw_covers_the_screen_and_changes_nothing():
    for level in (1, 9):
        g = r.Game(level, 11)
        g.charge = 9
        while not g.over:
            g.shield = True
            if g.row % 3 == 0:
                g.press(r.B)
            before = state(g)
            board = Board()
            cart.calls = []
            g.draw(board)
            assert state(g) == before
            assert None not in board.px
            assert cart.calls[-1] == (r.PACKET_X, r.LANE_TOP + g.lane * r.LANE_H + 9)
            words = [t[2] for t in board.texts]
            for word in ("A SHIELD", "B BOOST", "C HIDE", "CHARGE %d" % g.charge, "x%d" % g.mult):
                assert word in words
            g.advance(977)
        g.draw(Board())


def test_obstacles_are_drawn_where_they_collide():
    for cell in (F, C, P):
        g = game((E, cell, E), (E, E, E), (E, E, E))
        g.advance(1000)
        board = Board()
        g.draw(board)
        x = r.PACKET_X + r.PACKET_W + (g.enter_at(0) - g.pos) // 1000
        columns = []
        for col in range(r.PACKET_X + r.PACKET_W, 160):
            for y in range(r.LANE_TOP + r.LANE_H, r.LANE_TOP + 2 * r.LANE_H - 1):
                if board.px[y * 160 + col] != cart.BG:
                    columns.append(col)
                    break
        assert columns == list(range(x, x + r.CELL_W)), (cell, columns)


COURSE_SUM = 8787

if __name__ == "__main__":
    count = 0
    for name, test in sorted(globals().items()):
        if name.startswith("test_"):
            test()
            count += 1
    print("runner: %d tests ok" % count)
