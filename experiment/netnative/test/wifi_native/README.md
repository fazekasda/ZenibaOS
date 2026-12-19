# Native Settings and time surface (N43)

`firmware/runtime/zeniba_wifi_native.c` is the MicroPython binding that gives
Settings, the shell and apps the shapes of V1's `zeniba_wifi`,
`zeniba_wifiscan` and the time half of `zeniba_net`. It decides nothing. Its
header, `zeniba_wifi_native.h`, names the three things it stands on:

| Table | What it holds | Who fills it |
| --- | --- | --- |
| `zwn_rules_t` | Profile codec, store and edits (N16 to N20), trial joins and the reconnect queue (N24). They are Rust in `firmware/src/net`. | The row that links Rust into the native image (N45). Here `wifi_rules.rs` builds the same sources as a static library. |
| `zwn_service_t` | The station, the N42 interrupt, power saving, the transfer count and the N29 time query. | N45, from `station.c`, the interrupt and `time_query.c`. Here a scripted service in `usermod/zwtest/zwtest.c`. |
| `scan_service.h`, `scan.h` | The N26 scan binding, called directly. | Here a script in `zwtest.c`. `scan_service.c` has its own tests. |

The profile files go through the real adapter, `firmware/net/profile_vfs.c`
(N18), on a FAT volume with the S06 close patch.

## What it covers

- Boot: `boot_read`, `load`, `current`, `describe`, the summary dict, absent,
  malformed and unavailable volumes.
- Profiles: `save`, `select`, `forget`, `replace`, `edit`, `rekey`, the V1
  texts of every refusal, `MalformedError` and `FullError`.
- Start, status and reconnect: `start`, `status`, `reconnect`, the guest
  facade with numbered requests, `poll` serving them as one operation, four
  kept results and `expired`.
- Trials: `join_network` (once and save), `poll` finishing them, `trial`,
  `cancel_join`, a failed join with its hint, a save that fails after the join,
  a plan refused before any disruption, and a new service ending a joining
  trial.
- Off and forget: `disable`, `forget_network`, `forget_all`, an interrupt that
  raises, power saving applied to every service.
- Scan: `Scanner`, `Network`, `display_name`, every refusal and end the scan
  service reports.
- Network time: `svc.time_wait_ms`, `svc.query_time`, the query object, one
  query at a time, the wait, bad hosts and ports, a guest caller.
- System reset: trial, queue, power saving, scan readers and the time query.
- The real pages `zeniba_wifi_page`, `zeniba_time_page`, `zeniba_power_page`
  and `zeniba_system` calling the native module: the scan screen, Join once
  and Join & save, cancel, connect and rejoin, System forget all, the power
  page, and a time query whose answer the page reads without touching the
  clock.

## Differences from V1

- `selected_config()` does not exist. It returned the key. The key goes from
  the rules to the service's `configure` and nowhere else.
- `attach()` is `zwn_attach()` in C. The service is native.
- `Scanner.start(timeout_ms)` checks V1's range and scans for the 8 s of
  `scan.rs`.
- `join_network(timeout_ms=...)` treats a negative value as the default and
  caps a large one at 2^31 - 1.
- Nothing in the binding writes a clock. The time page sets the clock only
  when the wearer accepts an answer. The Nix check searches the binding's
  source for a clock setter and for a key reader.
- `power_save` survives `zwn_reset` (Sleep and USB) and is cleared by `zwn_init`,
  the boot. The next `zwn_attach` applies it to the new service.
- `TimeQuery.cancel()` after a reset, or with no service, returns `None`: the
  reset already ended the query. With a service, a guest still gets
  `NetError("system code only")`.
- `NetError` is this module's own class, not N41's static one, so an `except`
  on one does not catch the other. The pages catch `Exception`. N45 unifies
  them when it wires both modules.
- `boot_read` turns a failed load, a `MemoryError` included, into an
  unreadable summary as V1 does. It does not clear the rules' cache of the
  last load, because the rules table has no such call. The allocation
  failure paths of `boot_read` and `query_time` (the query object is
  allocated before the service starts one) are not injected by the fixture.
- Authority is V1's: profile calls and the Scanner are open to guests, the
  network-changing calls are refused by the rules, `query_time` and
  `TimeQuery.cancel` check `system()` in C.

## What it does not prove

No badge ran it. The service and the scan table are scripts: that the real
`station.c`, N42 interrupt, `time_query.c` and `scan_service.c` drive the same
tables is N45's check. The rules library is built for the host, so Arm code
size and stack use of the exported rules are not measured here. No image
links the binding.

## Run

```sh
nix build --no-link .#checks.x86_64-linux.netnative-wifi-native-tests
```

The port is `netwifi` in `experiment/unix-ports.nix`. Synthetic names and
keys only.
