# SPDX-License-Identifier: Apache-2.0
#
# Host fixture: a settings save the flash service refuses, through the
# MicroPython VFS and littlefs of the pinned tree, on the private partition
# as zeniba_storage mounts it. Run like boot_mount.py:
#
#   micropython -X heapsize=96M settings_save.py <storage dir> <fakes dir>
#
# The fake rp2.Flash reports a refused erase or program as -EBUSY, the
# return value the patched rp2_flash.c gives littlefs, so littlefs runs its
# own error handling. Each case checks that the previous settings survive on
# the same mount and after a remount, and that the next save on the same
# mount succeeds.
import os
import sys

import vfs

src, fakes = sys.argv[1], sys.argv[2]
sys.path.insert(0, fakes)
sys.path.insert(0, src)

import rp2  # noqa: E402
import zeniba_storage as zs  # noqa: E402

ROOT = "/priv"
SETTINGS = ROOT + "/settings.json"
TMP = SETTINGS + ".tmp"

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def text(n, size):
    head = '{"foreground": "apps/clock", "seq": %d, "pad": "' % n
    return head + "x" * (size - len(head) - 2) + '"}'


def save(t, refuse_at_close=None):
    """Write-then-rename. refuse_at_close=(after, count, partial) arms the
    refusal after the data is written, so it hits the close and rename."""
    f = open(TMP, "w")
    try:
        f.write(t)
        if refuse_at_close is not None:
            rp2.refuse["after"], rp2.refuse["count"], rp2.refuse["partial"] = refuse_at_close
    finally:
        f.close()
    os.rename(TMP, SETTINGS)


def read():
    with open(SETTINGS) as f:
        return f.read()


def remount():
    vfs.umount(ROOT)
    return zs.mount_boot(root=ROOT, log=lambda s: None)


rp2.reset()
check(zs.mount_boot(root=ROOT, log=lambda s: None)[0] == zs.FORMATTED, "blank private partition formatted")
saved = text(1, 3000)
save(saved)
check(read() == saved, "first save reads back")

cases = (
    # name, settings size, refusal (after, count, partial) armed before close
    ("refused at once, small file in the cache", 200, (0, 1000, False)),
    ("refused at once, file spans blocks", 9000, (0, 1000, False)),
    ("first unit accepted, then refused", 9000, (1, 1000, False)),
    ("a program writes half its pages, then refused", 9000, (0, 1000, True)),
    ("only the rename's commit refused", 600, (2, 1000, False)),
)
n = 2
for name, size, refusal in cases:
    print("-- " + name)
    attempt = text(n, size)
    n += 1
    before = rp2.counts["refused"]
    try:
        save(attempt, refusal)
        failed = None
    except OSError as e:
        failed = e
    rp2.refuse["count"] = 0
    refused = rp2.counts["refused"] - before
    if failed is None:
        # Nothing reached flash after the refusal was armed: the save is
        # complete and must read back whole.
        check(refused == 0 and read() == attempt, "%s: no refusal hit, the save is complete" % name)
        saved = attempt
    else:
        check(failed.errno == 16, "%s: the save fails with EBUSY from the service (%r)" % (name, failed))
        check(refused > 0, "%s: %d refused operations" % (name, refused))
        check(read() == saved, "%s: the previous settings read back on the same mount" % name)
    # The next save on the same mount succeeds.
    attempt = text(n, size)
    n += 1
    try:
        save(attempt)
        ok = read() == attempt
    except OSError as e:
        ok = False
        print("     next save: %r" % (e,))
    check(ok, "%s: the next save on the same mount succeeds" % name)
    saved = attempt
    check(remount()[0] == zs.MOUNTED and read() == saved, "%s: a remount sees the last good save" % name)
    check(sorted(os.listdir(ROOT)) in (["settings.json"], ["settings.json", "settings.json.tmp"]),
          "%s: the volume lists (%r)" % (name, os.listdir(ROOT)))

vfs.umount(ROOT)
if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("settings_save: ok")
