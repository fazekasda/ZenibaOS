# Native networking reference (N82)

This page is the author and contributor reference for the native networking
experiment. It says which images carry which calls, which calls are not in any
image, how to build and test each image and example, the measured memory
figures, and how to roll back. The design is in
[network-design.md](network-design.md), the plan in
[network-implementation-plan.md](network-implementation-plan.md), and the
per-directory notes in [`experiment/netnative/README.md`](../experiment/netnative/README.md).

## Status

- H01 (retail V1 parity) ran on one retail Tufty 2350 on 21 and 22 December
  2026. On image `2a905dc8` (commit `8c0f497`) every H01 case passed in one
  session on 21 December. On image `7ad1a19f` (commit `0813df3`) every case
  passed on 22 December, but the session found a watchdog fault. The
  proof-of-concept image `cd5d47c3` (commit `a7f2639`) fixes it and never ran
  on a badge. It is replaced by the station RC, frozen on 28 December 2026: image
  `0162b3ff` at commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`
  ([plan](network-implementation-plan.md#rc1--verify-and-freeze-the-image)). **No
  badge has run the RC, and H01 is open on it.** The [H01 report](evidence/station-rc1-h01-report.md)
  lists the cases, the shutdown hang found on 22 December and its fix, and
  what was not measured. H02 (retail AP) and H03 (retail capacity and
  interoperability) are open. Every other "works" statement below is host
  evidence, unless a row says the image audit or the binary inspection proved
  it.
- The default firmware is still V1. `nix build` and `nix build .#tufty2350-v1-candidate`
  build the V1 candidate, UF2 sha256 `1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695`.
- The native image is not promoted. Promotion is a later row (N83) and a
  maintainer decision.

## Images

| Image | Build | UF2 sha256 | Status |
| --- | --- | --- | --- |
| V1 candidate (rollback) | `nix build .#tufty2350-v1-candidate` | `1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695` | Default V1 image, and the rollback image of the station RC. Keeps 408,796 bytes free. Has HF16; no badge has run it. |
| **Station RC**, frozen on 28 December 2026 (`tufty2350-netnative` at commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`) | `nix build .#tufty2350-netnative` in a checkout of that commit | `0162b3ff4a443a94832326e79a9e2dd3a9bb536a9e2ef040245f2a8d9a470d1d` | Experimental native service image (N45). Not run on a badge. Hardware gate H01 open. [Known limits](network-implementation-plan.md#known-limits-of-the-rc). Keeps 355,824 bytes free, 28,144 above the 320 KiB reserve. |
| **Replaced by the RC:** station proof of concept (`tufty2350-netnative` at commit `a7f2639`) | `nix build .#tufty2350-netnative` in a checkout of that commit | `cd5d47c3e2d81605049fc6c4c1d2f723be6670e3cbe85ad213430454f018536b` | Experimental native service image (N45), without the [later changes](network-implementation-plan.md#starting-point). Its rollback image is the V1 candidate of the same commit, `4b10b217`. Not run on a badge ([report](evidence/station-rc1-h01-report.md)). Keeps 336,932 bytes free, 9,252 above the 320 KiB reserve. |
| Full feature (`tufty2350-netnative-full`), which excludes the radio binding, the HTTP client (`znet.request`), the WLAN aliases and the managed socket and select seam | `nix build .#tufty2350-netnative-full` | `7ceab89c924a0ec19671bc4ac665c816f2da4ee0bdb9a062d2e8a016345e7f31` | Non-promotable (N81). Links HTTP server, WebSocket, mDNS publish and browse, and the portal binding. Keeps 228,376 bytes free, 99,304 bytes short of the reserve. |

The native and full digests above and their memory figures below were measured
with the launcher icon grid of GH03, without the bench modules (K02), with the
stack of core 0 of K03, with the HTTP server changes of K10, with the service
fixes of K04, K05 and K07, and with K06, K08, K09, K11, K16 and the independent
launches (23 December 2026), without the parser's shared arena (CTF30), and with the
[scan refusal](#a-scan-while-the-service-does-not-run), the [lock around FatFs and
littlefs](file-access.md) and the [change to the two
formats](file-access.md#files-that-a-stopped-app-left-open) of 26 December 2026. The V1 column of the figures below is that of GH01, before HF16.
The current V1 figures are in [v1-qualification.md](v1-qualification.md).

The netnative candidate image does not contain the HTTP server, WebSocket, mDNS, portal or
walk-up features. Only the full-feature image links them, and it is not
promotable at its current free space.

The partition table and every volume offset are the V1 ones in all three images
(the layout check in the audit).

## Shutdown watchdog cover

Both native images arm the RP2350 watchdog around every stop of the network
service, so a stop that never returns reboots the badge instead of freezing it.
The cover is in `firmware/runtime/zeniba_net_cover.c`. It holds for:

- a soft reset (Ctrl-D, the end of a VM): the stop of the operations, the
  network lifetimes, the service and `znet`;
- `Service.shutdown()`, which the shell calls for Sleep and USB disk mode.

`Service.shutdown()` raises `OSError(EBUSY)` and changes nothing while the worker
slot is occupied, because the worker may be inside a call into the service. The
shell empties both slots first. On the console, stop the worker with
`_zeniba.stop()` and call `_zeniba.run()` until `_zeniba.occupant(1)` is 0. A soft
reset needs none of this. A slot that a soft reset left occupied does not count,
because the worker loop on core 1 has ended.

The timeout is `ZNC_COVER_MS`, 12 seconds. With the radio up, the stop path
makes at most three radio ioctls: the leave, then the signal and BSSID reads
only when the last observation still reads the link as up. The MAC read comes
from the board, not the chip, and issues none. The pinned cyw43 driver bounds
each ioctl at 2 seconds: 1 second for bus credit and 1 second for the reply.
MicroPython
sets `CYW43_IOCTL_TIMEOUT_US` to 1 second in `extmod/cyw43_config_common.h`,
over the driver's own 500 ms default. So the radio part is at most 6 seconds.
The watchdog counts at most about 16.7 seconds.

With the radio driver down, the stop makes no radio call. Every cyw43 ioctl
first runs `cyw43_ensure_up()`, which powers the chip and downloads its
firmware when the driver is down. The station leave in `firmware/net/station.c`
therefore skips the driver then, and only clears its own view of the network.
The published offline link is the same as before.

On one retail Tufty 2350 on 22 December 2026, the longest soft reset took
65.8 ms and the longest `Service.shutdown()` 62.0 ms. A soft reset with a
half-started driver took 1,417 ms, which matches a leave that powered the radio
up. That bench run used image `2a905dc8`, before this change. The
radio-down stop has not been timed on its own since. The longest stops in the
hang loops on image `7ad1a19f` are in the
[H01 report](evidence/station-rc1-h01-report.md#hang-loops).

A watchdog a guest armed (`machine.WDT`) that is still counting keeps its
deadline when that deadline is earlier, and is enabled again with its remaining
time after the stop. A guest's words in watchdog scratch 0 and 1
(`machine.mem_backup`) are saved when the cover arms and put back after the
stop. After a normal stop the cover is off.

After any watchdog timer reset the badge boots with the watchdog spent: CTRL
keeps ENABLE with a count of 0, and such a watchdog never fires. That is the
boot state after the USB disk eject (a delayed `watchdog_reboot()`), after a
guest's `machine.WDT` ran out and after the cover's own reboot. After
`machine.reset()` CTRL reads 0. The cover treats a spent watchdog as off: it
loads its full 12 seconds, does not mark the record `earlier`, and leaves the
watchdog disabled after the stop. The image before this fix took the spent
watchdog for a guest's: the stop ran with no cover and the badge reset right
after it, on the first soft reset or Sleep after such a boot.

When the cover reboots the badge, the next boot reports it once. The first VM
prints this line on the console:

```text
ZenibaOS: network shutdown (<caller>) hung at step <step>; the watchdog rebooted
```

`<caller>` is `soft reset`, `shutdown` or `vm end`. `zeniba_netsvc.shutdown_hang()`
returns `(caller, step, earlier)` for the rest of that boot, and `None` on any
other boot. `earlier` is `True` when a running guest watchdog's earlier
deadline was kept; a spent watchdog never sets it. The record lives in watchdog scratch registers 0 and 1 and carries a
magic and a check word. The next boot clears it, and leaves other words in
those registers alone. It is reported only when the watchdog's timer caused the
reset. A power-on or a RESET press clears the watchdog's reset reason, so an old
record is not reported then, and an intentional reboot replaces the SDK magic
in scratch 4. The power manager's reset flags are not read: the watchdog's
reset leaves them showing the power-on or RESET press that started the boot
chain. A hang overwrites a guest's words in scratch 0 and 1. The reboot after a
hang starts ZenibaOS, not USB disk mode.

The cyw43 driver's wait hook in the native images no longer runs MicroPython's
scheduler. A Ctrl-C or any other pending exception raised during a radio wait
(power-up, join) is now raised after the call returns, instead of unwinding
through the driver and its locks. Only the USB device task runs during the
wait. The V1 image keeps MicroPython's hook.

`nix build .#tufty2350-netnative-test-stuck-shutdown` builds a test-only image in
which every covered stop spins forever at the step `test stall`. It exists only
for the bench run that proves the cover, and it is not part of any default or
release package. Do not flash it for anything else. Each path stalls:

- Soft reset: Ctrl-C, then Ctrl-D at the console. Expect
  `("soft reset", "test stall", False)`.
- Sleep: the Sleep row of the launcher. Expect `("shutdown", "test stall", False)`.
- USB disk mode: the USB disk mode row. Expect `("shutdown", "test stall", False)`.

Sleep and USB disk mode stop the network only while the service runs, so boot
normally (not a safe boot) first. About 12 seconds after the stall the badge
restarts into ZenibaOS. Read `zeniba_netsvc.shutdown_hang()` at the REPL then.
The console line is printed at the first VM start, which can come before a
host opens the serial port.

The bench run of this image on one retail badge is in the
[H01 report](evidence/station-rc1-h01-report.md#watchdog-proof). Soft reset,
Sleep and USB disk mode each rebooted after about 12 s and were reported once.

## A scan while the service does not run

Fixed on 26 December 2026 in `tufty2350-netnative` and `tufty2350-netnative-full`, and
on 31 December 2026 in `tufty2350-ctf`.

The scan service in `firmware/net/scan_service.c` works only while the network
service runs. An app can ask at other times. Before the fix that went wrong in
these cases. No badge was tried.

- **A soft reset before the first start**, for example the one that
  `mpremote exec` does first, after a boot with C held or early in an ordinary
  boot. It called a null pointer. In the emulator core 0 halts.
- **A saved app that scans in `start()`, at boot.** The same null pointer. In the
  emulator the core that runs the app halts, at every ordinary boot. C held at
  reset is the way out.
- **A saved app that scans in `start()`, on wake from Sleep.** The shell starts the
  saved apps before the network there as well. The stopped service accepted the
  scan and could switch the radio on. The start that followed forgot the scan, so
  every later scan was busy until the next stop of the network service. A scan
  by the worker in the middle of the start could read a cleared station and call
  a null pointer. In the emulator the stopped service accepts the scan. Its radio
  does not work, so the busy state is shown only by the host test with the
  production service. The null pointer on wake is read from the source.

Now the scan service is closed until the network service has started, and again
from the beginning of its stop. A scan is [refused as
busy](wifi-scan.md#while-the-network-service-does-not-run) then, and a soft reset
before the first start leaves the scan service alone.

The build of the CTF image for 40C3 (UF2 `42460fca…`) does not have this fix, in any
of the three cases. On 31 December a copy of Citizen that scans while it is loaded was
saved as boot app, one emulator run for each image. The build for 40C3 halted core 0. The
present image (`94d08e39…`) refused the scan as busy and went on. No check repeats this on
the image. `netnative-ctf-radio-tests` covers the refusal with the image's sources.

## Signal and BSSID readings

While the link is up, the service asks the radio for the signal at most once a
second. It asks for the BSSID when the link comes up and then every 10 s, which
finds a new access point after roaming. `zeniba_wifi.status()` shows a new
signal within about a second. A change of signal alone publishes no link event,
so a `znet` watcher sees none for it, and `znet.events()` and `znet.info()` keep
the RSSI of the last published event.

## A radio that stops answering

The pinned driver reports a command the chip did not answer as a timeout, or as
an I/O error when the chip or its bus did not come up. A command the chip
answers reports success, also when the answer is an error, so a wrong key, a
missing network, a refused association or a lost signal never count. Only the
RSSI, BSSID and leave commands show that the chip is alive, because the driver
drops the results of the join and power management commands.

A join asks a radio that did not answer before it starts the station interface,
which sends many commands whose results the driver ignores. When the bus of a
chip does not start, the driver keeps its PIO state machine and DMA channels.
The station then releases them with `cyw43_ll_deinit` and drives the chip's
power pin low, so a retry claims them again and nothing leaks.

After three unanswered commands in a row the service reports the link as
failed, with the `radio` failure, ends the connections and powers the chip off
through `cyw43_deinit`. The station rules join again after their usual pauses
of 5, 15, 30 and 60 s. A join that system code left or a single attempt is not
repeated. While a command is unanswered the next follows after 200 ms. Each
command blocks for up to about 2 s, so a link that is up is reported down
within about 8 s by host timing. The service counts these restarts in
`radio_resets` of its statistics.

One retry of a chip that stays dead blocks for the start of the bus and one
command: about 2 s for a command that is not answered, plus up to about 2 s of
the driver's waits during the start, and the firmware download, which has not
been measured. A user join that such a chip refuses does not end the recovery.

A network shutdown that raises in one of its steps stays unfinished. The next
`shutdown` starts with that step, the service polls nothing meanwhile and
`zeniba_netsvc.start` raises `OSError(EBUSY)` until it has finished.

The access point has no such check: it sends no periodic command. A chip that
dies while the access point is up is not detected.

This is tested on the host with a fake driver. The 50 injected failures on a
badge of [kernel plan row K08](kernel-stability-plan.md#phase-1-correctness)
have not run.

## Who may call the service

System code means core 0 with no app instance bound. The shell, its Settings
pages, the volume owner and the REPL are system code. A foreground app and a
worker are not.

Every app can import `zeniba_netsvc`, `zeniba_wifi` and `znet`. A V1 app could
not import the network service or `zeniba_wifi`, and V1 had no `znet`. It used
the network through the `zeniba_net` facade. It changed saved networks only
through a `zeniba_wifi.facade()` that system code handed it
([network-config.md](network-config.md#guest-access)).

| Surface | May an app use it | What stops it |
| --- | --- | --- |
| `zeniba_netsvc.start`, `attach_volume`, `detach_volume`; `Service.poll`, `shutdown`, `instance_stopped`, `time_wait_ms`, `query_time` | No | `RuntimeError("system code only")` |
| `zeniba_netsvc.shutdown_hang`, `LINK_NAMES`; `Service.link`, `power_save` | Read | A store raises |
| `zeniba_wifi.save`, `select`, `forget`, `replace`, `edit`, `rekey`, `facade` | No | `WifiError` |
| `zeniba_wifi.start`, `poll`, `reconnect`, `join_network`, `cancel_join`, `disable`, `forget_network`, `forget_all`, `set_power_save` | No | `WifiError`, also with no service |
| `zeniba_wifi.svc.time_wait_ms`, `query_time`; `cancel` of a query on the running service | No | `NetError` |
| A time query's `result`, `utc` and attributes; `cancel` of a detached or stale query, which returns `None` | Whoever holds the query | No caller check. Only system code can start a query |
| `zeniba_wifi.load`, `current`, `describe`, `boot_read`, `status`, `trial`, `power_save`, `valid_ssid`, `valid_key`, errors and constants; `zeniba_wifiscan` | Yes. No answer holds a key | Nothing |
| A facade's `saved`, `reload`, `save`, `select`, `forget`, `reconnect`, `result`, `link` | Only the app it was handed to | Only system code can get a facade. `reconnect` only queues a request that the shell serves |
| `znet.watch`, `unwatch`, `events` | Yes, its own watch | They need a bound instance |
| `znet.http_listen`, `browse` and the objects they return, with a server's `advertise`, `withdraw` and `portal` (`browse` and these three: full image; `http_listen`: full and CTF images) | Yes, its own objects | `OSError` for another instance |
| `znet.claim_radio` and the `Radio` it returns (CTF image) | Only the worker in `/system/apps/ctf` | `OSError(EPERM)` |
| `znet.info`, `capabilities` (CTF image) and every `znet` constant | Read. No answer holds a key | Nothing |

No attribute of these modules and objects can be written.

This keeps an app's mistake away from the other apps. It is not a security
boundary ([instance-loader.md](instance-loader.md)), and it is no secret store.
As in V1, an app can open `/system/wifi.json` and read or rewrite it, keys
included, and can drive the station through `network.WLAN`. A callback that an
app registers with the scheduler, a timer or an interrupt runs with no instance
bound, so the checks let it through.

The network code reads `/system/ca.der`, and reads and writes the saved-network
files, under the loader's files lock. A worker on core 1 reads the same FAT
volume for its imports and assets, and can itself call `zeniba_wifi.load()`.
Core 0 holds that lock with MicroPython's scheduler locked
(`firmware/runtime/zeniba_files_guard.c`), so a Timer, pin or
`micropython.schedule` callback waits until the file work under it is done.
Other reads of `/system`, by the shell, the Settings pages and an app's own
`open()`, do not take that lock. Below it, every call into FatFs and littlefs takes
a lock of its own (`zeniba_fs_guard.c`,
[file access from two cores](file-access.md)).

## Compatibility matrix

"Candidate" is `tufty2350-netnative`. "Full" is `tufty2350-netnative-full`. "Yes"
means the image links the entry point, as proved by the image audit or the
ELF inspection. It does not mean the call was run on a device.

The Host column names the check that exercises the call on a unix port. A
check marked with an asterisk was run for this change (N82). Other checks are
cited from their own rows and were not rerun here.

| Surface | Candidate | Full | Host evidence | Notes |
| --- | --- | --- | --- | --- |
| `znet.watch`, `unwatch`, `events` and constants (`SOURCE_*`, `KIND_*`, `PHASE_*`, `EVENTS_MAX`) | Yes | Yes | `netnative-live-example-tests`*, `netnative-examples-tests`* (real `modznet.c`) | Base `znet` module. |
| Native Settings and time: `zeniba_wifi`, `zeniba_wifiscan`, time query | Yes | Yes | `netnative-wifi-native-tests` (cited) | Real Wi-Fi, Date & time, Power and System pages as callers. |
| Native service: `zeniba_netsvc` (`start`, `attach_volume`, `detach_volume`, `LINK_NAMES`, `Service`) | Yes | Yes | `netnative-service-host-tests`, `netnative-service-workflow` (cited) | Board I/O is faked on the host. Association and TLS on a radio are gated by H01. |
| Legacy transfer facade `zeniba_net` (`open(url)`, `Transfer`, `NetError`, `EV_*`) | Yes | Yes | `netnative-parity`, `netnative-host-tests` (cited) | Same surface as V1. Contract limits are in [network-service.md](network-service.md#known-limits): HTTPS GET only, one trust anchor, no redirects. |
| Station join, DHCP, DNS and verified TLS | Yes | Yes | `netnative-service-host-tests` (cited), `netnative-station-tests` (cited) | Host only. Radio behavior is gated by H01. |
| `znet.http_listen`, Server, Request, `reply`, `readinto` | No | Yes | `netnative-http-server-tests` (cited), `netnative-live-example-tests`* | Full image only. The live example was run on the unix port, not on the full image. |
| WebSocket: `req.upgrade_websocket`, Peer, text and binary | No | Yes | `netnative-ws-tests` (cited), `netnative-live-example-tests`* | Full image only. 2,048-byte message limit. |
| mDNS publish (`Server.advertise`, `withdraw`) and browse (`znet.browse`) | No | Yes | `netnative-discovery-tests` (cited) | Full image links `zn_mdns_advertise`. Retail discovery is H03. |
| Portal binding (`server.portal`) | No | Yes | `netnative-portal-tests` (cited) | Full image links `znx_portal_configure` and no portal DNS entry point. |
| Portal DNS responder and AP (`zn_portal_dns_init`, `zn_ap_start`) | No | No | `netnative-portal-dns-tests`, `netnative-ap-tests` (cited) | Linker-dropped in the full image (audit: absent-symbol check). |
| Radio claim: `znet.claim_radio`, hotspot, station claim, release, scan | No | No | `netnative-radio-tests` (cited), `netnative-lifecycle-tests`* | `ZNET_WITH_RADIO` is defined by no image. |
| Walk-up example (`examples/walkup`) | No | No | `netnative-walkup-tests`*, `netnative-walkup-preview`* | Needs `claim_radio`, which no image has. The host test uses stub `znet`, `_zeniba` and display, not the radio binding. |
| Live WebSocket example (`examples/live`) | No | Symbols linked | `netnative-live-example-tests`* | Needs `znet.http_listen`. Not run on any image. |
| TCP echo and UDP multicast examples | No | No | `netnative-examples-tests`* | Need the managed `socket` and `select` seam (N60), which no image carries. |
| `znet.request` HTTP client (N64) | No | No | `netnative-http-client-tests` (cited) | `ZNET_WITH_HTTP` is defined by no image. |
| `network.WLAN` native aliases (N59) | No | No | `netnative-wlan-tests` (cited) | `ZNET_WITH_WLAN` is defined by no image. |
| Managed `socket`, `select` and `network` resolution (N57, N58, N60) | No | No | `netnative-socket-tests`, `netnative-poll-tests`, `netnative-guest-resolver-tests` (cited) | The image still has the vendor modules. Their behavior on the native image was not tested. |
| Multicast, TCP listen, UDP options (N57, N54) | No | No | `netnative-socket-tests` (cited) | Not in the image. |

### Unsupported calls and gaps

These calls are absent from the image or have no production caller. Do not
rely on them in an app.

- `znet.claim_radio`, `znet.request_reboot`, and every radio entry point are
  absent from the candidate and from the full image. `ZNET_WITH_RADIO` is defined by no
  image, patch or CMake file.
- The radio hooks `znr_owner_stopped()`, `znr_force_stop()`, `znr_reset()` and
  `znr_request_reboot()` are defined in `firmware/runtime/znet_radio.c` and
  have no production caller. The radio is absent from the images, so these
  hooks cannot run in them.
- A Processes stop does not release a walk-up hotspot. Apps have no teardown
  callback, and the walk-up example's `stop()` is not called by the shell. The
  claim stays held until the next owner change. See
  [`experiment/netnative/test/native/lifecycle/README.md`](../experiment/netnative/test/native/lifecycle/README.md#gap-the-processes-stop-and-the-radio-hooks).
- Sleep, USB handoff and a new VM do not reach the radio in production.
- The shell does not call the walk-up example's `press_a()`.
- Outbound WebSocket, and incoming HTTPS and WSS, are not delivered. [network-design.md](network-design.md#transport-and-protocols) leaves them to later work: incoming HTTPS and WSS are "a separate future milestone", and outbound WebSockets are "outside this first delivery".
- IPv6 transfers, redirects, compression and client certificates are unsupported. [network-service.md](network-service.md#known-limits) lists them as limits of the V1 transfer service. The native facade keeps the V1 contract (N41), so they are unsupported here too.

## Examples

Each example has its own README. Read the image status above before copying one
to a badge. No example runs on the netnative candidate image.

| Example | Files | Host check | Run for N82 |
| --- | --- | --- | --- |
| Walk-up hotspot | [`experiment/netnative/examples/walkup`](../experiment/netnative/examples/walkup/README.md) | `netnative-walkup-tests`, `netnative-walkup-preview` | Passed: 16 mutants caught, 10 preview states |
| Live WebSocket | [`experiment/netnative/examples/live`](../experiment/netnative/examples/live/README.md) | `netnative-live-example-tests` | Passed: 8 mutants caught |
| TCP echo | [`experiment/netnative/examples/tcp`](../experiment/netnative/examples/tcp/README.md) | `netnative-examples-tests` | Passed: 4 mutants caught across TCP and UDP (`tcp_echo_short_writes`, `tcp_eagain_bound`, `udp_unicast_and_multicast`, `tcp_idle_deadline`) |
| UDP multicast echo | [`experiment/netnative/examples/udp`](../experiment/netnative/examples/udp/README.md) | `netnative-examples-tests` | Passed (its mutant is counted in the TCP row) |

Which seams are real and which are stubbed, per example:

- **Walk-up** (`netnative-walkup-tests`): runs `main.py` on a plain unix port
  (variant `zeniba-walkup`). The app code is real. `znet` (including
  `claim_radio`, `http_listen` and the portal), `_zeniba` and the display are
  recording stubs. The radio, HTTP and portal bindings are not run. The
  `netnative-walkup-preview` check is CPython, not a unix port. It loads the
  app's `render(sh)` through a recording `sh` and the same kind of `znet`
  stubs, and compares the rendered SVG files byte for byte.
- **Live WebSocket** (`netnative-live-example-tests`): runs `main.py` on the
  unix port (variant `zeniba-netlive`) with real `modznet.c`, the real
  `znet_http_server.c` and `znet_ws.c` bindings, the N65 to N71 Rust rules and
  `zeniba_ops.c`. The transport under them is stubbed: the shared N72
  scripted TCP model (`_zhtest`) replaces lwIP TCP. The HTTP/1.1 and RFC 6455
  peers are scripted in the test.
  The `_zeniba` timers are a test-only stand-in: `test/native/live/fixture/_zeniba.py` fires due callbacks on the scripted runtime. The badge uses the real built-in `_zeniba`, so this timer path is not tested on the badge.
- **TCP echo and UDP multicast echo** (`netnative-examples-tests`): run
  `main.py` on the unix port (variant `zeniba-netexamples`) with real
  `modznet.c`, the real `znet_socket.c` and `znet_poll.c` bindings, and the
  real loader with the N60 guest-resolver seam staged. Stubbed: the N57 socket
  service model (`zstest.c`) in place of the network transport, the N60
  DNS/resolver fixture (`zngtest.c`), and the N14 runtime fixture
  (`zntest.c`). No lwIP socket path is exercised.

No example's host check uses the netnative candidate image or the full image. The index is
[`experiment/netnative/examples/README.md`](../experiment/netnative/examples/README.md).

## Build and test commands

Run from the repository root. Use Nix with `nix-command` and `flakes` enabled.
The commands below are the ones this change ran. `nix flake check` was not run
locally, as the task required. CI runs it.

| Command | Result for N82 |
| --- | --- |
| `nix build --no-link --print-out-paths .#tufty2350-netnative .#tufty2350-netnative-full .#tufty2350-v1-candidate` | Built. Digests match the table above. |
| `nix develop -c picotool info -a "$(nix build --no-link --print-out-paths .#tufty2350-netnative)/zenibaos-netnative.uf2"` | Ran. Version `bw-1.29.0-gc-zenibaos-netnative`. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.tufty2350-netnative` | Passed. Writes `budget.txt` and `report.txt`. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.tufty2350-netnative-full` | Passed. Writes `full-report.txt` and `full-budget.txt`. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-examples-tests` | Passed. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-live-example-tests` | Passed. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-walkup-tests` | Passed. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-walkup-preview` | Passed. |
| `nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-lifecycle-tests` | Passed. |

The remaining N-series host checks are listed in
[`experiment/netnative/README.md`](../experiment/netnative/README.md#checks).
They were not rerun for this change.

To read the full-image audit numbers, open the report of the full check:

```sh
cat "$(nix build --no-link --print-out-paths .#checks.x86_64-linux.tufty2350-netnative-full)/full-report.txt"
```

The pinned values are in `experiment/netnative/audit.py`: `FULL_PINS`,
`FREE_MIN_NETNATIVE = 320 * 1024` (327,680 bytes) and `FULL_RESERVE_VERDICT`.
Changing a pin needs a measured value and a reason in the same change.

## Memory of the network

lwIP keeps every received frame in one pool of fixed buffers until somebody takes
it. `firmware/net/znet_pools.h` sets the size of the pool and the limit for
segments out of order, for the netnative and the netnative-full image. The CTF
image sets its own figures first and takes the same pool rule
([ctf-radio.md](ctf-radio.md#memory-of-the-network)). V1 keeps the figures of the
MicroPython port.

| Part of the pool | Buffers |
| --- | --- |
| Data that the app did not read yet (the receive table of the service) | 24 |
| 2 for each of the 5 TCP connections | 10 |
| The frame at work | 2 |
| Pool, 16 before | 36 |

A buffer takes 892 bytes, so the 20 more take 17,840 bytes of static SRAM. They
come out of the SRAM range of the GC heap, which the badge uses when PSRAM does
not start. With PSRAM the GC heap is in PSRAM. The stack of core 0 stays at
26,624 bytes. A compile-time check in `zeniba_net_service.c` fails the build when
the pool is smaller than the rule.

**Segments out of order.** All connections together keep at most 7 buffers of
them, `TCP_WND / TCP_MSS - 1`, a window without its first segment. lwIP asks
`zn_ooseq_limit()` (`firmware/net/tcp_rx.c`) when a segment arrives out of order.
The peer sends the others again. Before this limit, one connection could take the
whole pool.

What the host test `netnative-rx-pool-tests` measures with the unmodified lwIP:

| Case | Buffers in use | A DNS reply arrives |
| --- | --- | --- |
| Two streams that the app does not read, 8 byte segments | 27 of 36 | yes |
| Five such streams | 33 of 36 | yes |
| Segments out of order on all five connections | 7 of 36 | yes |
| Two unread streams and segments out of order on the other three | 34 of 36 | yes |

**A lossy link.** The same test downloads 400 KiB with 20 ms each way and drops
frames of the sender at random. The times are the mean of 8 runs of a simulation,
not of a radio.

| Frames lost | No limit | 7 shared (this) | 2 for each connection |
| --- | --- | --- | --- |
| 0 % | 2.9 s | 2.9 s | 2.9 s |
| 1 % | 4.3 s | 4.3 s | 11.0 s |
| 3 % | 10.3 s | 10.3 s | 29.0 s |
| 10 % | 51.3 s | 51.3 s | 79.5 s |

One download loses nothing against no limit. Several connections that lose frames
at the same time share the 7 buffers, and their peers send more again.

**This is no bound against a peer that wants to fill the pool.** The sum has no
place for the first segment of each stream together with a refused one on every
connection, for fragments of IP packets (lwIP's reassembly stays on in these
images), for the raw sockets of the `socket` module, or for answers that wait for
ARP. Such peers can take all 36. Frames are lost then and sent again, and lwIP
takes back segments out of order. In the host test a DNS lookup gets no first
reply and succeeds with lwIP's own retry.

**Closed connections.** A connection that was closed holds its PCB until the peer
acknowledged everything. lwIP alone waits without end for a peer that answers and
takes nothing. The poll of the service (`zn_tcp_close_poll()`) aborts a closed
connection after 20 s without an acknowledgement of new data, or 120 s after the
close. A stop of the service aborts all of them at once, because no poll comes
later. The poll attaches each deadline record to its lwIP PCB allocation through
an extension slot. lwIP clears the slot when it allocates a PCB, so reuse starts
a new deadline even when the ports and send sequence match. A half-close leaves
the receive side active and outside this sweep.

## Memory profile

All figures are from the image audit on the host, read from the ELF, the link
map and the layout tool. They are static. They are not runtime measurements.

| Figure | Candidate | Full | V1 candidate |
| --- | --- | --- | --- |
| Firmware partition use (of 2,097,152) | 1,741,328 | 1,868,776 | 1,686,532 |
| Firmware free | 355,824 | 228,376 | 410,620 |
| Free against the 320 KiB native reserve (327,680) | +28,144 | -99,304 | n/a (V1 floor 384 KiB) |
| Static SRAM (`.data` + `.bss` + vector table + uninitialized) | 311,688 | 440,716 | 232,744 |
| SRAM GC heap (linker symbols) | 185,972 | 56,944 | 279,252 |
| lwIP static total (pools, heap) | 45,539 | not in the full report (pool and heap checks pass) | 27,595 |
| lwIP heap `ram_heap` | 8,019 (`MEM_SIZE` 8000) | 8,019 | 8,019 |
| WebSocket static SRAM | not linked | 35,370 | not linked |
| HTTP server static SRAM | not linked | 45,409 | not linked |
| Discovery static SRAM (publish, browse, binding) | not linked | 46,324 | not linked |
| Frozen Python modules | 70 | 70 | 83 |
| TLS record content, two clients (16,384 in + 4,096 out each) | 40,960 | 40,960 (fits 56,944) | 40,960 |

Full against the candidate: firmware use +127,448, static SRAM +129,028, GC heap
-129,028, frozen modules unchanged.

The full image's pins in `experiment/netnative/audit.py` are `FULL_PINS`:
`firmware_use` 1868776, `free` 228376, `static_sram` 440716, `gc_heap` 56944,
`ws_static` 35370, `http_static` 45409 and `discovery_static` 46324. The reserve is `FREE_MIN_NETNATIVE = 320 * 1024`. The full image is below it by 99,304 bytes, and the audit pins
that verdict as `below` (`FULL_RESERVE_VERDICT`). The audit
(`tufty2350-netnative-full`) measures them again on every build and stops when one differs.
`firmware_use`, `free`, `static_sram` and `gc_heap` are those of the build with the [scan fix](#a-scan-while-the-service-does-not-run),
the [lock around FatFs and littlefs](file-access.md) and the [change to the two
formats](file-access.md#files-that-a-stopped-app-left-open) of 26 December 2026.

Constants: `MEM_SIZE` 8000, `TCP_MSS` 800, `TCP_WND` 6400,
`MEMP_NUM_TCP_SEG` 32, `MEMP_NUM_UDP_PCB` 5, `TCP_LISTEN_BACKLOG` 1,
`MBEDTLS_SSL_IN_CONTENT_LEN` 16384 and `OUT` 4096.

PSRAM is not in the ELF. On a badge with PSRAM the GC heap starts at
`__psram_end__`, and the SRAM range above is only the fallback
(`experiment/netnative/README.md`, budget section). Its size on the badge was
not measured.

The design budgets (1 KiB receive and 1 KiB transmit per durable peer, 2 KiB
scratch, 16 KiB for four peers before descriptors) in
[network-design.md](network-design.md#capacity-and-release-criteria) are
targets, not measurements.

### Unmeasured

These are not measured on any image. Treat each as unknown until a device run
or a measured host run says otherwise:

- Separate SRAM and PSRAM peaks, stack high-water marks under load, per-pool
  peaks, and allocation failures. H01 did not sample them.
- Per-peer and per-transfer memory at runtime.
- Handshake time and TLS throughput on the badge, and the time one `poll()`
  blocks core 0.
- Latency, input-to-display time, and any stall or service gap in the radio
  service or the foreground.
- Power draw, GC pause times and PSRAM behavior.
- Behavior over a long run. No overnight soak has run.
- Association limits, DHCP behavior and the station and client counts on a
  radio (H02, H03).

The [known limits](network-implementation-plan.md#known-limits-of-the-rc) of the
station RC are in the network plan. The H01 report lists what H01
[did not measure](evidence/station-rc1-h01-report.md#not-measured).

## Rollback procedure

Reflashing requires a separate maintainer request ([AGENTS.md](../AGENTS.md)
and the RC2 section of
[network-implementation-plan.md](network-implementation-plan.md#rc2--validate-those-bytes-on-one-retail-badge-h01)).
The reflash part of this procedure ran on one retail badge. The record is
at the end of this section.

1. Rebuild the V1 package from the checkout you are rolling back to. It is not a stored artifact, so the UF2 comes from that build. Check its digest and its flash address range before you flash it:

   ```sh
   sha256sum "$(nix build --no-link --print-out-paths .#tufty2350-v1-candidate)/zenibaos-v1-candidate.uf2"
   ```

   The digest must be `1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695` at the RC commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`. At the replaced proof-of-concept commit `a7f2639` it is `4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb`.
   Check the UF2 address ranges before you flash. `docs/board-services.md` (section 3, step 2) states the rule for its board-test image: "The audit fails unless the file holds exactly one RP2350 ARM Secure range starting at `0x10000000` and ending at or below the ROMFS partition at `0x10200000`, plus the 256-byte RP2350-E10 block at `0x10ffff00` that the stock image also carries." The E10 block is the one exception. It lies outside that window and is expected. Its end is read as `binary end` from `nix develop -c picotool info -a` on the file. That rule is for the board-test image, not this one. The netnative audit runs `layout.py` on the V1 and netnative UF2s against the V1 table, and this page does not restate that rule. The address-range check of the rebuilt V1 UF2 was not run. The build and the digest check ran for N82. The flash ran later, on a badge, with image `4b10b217` (see below).
2. Keep the user files. The native image uses the V1 partition table and the
   V1 volume offsets (the layout check), and it writes the saved network
   profile in the V1 format through the profile adapter. The parity check
   compares persisted state with V1 on the host. Do not reformat the public,
   private or recovery volume during a rollback.
3. Flash the V1 candidate UF2 only on an explicit maintainer request (AGENTS.md: "Flash a physical badge only on an
   explicit request"). Afterwards run the rollback drill: ordinary boot, profile loading, the original Minutely app, Settings,
   and USB recovery.

On one retail Tufty 2350 between 21 and 23 December 2026, both volumes were backed
up and verified against flash before each flashing session. Each time
picotool reflashed the V1 image `4b10b217` and verified it, and the badge
booted V1. On 21 December the original Wi-Fi settings, CA certificate and
Minutely source were read back byte for byte. The drill's steps after the
reflash of the RC test:

| Step | Result |
| --- | --- |
| Ordinary boot | Pass |
| Files on both volumes identical to the backup | Pass |
| Profile loading, Minutely and Settings | Not checked separately |
| USB disk mode and eject | Pass |

The [H01 report](evidence/station-rc1-h01-report.md#rollback) has the details.

## Hardware gates

- H01: retail V1 parity (same board and peers, paced foreground swap, two TLS
  transfers, retry, trial, time, scan, flash save, Sleep, USB and GC). Run on
  one retail badge. Every case passed on images `2a905dc8` and
  `7ad1a19f`. Open on the RC. See the
  [H01 report](evidence/station-rc1-h01-report.md).
- H02: retail AP evidence (four physical clients, negotiated protected mode
  and open mode, DHCP renewal, unsupported-channel behavior, deliberate takeover
  of a transfer, clean release, crash and offline boot). Open.
- H03: retail capacity and interoperability (the qualification workload with
  four physical clients in AP and LAN modes, including mDNS, DNS-SD, portal
  fallback, slow peer, two outbound HTTPS transfers on LAN, multicast, power,
  recovery and GC). Open. Promotion (N83) needs it.

Until these gates pass, a row above is hardware-verified only where the H01
report names it.
