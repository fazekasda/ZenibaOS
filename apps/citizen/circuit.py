# SPDX-License-Identifier: Apache-2.0
#
# Circuit Breaker, one of the three Model Citizens games: turn the wire tiles
# until every citizen is connected to a power source, before the moves run out.
#
# Game holds one round and has no timers. The app shell passes it one button
# per press() and handles C itself, calls draw() and presents the frame, and
# shows result() once it is not None.

import cart

A, B, UP, DOWN = 0x10, 0x08, 0x02, 0x01

# A tile is a mask of its connectors, one bit per side in clockwise order.
NORTH, EAST, SOUTH, WEST = 1, 2, 4, 8

# (board size, sources, locked tiles) for each level. Later levels repeat the
# last entry with a new board.
LEVELS = ((4, 1, 1), (4, 1, 2), (5, 1, 3), (5, 2, 4), (6, 2, 5), (6, 3, 6))

SCRAMBLES = 8  # random scrambles tried before forcing an unsolved board

BOARD_X, BOARD_Y, BOARD_PX = 3, 3, 96
PANEL_X = 104


def turned(tile, turns=1):
    """The tile after that many 90 degree clockwise turns."""
    for _ in range(turns & 3):
        tile = (tile << 1 | tile >> 3) & 15
    return tile


class Game:
    def __init__(self, level, seed):
        self.level = level
        self._state = (seed ^ level * 7919) & 0x7FFFFFFF
        self.size, sources, locks = LEVELS[min(max(level, 1), len(LEVELS)) - 1]
        self.row = self.col = 0
        self._result = None
        self._grow()
        self._place(sources, locks)
        self._scramble()

    # Generation

    def _rand(self, n):
        self._state = (self._state * 1103515245 + 12345) & 0x7FFFFFFF
        return (self._state >> 12) % n

    def _next(self, cell, side):
        """The cell on that side, or -1 past the edge of the board."""
        n = self.size
        row, col = divmod(cell, n)
        if side == NORTH:
            return cell - n if row else -1
        if side == EAST:
            return cell + 1 if col < n - 1 else -1
        if side == SOUTH:
            return cell + n if row < n - 1 else -1
        return cell - 1 if col else -1

    def _grow(self):
        """Fill the board with one connected tree of wires, the solution."""
        cells = self.size * self.size
        tiles = [0] * cells
        first = self._rand(cells)
        active = [first]
        seen = [False] * cells
        seen[first] = True
        full = []  # tiles with three connectors, used again only if needed
        while active or full:
            pool = active or full
            # Half the time go on from the newest tile, for longer wires.
            at = len(pool) - 1 if self._rand(2) else self._rand(len(pool))
            cell = pool[at]
            sides = []
            for side in (NORTH, EAST, SOUTH, WEST):
                other = self._next(cell, side)
                if other >= 0 and not seen[other]:
                    sides.append(side)
            if not sides:
                pool.pop(at)
                continue
            side = sides[self._rand(len(sides))]
            other = self._next(cell, side)
            tiles[cell] |= side
            tiles[other] |= turned(side, 2)
            seen[other] = True
            if tiles[cell] in (7, 11, 13, 14):
                pool.pop(at)
                full.append(cell)
            active.append(other)
        self.solution = tiles

    def _place(self, sources, locks):
        """Citizens on every dead end, then sources and locks elsewhere."""
        n = self.size
        self.citizens = []
        inner = []
        for cell, tile in enumerate(self.solution):
            if tile in (NORTH, EAST, SOUTH, WEST):
                self.citizens.append(cell)
            else:
                inner.append(cell)
        self.sources = [inner[self._rand(len(inner))]]
        while len(self.sources) < sources:
            # The tile farthest from the sources placed so far.
            best = far = -1
            for cell in inner:
                near = min([abs(cell // n - s // n) + abs(cell % n - s % n) for s in self.sources])
                if near > far:
                    best, far = cell, near
            self.sources.append(best)
        # Turning a crossing changes nothing, so it must not cost a move.
        self.locked = [cell for cell in inner if self.solution[cell] == 15]
        inner = [cell for cell in inner if self.solution[cell] != 15]
        while inner and len(self.locked) < locks:
            self.locked.append(inner.pop(self._rand(len(inner))))

    def _scramble(self):
        for _ in range(SCRAMBLES):
            self.tiles = [
                tile if cell in self.locked else turned(tile, self._rand(4))
                for cell, tile in enumerate(self.solution)
            ]
            self.trace()
            if not self.solved():
                break
        else:
            # A solved tree has one wire to each citizen. Turning a citizen
            # away from it always cuts the power, and citizens are not locked.
            cell = self.citizens[0]
            self.tiles = list(self.solution)
            self.tiles[cell] = turned(self.tiles[cell])
            self.trace()
        need = 0
        for cell in range(len(self.tiles)):
            need += self.turns_needed(cell)
        self.moves = need + max(3, need // (self.size - 2))

    def turns_needed(self, cell):
        """Clockwise turns from the tile as it is to the known solution."""
        turns = 0
        while turned(self.tiles[cell], turns) != self.solution[cell]:
            turns += 1
        return turns

    # Rules

    def trace(self):
        """Follow matching connectors from every source."""
        self.powered = [False] * len(self.tiles)
        for cell in self.sources:
            self.powered[cell] = True
        todo = list(self.sources)
        while todo:
            cell = todo.pop()
            for side in (NORTH, EAST, SOUTH, WEST):
                if not self.tiles[cell] & side:
                    continue
                other = self._next(cell, side)
                if other >= 0 and not self.powered[other] and self.tiles[other] & turned(side, 2):
                    self.powered[other] = True
                    todo.append(other)

    def lit(self):
        """How many citizens have power."""
        return sum([1 for cell in self.citizens if self.powered[cell]])

    def solved(self):
        return self.lit() == len(self.citizens)

    def press(self, mask):
        if self._result is not None:
            return
        if mask == UP:
            self.row = (self.row - 1) % self.size
        elif mask == DOWN:
            self.row = (self.row + 1) % self.size
        elif mask == A:
            self.col = (self.col + 1) % self.size
        elif mask == B:
            self._rotate(self.row * self.size + self.col)

    def _rotate(self, cell):
        if cell in self.locked:
            return
        self.tiles[cell] = turned(self.tiles[cell])
        self.moves -= 1
        self.trace()
        # The last move may still win, so look for a victory first.
        if self.solved():
            lines = ("POWER RESTORED", "CITIZENS LIT: %d" % self.lit(), "MOVES LEFT: %d" % self.moves)
            self._result = (True, lines)
        elif self.moves <= 0:
            lines = ("OUT OF MOVES", "CITIZENS LIT: %d OF %d" % (self.lit(), len(self.citizens)))
            self._result = (False, lines)

    def result(self):
        return self._result

    # Drawing

    def draw(self, board):
        board.fill(0, 0, 160, 120, cart.BG)
        for cell in range(len(self.tiles)):
            self._draw_tile(board, cell)
        board.text(PANEL_X, 4, "CIRCUIT", 1, cart.GREEN)
        board.text(PANEL_X, 14, "LEVEL %d" % min(self.level, 999), 1, cart.FG)
        board.text(PANEL_X, 32, "MOVES", 1, cart.FG)
        board.text(PANEL_X, 42, "%d" % self.moves, 3, cart.GOLD)
        board.text(PANEL_X, 70, "LIT %d/%d" % (self.lit(), len(self.citizens)), 1, cart.FG)
        board.text(PANEL_X, 88, "UP/DN ROW", 1, cart.FG)
        board.fill(0, 102, 160, 1, cart.GREEN)
        board.text(6, 108, "A COL", 1, cart.FG)
        board.text(62, 108, "B TURN", 1, cart.FG)
        board.text(118, 108, "C HIDE", 1, cart.FG)

    def _draw_tile(self, board, cell):
        size = BOARD_PX // self.size
        row, col = divmod(cell, self.size)
        x = BOARD_X + col * size
        y = BOARD_Y + row * size
        mid = (size - 1) // 2
        last = size - 1
        if row == self.row and col == self.col:
            board.fill(x, y, size, 1, cart.FG)
            board.fill(x, y + last, size, 1, cart.FG)
            board.fill(x, y, 1, size, cart.FG)
            board.fill(x + last, y, 1, size, cart.FG)
        if cell in self.locked:
            for dx in (2, last - 3):
                for dy in (2, last - 3):
                    board.fill(x + dx, y + dy, 2, 2, cart.FG)
        # Powered wires are wide and reach the next tile. Dead ones are thin
        # and stop short of it, so the difference does not rest on color.
        if self.powered[cell]:
            color, gap, half = cart.GOLD, 0, 1
        else:
            color, gap, half = cart.GREEN, 1, 0
        tile = self.tiles[cell]
        wide = 2 * half + 1
        if tile & NORTH:
            board.fill(x + mid - half, y + gap, wide, mid + half + 1 - gap, color)
        if tile & EAST:
            board.fill(x + mid - half, y + mid - half, size - mid + half - gap, wide, color)
        if tile & SOUTH:
            board.fill(x + mid - half, y + mid - half, wide, size - mid + half - gap, color)
        if tile & WEST:
            board.fill(x + gap, y + mid - half, mid + half + 1 - gap, wide, color)
        if cell in self.sources:
            board.fill(x + mid - 4, y + mid - 4, 9, 9, cart.GOLD)
            board.fill(x + mid - 2, y + mid - 2, 5, 5, cart.BG)
            board.fill(x + mid - 1, y + mid - 1, 3, 3, cart.GOLD)
        elif cell in self.citizens:
            if self.powered[cell]:
                board.fill(x + mid - 5, y + mid - 5, 11, 11, cart.GOLD)
                board.fill(x + mid - 4, y + mid - 4, 9, 9, cart.BG)
            else:
                board.fill(x + mid - 3, y + mid - 3, 7, 7, cart.BG)
            cart.sprite(board, x + mid - 3, y + mid - 3)
