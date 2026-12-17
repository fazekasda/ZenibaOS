# Scan table host tests (N25)

`firmware/net/scan.c` is the SET05 scan table (`experiment/network-service/c/zeniba_scan.c`, see [docs/wifi-scan.md](../../../../docs/wifi-scan.md)) with the same `zn_scan_*` calls, plus a second projection kept per BSSID. The SET05 table and its lifecycle do not change. The callback fills both tables from one driver result, with no allocation.

## BSSID projection

| Rule | Behaviour |
| --- | --- |
| Rows | Up to 24, one per BSSID. |
| Duplicates | A stronger observation replaces every field of the row. An equal or weaker one only raises `seen`, which saturates at 255. |
| Hidden | Kept, with `hidden` set, when the SSID is empty or all NUL. SET05 still counts them and does not store them. |
| SSID | Raw bytes, 0 to 32. A length over 32 is malformed and enters neither table. |
| Order | Signal, strongest first, then BSSID bytes, lowest first. Sorted at completion. |
| Overflow | With 24 rows, a new BSSID replaces the row that sorts last if it sorts before it. Each new BSSID that cannot stay, or that evicts one, adds 1 to the scan's overflow and to `stats.bss_overflow`. |
| Security | Only the pinned driver's bits: privacy (1), WPA element (2), RSN element (4). Other bits are dropped. SET05's `secured` still means any bit. |
| Lifetime | Readable through the same token as `zn_scan_count()`, only after completion. A start, cancel, timeout, loss or reset forgets it. Late and stale callbacks change nothing; drain applies as in SET05. |

## Running

```sh
nix build --no-link .#checks.x86_64-linux.netnative-scan-tests
```

or locally:

```sh
nix develop -c env ARM_CC=arm-none-eabi-gcc bash experiment/netnative/test/scan/run.sh \
  "$PWD" <cyw43-driver source> <lwip source> <scratch dir>
```

`run.sh` does five things:

1. Builds `harness.c` with `scan.c` against the SET05 driver stub (`experiment/network-service/test/scan_stub`), with ASan and UBSan and plain at `-O2`, and runs both.
2. Builds the SET05 test `experiment/network-service/test/host_scan.c` unchanged against `scan.c` at `-O0` and `-O2` with sanitizers. `legacy/zeniba_scan.h` maps its include to `scan.h`.
3. Builds `diff.c` twice, with the SET05 source and with `scan.c`, runs 3,200 generated driver scripts per build (8 seeds) and requires equal output: every start, poll, row, hidden count and SET05 counter.
4. Compiles `scan.c` with the device binding `firmware/net/scan_port.h` against the pinned `cyw43.h` for the Cortex-M33, soft-float, and requires the object to reference only `cyw43_state`, `cyw43_wifi_scan`, the lock, `memcmp`, `memcpy` and `memset`.
5. Plants nine defects in copies of `scan.c` and requires the named case to fail each.

## Cases

| Case | Checks |
| --- | --- |
| both projections | Two access points of one network give one SET05 row and two BSSID rows. A hidden one is in the BSSID table only. Fields and order. |
| hidden | Empty and all-NUL SSIDs kept with `hidden`; an inner NUL is not hidden. |
| byte-exact and lengths | 32 non-UTF-8 bytes kept, 33 and 255 counted as malformed and dropped, 31 bytes zero-padded. |
| duplicates | Stronger replaces all fields, weaker and equal only count, `seen` saturates. |
| sorting | Equal signals by BSSID, clamping to 0 and -127. |
| overflow | 41 new BSSIDs in a scrambled order keep the 24 strongest, overflow 17, a tie at the edge loses on BSSID, a duplicate is no overflow, 24 exactly is none. Index bounds. |
| security | Unknown bits dropped; SET05 `secured` unchanged. |
| stale | Wrong token and post-completion callbacks ignored, stale tokens refused, rows unreadable while the next scan runs. |
| cancel and drain | Cancel forgets the rows, a start is refused while the old scan drains, its late result is ignored, timeout and cancel after completion forget the rows. |
| lock ownership | Lock balanced, never deeper than the callback inside a call, driver called with it held. |

## Mutants

| Mutant | First case that fails |
| --- | --- |
| a stronger duplicate does not replace the row | duplicates |
| hidden networks are not stored | both projections |
| the BSSID rows are not sorted | both projections |
| equal signals do not sort by BSSID | sorting |
| a full table never evicts | overflow |
| overflow is not counted | overflow |
| unknown security bits are kept | security |
| rows readable before completion | stale |
| callbacks with another token are accepted | stale |

No image includes `scan.c` yet; N26 binds it.
