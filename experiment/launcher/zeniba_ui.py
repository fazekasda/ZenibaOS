# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS UI01: the conference console look of the firmware screens. Frozen
# beside zeniba_shell, which imports it on every boot, recovery and USB disk
# mode included, so it imports nothing and touches no volume.
#
# Every function draws through the sh it is given: sh.fill(x, y, w, h,
# color) and sh.text(x, y, s, color, scale), the shell's guarded wrappers of
# _zeniba_board.fill() and text(). Nothing here keeps state, presents a
# frame or reads a button. docs/console-design.md describes the layout.
#
# The vertical budget of a list screen, in framebuffer pixels:
#
#     0- 11  masthead: mark, title, position or state on the right
#    13- 20  status line
#    22- 91  seven rows of ROW pixels, each with a BAR pixel focus bar
#    93-107  two detail lines
#   109-119  key strip
W = 160
H = 120
X = 2  # left text margin
CELL = 6  # one 5 x 7 glyph and its gap
COLS = 26  # cells between the margins
LINE = 8  # pitch of wrapped text
ROW = 10  # pitch of list rows
BAR = 9  # height of a focus bar
STATUS_Y = 13
BODY_Y = 22
DETAIL_Y = 93
KEYS_Y = 109

# RGB565 of the palette. The comment is the colour asked for; the panel
# shows the nearest 5-6-5 value.
CANVAS = 0x0064  # 060E24 midnight
PANEL = 0x116C  # 142F63 title and key rails
RULE = 0x2AB2  # 285490 separators
TEXT = 0xF7BF  # F1F7FF primary
SOFT = 0xA5FC  # A7BFE5 secondary
FOCUS = 0x47BD  # 46F5EE focus bar, values
KEY = 0xFE8B  # FFD05A key caps, attention
DANGER = 0xFBAD  # FF756B errors, destructive actions
INK = CANVAS  # text on FOCUS, KEY and DANGER


# ---- text ----

def printable(s):
    """s with each character outside printable ASCII (0x20-0x7E) as "?". The
    font draws bytes, one cell each, so a letter such as e-acute would draw
    one block per UTF-8 byte and overflow the width wrap() counted in
    characters. A str that needs no change, and anything not a str, is
    returned as it is."""
    if not isinstance(s, str) or not s or (" " <= min(s) and max(s) <= "~"):
        return s
    return "".join(c if " " <= c <= "~" else "?" for c in s)


def wrap(text, cols=COLS):
    """Words into lines of at most cols characters."""
    out = []
    for para in str(text).split("\n"):
        line = ""
        for word in para.split(" "):
            while len(word) > cols:
                if line:
                    out.append(line)
                    line = ""
                out.append(word[:cols])
                word = word[cols:]
            if not line:
                line = word
            elif len(line) + 1 + len(word) <= cols:
                line += " " + word
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


def clip(s, cols):
    """s in at most cols characters; a cut ends in "..", so a shortened name
    never passes for a whole one."""
    s = str(s)
    if len(s) <= cols:
        return s
    return s[:cols - 2] + ".." if cols > 2 else s[:max(0, cols)]


def tail(s, cols):
    """Like clip(), keeping the end: what matters in a path."""
    s = str(s)
    return s if len(s) <= cols else ".." + s[2 - cols:]


def fold(text, rows, cols=COLS):
    """wrap() in at most rows lines. What does not fit fills the last line,
    cut as clip() cuts."""
    out = wrap(text, cols)
    if len(out) > rows:
        out[rows - 1:] = [clip(" ".join(out[rows - 1:]), cols)]
    return out


def name_lines(s, rows, cols=COLS):
    """A name in at most rows lines, broken at the width and not at spaces.
    A longer one keeps its start and its end around "<...>", which ends a
    line. No FAT name contains < or >, so the mark is never part of one."""
    s = printable(str(s))
    if len(s) > rows * cols:
        end = cols * (rows // 2) if rows > 1 else (cols - 5) // 2
        s = s[:rows * cols - end - 5] + "<...>" + s[len(s) - end:]
    return [s[i:i + cols] for i in range(0, len(s), cols)]


def right_x(s, scale=1, edge=W - X):
    """The x at which s ends at edge."""
    return edge - (len(s) * CELL - 1) * scale


# ---- parts ----

def mark(sh, x, y, ink=FOCUS, stripe=KEY):
    """The stepped Z, 9 x 8, with its offset speed stripe: 14 x 8 in all."""
    sh.fill(x, y, 9, 2, ink)
    sh.fill(x + 5, y + 2, 3, 1, ink)
    sh.fill(x + 4, y + 3, 3, 1, ink)
    sh.fill(x + 2, y + 4, 3, 1, ink)
    sh.fill(x + 1, y + 5, 3, 1, ink)
    sh.fill(x, y + 6, 9, 2, ink)
    sh.fill(x + 10, y + 3, 4, 1, stripe)
    sh.fill(x + 8, y + 4, 4, 1, stripe)


def screen(sh, title, right="", rail=PANEL):
    """A cleared canvas with the masthead. rail is PANEL, or KEY or DANGER
    for a screen that must not pass for an ordinary one."""
    sh.clear(CANVAS)
    plain = rail == PANEL
    sh.fill(0, 0, W, 11, rail)
    mark(sh, X, 1, FOCUS if plain else INK, KEY if plain else INK)
    room = COLS - 3
    if right:
        right = clip(right, 12)
        sh.text(right_x(right), 2, right, SOFT if plain else INK)
        room -= len(right) + 1
    sh.text(20, 2, clip(title, room), TEXT if plain else INK)
    # The double rule: full width, then a short step under the mark.
    sh.fill(0, 11, W, 1, RULE if plain else rail)
    sh.fill(0, 12, 20, 1, FOCUS if plain else rail)


def status(sh, left, right="", y=STATUS_Y, color=SOFT):
    """One line of state: left cut to what right leaves."""
    if right:
        right = clip(right, COLS - 4)
    sh.text(X, y + 1, clip(left, COLS - (len(right) + 1 if right else 0)), color)
    if right:
        sh.text(right_x(right), y + 1, right, color)


def paragraph(sh, y, text, color=SOFT, rows=2, pitch=LINE, indent=0):
    """Wrapped text in at most rows lines, indent cells from the margin.
    Returns the y below it."""
    for s in fold(text, rows, COLS - indent):
        sh.text(X + indent * CELL, y, s, color)
        y += pitch
    return y


def name(sh, y, s, color=SOFT, rows=2, pitch=LINE):
    """name_lines() from y. Returns the y below them."""
    for line in name_lines(s, rows):
        sh.text(X, y, line, color)
        y += pitch
    return y


def row(sh, y, label, right="", selected=False, color=TEXT, tag_color=None):
    """One list row. The selected one is an inverse bar across the panel and
    starts with ">", so it reads without colour too."""
    if selected:
        sh.fill(0, y, W, BAR, FOCUS)
        color = tag_color = INK
    room = COLS - (len(right) + 1 if right else 0)
    sh.text(X, y + 1, clip((">" if selected else " ") + label, room), color)
    if right:
        sh.text(right_x(right), y + 1, right, SOFT if tag_color is None else tag_color)


def window(sel, top, count, rows):
    """The first row to show so that sel is in view: top moves only as far
    as it must, and never past the end of the list."""
    if sel < top:
        top = sel
    if sel >= top + rows:
        top = sel - rows + 1
    return max(0, min(top, count - rows))


def position(sel, count):
    return "%d/%d" % (sel + 1, count) if count else "0/0"


def message(sh, text, good=False, rows=2, bottom=DETAIL_Y - 1):
    """A band that ends at bottom: ink on coral for an error, light on the
    rail colour for a result. Returns its top; with no text it draws nothing
    and returns bottom."""
    if not text:
        return bottom
    out = fold(text, rows)
    top = bottom - len(out) * LINE - 2
    sh.fill(0, top, W, bottom - top, PANEL if good else DANGER)
    y = top + 1
    for s in out:
        sh.text(X, y + 1 if len(out) == 1 else y, s, TEXT if good else INK)
        y += LINE
    return top


def keys(sh, items, y=KEYS_Y, danger=None):
    """The key strip: (cap, action) pairs from the left, an amber cap with
    the action beside it. (cap, action, False) is a key that would be
    refused now: its cap is dim. danger names the cap drawn in coral. The
    strip is not cut: the caller keeps it inside the panel."""
    sh.fill(0, y, W, H - KEYS_Y, PANEL)
    x = X
    for item in items:
        cap, action = item[0], item[1]
        live = len(item) < 3 or item[2]
        w = len(cap) * CELL + 3
        sh.fill(x, y + 1, w, 9, (DANGER if cap == danger else KEY) if live else RULE)
        sh.text(x + 2, y + 2, cap, INK if live else TEXT)
        x += w + 3
        sh.text(x, y + 2, action, TEXT if live else SOFT)
        x += len(action) * CELL + CELL
