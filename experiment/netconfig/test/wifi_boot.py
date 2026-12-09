# SPDX-License-Identifier: Apache-2.0
#
# S06 host fixture: the boot reader through the image's entry point. Each
# case boots with the image's _boot_fat.py and runs the S06 main.py with a
# stand-in for the P08 gate. The boot reader must log one line without an
# SSID or key, write nothing, import nothing of the network stack, and leave
# the app path running whatever state the Wi-Fi file is in. A broken public
# volume still goes to recovery, as in S03.
import sys
import time

from s06_harness import (
    MAIN, NET_A, NET_B, boot, capture, case, check, down, finish, host_write, no_secret, platform_note,
)
import s03_harness as h
import rp2
import zeniba_p08

platform_note()
NETWORK_MODULES = ("zeniba_net", "zeniba_net_device", "network", "_zeniba_net", "socket", "tls", "ssl")


def run_main():
    """Runs main.py as the image does after the boot. Returns (app path
    ran, printed lines, microseconds)."""
    for m in NETWORK_MODULES:
        sys.modules.pop(m, None)
    log = capture()
    before = zeniba_p08.ran[0]
    w0 = h.writes()
    t0 = time.ticks_us()
    exec(MAIN, {"__name__": "__main__", "print": log})
    us = time.ticks_diff(time.ticks_us(), t0)
    check(h.writes() == w0, "main.py wrote nothing to flash")
    loaded = [m for m in NETWORK_MODULES if m in sys.modules]
    check(not loaded, "main.py imported no network module (%r)" % (loaded,))
    no_secret("\n".join(log.lines), "main.py output")
    return zeniba_p08.ran[0] > before, log.lines, us


def wifi_lines(lines):
    return [l for l in lines if l.startswith("ZenibaOS: Wi-Fi settings")]


case("healthy, two networks saved")
b = boot()
b.st.save("clock", None)
b.wf.save(*NET_A)
b.wf.save(*NET_B)
down()
b = boot()
ran, lines, us = run_main()
check(ran, "the app path runs")
check(wifi_lines(lines) == ["ZenibaOS: Wi-Fi settings ok, 2 networks saved, one selected (secured)"],
      "one Wi-Fi line, counts only (%r)" % (wifi_lines(lines),))
check(b.wf.selected_config() == {"ssid": NET_B[0], "key": NET_B[1]}, "the boot reader holds the selected network")
check(b.wf._s["svc"] is None, "no network service attached: the boot did not configure or join")
print("main.py with the boot reader: %d us on the host (fake flash, %d us per operation)" % (us, rp2.OP_US))
down()

case("no Wi-Fi file")
b = boot()
ran, lines, _ = run_main()
check(ran and wifi_lines(lines) == ["ZenibaOS: Wi-Fi settings absent: no /system/wifi.json"],
      "absent: the app path runs offline (%r)" % (wifi_lines(lines),))
down()

case("malformed Wi-Fi file")
b = boot()
b.st.save("clock", "weather")
b.zv.release_public()
host_write("wifi.json", b'{"v": 1, "selected": "%s", "networks": [{"ssid": "%s", "key": "%s"}' % (
    NET_A[0].encode(), NET_A[0].encode(), NET_A[1].encode()))
down()
b = boot()
ran, lines, _ = run_main()
check(ran and b.st.current()["worker"] == "weather", "malformed: the app path runs with the saved selection")
check(wifi_lines(lines) == ["ZenibaOS: Wi-Fi settings malformed: wifi.json: not JSON"],
      "malformed: the reason, no content (%r)" % (wifi_lines(lines),))
down()

case("Wi-Fi file unreadable")
b = boot()
b.wf.save(*NET_A)
down()
b = boot()
# Find the blocks whose failure makes the file unreadable but leaves the
# volume mounted, then boot with them failing.
pub = h.PUBLIC[0] // h.SECTOR
bad = []
for blk in range(pub, pub + 64):
    rp2.fail_status.add(blk)
    if b.wf.load()["state"] == b.wf.UNREADABLE:
        bad.append(blk)
    rp2.fail_status.discard(blk)
down()
data = [blk for blk in bad if blk > pub + 8]
rp2.fail_status.update(data or bad)
b = boot()
ran, lines, _ = run_main()
if b.zv.needs_recovery():
    check(not ran, "unreadable media: recovery, no app")
else:
    check(ran and wifi_lines(lines) and "unreadable" in wifi_lines(lines)[0],
          "unreadable file: the app path runs offline (%r)" % (wifi_lines(lines),))
rp2.fail_status.clear()
down()

case("corrupt public volume")
b = boot()
b.wf.save(*NET_A)
down()
for i in range(0, 4 * h.SECTOR, 7):
    rp2.FLASH[h.PUBLIC[0] + i] = 0xA5
b = boot()
ran, lines, _ = run_main()
check(not ran and not wifi_lines(lines), "corrupt public: recovery, no app and no Wi-Fi read")
down()

finish("wifi_boot")
