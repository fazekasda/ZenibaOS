# SPDX-License-Identifier: Apache-2.0
#
# N02f: the USB disk mode handover on the S06 FAT harness. While the badge
# has released the public volume for USB, save, select and forget are
# refused with ENODEV and load reports the volume unavailable; after
# retry_public() remounts it, the saved record and its selection load
# unchanged. Mirrors the "USB edit" case of experiment/netconfig/test/
# wifi_storage.py, without a host edit. Synthetic identities only: no
# SSID, key or machine path reaches the output. Staged and run on the
# pinned netcfg unix port by fat_fixture.run_fixture():
#
#   micropython -X heapsize=96M usb.py <src> <fakes>
import json
import sys

from s06_harness import (NET_A, NET_B, boot, case, check, down, errno_of, host_read, no_secret,
                         platform_note, ssids)
import s03_harness as h

CASE = "usb_release_remount"
ENODEV = 19
platform_note()

case("USB release refuses edits; the remount keeps the record")
b = boot()
saved = b.wf.save(*NET_A)  # one synthetic network, selected
stored, flash, w0 = host_read("wifi.json"), h.digest(h.PUBLIC), h.writes()

b.zv.release_public()  # S05's handoff before it exports the partition
refused = [errno_of(b.wf.save, *NET_B), errno_of(b.wf.select, NET_A[0]),
           errno_of(b.wf.forget, NET_A[0])]
unavail = b.wf.load()
w1 = h.writes()
check(stored and saved["state"] == "ok" and saved["selected"] == NET_A[0],
      "the synthetic save returns ok and selects its network before the release")
check(refused == [ENODEV] * 3, "released: save, select and forget are refused with ENODEV")
check(unavail["state"] == b.wf.UNAVAILABLE and unavail["selected"] is None,
      "released: load reports the public volume unavailable")
check(h.digest(h.PUBLIC) == flash and host_read("wifi.json") == stored and w1 == w0,
      "released: the refusals touch neither the bytes nor the flash counters")

b.zv.retry_public()  # remount without a reboot
summ = b.wf.load()
w2 = h.writes()
check(summ["state"] == "ok" and summ["selected"] == NET_A[0] and ssids(summ) == [NET_A[0]],
      "remount: the saved record and its selection load unchanged")
unchanged = h.digest(h.PUBLIC) == flash and host_read("wifi.json") == stored
check(unchanged and w2 == w1, "remount preserves the saved bytes without writing to flash")
down()

trace = {
    "case": CASE,
    "events": [
        {"kind": "save", "state": saved["state"]},
        {"kind": "release"},
        {"kind": "refused", "call": "save", "errno": refused[0]},
        {"kind": "refused", "call": "select", "errno": refused[1]},
        {"kind": "refused", "call": "forget", "errno": refused[2]},
        {"kind": "load", "state": unavail["state"]},
        {"kind": "remount"},
        {"kind": "load", "state": summ["state"]},
    ],
    "result": {
        "save_ok": saved["state"] == "ok",
        "refused_enodev": refused == [ENODEV] * 3,
        "released_state": unavail["state"],
        "remount_state": summ["state"],
        "selection_kept": summ["selected"] == NET_A[0],
        "bytes_unchanged": unchanged,
    },
    "counters": {
        "refused": refused.count(ENODEV),
        "flash_writes_release": w1 - w0,
        "flash_writes_remount": w2 - w1,
        "networks_after_remount": len(summ["networks"]),
    },
}
line = "TRACE " + json.dumps(trace)
no_secret(line, "trace")
if h.failures:
    sys.exit(1)
print(line)
