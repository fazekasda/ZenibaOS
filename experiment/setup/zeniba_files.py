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
import zeniba_ui as ui
import zeniba_volumes as zv

ROW_FILES = 220
MODE_FILES = "files"
MODE_DELETE = "filesdel"
ROOT = zv.PUBLIC_ROOT
APPS = zv.APPS_DIR
S_IFDIR = 0x4000
ENTRIES_MAX = 64
DEPTH_MAX = 8
PAGE = 7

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


def full_name(e):
    return label(e[0]) + "/" if e[1] and e[0] != b".." else label(e[0])


def entry_text(e, mark):
    """One list line of at most ui.COLS characters: mark, name, size."""
    text = full_name(e)
    right = "" if e[1] else size_text(e[2])
    room = ui.COLS - len(mark) - len(right) - (1 if right else 0)
    s = mark + ui.clip(text, room)
    if right:
        s = s + " " * (ui.COLS - len(s) - len(right)) + right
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
        self.good = False  # message reports a success

    def load(self, path):
        self.path = path
        self.sel = 0
        self.message = ""
        self.good = False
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
        n = len(self.entries)
        pages = max(1, (n + PAGE - 1) // PAGE)
        ui.screen(sh, "FILES", ui.position(self.sel, n))
        page = "%d/%d" % (self.sel // PAGE + 1, pages)
        ui.status(sh, ui.tail(self.path, ui.COLS - 6 - len(page)), "PAGE " + page)
        top = (self.sel // PAGE) * PAGE
        y = ui.BODY_Y
        for i in range(top, min(n, top + PAGE)):
            here = i == self.sel
            if here:
                sh.fill(0, y, ui.W, ui.BAR, ui.FOCUS)
            sh.text(ui.X, y + 1, entry_text(self.entries[i], ">" if here else " "),
                    ui.INK if here else ui.SOFT if self.entries[i][1] else ui.TEXT)
            y += ui.ROW
        if self.message:
            ui.message(sh, self.message, self.good, bottom=ui.KEYS_Y - 1)
        elif n and len(full_name(self.entries[self.sel])) > ui.COLS - 7:
            # A name the row may have cut.
            ui.name(sh, ui.DETAIL_Y, full_name(self.entries[self.sel]))
        ui.keys(sh, self.actions())
        sh.present()

    def actions(self):
        """The keys that act on the selected entry; A on a file and B on
        anything but an app folder are refused, so neither is offered."""
        name, is_dir, _size, readable = self.entries[self.sel] if self.entries else (b"", False, 0, False)
        out = []
        if is_dir and readable:
            out.append(("A", "UP" if name == b".." else "OPEN"))
        if self.app_folder() and readable:
            out.append(("B", "DELETE"))
        out.append(("C", "BACK" if self.path == ROOT else "UP"))
        if len(out) < 3:
            out.append(("HOME", "BACK"))
        return out

    def app_folder(self):
        """True if the selected entry is a folder directly under APPS."""
        if not self.entries:
            return False
        name, is_dir = self.entries[self.sel][:2]
        return self.path == APPS and is_dir and name != b".."

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return self.up(sh)
        self.good = False  # every key below clears or replaces the message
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
            name, readable = self.entries[self.sel][0], self.entries[self.sel][3]
            if self.app_folder():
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

    awake = True  # the auto blank and the dim leave the question readable

    def __init__(self):
        self.pkg_id = None
        self.affected = []
        self.message = ""

    def draw(self, sh):
        ui.screen(sh, "DELETE?", rail=ui.DANGER)
        # Any folder can be deleted, so the name can be longer than the 51
        # bytes a package may have, up to FAT's 255 characters: large if it
        # fits, else on up to three lines that keep its start and its end.
        if len(self.pkg_id) * 2 <= ui.COLS:
            sh.text(ui.X, 18, self.pkg_id, ui.DANGER, 2)
            y = 38
        else:
            y = ui.name(sh, 14, "apps/%s" % self.pkg_id, ui.DANGER, 3) + 2
        if self.affected:
            sh.text(ui.X, y, "Stops first:", ui.KEY)
            y += 9
            # At most a foreground and a worker. The instance number has its
            # own column; a worker's owner goes below, on up to two lines.
            for _slot, gen, why in self.affected:
                why, _sep, owner = why.partition(" owned by ")
                ui.status(sh, why + " owned by" if owner else why, "#%d" % gen, y - 1, ui.TEXT)
                y += ui.LINE
                if owner:
                    y = ui.name(sh, y, owner)
        else:
            sh.text(ui.X, y, "Nothing of it is running.", ui.SOFT)
            y += 10
        if self.message:
            ui.message(sh, self.message, bottom=ui.KEYS_Y - 1)
        else:
            ui.paragraph(sh, ui.DETAIL_Y, "Deletes the app folder and everything in it.")
        ui.keys(sh, (("A", "DELETE"), ("B", "KEEP"), ("C", "KEEP")), danger="A")
        sh.present()

    def key(self, sh, keys):
        if keys & A:
            why = delete_package(sh, self.pkg_id)
            if why is None:
                sh.log("deleted package %s" % self.pkg_id)
                _FILES.load(APPS)
                return sh.open_launcher("Deleted %s" % self.pkg_id, True)
            self.message = why
            sh.log("delete of %s refused: %s" % (self.pkg_id, why))
        elif keys & (B | C | HOME):
            _FILES.message, _FILES.good = "Kept", True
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
