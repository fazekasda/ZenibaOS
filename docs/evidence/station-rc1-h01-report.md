# Station RC1 H01 report (21 and 22 December 2026)

This report records hardware gate H01 (retail V1 parity) for the native
networking station release candidate RC1 on one retail Tufty 2350. The
[plan](../network-implementation-plan.md) defines the RC and the gate. The
[native reference](../network-native-reference.md) describes the images. Raw
serial logs, fixture traces and volume backups stay outside the repository.
The board serial number, the names of the Wi-Fi networks, keys and the bench
machine's names and paths are left out.

All results are from one badge. They do not establish behavior on other
badges.

## Summary

- On image `2a905dc8` every H01 case passed in one session on 21 December.
- On 22 December a hang loop on that image found a freeze at soft reset. Its
  cause was a Ctrl-C raised inside the cyw43 driver during radio bring-up.
  PR #196 fixed it, and the frozen RC image `7ad1a19f` contains the fix.
- H01 on the frozen RC image: RC1-PENDING.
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
| Frozen RC image | `tufty2350-netnative` | `0813df3` (PR #196) | `7ad1a19f4cf1bb0eefe76ef7009666e03038975aa31506000c3cf24ed74c162f` | H01 on the RC |
| Test-only stuck image | `tufty2350-netnative-test-stuck-shutdown` | `0813df3` (PR #196) | `2a1c70f9888fe2e6c7e8eee24d4cbfe1b8567fc54576a31c34635e5b516ee38e` (built for this report; flashed digest RC1-PENDING) | Watchdog proof only |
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

H01 cases on the frozen RC image `7ad1a19f`:

| Case | Expected | Result | Notes |
| --- | --- | --- | --- |
| Normal boot with verified HTTPS | Clock and Minutely start from saved settings. Association, DHCP, DNS and a verified HTTPS fetch succeed. | RC1-PENDING | RC1-PENDING |
| Paced foreground swap | The same worker and connection, one GET, correct bytes and one completion | RC1-PENDING | RC1-PENDING |
| Display blanking | The transfer continues while the display is off | RC1-PENDING | RC1-PENDING |
| Foreground startup failure | The worker and its transfer continue | RC1-PENDING | RC1-PENDING |
| Owner stop | The same result as on V1 | RC1-PENDING | RC1-PENDING |
| Two TLS transfers with GC and SNTP | Both complete with correct bytes during a collection and a time sync | RC1-PENDING | RC1-PENDING |
| Invalid clock | TLS is refused while the clock is unset | RC1-PENDING | RC1-PENDING |
| Untrusted issuer | TLS is refused | RC1-PENDING | RC1-PENDING |
| Wrong hostname | TLS is refused | RC1-PENDING | RC1-PENDING |
| Sleep and wake | Wi-Fi comes back after the wake | RC1-PENDING | RC1-PENDING |
| Scan while connected, failed trial and retry | The scan lists networks. A failed trial keeps the saved network. A retry succeeds. | RC1-PENDING | RC1-PENDING |
| Save another network mid-transfer and reconnect | The transfer finishes on the original connection. An explicit reconnect then fetches on the new network. | RC1-PENDING | RC1-PENDING |
| Second profile after a hard reset | The saved profile persists and is used after a RESET press | RC1-PENDING | RC1-PENDING |
| USB disk edit and eject | An edit made in disk mode takes effect after the eject | RC1-PENDING | RC1-PENDING |

Combined MicroPython heap sample: RC1-PENDING.

### Hang loops

The same loops as in the investigation, on the frozen RC image:

| Loop | Runs | Clean | Longest stop |
| --- | ---: | ---: | ---: |
| Soft reset with a Ctrl-C at a random time | RC1-PENDING | RC1-PENDING | RC1-PENDING |
| Sleep and wake | RC1-PENDING | RC1-PENDING | RC1-PENDING |
| USB disk mode and eject | RC1-PENDING | RC1-PENDING | RC1-PENDING |

Ctrl-C window of the soft reset loop: RC1-PENDING. Soft reset with a
half-started driver (radio-down stop): RC1-PENDING.

### Watchdog proof

With the test-only stuck image, every covered stop spins at the step
`test stall`. The cover must reboot the badge into ZenibaOS and report the hang
once, through the console line and `zeniba_netsvc.shutdown_hang()`.

| Path | Reboot time | Reported caller | Reported step | Reported once |
| --- | --- | --- | --- | --- |
| Soft reset | RC1-PENDING | RC1-PENDING | RC1-PENDING | RC1-PENDING |
| Sleep | RC1-PENDING | RC1-PENDING | RC1-PENDING | RC1-PENDING |
| USB disk mode | RC1-PENDING | RC1-PENDING | RC1-PENDING | RC1-PENDING |
| Soft reset after a RESET press | RC1-PENDING | RC1-PENDING | RC1-PENDING | RC1-PENDING |

After the proof the bench flashed the frozen RC image again: RC1-PENDING.

## Not measured

- No long run and no overnight soak.
- No separate SRAM and PSRAM peaks. Only a combined MicroPython heap sample.
- No figures for radio service gaps.
- Network selection with both access points in range at once.
- Power draw, handshake time and TLS throughput.
- H02 and H03 cases: hotspot, HTTP server, mDNS and portal.

## Known limits

These limits apply to the station RC1. They come from this report and from the
design of the shutdown watchdog.

- No long run or overnight soak was done.
- There are no separate SRAM and PSRAM peaks, only a combined MicroPython heap
  sample.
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

On 21 and 22 December picotool reflashed the V1 image `4b10b217` and verified
it, and the badge booted V1. On 21 December the original Wi-Fi settings, CA
certificate and Minutely source were read back byte for byte. Both volumes
were backed up and verified against flash before each flashing session.

The rollback drill after the RC test:

| Step | Result |
| --- | --- |
| Reflash V1 and verify | RC1-PENDING |
| Ordinary boot | RC1-PENDING |
| Profile loading | RC1-PENDING |
| Original Minutely app | RC1-PENDING |
| Settings | RC1-PENDING |
| USB recovery | RC1-PENDING |

## V1 finding

On the V1 image `4b10b217`, 24 soft resets with a Ctrl-C between 300 and
1,600 ms were all clean. In 13 of them the Ctrl-C landed inside
`zeniba_net_device.join`. It left the PendSV mutex's enter count at 2 instead
of 0 or 1. No freeze followed. Other effects were not tested. V1 stays
unchanged.
