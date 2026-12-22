# SPDX-License-Identifier: Apache-2.0
#
# Escape the Model, a turn based puzzle for the 40C3 badge app.
#
# The shell owns the screen: it calls press() with one button, draw() when it
# wants a frame, and result() to learn whether the round has ended. This
# module never presents a frame, reads a clock or starts a timer.
#
# A turn has a fixed order. The move is checked against walls and doors, the
# tile is resolved, the drones advance, then detection is checked, and only
# then can the exit end the round. step() is the one place that knows this.
# The game and the search that validates maps both call it.
import cart

UP, DOWN, LEFT, RIGHT = _BUTTONS = 0x02, 0x01, 0x10, 0x08

FLOOR, WALL, EXIT, FRAGMENT, KEY, EMP, SWITCH, DOOR, GATE = range(9)
_LEGEND = {".": FLOOR, "S": FLOOR, "#": WALL, "X": EXIT, "F": FRAGMENT, "K": KEY,
           "E": EMP, "T": SWITCH, "D": DOOR, "G": GATE}

# A state is one int that fits a 31-bit small int on the badge:
#   bits 0-7 tile, 8-11 patrol phase, 12-21 one flag for each thing taken,
#   pressed or unlocked, 22-23 EMP charges spent.
_PHASE = 8
_FLAGS = 12
_SPENT = 22

# States expanded while generating one level, over all its attempts, and what
# building an attempt counts for. This bounds the time the constructor takes.
BUDGET = 3000
_ATTEMPT = 20
# The share of it that one more drone may use, and the drones tried per beat.
_SEARCH = 200
_TRIES = 6

TILE = 10
_TOP = 12
_AREA_H = 92

# Rows, drones as (x, y, dx, dy, length, turns ahead), and the fewest moves to escape
# without spending a charge. The tests search both maps again.
TEACHING = (("S..#..X",
             ".#.#.#.",
             ".#...#.",
             ".#.#.#.",
             "..F#..."), ((4, 0, 0, 1, 3, 1),), 18)
FALLBACK = (("...#..F#....F.X",
             ".#.#...#####...",
             "...D...#.#.....",
             "...#.#.#.#..##.",
             ".#E#T..#.#.....",
             "...#...#.#.....",
             "K..#...G.....#.",
             "##.###.#..####.",
             "S..#...#......."),
            ((0, 2, 1, 0, 3, 1), (6, 2, 0, 1, 3, 3), (14, 2, 0, 1, 3, 3)), 44)


def _ones(n):
    count = 0
    while n:
        n &= n - 1
        count += 1
    return count


class Map:
    """A city block with its patrols worked out for every phase."""

    def __init__(self, rows, drones=(), par=0):
        self.h = len(rows)
        self.w = w = len(rows[0])
        self.par = par
        size = w * self.h
        self.cells = cells = bytearray(size)
        self.marks = marks = [0] * size
        masks = [0] * 9
        flag = 1 << _FLAGS
        for i in range(size):
            char = rows[i // w][i % w]
            cells[i] = kind = _LEGEND[char]
            if char == "S":
                self.start = i
            if kind == EXIT:
                self.exit = i
            if FRAGMENT <= kind <= DOOR:
                marks[i] = flag
                masks[kind] |= flag
                flag <<= 1
        self.fragments = masks[FRAGMENT]
        self.keys = masks[KEY]
        self.emps = masks[EMP]
        self.switches = masks[SWITCH]
        self.doors = masks[DOOR]
        # Open neighbours in the order up, down, left, right, -1 for a wall.
        self.near = [(self._open(i % w, i // w - 1), self._open(i % w, i // w + 1),
                      self._open(i % w - 1, i // w), self._open(i % w + 1, i // w))
                     for i in range(size)]
        self._patrol(drones)

    def _open(self, x, y):
        if 0 <= x < self.w and 0 <= y < self.h and self.cells[y * self.w + x] != WALL:
            return y * self.w + x
        return -1

    def _patrol(self, drones):
        # Lengths are 2, 3 or 5, so the longest period is a multiple of the
        # others and one phase counter serves every drone.
        self.period = period = max([2 * (d[4] - 1) for d in drones] or [1])
        self.drones = [[] for _ in range(period)]   # tiles by phase
        self.watch = []                             # nonzero where a drone sees
        self.cross = []                             # (drone from << 8 | to)
        for phase in range(period):
            seen = bytearray(len(self.cells))
            swaps = []
            for x, y, dx, dy, length, ahead in drones:
                i = (phase + ahead) % (2 * (length - 1))
                if i >= length - 1:             # on the way back
                    x += dx * (length - 1)
                    y += dy * (length - 1)
                    dx, dy, i = -dx, -dy, i - length + 1
                x += dx * i
                y += dy * i
                self.drones[phase].append(y * self.w + x)
                swaps.append((y * self.w + x) << 8 | (y + dy) * self.w + x + dx)
                self._cone(seen, x, y, dx, dy)
            self.watch.append(seen)
            self.cross.append(swaps)

    def _cone(self, seen, x, y, dx, dy):
        # The drone's tile, the two ahead, and the second one's neighbours.
        # Walls block the view. Doors and gates are bars and never do, so no
        # move can change what the next turn's hatching promised.
        seen[y * self.w + x] = 1
        ahead = self._open(x + dx, y + dy)
        if ahead < 0:
            return
        seen[ahead] = 1
        x += 2 * dx
        y += 2 * dy
        ahead = self._open(x, y)
        if ahead < 0:
            return
        seen[ahead] = 1
        for side in (-1, 1):
            tile = self._open(x + dy * side, y + dx * side)
            if tile >= 0:
                seen[tile] = 1

    def charges(self, state):
        return _ones(state & self.emps) - (state >> _SPENT)

    def held_keys(self, state):
        return _ones(state & self.keys) - _ones(state & self.doors)

    def escaped(self, state):
        return self.cells[state & 255] == EXIT and state & self.fragments == self.fragments


def step(m, state, to):
    """Play one turn onto the open neighbour `to`.

    Returns the next state, None if a door or gate blocks the way and no turn
    passes, or ~state (negative) if a drone spotted the citizen there.
    """
    kind = m.cells[to]
    if kind == DOOR:
        if not state & m.marks[to] and m.held_keys(state) <= 0:
            return None
    elif kind == GATE and state & m.switches != m.switches:
        return None
    at = state & 255
    phase = (state >> _PHASE) & 15
    after = (phase + 1) % m.period
    state = (state >> _FLAGS << _FLAGS) | m.marks[to] | after << _PHASE | to
    if m.watch[after][to] or (to << 8 | at) in m.cross[phase]:
        if m.charges(state) <= 0:
            return ~state
        state += 1 << _SPENT
    return state


def _distances(m, goal):
    # Moves from every tile to the goal with all doors open and no drones.
    far = [-1] * len(m.cells)
    far[goal] = 0
    queue = [goal]
    for at in queue:
        for to in m.near[at]:
            if to >= 0 and far[to] < 0:
                far[to] = far[at] + 1
                queue.append(to)
    return far


def solve(m, budget, emp=False):
    """Search for the shortest escape, expanding at most `budget` states.

    Returns (route, expanded). The route is a list of buttons, or None if the
    map has no escape or the budget ran out. Without `emp` the search drops
    every charge, so a route proves that the map can be finished with all
    charges unused.

    This is A*: states are taken in the order of moves made plus the least
    that can remain. Every fragment, key and switch still has to be visited
    before the exit. A map with a key or switch it does not need would still
    get a valid route, though maybe not the shortest.
    """
    keep = -1 if emp else ~m.emps
    out = _distances(m, m.exit)
    # (flag, distance to it, distance from it to the exit)
    stops = [(m.marks[i], _distances(m, i), out[i]) for i in range(len(m.cells))
             if m.marks[i] & (m.fragments | m.keys | m.switches)]
    came = {m.start: -1}
    cost = {m.start: 0}
    ranks = [[m.start]]         # open states by moves made plus moves remaining
    rank = done = 0
    while rank < len(ranks):
        if not ranks[rank]:
            rank += 1
            continue
        if done >= budget:
            break
        state = ranks[rank].pop()
        moves = cost[state]
        if moves < 0:
            continue            # already expanded
        cost[state] = -1
        done += 1
        if m.escaped(state):
            return _route(m, came, state), done
        moves += 1
        for to in m.near[state & 255]:
            if to < 0:
                continue
            new = step(m, state, to)
            if new is None or new < 0:
                continue
            new &= keep
            if new in cost and cost[new] <= moves:
                continue
            came[new] = state
            cost[new] = moves
            total = out[to]
            for flag, near, rest in stops:
                if not new & flag and near[to] + rest > total:
                    total = near[to] + rest
            total += moves
            while len(ranks) <= total:
                ranks.append([])
            ranks[total].append(new)
    return None, done


def _route(m, came, state):
    route = []
    while came[state] >= 0:
        old = came[state]
        route.append(_BUTTONS[m.near[old & 255].index(state & 255)])
        state = old
    route.reverse()
    return route


class _Random:
    # The same sequence on the badge and on a computer.
    def __init__(self, seed):
        self.x = seed & 0x7FFFFFFF

    def below(self, n):
        self.x = (self.x * 1103515245 + 12345) & 0x7FFFFFFF
        return (self.x >> 12) % n


def _draft(level, rng):
    """One random layout as (rows, beats). Without drones it is always solvable."""
    w, h = (11, 7) if level < 4 else (13, 7) if level < 6 else (15, 9)
    grid = [["#"] * w for _ in range(h)]
    # Full height walls split the map into zones. The only way on is a door,
    # whose key lies before it, or a gate, whose switch does.
    columns = (w + 1) // 2
    if level < 3:
        parts, barriers = [columns], ""
    elif level < 5:
        first = 2 + rng.below(columns - 3)
        parts, barriers = [first, columns - first], "DG"[rng.below(2)]
    else:
        first = 2 + rng.below(columns - 5)
        second = 2 + rng.below(columns - first - 3)
        parts = [first, second, columns - first - second]
        barriers = ("DG", "GD")[rng.below(2)]
    zones = []
    left = 0
    for count in parts:
        _carve(grid, left, count, h, rng)
        zones.append([(left + 2 * cx, 2 * cy) for cx in range(count)
                      for cy in range((h + 1) // 2)])
        left += 2 * count
    grid[h - 1][0] = "S"
    zones[0].remove((0, h - 1))
    grid[0][w - 1] = "X"
    zones[-1].remove((w - 1, 0))

    def place(char, zone):
        x, y = zone.pop(rng.below(len(zone)))
        grid[y][x] = char

    for i, char in enumerate(barriers):
        grid[2 * rng.below((h + 1) // 2)][zones[i + 1][0][0] - 1] = char
        place("K" if char == "D" else "T", zones[i])
    for i in range(1 if level < 3 else 2):
        place("F", zones[-1 - i % len(zones)])
    if level > 2:
        place("E", zones[rng.below(len(zones))])

    # The zone each drone patrols, as (first column, number of room columns).
    beats = []
    for i in range(1 if level < 3 else 2 if level < 6 else 3 if level < 9 else 4):
        zone = i % len(parts)
        beats.append((2 * sum(parts[:zone]), parts[zone]))
    return ["".join(row) for row in grid], beats


def _carve(grid, left, count, h, rng):
    # A maze over the even tiles, then a few more openings, so that there is
    # usually a second way around a patrol.
    x, y = left, 0
    right = left + 2 * count - 2
    grid[y][x] = "."
    trail = [(x, y)]
    while trail:
        x, y = trail[-1]
        ways = [(dx, dy) for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0))
                if left <= x + 2 * dx <= right and 0 <= y + 2 * dy < h
                and grid[y + 2 * dy][x + 2 * dx] == "#"]
        if not ways:
            trail.pop()
            continue
        dx, dy = ways[rng.below(len(ways))]
        grid[y + dy][x + dx] = grid[y + 2 * dy][x + 2 * dx] = "."
        trail.append((x + 2 * dx, y + 2 * dy))
    for y in range(h):
        for x in range(left, right + 1):
            if x & y & 1 and grid[y][x - 1] == "#":
                continue        # never open a tile nobody can reach
            if grid[y][x] == "#" and rng.below(2) == 0:
                grid[y][x] = "."


def _drone(grid, left, count, rng):
    h = len(grid)
    for _ in range(30):
        x = left + 2 * rng.below(count)
        y = 2 * rng.below((h + 1) // 2)
        dx = rng.below(2)
        dy = 1 - dx
        if x + dx * 2 >= left + 2 * count or y + dy * 2 >= h:
            continue
        if x + h - 1 - y < 4 or x + h - 1 - (y + dy * 2) < 4:
            continue            # too close to the start
        if any(grid[y + dy * i][x + dx * i] == "#" for i in range(3)):
            continue
        return x, y, dx, dy, 3, rng.below(4)
    return None


def _holds(m, route):
    state = m.start
    for button in route:
        state = step(m, state, m.near[state & 255][_BUTTONS.index(button)])
        if state < 0 or state >> _SPENT:
            return False
    return True


def _generate(level, rng, budget):
    """A proven layout, or None once the budget is spent.

    A layout without drones always has a way out. Each drone is kept only if
    the shortest route so far still works, which costs no search, or a short
    search finds a new one. A drone never shortens a route, so the last route
    is the shortest and its length is par.
    """
    while budget > 0:
        rows, beats = _draft(level, rng)
        drones = []
        m = Map(rows, drones)
        route, spent = solve(m, budget)
        budget -= spent + _ATTEMPT
        for first, count in beats:
            for _ in range(_TRIES):
                if route is None or budget <= 0:
                    return None
                budget -= _ATTEMPT
                drone = _drone(rows, first, count, rng)
                if drone is None:
                    continue
                m = Map(rows, drones + [drone])
                if _holds(m, route):
                    break
                new, spent = solve(m, min(budget, _SEARCH))
                budget -= spent
                if new is not None:
                    route = new
                    break
            else:
                break           # no room for this drone: start over
            drones.append(drone)
        else:
            m.par = len(route)
            return m
    return None


def build(level, seed, budget=BUDGET):
    """The map for a level. Past the budget it is the known fallback."""
    if level <= 1:
        return Map(*TEACHING)
    return _generate(level, _Random(seed ^ level * 0x5851F42D), budget) or Map(*FALLBACK)


def _blend(a, b):
    return ((a & 0xF7DE) >> 1) + ((b & 0xF7DE) >> 1)


# Filled rectangles (x, y, w, h) inside a tile.
_ART = {
    FRAGMENT: ((4, 1, 2, 8), (1, 4, 8, 2), (3, 3, 4, 4)),
    KEY: ((1, 3, 4, 1), (1, 6, 4, 1), (1, 3, 1, 4), (4, 3, 1, 4), (5, 4, 4, 2), (7, 6, 1, 2)),
    EMP: ((5, 1, 2, 2), (4, 3, 2, 2), (3, 4, 5, 2), (5, 6, 2, 1), (4, 7, 2, 2)),
    DOOR: ((0, 0, 10, 2), (0, 8, 10, 2), (1, 2, 2, 6), (4, 2, 2, 6), (7, 2, 2, 6)),
    GATE: ((0, 0, 10, 1), (0, 9, 10, 1), (2, 1, 1, 8), (7, 1, 1, 8), (3, 4, 4, 2)),
}
_DRONE = ((2, 2, 6, 6), (0, 1, 3, 1), (7, 1, 3, 1), (0, 8, 3, 1), (7, 8, 3, 1))
_FRAME = ((0, 0, 10, 1), (0, 9, 10, 1), (0, 1, 1, 8), (9, 1, 1, 8))
_HATCH = ((0, 3, 2, 1), (2, 2, 1, 1), (3, 0, 1, 2), (0, 8, 2, 1), (2, 6, 2, 1), (4, 4, 2, 1),
          (6, 2, 2, 1), (8, 0, 1, 2), (5, 9, 1, 1), (6, 7, 2, 1), (8, 5, 2, 1))


def _art(board, x, y, parts, color):
    for px, py, w, h in parts:
        board.fill(x + px, y + py, w, h, color)


class Game:
    def __init__(self, level, seed):
        self.level = max(1, level)
        self.map = build(self.level, seed)
        self.state = self.map.start
        self.moves = 0
        self._note = ""
        self._won = None

    def press(self, mask):
        """Play one button. Anything but a single direction is ignored."""
        if self._won is not None or mask not in _BUTTONS:
            return
        m = self.map
        self._note = ""
        to = m.near[self.state & 255][_BUTTONS.index(mask)]
        if to < 0:
            return
        new = step(m, self.state, to)
        if new is None:
            self._note = "DOOR NEEDS A KEY" if m.cells[to] == DOOR else "GATE NEEDS THE SWITCH"
            return
        self.moves += 1
        if new < 0:
            self.state = ~new
            self._won = False
            return
        if new >> _SPENT != self.state >> _SPENT:
            self._note = "EMP USED, SENSORS STUNNED"
        self.state = new
        if m.escaped(new):
            self._won = True
        elif m.cells[to] == EXIT:
            self._note = "EXIT NEEDS EVERY FRAGMENT"

    def score(self):
        """100 for the shortest escape, less for detours, 25 for each charge left."""
        if not self._won:
            return 0
        detour = max(0, self.moves - self.map.par)
        return max(10, 100 - 2 * detour) + 25 * self.map.charges(self.state)

    def result(self):
        if self._won is None:
            return None
        m = self.map
        if self._won:
            return True, ("ESCAPED IN %d MOVES" % self.moves,
                          "PAR %d, EMP LEFT %d" % (m.par, m.charges(self.state)),
                          "SCORE %d" % self.score())
        return False, ("SPOTTED ON MOVE %d" % self.moves,
                       "FRAGMENTS %d OF %d" % (_ones(self.state & m.fragments),
                                               _ones(m.fragments)))

    def watched(self):
        """The tiles where a move made now would be detected, a flag for each."""
        m = self.map
        phase = (self.state >> _PHASE) & 15
        tiles = bytearray(m.watch[(phase + 1) % m.period])
        for swap in m.cross[phase]:
            if swap & 255 == self.state & 255:
                tiles[swap >> 8] = 1
        return tiles

    def draw(self, board):
        m = self.map
        state = self.state
        board.fill(0, 0, 160, 120, cart.BG)
        if self._note:
            board.text(3, 2, self._note, 1, cart.GOLD)
        else:
            board.text(3, 2, "L%d ID%d/%d KEY%d EMP%d T%d" % (
                min(self.level, 99), _ones(state & m.fragments), _ones(m.fragments),
                m.held_keys(state), m.charges(state), min(self.moves, 999)), 1, cart.FG)
        left = (160 - m.w * TILE) // 2
        top = _TOP + (_AREA_H - m.h * TILE) // 2
        phase = (state >> _PHASE) & 15
        watched = self.watched()
        wall = _blend(cart.BG, cart.GREEN)
        hatch = _blend(cart.BG, cart.FG)
        board.fill(left - 1, top - 1, m.w * TILE + 2, m.h * TILE + 2, wall)
        for i in range(len(m.cells)):
            kind = m.cells[i]
            if kind == WALL:
                continue
            x = left + i % m.w * TILE
            y = top + i // m.w * TILE
            board.fill(x, y, TILE, TILE, cart.BG)
            if watched[i]:
                _art(board, x, y, _HATCH, hatch)
            if kind == EXIT:
                ready = state & m.fragments == m.fragments
                _art(board, x, y, _FRAME, cart.GREEN)
                board.fill(x + 3, y + 3, 4, 4, cart.GREEN if ready else wall)
            elif kind == SWITCH:
                _art(board, x + 1, y + 1, ((0, 0, 8, 1), (0, 7, 8, 1), (0, 1, 1, 6), (7, 1, 1, 6)), cart.FG)
                board.fill(x + (5 if state & m.marks[i] else 3), y + 3, 2, 4, cart.FG)
            elif kind == GATE:
                if state & m.switches != m.switches:
                    _art(board, x, y, _ART[GATE], cart.FG)
            elif kind != FLOOR and not state & m.marks[i]:
                _art(board, x, y, _ART[kind], cart.FG if kind == EMP else cart.GOLD)
        for i in m.drones[(phase + 1) % m.period]:
            _art(board, left + i % m.w * TILE, top + i // m.w * TILE, _FRAME, cart.FG)
        for i in m.drones[phase]:
            x = left + i % m.w * TILE
            y = top + i // m.w * TILE
            _art(board, x, y, _DRONE, cart.FG)
            board.fill(x + 4, y + 4, 2, 2, cart.BG)
        at = state & 255
        cart.sprite(board, left + at % m.w * TILE + 1, top + at // m.w * TILE + 1)
        board.text(3, 110, "A LEFT", 1, cart.FG)
        board.text(59, 110, "B RIGHT", 1, cart.FG)
        board.text(121, 110, "C HIDE", 1, cart.FG)
