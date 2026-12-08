# SPDX-License-Identifier: Apache-2.0
#
# Replaces the S02 _boot_fat.py in the ZenibaOS S03 image. The rp2 port runs
# it first after mp_init(), on every power-on and soft reset, before any
# volume is mounted.
#
# Firmware code first. mp_init() sets sys.path to ["", ".frozen", "/lib"],
# and "" is the current directory, "/", which is about to become the private
# littlefs. A same-name file there (zeniba_volumes.py, json.py, os.py...)
# would shadow the frozen module or the extensible built-in it imports. So
# before anything is mounted this file puts ".frozen" first and imports every
# module the boot, main.py and recovery use. With nothing mounted these can
# only resolve to frozen or built-in code, and sys.modules keeps them. The
# owner's files are left where they are; other names still import from "/".
#
# Next, while nothing is mounted at "/", the refusing placeholder goes to
# /system. From then on /system always holds the placeholder or the public
# FAT, so no path under it can reach the private volume, including a
# "system" directory an owner left there.
#
# Then the private littlefs is mounted at / by zeniba_storage exactly as in
# S02: formatted only when erased, anything else left untouched. The public
# FAT is mounted read-write at /system by zeniba_volumes, which retries I/O
# errors and never formats. Neither step raises an Exception. pyexec runs
# this frozen file with interrupts off, and boot_context() keeps the public
# transitions from turning Ctrl-C back on. If an exception still leaves the
# private mount, the public mount runs in the finally clause.
import sys

sys.path[:] = [".frozen"] + [p for p in sys.path if p != ".frozen"]

# Every extensible built-in of the pinned tree (MP_REGISTER_EXTENSIBLE_MODULE
# in py/, extmod/ and ports/rp2/; volumes-boot-tests checks the list). A
# file of the same name on a search path wins over these. Importing a
# built-in does not enter it in sys.modules, so each is loaded while no
# volume is mounted and stored there explicitly: every later import, by
# firmware or an app, finds the built-in first. Names this build lacks are
# skipped.
for _name in ("array", "binascii", "bluetooth", "collections", "cryptolib", "errno", "hashlib",
              "heapq", "io", "json", "machine", "os", "platform", "random", "re", "select",
              "socket", "string", "struct", "time", "websocket"):
    try:
        sys.modules[_name] = __import__(_name)
    except ImportError:
        pass
del _name

import vfs  # noqa: E402
import rp2  # noqa: E402,F401
import _zeniba_flash  # noqa: E402,F401
import zeniba_storage  # noqa: E402
import zeniba_volumes  # noqa: E402
import zeniba_settings  # noqa: E402,F401
import zeniba_recovery  # noqa: E402,F401

zeniba_volumes.boot_context(True)
try:
    zeniba_volumes.cover()
    try:
        zeniba_storage.mount_boot()
    finally:
        try:
            zeniba_volumes.mount_boot()
        except Exception as e:  # noqa: BLE001
            try:
                print("ZenibaOS: public volume boot mount failed: %r" % (e,))
            except Exception:  # noqa: BLE001
                pass
finally:
    zeniba_volumes.boot_context(False)

del vfs
