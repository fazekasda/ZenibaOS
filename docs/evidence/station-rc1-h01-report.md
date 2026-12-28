# Station RC1 H01 report (21 to 23 December 2026)

This report records hardware gate H01 (retail V1 parity) for the native
networking station release candidate RC1 on one retail Tufty 2350. The
[plan](../network-implementation-plan.md) defines the RC and the gate. The
[native reference](../network-native-reference.md) describes the images. Raw
serial logs, fixture traces and volume backups stay outside the repository.
The board serial number, the names of the Wi-Fi networks, keys and the bench
machine's names and paths are left out.

All results are from one badge. They do not establish behavior on other
badges.

**Note, 28 December 2026:** the proof-of-concept image `cd5d47c3` is replaced by
a [new RC](../network-implementation-plan.md#rc1--verify-and-freeze-the-image),
which no badge has run. Its limits are in [one list](../network-implementation-plan.md#known-limits-of-the-rc).
Nothing below is a result of the new image, and nothing below was changed.

## Summary

- On image `2a905dc8` every H01 case passed in one session on 21 December.
- On 22 December a hang loop on that image found a freeze at soft reset. Its
  cause was a Ctrl-C raised inside the cyw43 driver during radio bring-up.
  PR #196 fixed it in image `7ad1a19f`.
- On image `7ad1a19f` all 13 H01 cases, all hang loops and the watchdog proof
  passed on 22 December. The same session found a
  [new fault](#spent-watchdog-fault): after a USB disk eject the first soft
  reset or Sleep reboots the badge.
- The proof-of-concept image `cd5d47c3` is `7ad1a19f` plus the fix for that
  fault. **It has not run on a badge.** The maintainer stopped testing on 23
  December to get a proof of concept. H01 on this image is open.
- A separate finding on the V1 image is recorded [below](#v1-finding). V1 is
  unchanged.

## Board and setup

| Item | Value |
| --- | --- |
| Board | One retail Pimoroni Tufty 2350 |
| Host | One Linux laptop with one Wi-Fi adapter. It ran the [paced fixture](../paced-transfer-fixture.md), the USB serial console and USB disk mode. |
| Networks | Two Wi-Fi access points, each saved as a profile on the badge. The laptop's single adapter served them one after the other, never both at once. |
| Peer | The paced HTTPS fixture on the laptop, with its own CA certificate in `/system/ca.der` on the badge |
| Flashing | picotool, with a verify after every write |
| Backups | Both volumes were backed up and verified against flash before each flashing session. |

## Images

Each image is built from the commit named, with
`nix build .#<package>`. No UF2 is published.

| Image | Package | Commit | UF2 SHA-256 | Use |
| --- | --- | --- | --- | --- |
| First native image | `tufty2350-netnative` | `a056304` | `f479bf2d…` | Earlier session, stopped at the scan regression |
| Native image with the scan fix | `tufty2350-netnative` | `8c0f497` (PR #192) | `2a905dc8…` | H01 on 21 December, hang investigation on 22 December |
| Tested RC image | `tufty2350-netnative` | `0813df3` (PR #196) | `7ad1a19f4cf1bb0eefe76ef7009666e03038975aa31506000c3cf24ed74c162f` | H01 on 22 December. Not releasable, see the fault below. |
| Proof-of-concept image | `tufty2350-netnative` | `a7f2639` | `cd5d47c3e2d81605049fc6c4c1d2f723be6670e3cbe85ad213430454f018536b` | Built only. Not run on a badge. |
| Test-only stuck image | `tufty2350-netnative-test-stuck-shutdown` | `0813df3` (PR #196) | `2a1c70f9888fe2e6c7e8eee24d4cbfe1b8567fc54576a31c34635e5b516ee38e` (flashed) | Watchdog proof only |
| V1 candidate | `tufty2350-v1-candidate` | `0813df3` | `4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb` | Default and rollback image, V1 finding |

## Earlier H01 runs

On the first native image `f479bf2d` (commit `a056304`) H01 stopped at a scan
regression. `zeniba_wifi.status()["link"]` read `up`, but `Scanner.start()`
returned `joining`. PR #192 fixed this in image `2a905dc8` (commit
`8c0f497`). On `2a905dc8` every H01 case passed in one session on 21
December.

In an earlier session on `f479bf2d`, the first serial session stalled and the
badge's USB device disappeared until a manual RESET. That was the first sight
of the freeze below.

## Hang investigation

On 22 December the bench ran three loops on image `2a905dc8`:

| Loop | Method | Runs | Clean | Froze |
| --- | --- | ---: | ---: | ---: |
| Soft reset | Ctrl-C at a random time 0.3 to 10 s after USB enumeration, then Ctrl-D | 30 | 28 | 2 |
| Sleep and wake | Sleep from the launcher, then wake. Wi-Fi came back after every wake. | 30 | 30 | 0 |
| USB disk mode | Disk mode from the launcher, then eject | 10 | 10 | 0 |

Both freezes followed a Ctrl-C at 459 ms and at 812 ms. The longest normal
stops were 65.8 ms for a soft reset, 62.0 ms for Sleep and 56.7 ms for USB disk
mode. One soft reset with a half-started radio driver took 1,417 ms.

15 directed runs confirmed the cause. A Ctrl-C during the radio bring-up was
raised inside the cyw43 driver's wait and unwound past a Rust spin lock:

- A Ctrl-C between 450 and 950 ms left the lock held in 11 of 11 runs.
- In 6 of those runs the bench left the lock alone. Each froze at the next
  soft reset.
- In the other 5 the bench cleared the lock byte. Each finished.
- 4 of 4 runs with the Ctrl-C at 1,000 ms or later were clean.

A frozen badge kept no USB device and needed a RESET press.

PR #196 fixed this. In the native images the driver's wait hook no longer
raises exceptions or runs Python. A 12-second watchdog covers every network
stop: soft reset, Sleep and USB disk mode. The
[native reference](../network-native-reference.md#shutdown-watchdog-cover)
describes the cover.

## RC results

H01 cases on image `7ad1a19f`, 22 December. `zeniba_netsvc.shutdown_hang()`
was `None` in every case.

| Case | Expected | Result | Notes |
| --- | --- | --- | --- |
| Normal boot with verified HTTPS | Clock and Minutely start from saved settings. Association, DHCP, DNS and a verified HTTPS fetch succeed. | Pass | Covered by the paced case |
| Paced foreground swap | The same worker and connection, one GET, correct bytes and one completion | Pass |  |
| Display blanking | The transfer continues while the display is off | Pass |  |
| Foreground startup failure | The worker and its transfer continue | Pass |  |
| Owner stop | The same result as on V1 | Pass |  |
| Two TLS transfers with GC and SNTP | Both complete with correct bytes during a collection and a time sync | Pass |  |
| Invalid clock | TLS is refused while the clock is unset | Pass |  |
| Untrusted issuer | TLS is refused | Pass |  |
| Wrong hostname | TLS is refused | Pass |  |
| Sleep and wake | Wi-Fi comes back after the wake | Pass |  |
| Scan while connected, failed trial and retry | The scan lists networks. A failed trial keeps the saved network. A retry succeeds. | Pass | The scan listed 8 networks |
| Save another network mid-transfer and reconnect | The transfer finishes on the original connection. An explicit reconnect then fetches on the new network. | Pass |  |
| Second profile after a hard reset | The saved profile persists and is used after `machine.reset()` | Pass | No RESET press was used |
| USB disk edit and eject | An edit made in disk mode takes effect after the eject | Pass | The next soft reset hit the fault below |


### Hang loops

The same loops as in the investigation, on image `7ad1a19f`:

| Loop | Runs | Clean | Longest stop |
| --- | ---: | ---: | ---: |
| Soft reset with a Ctrl-C at a random time | 30 | 30 | 53.8 ms |
| Sleep and wake | 30 | 30 | 66.0 ms |
| USB disk mode and eject | 10 | 10 | 57.4 ms |

A sweep put the Ctrl-C between 300 and 1,600 ms. All 40 runs were clean, 15 of
them in the 450 to 950 ms window that froze the earlier image. The longest
soft reset in the sweep took 68 ms. The stop with a half-started driver was
not timed on its own.

### Watchdog proof

With the test-only stuck image, every covered stop spins at the step
`test stall`. The cover must reboot the badge into ZenibaOS and report the hang
once, through the console line and `zeniba_netsvc.shutdown_hang()`.

| Path | Reboot time | Reported caller | Reported step | Reported once |
| --- | --- | --- | --- | --- |
| Soft reset | 12.002 s | `soft reset` | `test stall` | Yes |
| Sleep | 12.125 s | `shutdown` | `test stall` | Yes |
| USB disk mode | 12.132 s | `shutdown` | `test stall` | Yes |
| Soft reset after a RESET press | 12.002 s | `soft reset` | `test stall` | Yes |

The reports were read with `shutdown_hang()`. The console line was not seen,
because it prints before the host opens the serial port. After the proof the
bench flashed image `7ad1a19f`.

### Spent watchdog fault

On image `7ad1a19f` the first network stop after a boot caused by the
watchdog's timer reboots the badge at once. The stop itself runs without
watchdog cover, and no hang is reported. A USB disk eject ends in such a boot.

| Boot before | First stop | Runs | Rebooted |
| --- | --- | ---: | ---: |
| USB disk eject | Soft reset | 5 | 5 |
| USB disk eject | Sleep | 1 | 1 |
| Expired guest `machine.WDT` | Soft reset | 1 | 1 |
| Expired guest `machine.WDT` | Sleep | 1 | 1 |
| `machine.reset()` | Soft reset and Sleep | 2 | 0 |

A timer reset leaves the watchdog enabled with a count of 0, and such a
watchdog never fires. The cover took it for a guest's running watchdog. Commit
`39fc47c` treats a count of 0 as off. Host tests cover each boot kind and catch
the old behavior. The fix has not run on a badge.

## Not measured

- Everything on the proof-of-concept image: H01, the loops, the watchdog proof
  and the spent watchdog fix.
- No long run and no overnight soak.
- No separate SRAM and PSRAM peaks.
- No figures for radio service gaps.
- Network selection with both access points in range at once.
- Power draw, handshake time and TLS throughput.
- H02 and H03 cases: hotspot, HTTP server, mDNS and portal.

## Known limits

These limits apply to the station proof of concept. They come from this report
and from the design of the shutdown watchdog.

- The proof-of-concept image has not run on a badge.
- No long run or overnight soak was done.
- There are no separate SRAM and PSRAM peaks.
- There are no figures for radio service gaps.
- Network selection was not tested with both access points in range at once.
  The bench has one Wi-Fi adapter and switched networks one after the other.
- A hang report can be false if the network stop runs in the 250 ms between a
  USB disk eject and its reboot. That needs a serial Ctrl-D in that window. The
  only effect is one console line that names "another watchdog's deadline".
- A guest `machine.WDT` that expires during a stop is reported as a hang with
  `earlier` set.
- The loop counts rule out only frequent failures. At 95 percent confidence,
  30 clean cycles exclude failure rates above about 10 percent, and 10 clean
  cycles exclude rates above about 25 percent.
- The results come from one badge.
- Out of scope: hotspot, HTTP server, mDNS, portal, H02, H03, the full image's
  flash deficit, and making the native image the default (N83).

## Rollback

On 21, 22 and 23 December picotool reflashed the V1 image `4b10b217` and verified
it, and the badge booted V1. On 21 December the original Wi-Fi settings, CA
certificate and Minutely source were read back byte for byte. Both volumes
were backed up and verified against flash before each flashing session.

After the RC test:

| Step | Result |
| --- | --- |
| Reflash V1 and verify | Pass |
| Ordinary boot | Pass |
| Files | All 186 public files and the private volume are byte-identical to the backup |
| Profile loading, Minutely and Settings | Not checked separately |
| USB disk mode and eject | Pass |

## V1 finding

On the V1 image `4b10b217`, 24 soft resets with a Ctrl-C between 300 and
1,600 ms were all clean. In 13 of them the Ctrl-C landed inside
`zeniba_net_device.join`. It left the PendSV mutex's enter count at 2. No
freeze followed. Other effects were not tested.

On the same image, 6 soft resets were sent 4 to 8 s after boot. One was clean.
Three ended in a safety reboot after about 2.1 s, because core 1 did not stop
in time. Two stopped with `Hard assert` after `MPY: soft reboot`, and one of
those needed a RESET press. The cause is open. V1 stays unchanged.
