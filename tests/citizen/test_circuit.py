# SPDX-License-Identifier: Apache-2.0
#
# Host tests for apps/citizen/circuit.py. They run under CPython and under the
# MicroPython unix port, from any directory:
#
#   python3 tests/citizen/test_circuit.py
#   micropython tests/citizen/test_circuit.py
#
# "cart" is a stand-in here, so the file does not need the rest of the app.

import sys

HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
APP = HERE + "/../../apps/citizen"

A, B, C, UP, DOWN = 0x10, 0x08, 0x04, 0x02, 0x01
N, E, S, W = 1, 2, 4, 8
LEVELS = range(1, 9)
SEEDS = range(40)


class Cart:
    BG, FG, GREEN, GOLD = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

    @staticmethod
    def sprite(board, x, y):
        board.sprites.append((x, y))
        board.fill(x, y, 7, 7, Cart.GREEN)


def load():
    """Import circuit with the stand-in and leave sys.modules as it was."""
    before = sys.modules.get("cart")
    sys.modules["cart"] = Cart
    sys.path.insert(0, APP)
    try:
        import circuit
    finally:
        sys.path.pop(0)
        sys.modules.pop("circuit", None)
        if before is None:
            del sys.modules["cart"]
        else:
            sys.modules["cart"] = before
    return circuit


circuit = load()


class Board:
    """The two drawing calls of _zeniba_board, refusing anything off screen."""

    def __init__(self):
        self.pixels = [None] * (160 * 120)
        self.texts = []
        self.sprites = []

    def fill(self, x, y, w, h, color):
        for value in (x, y, w, h, color):
            assert isinstance(value, int)
        assert w > 0 and h > 0 and 0 <= color <= 0xFFFF
        assert x >= 0 and y >= 0 and x + w <= 160 and y + h <= 120
        for row in range(y, y + h):
            for at in range(row * 160 + x, row * 160 + x + w):
                self.pixels[at] = color

    def text(self, x, y, s, scale, color):
        assert 1 <= scale <= 8 and 0 <= color <= 0xFFFF
        assert all([32 <= ord(ch) < 127 for ch in s])
        width = len(s) * 6 * scale - scale
        assert x >= 0 and y >= 0 and x + width <= 160 and y + 7 * scale <= 120, s
        self.texts.append(s)
        return width

    def at(self, x, y):
        return self.pixels[y * 160 + x]


def puzzle(tiles, sources, citizens, locked=(), moves=10):
    """A hand-made 4 x 4 round. Tiles left out are empty."""
    game = circuit.Game(1, 0)
    game.tiles = [0] * 16
    for cell in tiles:
        game.tiles[cell] = tiles[cell]
    game.sources = list(sources)
    game.citizens = list(citizens)
    game.locked = list(locked)
    game.moves = moves
    game.trace()
    return game


def select(game, cell):
    row, col = divmod(cell, game.size)
    while game.row != row:
        game.press(DOWN)
    while game.col != col:
        game.press(A)


def solve(game):
    """Play the known solution with buttons only. Returns the moves spent."""
    spent = 0
    for cell in range(len(game.tiles)):
        for _ in range(game.turns_needed(cell)):
            if game.result() is not None:
                return spent
            select(game, cell)
            game.press(B)
            spent += 1
    return spent


def snapshot(game):
    return (list(game.tiles), list(game.powered), game.moves, game.row, game.col, game.result())


def check_lines(result):
    assert isinstance(result, tuple) and len(result) == 2
    won, lines = result
    assert won is True or won is False
    assert isinstance(lines, tuple) and 1 <= len(lines) <= 3
    for line in lines:
        assert len(line) <= 25
        assert all([32 <= ord(ch) < 127 for ch in line])


def test_known_solution_wins_every_size():
    sizes = set()
    for level in LEVELS:
        for seed in SEEDS:
            game = circuit.Game(level, seed)
            allowance = game.moves
            spent = solve(game)
            assert game.result() is not None and game.result()[0] is True
            assert 0 < spent < allowance
            assert game.moves == allowance - spent
            check_lines(game.result())
            sizes.add(game.size)
    assert sizes == {4, 5, 6}


def test_levels_progress():
    boards = [circuit.Game(level, 7) for level in LEVELS]
    assert [game.size for game in boards] == [4, 4, 5, 5, 6, 6, 6, 6]
    assert [len(game.sources) for game in boards] == [1, 1, 1, 2, 2, 3, 3, 3]
    assert circuit.Game(1000, 7).size == 6


def test_solution_is_one_connected_tree():
    for level in LEVELS:
        for seed in SEEDS:
            game = circuit.Game(level, seed)
            cells = game.size * game.size
            game.tiles = list(game.solution)
            game.sources = game.sources[:1]
            game.trace()
            assert all(game.powered)
            # A connected board with cells - 1 wires has no loop. Every wire
            # has two ends, so none points at an edge or a blank side.
            ends = sum([sum([tile >> bit & 1 for bit in range(4)]) for tile in game.solution])
            assert ends == 2 * (cells - 1)


def test_generated_boards_have_the_promised_parts():
    junctions = 0
    for level in LEVELS:
        for seed in SEEDS:
            game = circuit.Game(level, seed)
            assert game.citizens and game.locked
            assert len(set(game.sources)) == len(game.sources)
            assert not set(game.sources) & set(game.citizens)
            assert not set(game.locked) & set(game.citizens)
            assert len(game.locked) >= circuit.LEVELS[min(level, 6) - 1][2]
            for cell in game.locked:
                assert game.tiles[cell] == game.solution[cell]
            for cell, tile in enumerate(game.solution):
                assert tile != 15 or cell in game.locked
                junctions += tile in (7, 11, 13, 14)
    assert junctions


def test_boards_start_unsolved():
    for level in LEVELS:
        for seed in range(200):
            game = circuit.Game(level, seed)
            assert not game.solved() and game.result() is None


def test_solved_scrambles_are_rejected():
    class Unlucky(circuit.Game):
        def _rand(self, n):
            return 0  # every scramble leaves the solution in place

    for level in LEVELS:
        game = Unlucky(level, 0)
        assert not game.solved()
        assert solve(game) == 3
        assert game.result()[0] is True


def test_seed_repeats_a_board():
    first, again, other = circuit.Game(5, 11), circuit.Game(5, 11), circuit.Game(5, 12)
    assert first.tiles == again.tiles and first.sources == again.sources
    assert first.tiles != other.tiles
    for seed in (0, -1, 2**31, 2**40 + 3):
        assert circuit.Game(6, seed).size == 6


def test_cursor_wraps():
    game = circuit.Game(5, 1)
    before = game.moves
    game.press(UP)
    assert (game.row, game.col) == (5, 0)
    game.press(DOWN)
    assert (game.row, game.col) == (0, 0)
    for col in (1, 2, 3, 4, 5, 0):
        game.press(A)
        assert (game.row, game.col) == (0, col)
    assert game.moves == before


def test_other_presses_do_nothing():
    game = circuit.Game(1, 1)
    before = snapshot(game)
    for mask in (0, C, 0x20, A | B, UP | DOWN, B | C):
        game.press(mask)
        assert snapshot(game) == before


def test_rotation_is_clockwise():
    assert [circuit.turned(tile) for tile in (N, E, S, W)] == [E, S, W, N]
    game = puzzle({0: N, 15: N}, [15], [0])
    seen = []
    for _ in range(4):
        game.press(B)
        seen.append(game.tiles[0])
    assert seen == [E, S, W, N] and game.moves == 6


def test_wires_need_both_connectors():
    game = puzzle({0: E, 1: E}, [0], [1])
    assert game.powered[:2] == [True, False]
    game.tiles[1] = W
    game.trace()
    assert game.powered[:2] == [True, True]


def test_power_does_not_wrap_around_the_edge():
    game = puzzle({3: E, 4: W, 0: N, 12: S}, [3, 0], [4, 12])
    assert game.lit() == 0


def test_disconnected_loop_stays_dark():
    # A closed ring on the right, a source and its wire on the left.
    loop = {2: E | S, 3: S | W, 6: N | E, 7: N | W}
    tiles = {0: S, 4: N | E, 5: W}
    tiles.update(loop)
    game = puzzle(tiles, [0], [5, 3])
    assert [cell for cell in range(16) if game.powered[cell]] == [0, 4, 5]
    assert game.lit() == 1 and not game.solved()


def test_powered_loop_ends():
    game = puzzle({0: E | S, 1: S | W, 4: N | E, 5: N | W}, [0], [5])
    assert [cell for cell in range(16) if game.powered[cell]] == [0, 1, 4, 5]
    assert game.solved()


def test_every_source_supplies_power():
    tiles = {0: E, 1: W, 14: E, 15: W}
    game = puzzle(tiles, [0], [1, 15])
    assert game.lit() == 1 and not game.solved()
    game = puzzle(tiles, [0, 14], [1, 15])
    assert game.lit() == 2 and game.solved()


def test_win_needs_both_sources():
    game = puzzle({0: E, 1: W, 14: E, 15: S}, [0, 14], [1, 15])
    select(game, 15)
    game.press(B)
    assert game.result()[0] is True


def test_locked_tile_costs_no_move():
    game = puzzle({0: S, 1: W}, [0], [1], locked=[0], moves=1)
    before = snapshot(game)
    for _ in range(5):
        game.press(B)
    assert snapshot(game) == before


def test_final_move_wins():
    game = puzzle({0: E, 1: S}, [0], [1], moves=1)
    select(game, 1)
    game.press(B)
    assert game.moves == 0
    assert game.result() == (True, ("POWER RESTORED", "CITIZENS LIT: 1", "MOVES LEFT: 0"))


def test_final_move_loses():
    game = puzzle({0: E, 1: N}, [0], [1], moves=2)
    select(game, 1)
    game.press(B)
    assert game.result() is None
    game.press(B)
    assert game.result() == (False, ("OUT OF MOVES", "CITIZENS LIT: 0 OF 1"))
    check_lines(game.result())


def test_finished_round_ignores_presses():
    game = circuit.Game(3, 3)
    solve(game)
    before = snapshot(game)
    for mask in (UP, DOWN, A, B, C):
        game.press(mask)
    assert snapshot(game) == before


def test_draw_fills_the_screen():
    for level in (1, 3, 6, 100000):
        for seed in range(3):
            game = circuit.Game(level, seed)
            for finished in (False, True):
                if finished:
                    solve(game)
                before = snapshot(game)
                board = Board()
                game.draw(board)
                assert None not in board.pixels
                assert len(board.sprites) == len(game.citizens)
                assert str(game.moves) in board.texts
                for label in ("A COL", "B TURN", "C HIDE"):
                    assert label in board.texts
                assert snapshot(game) == before


def test_draw_marks_power_and_cursor():
    game = puzzle({0: E, 1: E | W, 2: W, 8: E, 9: W}, [0], [2, 9])
    board = Board()
    game.draw(board)
    line = 3 + 11
    # Gold without a break from the source to the ring around the citizen,
    # across both tile edges.
    for x in range(3 + 16, 3 + 48 + 7):
        assert board.at(x, line) == Cart.GOLD, x
    # The dark wire is thin and stops short of the tile edge.
    assert board.at(3 + 21, line + 48) == Cart.GREEN
    assert board.at(3 + 21, line + 47) == Cart.BG
    assert board.at(3 + 23, line + 48) == Cart.BG
    # The outline follows the cursor.
    assert board.at(3, 3) == Cart.FG and board.at(3 + 24, 3) == Cart.BG
    game.press(A)
    board = Board()
    game.draw(board)
    assert board.at(3, 3) == Cart.BG and board.at(3 + 24, 3) == Cart.FG


def test_draw_marks_locked_tiles():
    tiles = {5: N | S}
    plain, locked = Board(), Board()
    puzzle(tiles, [0], [15]).draw(plain)
    puzzle(tiles, [0], [15], locked=[5]).draw(locked)
    assert plain.pixels != locked.pixels
    assert locked.at(3 + 24 + 2, 3 + 24 + 2) == Cart.FG


def main():
    names = [name for name in sorted(globals()) if name.startswith("test_")]
    for name in names:
        globals()[name]()
        print("ok", name)
    print("%d tests passed" % len(names))


if __name__ == "__main__":
    main()
