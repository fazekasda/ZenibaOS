# SPDX-License-Identifier: Apache-2.0
#
# A format in the native images' shell stops the apps and leaves none of their
# files to close later (patches/format-stops-apps.patch; the V1 shell and the
# CTF image do not have it). Run by experiment/launcher/test/run.py with
# format_apps_mutants.py, in netnative-shell-workflow.
#
# Recovery offers the settings format only while zeniba_storage says "unmounted". An
# app has no file on "/" then, except after a format that was interrupted
# between its mount and its last line: "/" is mounted and the state still says
# "unmounted". interrupted() makes that state with a KeyboardInterrupt, as
# Ctrl-C at the console does.
#
# The app volume is mounted when it is formatted, so there any worker can have
# a file open.
#
# This port closes files inside the collection, so nothing here needs the
# self.pump(0) of drop_files(), which closes them on the badge, and no case
# fails without it.
#
# It needs a port with patches/readonly-erase.patch. On one without it
# case_kept_file() must fail, which netnative-shell-workflow checks.
#
# Prints "format_apps: ok".
import gc

from shellkit import (A, B, BASE, FG, HOME, WIFI, WK, check, h, last_shell_text, press, rp2, run, shell, stuck,
                      to_recovery, volume, z)

ITEM = "Format settings volume"
PADS = 14
WRITER = b"""import _zeniba as z
PATH = "/note"
OUT = [None, 0]


def tick(ctx, h):
    if OUT[0] is None:
        OUT[0] = open(PATH, "w")
    OUT[0].write("old volume ")
    OUT[1] += 1


def start(ctx):
    z.after(100, tick, 100)


def on_event(ctx, kind, arg):
    pass
"""
FILES = dict(BASE)
FILES["apps/writer/app.json"] = b'{"worker": "w.py", "name": "Writer"}'
FILES["apps/writer/w.py"] = WRITER
FILES["apps/appnote/app.json"] = b'{"worker": "w.py", "name": "Appnote"}'
FILES["apps/appnote/w.py"] = WRITER.replace(b'"/note"', b'"/system/note.txt"')


def erase(sh, item=ITEM):
    to_recovery(sh, item)
    press(sh, A)
    check(sh.mode == "confirm", "%s asks first" % item)
    for _ in range(3):
        press(sh, B)


def package(sh, name):
    return [i.pkg for i in sh.items if i.pkg is not None and i.pkg.id == name][0]


def interrupted():
    """A shell in the launcher, "/" mounted and its state "unmounted"."""
    volume(FILES, wifi=WIFI)
    rp2.FLASH[h.PRIVATE[0]:h.PRIVATE[0] + 8192] = b"\x00" * 8192
    sh = shell()
    import zeniba_storage as zs

    real = zs._mount

    def ctrl_c(bdev, root):
        real(bdev, root)
        raise KeyboardInterrupt

    zs._mount = ctrl_c
    try:
        erase(sh)
        left = False
    except KeyboardInterrupt:
        left = True
    finally:
        zs._mount = real
    check(left and "/" in h.points() and zs.private_state()[0] == zs.UNMOUNTED,
          "an interrupted format leaves / mounted and the state unmounted")
    sh.open_launcher("")
    return sh


def with_writer(pads=0):
    """interrupted(), then the clock held by HOME and a worker that has a file
    with unsaved data open on "/". pads: files written there before, which fill
    the root directory's block until the next save has to erase the other one."""
    sh = interrupted()
    for _ in range(pads):
        with open("/pad", "w") as f:
            f.write("abc")
    check(sh.launch(package(sh, "writer"), "worker"), "the worker starts")
    check(sh.launch(package(sh, "clock"), "foreground"), "the clock starts")
    run(sh, 2000)
    out = z.modules(WK)["w"].OUT
    check(out[0] is not None and out[1] > 0, "the worker has a file open on /")
    press(sh, HOME)
    check(z.occupant(FG) and z.occupant(WK), "both slots are occupied")
    return sh


flash_calls = [0]


def counted(_self, _block, _n, _offset):
    # Runs with the heap locked: a closure of this size would allocate.
    flash_calls[0] += 1
    return True


def late_closes():
    """Collects, and returns how often that reached the flash. Only the close
    of a file that a stopped app left open does. This port runs the close with
    the heap locked, so the stand-in for the flash fails and nothing is
    written. The badge runs it later with the heap free, and writes."""
    flash_calls[0] = 0
    real = rp2.Flash._ok
    rp2.Flash._ok = counted
    try:
        gc.collect()
    finally:
        rp2.Flash._ok = real
    return flash_calls[0]


def case_open_file():
    h.case("settings format: the apps stop and their files close before the first write")
    sh = with_writer()
    svc = sh.svc
    link = sh.net_note
    check(svc is not None, "the network service runs")
    import zeniba_storage as zs

    real = zs.format_private
    seen = []

    def spy(confirm):
        seen.append((z.occupant(FG), z.occupant(WK)))
        return real(confirm)

    zs.format_private = spy
    try:
        erase(sh)
    finally:
        zs.format_private = real
    check(seen == [(0, 0)], "both slots free before the settings format (%r)" % (seen,))
    check(zs.private_state()[0] == zs.FORMATTED and sh.mode == "launcher", "formatted, on the launcher")
    check(sh.reason == "Boot apps and preferences erased. Apps kept.", "the result: %r" % sh.reason)
    fresh = h.digest(h.PRIVATE)
    run(sh, 1000)
    n = late_closes()
    check(n == 0, "no file of a stopped app closes after the format (%d flash calls)" % n)
    run(sh, 1000)
    check(h.digest(h.PRIVATE) == fresh, "nothing of the old volume is written into the new one")
    check(h.private_names() == [], "the new volume is empty (%r)" % (h.private_names(),))
    check(sh.svc is svc and sh.net_note == link, "the network goes on (%r)" % sh.net_note)
    import zeniba_settings as st

    st.save("clock", None)
    h.down()
    b = h.boot()
    check(b.private[0] == zs.MOUNTED and b.st.load()["foreground"] == "clock",
          "after a reset the volume mounts and keeps a selection (%r)" % (b.private,))
    h.down()


def late_write(f, region, name):
    """The close of a file object that outlived the format, as one does that
    the collector still sees on a stack."""
    before = h.digest(region)
    try:
        f.write("late")
    except (OSError, ValueError):
        pass
    try:
        f.close()
    except OSError:
        pass
    check(h.digest(region) == before, "%s: a file that outlived the format changes nothing" % name)


def case_kept_file():
    h.case("settings format: a file object that the collection does not find")
    sh = with_writer()
    kept = z.modules(WK)["w"].OUT[0]
    erase(sh)
    check(sh.reason == "Boot apps and preferences erased. Apps kept.", "formatted: %r" % sh.reason)
    late_write(kept, h.PRIVATE, "settings volume")
    h.down()


def case_kept_file_erase():
    h.case("settings format: the late close would erase a block of the new volume")
    sh = with_writer(PADS)
    kept = z.modules(WK)["w"].OUT[0]
    erase(sh)
    check(sh.reason == "Boot apps and preferences erased. Apps kept.", "formatted: %r" % sh.reason)
    with open("/boot", "w") as f:
        f.write("clock")
    late_write(kept, h.PRIVATE, "settings volume")
    h.down()
    b = h.boot()
    try:
        left = h.read("/boot")
    except OSError as e:
        left = e
    check(b.private[0] == b.zs.MOUNTED and left == b"clock",
          "after a reset the new volume still has its file (%r, %r)" % (b.private, left))
    h.down()


def with_app_note():
    volume(FILES, wifi=WIFI)
    sh = shell()
    sh.open_launcher("")
    check(sh.launch(package(sh, "appnote"), "worker"), "the worker starts")
    run(sh, 1000)
    out = z.modules(WK)["w"].OUT
    check(out[0] is not None and out[1] > 0, "the worker has a file with unsaved data open on /system")
    return sh, out


def formatted_app_volume(sh):
    erase(sh, "Format the app volume")
    check(sh.mode == "launcher" and sh.reason.startswith("Formatted."), "formatted: %r" % sh.reason)
    check(not z.occupant(WK), "the worker is stopped")


def case_app_volume():
    h.case("app volume format: the worker's file closes before the format")
    sh, out = with_app_note()
    del out
    formatted_app_volume(sh)
    fresh = h.digest(h.PUBLIC)
    n = late_closes()
    check(n == 0, "app volume: no file of a stopped app closes after the format (%d flash calls)" % n)
    check(h.digest(h.PUBLIC) == fresh, "the new app volume is as it was formatted")
    h.down()
    b = h.boot()
    check(b.public[0] == b.zv.MOUNTED and h.errno_of(lambda: open("/system/note.txt")) == 2,
          "after a reset the volume mounts without the old file (%r)" % (b.public,))
    h.down()


def case_app_volume_kept_file():
    h.case("app volume format: a file object that the collection does not find")
    sh, out = with_app_note()
    kept = out[0]
    formatted_app_volume(sh)
    late_write(kept, h.PUBLIC, "app volume")
    h.down()
    b = h.boot()
    check(b.public[0] == b.zv.MOUNTED and h.errno_of(lambda: open("/system/note.txt")) == 2,
          "after a reset the volume mounts without the old file (%r)" % (b.public,))
    with open("/system/new.txt", "w") as f:
        f.write("x")
    check(h.read("/system/new.txt") == b"x", "the new volume takes a write")
    h.down()


def case_refused(slot, name):
    h.case("settings format: refused when the %s does not stop" % name)
    sh = with_writer()
    svc, gen = sh.svc, z.occupant(slot)
    import zeniba_storage as zs

    real = zs.format_private
    calls = []

    def spy(confirm):
        calls.append(confirm)
        return zs.private_state()

    zs.format_private = spy
    undo = stuck(slot)
    try:
        erase(sh)
    finally:
        undo()
        zs.format_private = real
    check(calls == [], "the settings format is refused: %s still runs" % name)
    check(z.occupant(slot) == gen and sh.svc is svc, "the %s and the network are left running" % name)
    text = last_shell_text()
    check(sh.mode == "recovery" and "An app did not stop, so nothing was erased." in text,
          "recovery says so (%r)" % text)
    check(ITEM in [i[0] for i in sh.recovery_items], "the format is offered again")
    h.down()


case_open_file()
case_kept_file()
case_kept_file_erase()
case_app_volume()
case_app_volume_kept_file()
case_refused(WK, "worker")
case_refused(FG, "held app")
h.finish("format_apps")
