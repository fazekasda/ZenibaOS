# Wi-Fi scan (SET05)

Task SET05 lets system code list the Wi-Fi networks around the badge without blocking its loop. The later Wi-Fi settings screen (SET06) uses it to offer networks to join. This task adds no screen and changes no boot, shell or extension behavior.

The vendor's `network.WLAN.scan()` cannot serve a settings screen. It waits up to 10 s on core 0, so buttons, workers and the network service stall for the whole scan. It also builds Python objects inside the CYW43 result callback, which runs from PendSV. SET05 adds a native scan to `_zeniba_net` that returns at once and copies results into a fixed table, plus an optional Python helper for the radio handling.

| File | Role |
| --- | --- |
| [`c/zeniba_scan.c`, `c/zeniba_scan.h`](../experiment/network-service/c) | The scan table: start, poll, results, cancel, reset. No allocation. |
| `c/zeniba_scan_cyw43.h` | Binds the table to the pinned cyw43-driver and the rp2 lwIP lock. |
| `c/modzeniba_net.c` | Adds the `scan_*` calls to `_zeniba_net`. `init()` now also cancels a scan. |
| `zeniba_wifiscan.py` | Optional helper: `Scanner` brings the station interface up and down and turns rows into `Network` objects. Frozen into the image. |
| `test/host_scan.c`, `test/scan_stub/` | C host test of the table against a scripted driver. |
| `test/wifiscan_cases.py`, `test/test_wifiscan.py` | Helper cases, under CPython and the MicroPython unix port. |

All of it lives in [`experiment/network-service/`](../experiment/network-service) and is part of the [P07 image](network-service.md). Every later image, the V1 candidate included, extends P07 and so carries the scan.

## Commands

```sh
nix build .#checks.x86_64-linux.network-service-tests
nix build .#checks.x86_64-linux.tufty2350-p07-experiment
nix flake check
```

The first runs `host_scan` at `-O0` and `-O2` under AddressSanitizer and UBSan, and the helper cases. The second audits the image.

## Native interface

`_zeniba_net` gains these calls. Call them from system code on core 0, the same code that polls the network service. None of them waits.

| Call | Result |
| --- | --- |
| `scan_start(timeout_ms)` | Token (int, never 0). Raises `ValueError` for a timeout outside 1,000 to 30,000 ms, `OSError(EBUSY)` while a scan runs or a cancelled one [drains](#draining), and the driver's `OSError`: `EPERM` while the station interface is down. |
| `scan_poll(token)` | `None` while running. The number of networks when done. A negative code when the scan ended without results: `SCAN_ETIMEDOUT`, `SCAN_ECANCELLED` or `SCAN_ELOST`. Raises `ValueError` for a token that names no scan. Repeating the call after the end repeats the result. |
| `scan_results(token)` | `([(ssid, rssi, secured, channel), ...], hidden)`, strongest first. Raises `ValueError` unless the token names a completed scan. |
| `scan_cancel(token)` | Ends a running scan and forgets the results of a finished one. A token that is not current is ignored. |
| `scan_active()` | `True` while a scan runs or a cancelled one drains. `scan_start()` would raise `EBUSY`. |
| `scan_stats()` | `(started, completed, timeouts, cancelled, lost, failed, results, late, hidden, malformed, dropped, unstuck)`, totals since boot. |
| `SCAN_MAX` | 16, the most networks one scan keeps. |

`init()` cancels any scan. The shell calls it whenever it starts the network service: at boot, and on wake after sleep and after USB disk mode. A scan cannot survive a reset or a new VM and hand its results to the next one. The old token then gets `SCAN_ECANCELLED` or `ValueError`.

### Results

Each row has four fields.

- **`ssid`**: The network name as the beacon carried it, 1 to 32 bytes. It is not decoded. Join with these bytes.
- **`rssi`**: Signal strength in dBm, clamped to −127 to 0.
- **`secured`**: `True` when the beacon asks for any encryption: the privacy capability bit, a WPA element or an RSN element. `False` for an open network. The pinned driver does not parse the RSN element, so it cannot tell WPA2 from WPA3, a personal key from enterprise (802.1X), or WEP from WPA. A secured network may still need something V1 cannot join with. Enhanced Open (OWE) networks carry an RSN element and appear as secured.
- **`channel`**: The 2.4 GHz channel, 1 to 14. It is 0 when the driver reported another value. The CYW43439 has no 5 GHz radio.

The table keeps one row per network, keyed by the SSID bytes and `secured`. When several access points share a name and security, the row keeps the strongest signal and that access point's channel. The same name heard once open and once secured gives two rows, so a wearer can tell a look-alike open network from the real one.

When all 16 rows are taken, a new network replaces the weakest row if it is stronger and is dropped otherwise. The scan therefore ends with the 16 strongest networks it heard. On completion the rows are sorted by signal, strongest first. Equal signals sort by SSID bytes, then open before secured, so the order does not depend on the order of the driver's results.

Hidden networks (an empty SSID, or one of only NUL bytes) are not stored. Their count is `hidden`, so a screen can mention them and offer to type a name. A result with an SSID length over 32 is counted as `malformed` and dropped. SSIDs that are not UTF-8, or that contain control bytes or a NUL inside the name, are kept byte for byte.

## Radio activation and cleanup

The scan uses the existing CYW43 station interface. It never joins, leaves, disconnects or reconfigures a network, and it needs no saved network. The station interface must be up when `scan_start()` runs: `scan_start()` raises `OSError(EPERM)` while it is down and never loads the radio firmware itself.

When code calls the native interface directly, it handles the radio itself:

1. Read `wlan = network.WLAN(network.STA_IF)` and `wlan.status()`. If the status is 1 or 2, a join is under way. Do not scan: an escan while the driver is joining can break the join. Offer the scan again later.
2. If `scan_active()` is `True`, try again later, before touching the radio. If `wlan.active()` is `False`, call `wlan.active(True)` and remember that you did. The first activation after boot loads the CYW43 firmware, which is a vendor blocking step on core 0. An interface that the network service brought up stays as it is.
3. Call `scan_start(timeout_ms)`, then `scan_poll(token)` once per loop step until it returns something other than `None`. Keep polling buttons, workers and the service between steps. 8 s is a good timeout; the vendor's blocking scan uses 10 s.
4. After the end (done, failed or cancelled), call `wlan.active(False)` only if step 2 brought the interface up and `wlan.status()` is 0. Any other status means the network service started a join in the meantime and the interface is now its own.

The end state is the state the scan found. With no network selected and the radio off, a scan turns the station interface on and, at the end, off again. With the interface on, whether associated, left or waiting for a retry, the scan does not switch it. "Off" here means the interface is down. The pinned driver keeps the CYW43 chip powered and its firmware loaded after `active(False)`, so a badge that has scanned may draw more than one whose radio was never used. Nobody has measured this. Only a restart powers the chip down.

While the badge is associated, the radio leaves the home channel briefly to listen on the others. Transfers continue, though packets may wait in that time. The scan does not change the association, so the [network service](network-service.md) sees no link event.

`zeniba_wifiscan.Scanner` does steps 1 to 4:

```python
import zeniba_wifiscan

scanner = zeniba_wifiscan.Scanner()  # network.WLAN(STA_IF) and _zeniba_net
scanner.start()                      # False with scanner.reason on refusal
# in the loop, between button and service polls:
state = scanner.poll()               # "scanning", "done" or "failed"
if state == "done":
    for net in scanner.results(limit=8):
        print(net.name, net.rssi, net.label, net.channel)  # label: "open" or "secured"
scanner.cancel()                     # on leaving the screen
```

| Attribute | Meaning |
| --- | --- |
| `state` | `idle`, `scanning`, `done` or `failed` |
| `reason` | After `failed`: `busy`, `joining`, `radio`, `timeout`, `cancelled`, `lost` or `error` |
| `errno` | The `OSError` code behind `busy` or `radio` |
| `networks`, `results(limit=None)` | `Network` objects of the last completed scan, strongest first |
| `hidden` | Hidden networks the last completed scan heard |

`Network.ssid` holds the exact bytes. `Network.name` is for display: valid UTF-8 stays as it is, and control characters, bytes that are not UTF-8, and the backslash become `\xNN` escapes. Two different SSIDs therefore never display alike. `start()` while a scan runs returns `False` and changes nothing. `reason` is `busy` for up to 5 s after a cancel, so a screen that scans again at once should retry `start()` every half second or so. Such a refusal does not touch the radio. `cancel()` is safe in any state and drops any results.

## Failures, timeouts and the driver

| Case | Native result | What the table does |
| --- | --- | --- |
| Station interface down | `scan_start` raises `OSError(EPERM)` | Nothing changes; `failed` counts it. |
| A scan of ours runs | `scan_start` raises `OSError(EBUSY)` | The running scan is untouched. |
| No completion within the timeout | `SCAN_ETIMEDOUT` at the first poll after the deadline | Hands the driver back idle. |
| `scan_cancel()` or `init()` | `SCAN_ECANCELLED` | Forgets the rows at once. The driver's scan [drains](#draining). |
| A start while an abandoned scan drains | `scan_start` raises `OSError(EBUSY)` | Waits for the old completion, at most 5 s from the old start. |
| The driver was initialized again during the scan | `SCAN_ELOST` | The partial rows are dropped, not reported as complete. |
| Another driver user (vendor `WLAN.scan()`) starts a scan while ours runs | `SCAN_ELOST` | Leaves the other scan and the driver state alone. |
| A foreign scan looks active at our start | `OSError(EBUSY)` | After the same foreign scan has looked active for 15 s, the next start takes the driver over and counts `unstuck`. |
| A callback for any token but the running scan | — | Counted as `late`, changes nothing. |

Several of these cases come from how the pinned driver tracks a scan. `cyw43_wifi_scan()` sets `wifi_scan_state` to 1, stores the callback and its argument, and sends the escan request without checking the reply. The async event handler passes results to the callback only while the state is 1 and sets it to 2 on the completion event. Nothing else clears it. A refused escan or a lost completion event therefore leaves the driver reporting an active scan for ever. SET05 never waits on that state without a deadline. At the deadline it writes the state back to 0 if the scan is still its own, and so does a failed start. The image build checks these driver lines in the pinned source and fails if they change.

The token travels to the callback as the driver's argument, and the table is static memory. A callback that arrives after a timeout, cancel, reset or soft reset only compares a number, so it cannot reach freed memory or put old rows into a new scan.

### Draining

The driver has no call to stop a scan, so the firmware goes on after a cancel. The driver hands every escan event to the callback and argument of the current scan and does not say which request it belongs to. If a new scan started straight after a cancel, the old scan's completion could end it early with a short list, and nothing would show that.

A scan that was cancelled, reset, or timed out less than 5 s after its start therefore drains. The caller is free at once and the results that still arrive are ignored. The driver's scan stays active until its completion arrives, or until 5 s after its start, and a new start is refused as busy until then. After those 5 s the completion counts as lost, the state is written back to 0 and `unstuck` rises. This also covers a scan left over from an earlier VM.

### A join during a scan

The network service can start a join while a scan runs, for example the [HF11 retry](network-service.md#association) of a saved network that is out of range. Its pauses are 5, 15, 30 and then 60 s. The join and the scan compete for the radio, and the firmware may abort the scan. The driver ignores the abort status, so the scan then ends as `timeout`. A screen should offer to scan again. SET05 does not pause the retries, because the service owns them.

## Memory and threading

The table is 16 rows of 38 bytes plus its state and counters, all in `.bss`. The callback copies one result into it with `memcpy` and allocates nothing. Python objects are created only in `scan_results()`, on the caller's thread. Every call takes the lwIP lock, which suspends PendSV on both cores, and the driver's own entry points take the same lock, so the callback never runs while a call changes the table. Apart from `scan_start()`, each call runs in time bounded by the 16 rows. `scan_start()` also sends one request to the CYW43 chip and waits for its reply, as any other driver call does. The helper's `start()` can take longer, because `active(True)` waits for the chip: the pinned driver has more than 150 ms of fixed delays in it, and the first activation after boot also loads the firmware.

The scan adds 692 bytes of `.bss`: 608 for the rows, 36 of state and 48 of counters. The P07 image now has 980 bytes of static SRAM above P04, of which 288 were there before. SET05 raised the audit's limit from 512 to 1,024 bytes for this. Images built on P07 compare their SRAM with the image before them, and those limits are unchanged.

## Tests

`host_scan` compiles `zeniba_scan.c` against a stub driver that follows the pinned driver's scan state rules. The check also requires the stub's `cyw43_ev_scan_result_t` to match the pinned header line for line. The cases:

| Case | Checks |
| --- | --- |
| radio down | `-EPERM`, nothing active, driver untouched |
| success | Three networks sorted, fields kept, results stay until the next start, a stray callback after completion is late |
| duplicates | One row per name and security, strongest signal and its channel, `seen` count, the same name open and secured as two rows |
| overflow | 41 networks in a scrambled order keep exactly the 16 strongest, a stronger repeat of an evicted network returns |
| busy and retry | Second start refused, a new start forgets finished rows, timeouts out of range refused |
| drain | A start after a cancel or a short timeout is refused until the old completion, or 5 s after the old start, also across the tick wrap |
| driver reset | A driver initialized again ends the scan as lost, not as complete |
| timeout | Ends at the deadline, the driver is idle, a late result changes nothing, a retry sees only its own rows |
| tick wrap | The deadline across the 32-bit millisecond wrap |
| cancel | Stale and zero tokens ignored, late results ignored, a new start waits for the old completion, cancelling a finished scan forgets it |
| reset | A running scan cancelled, one left over from an earlier VM cleared after the drain time |
| failed start | A driver that marked the scan active and then failed is left idle; positive errors come back negated |
| foreign scan | Refused while it may be running, the clock restarts for a different foreign scan, taken over after 15 s |
| lost | A scan replaced by another driver user ends without touching theirs |
| malformed | Empty and all-NUL SSIDs counted as hidden, lengths 33 and 255 dropped, non-UTF-8 bytes and an inner NUL kept, 32-byte SSID, RSSI and channel clamped |
| ties | Equal signals sort by SSID bytes, open first |

The run also checks that every driver call happened with the lock held and that the lock is released on every path.

`wifiscan_cases.py` runs 49 checks on the helper with scripted stand-ins for `_zeniba_net` and the WLAN object: a scan that brings the radio up and down again, an associated radio left alone, a join that starts during the scan, a refusal while joining, `EBUSY` and `EPERM`, a second start, timeout and cancel with retries, a native reset, a lost scan, an unknown code, malformed rows, and display names for UTF-8, Latin-1, control bytes, a backslash and a C1 control. `test_wifiscan.py` runs it under CPython and under the MicroPython unix port. Only the MicroPython run shows how `bytes.decode()` treats an SSID that is not UTF-8 on the badge.

The image audit checks that `zeniba_scan.c` reaches the driver only through `cyw43_wifi_scan()`, `cyw43_state` and the lwIP lock, that only the vendor WLAN and `zeniba_scan.c` call `cyw43_wifi_scan()`, that the object references nothing else except `memcmp`, `memcpy` and `memset`, so the callback has no way to allocate, that only `modzeniba_net.c` calls the table, and that `zeniba_wifiscan.py` is frozen.

## Open hardware gates

None of the following has run on a retail badge yet. Record the image, the access points and the observation for each.

1. **Scan with no saved network.** Remove `wifi.json`, boot the candidate, and run the helper from the REPL. Expect `done` with nearby networks, the radio down again afterwards, and no join attempt.
2. **Scan while associated.** With the network service up and a worker downloading, scan three times. Expect each scan to complete, the transfer to finish with `ok`, no `link` END, and the link to stay `up`.
3. **Scan time and loop stalls.** Confirm that a full scan, idle and associated, takes less than the 5 s drain time. Measure from `scan_start()` to the end, and the longest single `scan_start()`, `scan_poll()` and `scan_results()` call, and `Scanner.start()` with the radio off, the first time after boot and later. Watch button response during a scan.
4. **Refused escan.** Start two scans back to back through the vendor `WLAN.scan()` and the native call, and confirm the timeout path returns the driver to idle: `scan_active()` and `wlan.scan()` both work afterwards.
5. **Odd SSIDs.** Use a hotspot whose name contains non-ASCII and non-UTF-8 bytes, and a hidden network. Expect byte-exact `ssid`, an escaped `name`, and `hidden` of at least 1.
6. **Security labels.** Check an open network, a WPA2 personal network, and a WPA3 or mixed network. Expect `open`, `secured` and `secured`.
7. **Sleep and USB disk mode during a scan.** Expect the scan to end as `cancelled` and no late callback to change a later scan (`late` may rise).
8. **Cancel and scan again.** Cancel a scan after about 0.5 s and retry `start()` until it is accepted. Expect `busy` first, then a full list, not a short one.
9. **Saved network out of range.** Scan repeatedly while the service retries its join. Record how often a scan ends as `timeout`, and that the retries go on.
10. **Idle power after a scan.** With no network selected, compare the supply current before the first scan and after it.

## Not in this task

- The settings screen and its keys (SET06).
- Joining a scanned network, trial joins and saved profiles (SET03, `zeniba_wifi`).
- Telling WPA3, enterprise or WEP apart, and scanning for one SSID or a hidden network by name.
