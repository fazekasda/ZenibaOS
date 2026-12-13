# SPDX-License-Identifier: Apache-2.0
#
# U03 fixture: boot selectors, clock setting and file browser
# (docs/settings-files.md).
#
#   micropython -X heapsize=96M setup.py <src> <fakes> <volumes test dir>
#
# Prints "setup: ok".
import os

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, UP, WK, app, board, check, clock_seconds, h,  # noqa: F401
                      last_shell_text, press, run, select, shell, volume, z)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device", "zeniba_power_page")
SETTINGS = ("Boot apps", "Set clock")  # rows of the Settings menu (SET01)
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES


def case_attach():
    h.case("attach: both modules attach and add rows 200 and 220")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check("zeniba_prefs" in sh.extensions and "zeniba_files" in sh.extensions,
          "both extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Settings", "Files", "USB disk mode", "Storage and recovery"],
          "rows in order (%r)" % (labels,))


def open_row(sh, label):
    """From anywhere: the launcher, then A on the row called label."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    if label in SETTINGS:
        return check(shellkit.open_setting(sh, label), "Settings lists %r" % label)
    check(select(sh, label), "launcher lists %r" % label)
    press(sh, A)


def choose(sh, field, value):
    """Steps the Boot apps selector field (0 FG, 1 WK) with A until it shows value."""
    scr = sh.screens["bootapps"][0]
    while scr.row != field:
        press(sh, DOWN)
    for _ in range(len(scr.opts[field])):
        if scr.values()[field] == value:
            return True
        press(sh, A)
    return scr.values()[field] == value


def save_boot(sh):
    scr = sh.screens["bootapps"][0]
    while scr.row != 2:
        press(sh, DOWN)
    press(sh, A)


def case_boot_selectors():
    h.case("boot apps: FG and WK chosen independently, None included, saved and booted")
    volume(BASE, selection=("clock", None))
    sh = shell()
    open_row(sh, "Boot apps")
    check(sh.mode == "bootapps", "Boot apps opens its screen (%r)" % sh.mode)
    scr = sh.screens["bootapps"][0]
    check(None in scr.opts[0] and None in scr.opts[1], "both selectors offer None")
    check(choose(sh, 0, "clock") and choose(sh, 1, "ticker"), "FG clock and WK ticker chosen")
    save_boot(sh)
    sh = shell()
    check(sh.logged.has("boot selection foreground='clock' worker='ticker'"), "the boot log shows the saved pair")
    check(z.occupant(FG) != 0 and z.occupant(WK) != 0, "both slots run after the reboot")
    open_row(sh, "Boot apps")
    scr = sh.screens["bootapps"][0]
    check(scr.values() == ("clock", "ticker"), "the saved pair shows as saved (%r)" % (scr.values(),))
    w0 = h.writes()
    save_boot(sh)
    check(h.writes() == w0, "saving an unchanged choice writes nothing")
    check(scr.message == "Unchanged; nothing written.", "the unchanged save says so (%r)" % (scr.message,))
    check(choose(sh, 1, None), "WK None chosen")
    save_boot(sh)
    press(sh, C)
    check(sh.mode == "settings", "C goes back to Settings (%r)" % sh.mode)
    open_row(sh, "Boot apps")
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME leaves for the launcher (%r)" % sh.mode)
    sh = shell()
    check(sh.logged.has("boot selection foreground='clock' worker=None"), "the boot log shows worker None")
    check(z.occupant(FG) != 0 and z.occupant(WK) == 0, "worker None leaves the slot free")


def case_boot_case_fold():
    h.case("boot apps: a saved default in different case is shown and kept when another field is saved")
    volume(BASE, selection=("CLOCK", None))
    sh = shell()
    open_row(sh, "Boot apps")
    check(sh.mode == "bootapps", "Boot apps opens its screen (%r)" % sh.mode)
    import zeniba_prefs as zp
    scr = sh.screens["bootapps"][0]
    check(zp._fold(scr.values()[0]) == "clock", "FG shows the saved clock despite its case (%r)" % (scr.values(),))
    check(choose(sh, 1, "ticker"), "WK ticker chosen")
    save_boot(sh)
    import zeniba_settings
    s = zeniba_settings.load()
    check(zp._fold(s["foreground"]) == "clock", "saving the worker keeps the foreground (%r)" % (s,))


def case_clock():
    h.case("set clock: the clock app draws the new time; an invalid time is refused")
    volume(BASE, selection=("clock", None))
    sh = shell()
    calls = []
    real = board.rtc_set

    def spy(text):
        calls.append(text)
        return real(text)

    board.rtc_set = spy
    try:
        open_row(sh, "Set clock")
        check(sh.mode == "setclock", "Set clock opens its screen")
        scr = sh.screens["setclock"][0]
        scr.t = [2026, 2, 30, 12, 0, 0]
        scr.cur = 5
        press(sh, A)
        check(calls == [], "an invalid time never reaches rtc_set (%r)" % (calls,))
        check(board.rtc()[1][:3] == (2026, 12, 9), "the RTC keeps its date")
        scr.t = [2030, 1, 2, 3, 4, 5]
        scr.cur = 0
        press(sh, B)
        check(sh.mode == "settings" and calls == [], "B on the year goes back to Settings, the clock not set")
        press(sh, A)
        check(sh.mode == "setclock", "its row is still selected (%r)" % sh.mode)
        scr.t = [2030, 1, 2, 3, 4, 5]
        scr.cur = 5
        press(sh, A)
        check(calls == ["2030-01-02 03:04:05"], "rtc_set called once with the new time (%r)" % (calls,))
    finally:
        board.rtc_set = real
    t0 = z._ticks_ms()
    check(sh.resume(), "the held clock resumes")
    run(sh, 2500)
    seen = clock_seconds(since=t0)
    check(any(s.startswith("03:04:0") for s in seen), "the clock draws the new time (%r)" % (seen[:3],))


def shown(raw):
    """An entry name as text: bytes that do not decode show as code page 437."""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode()
    except UnicodeError:
        import zeniba_packages
        return zeniba_packages.cp437(raw)


def goto(sh, scr, name):
    """DOWN until the entry called name is selected."""
    for _ in range(len(scr.entries)):
        if shown(scr.entries[scr.sel][0]) == name:
            return True
        press(sh, DOWN)
    return bool(scr.entries) and shown(scr.entries[scr.sel][0]) == name


def case_browse():
    h.case("files: folders, sizes and pages inside the 160 x 120 panel; nothing written")
    volume(BASE, selection=("clock", None), many=12)
    sh = shell()
    import zeniba_files as zf

    drawn = []
    per_frame = []
    real_text, real_present = board.text, board.present

    def text_spy(x, y, s, scale, color):
        if sh.mode in ("files", "filesdel"):
            drawn.append((x, y, s, scale))
        return real_text(x, y, s, scale, color)

    def present_spy(vsync=False):
        if sh.mode in ("files", "filesdel"):
            per_frame.append(len(set(o[2] for o in board._state["ops"] if o[0] == "text")))
        return real_present(vsync)

    board.text, board.present = text_spy, present_spy
    try:
        w0 = h.writes()
        open_row(sh, "Files")
        check(sh.mode == "files", "Files opens its screen (%r)" % sh.mode)
        scr = sh.screens["files"][0]
        check(scr.path == "/system" and goto(sh, scr, "apps"), "/system lists apps")
        press(sh, A)
        check(scr.path == "/system/apps", "A opens /system/apps (%r)" % scr.path)
        want = [shown(e[0]) for e in scr.entries if shown(e[0]) != ".."]
        seen = []
        for _ in range(len(scr.entries)):
            for s in board._frames("shell")[-1][2]:
                seen.append(s[1:].rstrip("/"))
            press(sh, DOWN)
        missing = [n for n in want if n not in seen]
        check(len(want) >= 21 and not missing,
              "paging shows every package folder (%d, missing %r)" % (len(want), missing[:3]))
        check(goto(sh, scr, "clock"), "clock listed")
        press(sh, A)
        check(goto(sh, scr, "main.py"), "main.py listed in clock/")
        size = zf.size_text(len(shellkit.CLOCK))
        lines = board._frames("shell")[-1][2]
        check(any("main.py" in s and s.endswith(size) for s in lines), "a file shows its size %s (%r)" % (size, lines))
        press(sh, A)
        check(scr.message == "Read-only" and scr.path == "/system/apps/clock", "A on a file opens nothing")
        press(sh, C)
        check(scr.path == "/system/apps", "C goes up (%r)" % scr.path)
        press(sh, HOME)
        check(sh.mode == "launcher", "HOME leaves")
        check(per_frame and max(per_frame) <= 13, "at most 13 lines per frame (%r)" % (max(per_frame or [0]),))
        bad = [d for d in drawn if d[0] < 0 or d[1] < 0 or d[0] + len(d[2]) * 6 * d[3] > 160 or d[1] + 8 * d[3] > 120]
        check(drawn and not bad, "every text line lies inside the 160 x 120 panel (%r)" % (bad[:2],))
        check(h.writes() == w0, "browsing writes nothing")
    finally:
        board.text, board.present = real_text, real_present


def to_delete(sh, name):
    """Files, then /system/apps, then B on the folder name."""
    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    check(goto(sh, scr, "apps"), "/system lists apps")
    press(sh, A)
    check(goto(sh, scr, name), "/system/apps lists %s" % name)
    press(sh, B)
    check(sh.mode == "filesdel", "B on %s asks first (%r)" % (name, sh.mode))


def case_delete_cancel():
    h.case("delete: B keeps the package; files byte-identical, generations unchanged")
    volume(BASE, selection=("combo", "combo"))
    sh = shell()
    fg, wk = z.occupant(FG), z.occupant(WK)
    to_delete(sh, "combo")
    check(not sh.can_blank(), "the confirmation never goes dark")
    text = last_shell_text()
    check("held foreground #%d" % fg in text and "worker #%d" % wk in text,
          "the confirmation lists affected(): the held foreground and the worker (%r)" % text)
    d0, w0 = h.digest(h.PUBLIC), h.writes()
    press(sh, B)
    check(sh.mode == "files", "B returns to the browser")
    check(h.digest(h.PUBLIC) == d0 and h.writes() == w0, "cancel leaves the files byte-identical")
    check(z.occupant(FG) == fg and z.occupant(WK) == wk and z.phase(FG) == HELD,
          "cancel leaves the generations unchanged and the foreground held")


def case_delete_scope():
    h.case("delete scope: B deletes only app folders directly under /system/apps")
    files = dict(BASE)
    files["assets/readme.txt"] = b"keep"
    volume(files, selection=("combo", "combo"))
    sh = shell()
    d0, w0 = h.digest(h.PUBLIC), h.writes()
    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    check(goto(sh, scr, "apps"), "/system lists apps")
    press(sh, A)
    check(goto(sh, scr, ".."), "/system/apps lists ..")
    press(sh, B)
    check(sh.mode == "files" and scr.message == "Not an app folder"
          and h.digest(h.PUBLIC) == d0 and h.writes() == w0,
          "delete scope: B on .. is refused: the Files screen stays, the message says Not an app folder, the volume is unchanged")
    press(sh, C)
    check(goto(sh, scr, "assets"), "/system lists assets")
    press(sh, B)
    check(sh.mode == "files" and scr.message == "Not an app folder"
          and h.digest(h.PUBLIC) == d0 and h.writes() == w0,
          "delete scope: B on the /system folder assets is refused: the Files screen stays, the message says Not an app folder, the volume is unchanged")


def case_delete_cancel_keys():
    h.case("delete: HOME and C both cancel the confirmation and keep the package")
    volume(BASE, selection=("combo", "combo"))
    sh = shell()
    fg, wk = z.occupant(FG), z.occupant(WK)
    to_delete(sh, "combo")
    d0, w0 = h.digest(h.PUBLIC), h.writes()
    press(sh, HOME)
    check(sh.mode == "files" and h.digest(h.PUBLIC) == d0 and h.writes() == w0
          and z.occupant(FG) == fg and z.occupant(WK) == wk and z.phase(FG) == HELD,
          "delete: HOME cancels: files byte-identical, generations unchanged, back in the Files screen")
    press(sh, B)
    check(sh.mode == "filesdel", "B re-opens the confirmation for the same folder")
    press(sh, C)
    check(sh.mode == "files" and h.digest(h.PUBLIC) == d0 and h.writes() == w0
          and z.occupant(FG) == fg and z.occupant(WK) == wk and z.phase(FG) == HELD,
          "delete: C cancels: files byte-identical, generations unchanged, back in the Files screen")


def case_delete_confirm():
    h.case("delete: A stops what affected() lists, frees the slots, removes the folder")
    volume(BASE, selection=("combo", "combo"))
    sh = shell()
    fg, wk = z.occupant(FG), z.occupant(WK)
    to_delete(sh, "combo")
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted combo", "the launcher says Deleted combo (%r)" % sh.reason)
    sel = sh.items[sh.sel].label if sh.items else None
    check(sel == "Files", "after the delete the launcher keeps Files selected, not the row below it (%r)" % (sel,))
    check(z.occupant(FG) == 0 and z.occupant(WK) == 0, "both slots are free after the delete")
    nf = [n for n in sh.notices if n[0] == 2 and n[1] == FG and n[2] == fg]
    nw = [n for n in sh.notices if n[0] == 2 and n[1] == WK and n[2] == wk]
    check(nf and nf[0][3] == 1 and nw and nw[0][3] == 1, "both stopped by request (%r %r)" % (nf, nw))
    try:
        os.stat("/system/apps/combo")
        gone = False
    except OSError:
        gone = True
    check(gone, "the folder is removed")
    check(sh.catalog.get("combo") is None and sh.catalog.get("clock") is not None, "scan() drops combo only")
    check(select(sh, "Storage and recovery"), "recovery row listed")
    press(sh, A)
    check(sh.mode == "recovery", "recovery still opens")


def case_delete_busy():
    h.case("delete: refused while busy(); busy_begin() held for the whole deletion")
    volume(BASE, selection=("combo", "ticker"))
    sh = shell()
    fg, wk = z.occupant(FG), z.occupant(WK)
    to_delete(sh, "combo")
    d0 = h.digest(h.PUBLIC)
    sh.busy_begin()
    press(sh, A)
    sh.busy_end()
    msg = sh.screens["filesdel"][0].message
    check(sh.mode == "filesdel" and "Busy" in msg, "delete refused while busy() (%r)" % msg)
    check(h.digest(h.PUBLIC) == d0 and z.occupant(FG) == fg, "a refused delete writes and stops nothing")
    seen = []
    launch_results = []
    import zeniba_packages as zp

    def _busy_notice_hook(n):
        seen.append(sh.deleting)
        # Try to launch a different package while the delete is in progress.
        result = sh.launch(zp.find("ticker"), "foreground")
        launch_results.append(result)

    sh.on("notice", _busy_notice_hook)
    press(sh, A)
    check(seen and all(d > 0 for d in seen),
          "every notice during the delete sees busy_begin() open, so no launch can start (%r)" % (seen,))
    check(launch_results and not any(launch_results),
          "launch() during the delete is refused (results %r)" % (launch_results,))
    check(sh.deleting == 0 and not sh.busy(), "busy_end() closed the section")
    check(z.occupant(WK) == wk, "the unrelated worker keeps running")


def case_delete_default():
    h.case("delete: the saved default is cleared and the next boot shows it")
    volume(BASE, selection=("combo", "ticker"))
    sh = shell()
    to_delete(sh, "combo")
    press(sh, A)
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["foreground"] is None and s["worker"] == "ticker", "the foreground key is cleared, the worker kept (%r)" % (s,))
    sh = shell()
    check(sh.logged.has("boot selection foreground=None worker='ticker'"), "the next boot shows the key cleared")
    check(z.occupant(FG) == 0 and z.occupant(WK) != 0, "the boot starts the worker only")


def case_unreadable_file():
    h.case("delete: a package holding a name that is not UTF-8 lists, deletes and clears the selection")
    files = dict(BASE)
    files[b"caf\x82.txt"] = b"x"                # a root file, stored as code page 437
    files[b"apps/combo/caf\x82.txt"] = b"y"     # inside the existing combo folder
    h.make_vendor_fat(files, shellkit.dirs_of(BASE))
    b = shellkit.boot()
    b.st.save("combo", None)
    h.down()
    sh = shell()
    import zeniba_files as zf

    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    check(sh.mode == "files" and not sh.logged.has("raised") and scr.path == "/system" and scr.entries,
          "Files opens on a volume with a name that is not UTF-8 (%r, %r)" % (sh.mode, scr.message))
    try:
        entries = zf.list_dir("/system")
        err = None
    except Exception as e:  # noqa: BLE001
        entries, err = [], repr(e)
    check(err is None and any(shown(e[0]) == "caf\u00e9.txt" for e in entries),
          "list_dir(/system) lists the name that is not UTF-8 as caf\u00e9.txt (%r)" % (err,))
    check([e[3] for e in entries if e[0] == b"caf\x82.txt"] == [False],
          "list_dir marks the name that is not UTF-8 unreadable")
    to_delete(sh, "combo")
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted combo", "the package deletes (%r)" % sh.reason)
    try:
        os.stat("/system/apps/combo")
        gone = False
    except OSError:
        gone = True
    check(gone, "the whole package folder, including the file that is not UTF-8, is removed")
    check(sh.catalog.get("combo") is None, "scan() no longer lists combo")
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["foreground"] is None, "the saved foreground key is cleared (%r)" % (s,))


def case_unreadable_guard():
    h.case("files: A and B on a folder whose name is not readable are refused with Name not readable")
    volume(BASE)
    sh = shell()
    import zeniba_files as zf

    real = zf.list_dir

    def fake(path):
        entries = real(path)
        # The port's mkdir raises on a name that is not UTF-8, so the entry
        # list_dir would return for such a folder is injected here. The
        # four-item shape only exists once the listing keeps raw bytes
        # names; before that there is nothing to inject and the checks
        # below fail on their own.
        if path == "/system/apps" and entries and len(entries[0]) == 4:
            entries = entries + [(b"d\x82p", True, 0, False)]
        return entries

    zf.list_dir = fake
    try:
        w0 = h.writes()
        open_row(sh, "Files")
        check(sh.mode == "files", "Files opens (%r)" % sh.mode)
        scr = sh.screens["files"][0]
        check(goto(sh, scr, "apps"), "/system lists apps")
        press(sh, A)
        check(scr.path == "/system/apps", "A opens /system/apps (%r)" % scr.path)
        check(goto(sh, scr, "d\u00e9p"), "the injected unreadable folder is listed")
        press(sh, A)
        check(scr.message == "Name not readable" and scr.path == "/system/apps",
              "A on an unreadable name shows Name not readable and the path is unchanged (%r, %r)" % (scr.message, scr.path))
        press(sh, B)
        check(sh.mode == "files" and scr.message == "Name not readable" and sh.deleting == 0
              and h.writes() == w0,
              "B on an unreadable name shows Name not readable: the mode stays the Files screen and the write log is unchanged (%r, %r)" % (sh.mode, scr.message))
    finally:
        zf.list_dir = real


def case_delete_too_deep():
    h.case("delete: a package one folder deeper than DEPTH_MAX is refused; one exactly at the limit deletes")
    files = dict(BASE)
    # Two packages under /system/apps. "deep9" nests DEPTH_MAX+1 = 9 folders
    # (d0..d8, a file at the bottom): tree_depth_ok visits them at depth
    # 1..9 and refuses at the 9th, where remove_tree would raise too. "deep8"
    # nests exactly DEPTH_MAX = 8 folders (d0..d7), the deepest tree that
    # deletes. Each holds a file at the bottom.
    files["apps/deep9/app.json"] = b'{"name": "Deep9", "foreground": "main.py"}'
    files["apps/deep9/main.py"] = app(51)
    files["apps/deep9/" + "/".join("d%d" % i for i in range(9)) + "/file.txt"] = b"deep payload"
    files["apps/deep8/app.json"] = b'{"name": "Deep8", "foreground": "main.py"}'
    files["apps/deep8/main.py"] = app(50)
    files["apps/deep8/" + "/".join("d%d" % i for i in range(8)) + "/file.txt"] = b"shallow payload"
    volume(files, selection=("combo", None))
    sh = shell()
    fg = z.occupant(FG)
    # One folder past the limit: refused before anything happens.
    d0 = h.digest(h.PUBLIC)
    to_delete(sh, "deep9")
    press(sh, A)
    # The message "Folder too deep" must be shown and the screen stays on filesdel
    msg = sh.screens["filesdel"][0].message
    check("Folder too deep" in msg,
          "delete of a package DEPTH_MAX+1 folders deep shows Folder too deep (%r)" % msg)
    # Files must be byte-identical (nothing was removed)
    check(h.digest(h.PUBLIC) == d0, "too-deep delete leaves the files byte-identical")
    # The running foreground generation must be unchanged (nothing was stopped)
    check(z.occupant(FG) == fg, "too-deep delete does not stop the running app (%d != %d)" % (z.occupant(FG), fg))
    # sh.busy() must be False (no busy section was opened)
    check(not sh.busy(), "too-deep delete leaves busy() False")
    # Exactly at the limit: the delete goes through.
    to_delete(sh, "deep8")
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted deep8",
          "a package DEPTH_MAX folders deep deletes (%r)" % sh.reason)
    try:
        os.stat("/system/apps/deep8")
        gone = False
    except OSError:
        gone = True
    check(gone, "the package folder at the depth limit is removed")
    check(sh.catalog.get("deep8") is None, "scan() no longer lists deep8")

def case_delete_case_fold_clear():
    h.case("delete: clearing the selection folds case, as FAT compares names")
    volume(BASE, selection=("COMBO", None))
    sh = shell()
    to_delete(sh, "combo")
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted combo", "the package deletes (%r)" % sh.reason)
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["foreground"] is None,
          "deleting combo clears the differently-cased saved foreground key (%r)" % (s,))
    sh = shell()
    check(sh.logged.has("boot selection foreground=None worker=None"),
          "the next boot shows the key still cleared")


def case_delete_worker_case_fold():
    h.case("delete: the saved worker key clears when its differently-cased package deletes")
    volume(BASE, selection=(None, "TICKER"))
    sh = shell()
    to_delete(sh, "ticker")
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted ticker", "the package deletes (%r)" % sh.reason)
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["worker"] is None,
          "the saved worker key cleared despite the different case (%r)" % (s,))
    sh = shell()
    check(sh.logged.has("boot selection foreground=None worker=None"),
          "the next boot shows the key still cleared")


def case_delete_failures():
    h.case("delete failures: stop failure keeps files and clears busy; remove failure clears busy and allows launch")
    # --- Part 1: stop_package returns False ---
    volume(BASE, selection=("combo", None))
    sh = shell()
    to_delete(sh, "combo")
    d0 = h.digest(h.PUBLIC)
    real_stop = sh.stop_package

    def fake_stop_fail(pkg_id):
        return False

    sh.stop_package = fake_stop_fail
    try:
        press(sh, A)
    finally:
        sh.stop_package = real_stop
    msg = sh.screens["filesdel"][0].message
    check("An app did not stop" in msg,
          "stop failure shows the failure message on screen (%r)" % msg)
    check(sh.deleting == 0 and not sh.busy(),
          "stop failure: busy is cleared (deleting=%d busy=%r)" % (sh.deleting, sh.busy()))
    check(h.digest(h.PUBLIC) == d0,
          "stop failure: the package folder still exists with all its files")
    # --- Part 2: remove_tree raises OSError ---
    volume(BASE, selection=("combo", None))
    sh = shell()
    to_delete(sh, "combo")
    import zeniba_files as zf

    real_remove = zf.remove_tree

    def fake_remove_fail(path, depth=0):
        raise OSError(5, "I/O error")

    zf.remove_tree = fake_remove_fail
    try:
        press(sh, A)
    finally:
        zf.remove_tree = real_remove
    msg = sh.screens["filesdel"][0].message
    check("Delete failed" in msg,
          "remove failure shows the failure message on screen (%r)" % msg)
    check(sh.deleting == 0 and not sh.busy(),
          "remove failure: busy is cleared (deleting=%d busy=%r)" % (sh.deleting, sh.busy()))
    # The shell can launch an app after a failed delete.
    run(sh, 200)
    import zeniba_packages as zp

    check(sh.launch(zp.find("ticker"), "worker"),
          "remove failure: the shell can launch after the failed delete")


def case_delete_depth_read_error():
    h.case("delete failure: a read error while checking the depth shows Delete failed and stops nothing")
    volume(BASE, selection=("combo", None))
    sh = shell()
    fg = z.occupant(FG)
    to_delete(sh, "combo")
    d0 = h.digest(h.PUBLIC)
    import zeniba_files as zf

    real_depth = zf.tree_depth_ok

    def fake_depth_fail(path, depth=0):
        raise OSError(5, "I/O error")

    zf.tree_depth_ok = fake_depth_fail
    try:
        press(sh, A)
    finally:
        zf.tree_depth_ok = real_depth
    msg = sh.screens["filesdel"][0].message
    check(msg.startswith("Delete failed"),
          "depth read error shows a Delete failed message (%r)" % msg)
    check(not (sh.mode == "launcher" and "failed" in sh.reason),
          "the shell is not thrown back to the launcher with a failed reason (%r, %r)" % (sh.mode, sh.reason))
    try:
        os.stat("/system/apps/combo")
        gone = False
    except OSError:
        gone = True
    check(not gone and h.digest(h.PUBLIC) == d0, "the package folder still exists with all its files")
    check(z.occupant(FG) == fg and z.phase(FG) == HELD,
          "the running foreground keeps its generation (was %d, now %d)" % (fg, z.occupant(FG)))
    check(not sh.busy(), "no busy section was opened")


case_attach()
case_boot_selectors()
case_boot_case_fold()
case_clock()
case_browse()
case_delete_cancel()
case_delete_scope()
case_delete_cancel_keys()
case_delete_confirm()
case_delete_busy()
case_delete_default()
case_delete_case_fold_clear()
case_delete_worker_case_fold()
case_delete_too_deep()
case_delete_failures()
case_delete_depth_read_error()
case_unreadable_file()
case_unreadable_guard()
h.finish("setup")
