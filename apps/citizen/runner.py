# SPDX-License-Identifier: Apache-2.0
#
# Packet Runner: steer a packet through three lanes to its recipient. The
# shell owns C, presenting and timers. This module holds the rules and draws.
#
# All arithmetic is on integers. Travel is in thousandths of a pixel, so
# one millisecond at v pixels per second adds exactly v. advance() steps from
# one event to the next, which gives the same run however the elapsed time is
# divided between calls. Nothing is skipped when a frame is late.
import cart

DOWN, UP, B, A = 0x01, 0x02, 0x08, 0x10

EMPTY, FIREWALL, CORRUPT, BANDWIDTH = 0, 1, 2, 3

PACKET_X = 14  # left edge of the packet on screen
PACKET_W = 7
CELL_W = 10
SPACING = 72  # pixels between the left edges of consecutive rows
RUNWAY = 120  # clear pixels before the first row
CROSSING = (CELL_W + PACKET_W) * 1000  # travel while a row overlaps the packet
OUTRO = 40000  # travel from the last row to the recipient

SPEED_MAX = 80  # pixels per second before boost
BOOST_MS = 2000
SHIELD_COST = 3
BOOST_COST = 2
CHARGE_MAX = 9
MULT_MAX = 9
ROW_POINTS = 5
PICKUP_POINTS = 10

LANE_TOP = 18
LANE_H = 27


def row_count(level):
    return min(64, 16 + 4 * level)


def make_course(level, seed):
    """Three cells per row. Every open lane leads to an open lane at most one
    step away in the next row, so no choice of gap is a dead end."""
    count = row_count(level)
    cells = bytearray(3 * count)
    # 16-bit xorshift, the same on every port. Zero would stay zero.
    s = (seed ^ (seed >> 16) ^ (level * 40503)) & 0xFFFF or 0xACE1
    double = min(90, 30 + 10 * level)  # percent of rows with two obstacles
    path = 1
    before = (True, True, True)  # the runway lets the packet reach any lane
    for row in range(count):
        roll = []
        for _ in range(5):
            s ^= (s << 7) & 0xFFFF
            s ^= s >> 9
            s ^= (s << 8) & 0xFFFF
            roll.append(s >> 3)
        path = max(0, min(2, path + roll[0] % 3 - 1))
        others = [lane for lane in range(3) if lane != path]
        if roll[1] % 100 >= double:
            others.pop(roll[2] % 2)
        base = 3 * row
        for lane in others:
            cells[base + lane] = FIREWALL if (roll[3] >> lane) & 1 else CORRUPT
        # An outer lane is stuck when it and the middle are both blocked. The
        # middle is one step from everywhere, so opening it is enough.
        if cells[base + 1] and ((before[0] and cells[base]) or (before[2] and cells[base + 2])):
            cells[base + 1] = EMPTY
        before = [cells[base + lane] == EMPTY for lane in range(3)]
        # Pickups follow the path, so a full streak is always possible.
        if roll[4] % 100 < 70:
            cells[base + path] = BANDWIDTH
    return cells


class Game:
    def __init__(self, level, seed):
        self.level = max(1, level)
        self.cells = make_course(self.level, seed)
        self.rows = len(self.cells) // 3
        self.pos = 0  # travel in thousandths of a pixel
        self.lane = 1
        self.row = 0  # the row overlapping the packet, or the next one
        self.inside = False  # that row overlaps the packet now
        self.charge = 0
        self.mult = 1
        self.best = 1
        self.score = 0
        self.shield = False
        self.boost = 0  # milliseconds left
        self.over = None

    def enter_at(self, row):
        """Travel at which the packet's front reaches a row."""
        return (RUNWAY + row * SPACING) * 1000

    def finish_at(self):
        return self.enter_at(self.rows - 1) + CROSSING + OUTRO

    def speed(self):
        v = min(SPEED_MAX, 36 + 4 * self.level + self.row // 2)
        return v * 3 // 2 if self.boost else v

    def result(self):
        return self.over

    def press(self, mask):
        if self.over:
            return
        if mask == UP or mask == DOWN:
            lane = self.lane + (1 if mask == DOWN else -1)
            if 0 <= lane <= 2:
                self.lane = lane
                if self.inside:
                    self.touch()
        elif mask == A:
            if not self.shield and self.charge >= SHIELD_COST:
                self.charge -= SHIELD_COST
                self.shield = True
        elif mask == B:
            if not self.boost and self.charge >= BOOST_COST:
                self.charge -= BOOST_COST
                self.boost = BOOST_MS

    def advance(self, ms):
        while ms > 0 and not self.over:
            if self.row == self.rows:
                target = self.finish_at()
            else:
                target = self.enter_at(self.row)
                if self.inside:
                    target += CROSSING
            v = self.speed()
            # Whole milliseconds to the next change of speed or contact.
            dt = min(ms, (target - self.pos + v - 1) // v)
            if self.boost:
                dt = min(dt, self.boost)
                self.boost -= dt
            self.pos += v * dt
            ms -= dt
            if self.pos >= target:
                if self.row == self.rows:
                    self.end(True)
                elif self.inside:
                    self.leave()
                else:
                    self.inside = True
                    self.touch()

    def award(self, points):
        self.score += points * self.mult * (2 if self.boost else 1)

    def touch(self):
        """Resolve the cell the packet is now overlapping."""
        i = 3 * self.row + self.lane
        cell = self.cells[i]
        if cell == EMPTY:
            return
        if cell == BANDWIDTH:
            self.award(PICKUP_POINTS)
            self.charge = min(CHARGE_MAX, self.charge + 1)
            self.mult = min(MULT_MAX, self.mult + 1)
            self.best = max(self.best, self.mult)
        elif self.shield:
            self.shield = False
        else:
            self.end(False)
            return
        self.cells[i] = EMPTY

    def leave(self):
        """The packet has cleared a row. Bandwidth left behind ends a streak."""
        base = 3 * self.row
        for i in range(base, base + 3):
            if self.cells[i] == BANDWIDTH:
                self.mult = 1
        self.award(ROW_POINTS)
        self.inside = False
        self.row += 1

    def end(self, won):
        self.over = (
            won,
            (
                "DISTANCE %d m" % (self.pos // 10000),
                "CHARGE %d  BEST MULT x%d" % (self.charge, self.best),
                "SCORE %d" % self.score,
            ),
        )

    def draw(self, board):
        fill, text = board.fill, board.text
        fill(0, 0, 160, 120, cart.BG)
        text(4, 3, "%dm" % (self.pos // 10000), 1, cart.FG)
        text(42, 3, "CHARGE %d" % self.charge, 1, cart.GOLD)
        text(104, 3, "x%d" % self.mult, 1, cart.GOLD)
        text(126, 3, "%5d" % self.score, 1, cart.FG)
        fill(4, 13, 152 * self.pos // self.finish_at(), 2, cart.GREEN)
        for lane in range(4):
            fill(0, LANE_TOP - 1 + lane * LANE_H, 160, 1, cart.GREEN)

        front = PACKET_X + PACKET_W
        # The row just cleared is still on screen behind the packet.
        for row in range(max(0, self.row - 1), self.rows):
            x = front + (self.enter_at(row) - self.pos) // 1000
            if x >= 160:
                break
            for lane in range(3):
                cell = self.cells[3 * row + lane]
                if cell:
                    self.draw_cell(fill, cell, x, LANE_TOP + lane * LANE_H)
        x = front + (self.finish_at() - self.pos) // 1000
        if x < 160:
            fill(x, LANE_TOP, 1, 3 * LANE_H - 1, cart.GOLD)
            cart.sprite(board, x + 4, LANE_TOP + LANE_H + 9)

        y = LANE_TOP + self.lane * LANE_H + 9
        if self.boost:
            for i in range(3):
                fill(1 + i % 2 * 2, y + 3 * i, 8, 1, cart.GOLD)
        cart.sprite(board, PACKET_X, y)
        if self.shield:
            fill(PACKET_X - 3, y - 3, 13, 1, cart.GOLD)
            fill(PACKET_X - 3, y + 9, 13, 1, cart.GOLD)
            fill(PACKET_X - 3, y - 3, 1, 13, cart.GOLD)
            fill(PACKET_X + 9, y - 3, 1, 13, cart.GOLD)

        # A prompt turns gold when pressing it would do something.
        ready = not self.shield and self.charge >= SHIELD_COST
        text(4, 107, "A SHIELD", 1, cart.GOLD if ready else cart.FG)
        ready = not self.boost and self.charge >= BOOST_COST
        text(64, 107, "B BOOST", 1, cart.GOLD if ready else cart.FG)
        text(120, 107, "C HIDE", 1, cart.FG)

    def draw_cell(self, fill, cell, x, y):
        if cell == FIREWALL:  # a brick wall the height of the lane
            fill(x, y + 1, CELL_W, 24, cart.FG)
            for i in range(4):
                fill(x, y + 6 + 5 * i, CELL_W, 1, cart.BG)
            for i in range(5):
                fill(x + (3 if i % 2 else 6), y + 1 + 5 * i, 1, 5, cart.BG)
        elif cell == CORRUPT:  # a box with a cross through it
            fill(x, y + 8, CELL_W, CELL_W, cart.FG)
            fill(x + 1, y + 9, CELL_W - 2, CELL_W - 2, cart.BG)
            for i in range(4):
                fill(x + 1 + 2 * i, y + 9 + 2 * i, 2, 2, cart.FG)
                fill(x + 7 - 2 * i, y + 9 + 2 * i, 2, 2, cart.FG)
        else:  # bandwidth: a diamond
            for i in range(5):
                w = 10 - 4 * abs(i - 2)
                fill(x + (CELL_W - w) // 2, y + 8 + 2 * i, w, 2, cart.GOLD)
