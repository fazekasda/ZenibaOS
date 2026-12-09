# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U03: the file browser, a shell extension frozen into the U03
# image (docs/settings-files.md). Row 220 "Files" opens a read-only view of
# the public volume (/system): folders first, file sizes, pages that fit
# the 160 x 120 panel. B on a package folder directly under /system/apps
# opens the delete confirmation, which lists what affected() reports.
# Confirming stops those instances with stop_package() inside a
# busy_begin()/busy_end() section, removes the folder and clears a saved
# boot selection that names it. Nothing else under /system is written.
#
# Everything runs on the shell's loop between run() calls.
import os

import zeniba_settings
import zeniba_volumes as zv

ROW_FILES = 220
MODE_FILES = "files"
MODE_DELETE = "filesdel"
ROOT = zv.PUBLIC_ROOT
APPS = zv.APPS_DIR
S_IFDIR = 0x4000
ENTRIES_MAX = 64
DEPTH_MAX = 8
PAGE = 10
COLS = 26
LINE = 9
TOP = 11
FOOT = 120 - LINE

WHITE = 0xFFFF
GREY = 0x8410
YELLOW = 0xFFE0
RED = 0xF800
CYAN = 0x07FF

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20


# ---- listing ----

def list_dir(path):
    """[(name, is_dir, size)] of path, folders first, at most ENTRIES_MAX.
    Raises OSError if path cannot be listed."""
    out = []
    for e in os.ilistdir(path):
        if len(out) >= ENTRIES_MAX:
            break
        name = e[0]
        if name in (".", ".."):
            continue
        is_dir = (e[1] & S_IFDIR) != 0
        size = 0 if is_dir else (e[3] if len(e) > 3 else os.stat(path + "/" + name)[6])
        out.append((name, is_dir, size))
    out.sort(key=lambda t: (not t[1], t[0].lower()))
    return out


def size_text(n):
    if n < 1024:
        return "%dB" % n
    return "%dK" % ((n + 1023) // 1024)


def entry_text(e, mark):
    """One list line of at most COLS characters: mark, name, size."""
    name, is_dir, size = e
    label = name + "/" if is_dir and name != ".." else name
    right = "" if is_dir else size_text(size)
    room = COLS - len(mark) - len(right) - (1 if right else 0)
    s = mark + label[:room]
    if right:
        s = s + " " * (COLS - len(s) - len(right)) + right
    return s


# ---- screens ----

class FilesScreen:
    """UP/DOWN move, A opens a folder (".." goes up), B on a folder in
    /system/apps asks to delete it, C goes up, HOME leaves."""

    def __init__(self):
        self.path = ROOT
        self.entries = []
        self.sel = 0
        self.message = ""

    def load(self, path):
        self.path = path
        self.sel = 0
        self.message = ""
        try:
            self.entries = list_dir(path)
        except OSError as e:
            self.entries = []
            self.message = "Cannot read: %d" % (e.args[0] if e.args else 0)
        if path != ROOT:
            self.entries.insert(0, ("..", True, 0))

    def up(self, sh):
        if self.path == ROOT:
            return sh.open_launcher("")
        self.load(self.path[:self.path.rfind("/")])

    def draw(self, sh):
        sh.clear()
        title = self.path if len(self.path) <= COLS else "..." + self.path[-(COLS - 3):]
        sh.text(2, 1, title, CYAN)
        top = (self.sel // PAGE) * PAGE
        y = TOP
        for i in range(top, min(len(self.entries), top + PAGE)):
            mark = ">" if i == self.sel else " "
            sh.text(2, y, entry_text(self.entries[i], mark), YELLOW if i == self.sel else WHITE)
            y += LINE
        pages = max(1, (len(self.entries) + PAGE - 1) // PAGE)
        foot = self.message or "%d/%d A:open B:delete" % (top // PAGE + 1, pages)
        sh.text(2, FOOT, foot[:COLS], RED if self.message else GREY)
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return self.up(sh)
        n = len(self.entries)
        if not n:
            return
        if keys & UP:
            self.sel = (self.sel - 1) % n
            self.message = ""
        elif keys & DOWN:
            self.sel = (self.sel + 1) % n
            self.message = ""
        elif keys & A:
            name, is_dir, _size = self.entries[self.sel]
            if name == "..":
                return self.up(sh)
            if is_dir:
                return self.load(self.path + "/" + name)
            self.message = "Read-only"
        elif keys & B:
            name, is_dir, _size = self.entries[self.sel]
            if self.path == APPS and is_dir and name != "..":
                return ask_delete(sh, name)
            self.message = "Not an app folder"


def ask_delete(sh, name):
    """Step 3: deletion arrives in step 4."""
    _FILES.message = "Read-only"


# ---- attach ----

_FILES = FilesScreen()


def _open(sh, keys):
    _FILES.load(ROOT)
    sh.open_screen(MODE_FILES)


def attach(sh):
    sh.add_screen(MODE_FILES, _FILES)
    sh.add_row(ROW_FILES, "Files", _open, "Browse /system.")
