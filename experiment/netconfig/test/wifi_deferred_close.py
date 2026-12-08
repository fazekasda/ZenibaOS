# SPDX-License-Identifier: Apache-2.0
#
# S06 host fixture: a Wi-Fi writer whose close() failed must never write
# again, however late its close is retried.
#
#   micropython wifi_deferred_close.py <src> <fakes> patched|control
#
# A save is refused by the flash service at the point where the writer's
# close() fails. The fixture keeps that file object alive, as a finaliser
# queued on core 0 or the soft-reset sweep (gc_sweep_all) would, releases
# the public volume as S05 does, lets a host write benign sentinel files,
# and remounts. Then it runs the late close the finaliser would run. With
# the S06 patch (vfs-fat-close-invalidates) the public partition must stay
# byte-identical and the host's files intact. The control run uses the
# unpatched port and must show the hazard: the late close writes stale
# sectors. The fake rp2.Flash cannot do I/O from a real finaliser (the heap
# is locked there), so the fixture calls close() itself, which is the call
# the finaliser makes (mp_stream_close).
import gc
import sys

MODE = sys.argv[3]

from s06_harness import (  # noqa: E402
    NET_A, NET_B, boot, case, check, down, finish, host_read, host_remove, host_write, platform_note,
)
import s03_harness as h  # noqa: E402
import rp2  # noqa: E402

platform_note()
SENTINEL = bytes(range(256)) * 16  # benign: no record, no credential
SENTINEL_RECORD = b'{"v": 1, "selected": null, "networks": []}'


class Writer:
    """Wraps the save's file object: keeps it alive and records whether its
    close() failed."""

    kept = []

    def __init__(self, f):
        self.f = f
        self.close_error = None

    def write(self, data):
        return self.f.write(data)

    def flush(self):
        return self.f.flush()

    def close(self):
        try:
            self.f.close()
        except OSError as e:
            self.close_error = e
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def capturing_open(path, mode="r"):
    f = open(path, mode)
    if "w" in mode:
        w = Writer(f)
        Writer.kept.append(w)
        return w
    return f


case("writers whose close failed")
b = boot()
b.wf.save(*NET_A)
base = bytes(rp2.FLASH)
down()
tried, stale = [], []
for k in range(40):
    rp2.FLASH[:] = base
    b = boot()
    Writer.kept = []
    b.wf.open = capturing_open
    rp2.refuse["after"], rp2.refuse["count"], rp2.refuse["partial"] = k, 1000, False
    try:
        b.wf.save(*NET_B)
        raised = False
    except OSError:
        raised = True
    rp2.refuse["count"] = 0
    w = Writer.kept[0] if Writer.kept else None
    if not raised:
        down()
        break
    if w is None or w.close_error is None:
        down()
        continue
    # S05's handoff: release, a host edits the volume, the badge remounts.
    b.zv.release_public()
    host_remove("wifi.new")
    host_write("wifi.json", SENTINEL_RECORD)
    host_write("sentinel.bin", SENTINEL)
    b.zv.retry_public()
    before = h.digest(h.PUBLIC)
    writes0 = h.writes()
    # The late close, as the finaliser or the soft-reset sweep runs it.
    late = None
    try:
        w.f.close()
    except OSError as e:
        late = e
    writes = h.writes() - writes0
    w = None
    Writer.kept = []
    gc.collect()
    changed = h.digest(h.PUBLIC) != before
    intact = (host_read("sentinel.bin") == SENTINEL and host_read("wifi.json") == SENTINEL_RECORD
              and host_read("wifi.new") is None)
    tried.append(k)
    print("refused from op %d: close failed; late close: %d flash writes, error %r, partition %s, host files %s"
          % (k, writes, late, "CHANGED" if changed else "unchanged", "intact" if intact else "DAMAGED"))
    if writes or changed or not intact:
        stale.append(k)
    if MODE == "patched":
        check(writes == 0 and late is None and not changed and intact,
              "refused from op %d: the late close does no I/O; partition and host files unchanged" % k)
        check(b.wf.load()["networks"] == [], "refused from op %d: the badge reads the host's record" % k)
        b.wf.save(*NET_A)
        down()
        b = boot()
        check(b.wf.load()["selected"] == NET_A[0], "refused from op %d: a new save succeeds and survives a reboot" % k)
    down()
check(len(tried) >= 2, "the sweep found saves whose writer's close failed (%r)" % (tried,))
if MODE == "control":
    check(stale, "control: on the unpatched port a late close writes stale sectors (from ops %r)" % (stale,))

finish("wifi_deferred_close" if MODE == "patched" else "wifi_deferred_close control")
