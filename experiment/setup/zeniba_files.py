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

import zeniba_packages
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
    """[(name, is_dir, size, readable)] of path, folders first, at most
    ENTRIES_MAX. name is the raw bytes; readable says whether it decodes as
    UTF-8 (a name that does not is code page 437 on the pinned FatFs). The
    listing uses a bytes path: a text listing raises UnicodeError on the
    first such name. Raises OSError if path cannot be listed."""
    out = []
    raw = path.encode()
    for e in os.ilistdir(raw):
        if len(out) >= ENTRIES_MAX:
            break
        name = e[0]
        if name in (b".", b".."):
            continue
        is_dir = (e[1] & S_IFDIR) != 0
        try:
            name.decode()
            readable = True
        except UnicodeError:
            readable = False
        size = 0 if is_dir else (e[3] if len(e) > 3 else os.stat(raw + b"/" + name)[6])
        out.append((name, is_dir, size, readable))
    out.sort(key=lambda t: (not t[1], label(t[0]).lower()))
    return out


def label(name):
    """A raw bytes name as display text: decoded UTF-8 when it decodes,
    else code page 437, the way the pinned FatFs stored it."""
    try:
        return name.decode()
    except UnicodeError:
        return zeniba_packages.cp437(name)


def size_text(n):
    if n < 1024:
        return "%dB" % n
    return "%dK" % ((n + 1023) // 1024)


def entry_text(e, mark):
    """One list line of at most COLS characters: mark, name, size."""
    name, is_dir, size = e[0], e[1], e[2]
    text = label(name) + "/" if is_dir and name != b".." else label(name)
    right = "" if is_dir else size_text(size)
    room = COLS - len(mark) - len(right) - (1 if right else 0)
    s = mark + text[:room]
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
        except Exception as e:  # noqa: BLE001
            self.entries = []
            self.message = "Cannot read: %s" % (e.args[0] if e.args else 0,)
        if path != ROOT:
            self.entries.insert(0, (b"..", True, 0, True))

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
            name, is_dir, _size, readable = self.entries[self.sel]
            if name == b"..":
                return self.up(sh)
            if is_dir:
                if not readable:
                    self.message = "Name not readable"
                    return
                return self.load(self.path + "/" + label(name))
            self.message = "Read-only"
        elif keys & B:
            name, is_dir, _size, readable = self.entries[self.sel]
            if self.path == APPS and is_dir and name != b"..":
                if readable:
                    return ask_delete(sh, label(name))
                self.message = "Name not readable"
            else:
                self.message = "Not an app folder"


def ask_delete(sh, name):
    """Opens the delete confirmation for the folder APPS/name."""
    _DELETE.pkg_id = name
    _DELETE.affected = sh.affected(name)
    _DELETE.message = ""
    sh.open_screen(MODE_DELETE)


# ---- deletion ----

def remove_tree(path, depth=0):
    """Removes path and everything under it, working in bytes: a str path is
    encoded, a bytes path is used as it is, so a name that is not UTF-8 does
    not stop the walk. Raises OSError on failure."""
    if depth > DEPTH_MAX:
        raise OSError(36, "too deep")
    root = path.encode() if isinstance(path, str) else path
    for e in list(os.ilistdir(root)):
        name = e[0]
        if name in (b".", b".."):
            continue
        p = root + b"/" + name
        if e[1] & S_IFDIR:
            remove_tree(p, depth + 1)
        else:
            os.remove(p)
    os.rmdir(root)


def tree_depth_ok(path, depth=0):
    """Returns True if every folder under path is within DEPTH_MAX levels.
    Walks the tree read-only, working in bytes like remove_tree."""
    if depth > DEPTH_MAX:
        return False
    root = path.encode() if isinstance(path, str) else path
    for e in list(os.ilistdir(root)):
        name = e[0]
        if name in (b".", b".."):
            continue
        if e[1] & S_IFDIR:
            if not tree_depth_ok(root + b"/" + name, depth + 1):
                return False
    return True


def clear_selection(pkg_id):
    """Clears each saved boot selection key (foreground, worker) that names
    pkg_id, as FAT compares names. Returns True if it wrote."""
    sel = zeniba_settings.load()
    if sel["source"] != zeniba_settings.SAVED:
        return False
    key = pkg_id.lower()
    fg, wk = sel["foreground"], sel["worker"]
    nfg = None if fg is not None and fg.lower() == key else fg
    nwk = None if wk is not None and wk.lower() == key else wk
    if (nfg, nwk) == (fg, wk):
        return False
    zeniba_settings.save(nfg, nwk)
    return True


def delete_package(sh, pkg_id):
    """Stops and deletes the package folder APPS/pkg_id, in this order:
    refuse while busy(); refuse if too deep; busy_begin(); stop_package();
    remove the folder; clear the saved selection keys; busy_end(). Returns
    None once deleted, or why nothing was deleted."""
    if sh.busy():
        return "Busy; try again"
    try:
        depth_ok = tree_depth_ok(APPS + "/" + pkg_id)
    except Exception as e:  # noqa: BLE001
        return "Delete failed: %s" % (e.args[0] if e.args else 0,)
    if not depth_ok:
        return "Folder too deep"
    sh.busy_begin()
    try:
        if not sh.stop_package(pkg_id):
            return "An app did not stop; nothing was deleted."
        remove_tree(APPS + "/" + pkg_id)
        clear_selection(pkg_id)
    except Exception as e:  # noqa: BLE001
        return "Delete failed: %s" % (e.args[0] if e.args else 0,)
    finally:
        sh.busy_end()
    return None


class DeleteScreen:
    """Lists what stops first. A deletes, B, C or HOME keeps the package."""

    def __init__(self):
        self.pkg_id = None
        self.affected = []
        self.message = ""

    def draw(self, sh):
        sh.clear()
        sh.text(2, 1, ("Delete %s?" % self.pkg_id)[:COLS], YELLOW)
        y = 13
        if self.affected:
            sh.text(2, y, "Stops first:", WHITE)
            y += LINE
            for _slot, gen, why in self.affected[:4]:
                sh.text(2, y, ("  %s #%d" % (why, gen))[:COLS], WHITE)
                y += LINE
        else:
            sh.text(2, y, "Nothing of it is running.", GREY)
            y += LINE
        sh.lines(y + 4, "A: delete. B: keep it.", GREY, 2)
        if self.message:
            sh.lines(FOOT - LINE, self.message, RED, 2)
        sh.present()

    def key(self, sh, keys):
        if keys & A:
            why = delete_package(sh, self.pkg_id)
            if why is None:
                sh.log("deleted package %s" % self.pkg_id)
                _FILES.load(APPS)
                return sh.open_launcher("Deleted %s" % self.pkg_id)
            self.message = why
            sh.log("delete of %s refused: %s" % (self.pkg_id, why))
        elif keys & (B | C | HOME):
            _FILES.message = "Kept"
            sh.open_screen(MODE_FILES)


# ---- attach ----

_FILES = FilesScreen()
_DELETE = DeleteScreen()


def _open(sh, keys):
    _FILES.load(ROOT)
    sh.open_screen(MODE_FILES)


def attach(sh):
    sh.add_screen(MODE_FILES, _FILES)
    sh.add_screen(MODE_DELETE, _DELETE)
    sh.add_row(ROW_FILES, "Files", _open, "Browse /system.")
