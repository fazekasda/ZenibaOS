# SPDX-License-Identifier: Apache-2.0
#
# Shared harness for the S06 host fixtures. It extends the S03 harness
# (experiment/volumes/test/s03_harness.py, copied beside this file by the
# check): the same pinned unix port, the same fake rp2.Flash with power-cut,
# refusal and read-failure injection, and boot() running the image's exact
# _boot_fat.py. boot() here also re-imports zeniba_wifi, as a soft reset
# does, and returns it as b.wf.
#
#   micropython <fixture>.py <dir with the S06, S03 and S02 boot modules>
#       <dir with fake rp2.py and generated _zeniba_flash.py> [...]
import os
import sys

import s03_harness as h
from s03_harness import MAIN, PUBLIC, check, down, finish, read  # noqa: F401
import rp2
import vfs

h.MODULES = h.MODULES + ("zeniba_wifi",)

# Synthetic test identities. Nothing real: no fixture log, report or
# artifact may contain anything else, and the runner checks that none of
# these strings reaches stdout.
NET_A = ("zeniba-synthetic-a", "synthetic-passphrase-a1")
NET_B = ("zeniba-synthetic-b", "synthetic-passphrase-b2")
NET_C = ("zeniba-synthetic-c", "")
NET_D = ("zeniba-synthetic-d", "ab" * 32)
NET_E = ("zeniba-synthetic-e", "synthetic-passphrase-e5")  # SET03 wifi_trial
SECRETS = (NET_A[0], NET_A[1], NET_B[0], NET_B[1], NET_C[0], NET_D[0], NET_D[1], NET_E[0], NET_E[1])


def boot(prepare=None):
    """h.boot() with zeniba_wifi imported fresh before anything is mounted:
    once the private volume is at "/", the module directories are out of
    reach, as on the badge, where it is frozen."""

    def first(b):
        b.wf = __import__("zeniba_wifi")
        if prepare is not None:
            prepare(b)

    return h.boot(first)


def case(name):
    h.case(name)
    h.make_vendor_fat()


def host_view():
    """Mounts the public partition as a host sees it over USB, outside the
    flash service and the S03 mount: a second VfsFat on the raw bytes.
    Returns the mount point; call host_done() afterwards."""
    fs = vfs.VfsFat(rp2.Raw(PUBLIC[0], PUBLIC[1]))
    vfs.mount(fs, "/host")
    return "/host"


def host_done():
    vfs.umount("/host")


def host_read(name):
    """A file's bytes as stored on flash, or None if absent."""
    host_view()
    try:
        try:
            return read("/host/" + name)
        except OSError:
            return None
    finally:
        host_done()


def host_write(name, data):
    host_view()
    try:
        with open("/host/" + name, "wb") as f:
            f.write(data)
    finally:
        host_done()


def host_remove(name):
    host_view()
    try:
        try:
            os.remove("/host/" + name)
        except OSError:
            pass
    finally:
        host_done()


def no_secret(text, what):
    leaked = [i for i, s in enumerate(SECRETS) if s and s in text]
    check(not leaked, "%s contains no synthetic SSID or key (leaked indexes %r)" % (what, leaked))


class capture:
    """A print stand-in that records every line."""

    def __init__(self):
        self.lines = []

    def __call__(self, *args):
        self.lines.append(" ".join(str(a) for a in args))


def errno_of(fn, *args):
    try:
        fn(*args)
    except OSError as e:
        return e.errno
    except Exception as e:  # noqa: BLE001
        return type(e).__name__
    return None


def ssids(summ):
    return [n["ssid"] for n in summ["networks"]]


def platform_note():
    print("note: pinned MicroPython unix port %s, FAT and littlefs drivers of the pinned tree, "
          "fake rp2.Flash" % (sys.implementation.version,))
