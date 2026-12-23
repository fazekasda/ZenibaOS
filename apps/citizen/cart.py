# SPDX-License-Identifier: Apache-2.0
#
# Name card, break screen and shared artwork of the citizen app. The caller
# passes _zeniba_board, picks the frame and calls present(). Nothing here
# presents, sets a timer or reads a button.
#
# jersey10.bin holds the Jersey 10 letters under the SIL Open Font License,
# see OFL.txt. tools/citizen_art.py builds it and describes its format.

# RGB565, rounded down as _zeniba_board.rgb() does.
BG = 0x0080  # 031202
FG = 0xDF7A  # DFEED5
GREEN = 0x75A9  # 75B54B
GOLD = 0xFDC7  # FAB93E

FRAMES = 40  # one loop at 8 frames a second
TOPIC_COLS = 26  # characters from x = 4 to 158, as many as settings.py allows
NAME_W = 152
NAME_H = 34
# Letter sizes in half pixels per font pixel, largest first. Capitals are ten
# font pixels tall, so they are 30, 25, 20 or 15 pixels on the canvas.
SIZES = (6, 5, 4, 3)

BLINK = 30
BOB = (0, 0, 1, 1, 2, 2, 2, 1, 1, 0, 0, 0, -1, -1, -2, -2, -2, -1, -1, 0)

# The large citizen, 27 x 26: (x, y, w, h).
BODY = ((13, 0, 1, 1), (12, 1, 3, 2), (11, 3, 5, 2), (10, 5, 7, 1), (9, 6, 9, 2), (8, 8, 11, 1),
        (7, 9, 13, 2), (6, 11, 15, 2), (5, 13, 17, 1), (4, 14, 19, 2), (3, 16, 21, 1), (2, 17, 23, 2),
        (1, 19, 25, 2), (0, 21, 27, 2), (6, 23, 4, 3), (17, 23, 4, 3))
STAR = ((5, 0, 1, 2), (4, 2, 3, 2), (0, 4, 11, 1), (1, 5, 9, 1), (2, 6, 7, 1), (2, 7, 7, 1),
        (2, 8, 3, 1), (6, 8, 3, 1), (1, 9, 3, 1), (7, 9, 3, 1), (1, 10, 1, 1), (9, 10, 1, 1))
SMALL = ((3, 0, 1, 1), (2, 1, 3, 1), (1, 2, 5, 3), (0, 5, 7, 1), (1, 6, 1, 1), (5, 6, 1, 1))

_font = [None]
_last = {}  # sizes: (text, layout), one of the name and one of the topic


def _atlas():
    if _font[0] is None:
        import _zeniba
        _font[0] = _zeniba.read("jersey10.bin")
    return _font[0]


def _find(f, cp):
    """Offset of the index entry of a code point, or -1."""
    lo, hi = 0, f[4] | f[5] << 8
    while lo < hi:
        mid = (lo + hi) >> 1
        i = 6 + mid * 6
        v = f[i] | f[i + 1] << 8
        if v == cp:
            return i
        if v < cp:
            lo = mid + 1
        else:
            hi = mid
    return -1


def _place(f, entries, size):
    """(rectangles, width, height) with the ink's top left at 0, 0, or None
    if the ink is wider than NAME_W or taller than NAME_H."""
    out = []
    pen = 0
    x0 = y0 = 9999
    x1 = y1 = -9999
    for i in entries:
        p = f[i + 2] | f[i + 3] << 8
        for _ in range(f[i + 5]):
            x, y = f[p] - 16, f[p + 1]
            left, top = pen + (x * size >> 1), y * size >> 1
            right, bottom = pen + ((x + f[p + 2]) * size >> 1), (y + f[p + 3]) * size >> 1
            out.append((left, top, right - left, bottom - top))
            x0, y0 = min(x0, left), min(y0, top)
            x1, y1 = max(x1, right), max(y1, bottom)
            p += 4
        if x1 - x0 > NAME_W:
            return None
        pen += f[i + 4] * size + 1 >> 1
    if y1 - y0 > NAME_H:
        return None
    return [(x - x0, y - y0, w, h) for x, y, w, h in out], x1 - x0, y1 - y0


def _layout(name, sizes=SIZES):
    """What _place() returns at the largest size that fits, or the reason
    there is none. Keeps the last one, so a frame does not measure again."""
    if not isinstance(name, str) or not name.strip():
        return "NAME IS EMPTY"
    last = _last.get(sizes)
    if last and last[0] == name:
        return last[1]
    f = _atlas()
    entries = []
    found = "USE A SHORTER NAME"
    for ch in name:
        i = _find(f, ord(ch))
        if i < 0:
            found = "LETTER NOT IN FONT"
            break
        entries.append(i)
    else:
        if not any(f[i + 5] for i in entries):
            # Only blanks. MicroPython's strip() keeps U+00A0.
            found = "NAME IS EMPTY"
        else:
            for size in sizes:
                placed = _place(f, entries, size)
                if placed:
                    found = placed
                    break
    _last[sizes] = (name, found)
    return found


def _rects(board, x, y, rects, color):
    for rx, ry, w, h in rects:
        board.fill(x + rx, y + ry, w, h, color)


def _centered(board, y, s):
    board.text((161 - len(s) * 6) // 2, y, s, 1, FG)


def _name(board, name, top):
    """The name centered in the NAME_H rows from top. A name that cannot be
    shown is replaced by the reason, never by another spelling."""
    found = _layout(name)
    if isinstance(found, str):
        _centered(board, top + 8, "CANNOT SHOW NAME")
        _centered(board, top + 19, found)
    else:
        rects, w, h = found
        _rects(board, (160 - w) // 2, top + (NAME_H - h) // 2, rects, FG)


def _topic(board, topic):
    topic = " ".join(topic.replace("\u00a0", " ").split())
    if any(ord(ch) > 126 for ch in topic):
        # The firmware font is ASCII only.
        found = _layout(topic, (2,))
        if not isinstance(found, str):
            _rects(board, 4, 93 - found[2] // 2, found[0], GOLD)
            return
    lines = [""]
    for word in "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in topic).split(" "):
        if lines[-1] and len(lines[-1]) + 1 + len(word) > TOPIC_COLS:
            lines.append("")
        lines[-1] += (" " if lines[-1] else "") + word
    # A cut topic ends in dots.
    cut = len(lines) > 2
    lines = lines[:2]
    for n, line in enumerate(lines):
        if len(line) > TOPIC_COLS or (cut and n == 1):
            line = line[:TOPIC_COLS - 3] + "..."
        board.text(4, (89 if len(lines) == 1 else 85) + n * 9, line, 1, GOLD)


def fits(name):
    """True if every letter of the name is in the font and it is readable
    within the name card."""
    return not isinstance(_layout(name), str)


def sprite(board, x, y):
    """The 7 x 7 citizen with its top left at x, y. Pixels outside its shape
    are left alone."""
    _rects(board, x, y, SMALL, GREEN)
    board.fill(x + 2, y + 3, 1, 1, BG)
    board.fill(x + 4, y + 3, 1, 1, BG)


def card(board, name, topic, frame, key="A TOPIC"):
    """The name card. topic is None if there is none, key says what A does
    with it. frame 0 is the still card, 0 to 39 at 8 a second animate it."""
    frame %= FRAMES
    board.fill(0, 0, 160, 120, BG)
    board.text(4, 3, "40C3", 2, FG)
    board.text(73, 6, "MODEL_CITIZENS", 1, FG)
    _rects(board, 34, 29, STAR, GOLD)
    _rects(board, 115, 29, STAR, GOLD)
    y = 22 + BOB[frame % 20]
    _rects(board, 66, y, BODY, GREEN)
    for x in (74, 81):
        if frame == BLINK:
            board.fill(x, y + 16, 4, 1, BG)
        else:
            board.fill(x, y + 13, 4, 5, FG)
            board.fill(x + 1, y + 15, 2, 3, BG)
    _name(board, name, 50)
    if topic:
        _topic(board, topic)
        board.text(4, 107, key, 1, FG)
    board.text(60, 107, "B GAMES", 1, FG)
    board.text(121, 107, "C HIDE", 1, FG)


def envelope(board, count):
    """On the name card, right of its artwork: how many messages are unread,
    and nothing else about them."""
    board.fill(137, 26, 20, 13, GOLD)
    board.fill(138, 27, 18, 11, BG)
    for i in range(9):  # the flap
        board.fill(138 + i, 27 + i, 2, 1, GOLD)
        board.fill(154 - i, 27 + i, 2, 1, GOLD)
    s = str(count)
    board.text(147 - len(s) * 3, 41, s, 1, FG)


def quiet(board, name):
    """The break screen: the name alone in the middle of the canvas."""
    board.fill(0, 0, 160, 120, BG)
    _name(board, name, 43)
