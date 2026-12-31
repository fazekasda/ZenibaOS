# Native networking experiment

This directory holds the ZenibaOS native networking experiment, described in
the network implementation plan (`docs/network-implementation-plan.md`) and
the network design (`docs/network-design.md`). The experiment has a
separate image and audit. The crate check builds the opt-in Rust code
without any image.

## What the image is

`nix build .#tufty2350-netnative` builds the experimental native-networking
image, not a rename-only V1 build. The Arm image links the production
native network service: `firmware/runtime/zeniba_net_service.c`, the Rust
`firmware/src/net/ffi` exports (`znx_*`), the station, resolver, UDP, TCP,
verified TLS and scan leaves, the legacy network facade, the worker
handover and the native Settings and time modules. It freezes thirteen fewer
Python modules than V1 (83 to 70), keeps the patched shell and volume
owner, and leaves the default V1 image unchanged. `renamed` is the
rename-only V1 image, kept for the port lock and isolation checks.

The checks prove separate things. `tufty2350-netnative` and its audit
check the image identity, the V1 flash layout and volume offsets, V1 digest
stability, the N06 budget with the native-only reserve, and the N46 final
module audit: the replaced Python modules are absent from the built ELF's
frozen table, the native `zeniba_netsvc`, `zeniba_wifi`, `zeniba_wifiscan`
and `zeniba_net` facade are present, the SDK and dependency pins match V1,
both reserve floors hold at their exact boundaries, and the net flash cost,
GC heap delta, frozen module delta and floor margin are reported.
`tufty2350-netnative-service-link`
reads the ELF to prove every service, facade, handover and `znx_*` symbol
is defined, no network symbol is undefined, the gated N52, N59, N57 and N58
bindings stay out and V1 `_zeniba_net` is absent. It also proves the
shutdown watchdog cover and the cyw43 wait hook are linked, the driver's
waits call the hook and never `mp_event_handle_nowait`, the soft reset calls
`znc_arm` before its network stops and `znc_disarm` after, and only
`tufty2350-netnative-test-stuck-shutdown` holds the test stall.
`netnative-shell-workflow` runs the candidate and console fixtures and
their mutants against the patched shell and volume owner; it still uses a
`zeniba_netsvc` Python adapter backed by the V1 service, so it proves the
shell side only. The production service runs in
`netnative-service-workflow`.
`netnative-service-restart-tests` runs the production service, modznet and
Rust station code on the host with stubbed leaves and proves the published
interface epoch and sequence continue across a restart in one VM; its
mutant seeds 1, 1 and must fail. `netnative-service-host-tests` runs the
production service on the pinned unix port with the real station rules,
Settings binding, resolver, lwIP core and Mbed TLS, substituting only board
I/O: a saved test network and the test CA on a RAM FAT volume, association,
DHCP, a DNS answer for `tls.test`, the published up link and a clean
shutdown. The same check runs the watchdog cover's test on fake registers
and `test_shutdown_join.py`: a Ctrl-C pending in a driver wait inside
`zeniba_wifi.start()` is raised after the call returns and the soft reset
after it finishes; shutdowns while joining hold the cover and end it; a
guest's watchdog and its scratch words are restored; a hang is reported
once, after a boot chain begun by a power-on or a RESET press; a stop with
the radio driver down never powers the radio. Mutants without the cover and
with MicroPython's default cyw43 wait hook must fail.
`netnative-service-workflow` drives the N45 patched shell and that
production service together: the real Clock and Minutely apps on a RAM FAT
volume, Minutely's single HTTPS GET to a paced verified-TLS peer on
`tls.test` with the 65,536-byte fixture body, the production handover
delivering `EV_NET` once before any IP address exists, a foreground change
during the paced response, one GET and one status-0 result with the expected
digest, no repeat within the 60 s period, clean shutdown and the V1 Python
modules absent. It also builds and runs two mutants of
`zeniba_net_service.c` that must fail: disabling native transfer polling in
`step()` fails at the paced response/GET check, and disabling worker
handover in `step()` fails at the handover `EV_NET` check. Radio behavior
and TLS transfers on the badge still need hardware evidence.

## Checks

| Command | What it proves |
| --- | --- |
| `nix build .#checks.x86_64-linux.tufty2350-netnative` | The image audit: distinct identity, the V1 flash layout and volume offsets on both images, V1 digest stability, the N06 budget report with deltas and the native-only 320 KiB reserve, and the N46 final module audit: replaced Python modules absent from the ELF frozen table, native built-ins and facade present, SDK and dependency pins equal and reported, both floors tested at their boundaries, and the net flash cost, GC heap/frozen deltas and floor margin reported. Then `ctf/stack.py`: core 0's stack, its guard and the frame limit (K03), with a planted 4,000-byte frame that must fail. |
| `nix build .#checks.x86_64-linux.netnative-fs-guard-tests` | The lock around FatFs and littlefs (`firmware/runtime/zeniba_fs_guard.c`) and [`fs-shared-path.patch`](patches/fs-shared-path.patch) on the unix port with two threads, and 25 mutants. [File access from two cores](../../docs/file-access.md) has the details. |
| `nix build .#checks.x86_64-linux.netnative-stack-guard-tests` | The guard below core 0's stack (`stack/`, K03) on QEMU's Cortex-M33 with real stack limits: overflows by pushes, one large frame, with interrupts off, on entry to and inside a handler and with float registers each reset the chip with a record and leave the memory below the stack as it was. Other faults and core 1 are not taken for an overflow. Ten planted defects are each caught. |
| `nix build .#checks.x86_64-linux.tufty2350-netnative-full` | The N81 full-feature image audit (`nix build .#tufty2350-netnative-full` builds the image): the audit's unit tests, then the full checks against the N45 image and the V1 candidate. The HTTP server, WebSocket server, mDNS publish/browse and portal binding are linked; no radio, AP or portal DNS entry point is; the frozen set is the N45 set; the flash layout and V1 digest hold; the measured firmware use, free space, static SRAM per feature and GC heap are pinned; the 320 KiB reserve verdict is pinned as below. Two real-artifact mutants (the N45 image in its place, and 1 KiB more WebSocket SRAM) must fail. |
| `nix build .#checks.x86_64-linux.tufty2350-ctf` | The CTF11 image audit (`nix build .#tufty2350-ctf` builds the image): its own board name, version and file names, the HTTP server and its transport linked, no WebSocket, mDNS, portal or discovery symbol, the radio binding without the station calls, the N45 frozen set without the 48 modules that CTF20 left out, no frozen module that nothing reaches, no way into FatFs or littlefs past the lock (`fs_guard.py`), the Rust session table in `.bss`, the flash layout and V1 digest, pinned flash and SRAM figures, and a reserve verdict computed from the image. The N45 image, the full image, a map with 1 KiB more HTTP SRAM and six defects in the frozen sources must fail. Then `ctf/ap.py`: the game's access point is linked here and nothing of it is in the V1 candidate, the N45 image or the full image, its guard interrupt runs from SRAM and calls nothing, only the radio runtime starts a DHCP server, nothing else binds port 67, lwIP's pools are those of `ctf/znet_ctf_lwip.h`, and core 0's stack keeps its margin, with its guard and frame limit. A 4,000-byte frame and an unknown pointer call must fail. See [the CTF networking image](../../docs/ctf-network.md), [its access point](../../docs/ctf-radio.md) and [its flash](../../docs/ctf-flash.md). |
| `nix build .#checks.x86_64-linux.netnative-ctf-radio-tests` | The access point of the CTF image (CTF12): the production network service, radio runtime, Rust rules, HTTP server, lwIP, DHCP server and CYW43 driver with the image's patches on a model of the radio chip: start, join, lease, pages, every end in every state, failed radio commands, a stuck power pin, a failed board start, Settings beside it, the wrong core, the radio profile, the guard that ends it when core 0 stops, the memory of the network and the bench worker. 409 scenarios and 52 mutants. |
| `nix build .#checks.x86_64-linux.netnative-ctf-rust-tests` | The Rust library as the CTF image builds it, with its size settings: the crate's tests and the C host tests of the supervisor, relay, safepoint, heap sampling, operation table and IPC table. |
| `nix build .#checks.x86_64-linux.tufty2350-netnative-service-link` | The wired image ELF: the production service, facade, handover and `znx_*` symbols are defined, no network symbol is undefined, the gated N52, N59, N57 and N58 bindings stay out, and V1 `_zeniba_net` is absent. The shutdown cover and cyw43 wait hook are linked and called in order, and the test stall is only in the stuck-shutdown image. |
| `nix build .#checks.x86_64-linux.tufty2350-netnative-full-service-link` | The full and CTF images: neither has the test stall or the panic injector, and both recover from a panic. |
| `nix build .#checks.x86_64-linux.netnative-shell-workflow` | The candidate and console fixtures against the patched shell and volume owner, with their mutants. The `zeniba_netsvc` there is still a Python adapter backed by the V1 service, so this proves the shell side only; the production service runs in `netnative-service-workflow`. |
| `nix build .#checks.x86_64-linux.netnative-service-restart-tests` | The production service, modznet and Rust station machine on the host with stubbed leaves: a stop and start in one VM publishes a strictly newer interface epoch and sequence, and a mutant seeded at 1, 1 fails. |
| `nix build .#checks.x86_64-linux.netnative-service-host-tests` | The production `zeniba_netsvc` service on the pinned unix port with the real station rules, Settings binding, resolver, lwIP core and Mbed TLS; only board I/O is faked. Attaches a RAM FAT test volume with `/system/wifi.json` and the test CA, joins the saved network, gets a DHCP lease, resolves `tls.test` through the production resolver, polls the published link to up and shuts down cleanly: one start, one shutdown, no live TLS/TCP, ASan and UBSan. Then the shutdown watchdog cover on fake registers, a Ctrl-C in the driver's waits inside `zeniba_wifi.start()`, shutdowns while joining, guest watchdog and scratch word restore, the one-time hang report and a stop with the radio driver down, with the `nocover` and `oldhook` mutants failing. |
| `nix build .#checks.x86_64-linux.netnative-service-workflow` | The N45 patched shell drives the production `zeniba_netsvc` service end to end: real Clock and Minutely on a RAM FAT volume with `/system/wifi.json` and the test CA, Minutely started before networking, `EV_NET` delivered once via the production handover before any IP address, association, DHCP and DNS, a paced verified-TLS peer serving the 65,536-byte fixture body while the foreground changes through Home and the launcher, one GET with the exact request bytes, one status-0 terminal result with digest `f98e28a6`, no second GET within the 60 s period, unchanged worker generation, clean shutdown with no live TLS/TCP/transfer, and the V1 Python modules absent. Mutants disabling native transfer polling or worker handover in `step()` rebuild the port and must fail at the paced response/GET and handover `EV_NET` checks respectively. ASan and UBSan. |
| `nix build .#checks.x86_64-linux.netnative-http-transport-tests` | The CTF image's network service, HTTP server binding, Rust rules and lwIP transport (CTF11) on the unix port with TCP clients over a fake netif: requests, bodies, slow, stalled, half-open, absent, waiting and refused clients, two servers that share the places, tiny segments, a late MSS option, how long each can hold a connection, the deadline for a request that the app never answers, lwIP's heap at the badge's size, listening from core 1, instance stop, link loss, shutdown and VM reset. 62 mutants must fail. Two real cores and the radio need a badge. |
| `nix build .#checks.x86_64-linux.netnative-parity` | The same N45 production-service path and port, one build, through 20 parity scenarios compared field by field with V1 traces regenerated in the check by actually running V1: N01 good/chunked/refused/cancelled; N02 clock sync, owner stop, Home, Sleep, full handover queue, failed trial, USB release/remount, explicit reconnect under two live transfers and save during download; plus V1 runs for Settings mutants, wake, a time query beside a real 64 KiB transfer, two concurrent transfers and fail-closed TLS on unset clock, wrong name and untrusted certificate. Every difference fails unless it is in the expected-differences table below with those exact values. Five mutants must fail for their intended reason: an edited V1 trace value, duplicate `EV_END`, a handover that retries twice, a stale `EV_READABLE` after close and a double service start at wake. ASan and UBSan. |
| `nix build .#checks.x86_64-linux.tufty2350-netnative-abi` | The image ABI: the image carries the runtime library for its recorded target, every runtime export is defined, and the ELF header and attributes prove Arm and the soft-float ABI. |
| `nix build .#checks.x86_64-linux.netnative-crate` | The opt-in crate: the Rust host tests pass with native networking enabled, the crate builds for Arm, and the C and Rust ABI layouts match on the host and Arm. |
| `nix build .#checks.x86_64-linux.netnative-host-tests` | The host runner: the fixtures in `test/native` pass on their own unix port, the N01 and N02 replays of V1 traces pass, and each mutant fails as expected. |
| `nix build .#checks.x86_64-linux.netnative-resolver-tests` | The resolver `firmware/net/resolver.c` (N23) over the pinned lwIP DNS client with [`patches/lwip-dns-flush.patch`](patches/lwip-dns-flush.patch): numeric, cached, delayed, failed, cancelled, full and late lookups, and the old network's cache and in-flight query after an epoch change, plus a control build on the unpatched lwIP, an Arm compile and mutants. See [`test/resolver/README.md`](test/resolver/README.md). |
| `nix build .#checks.x86_64-linux.netnative-station-tests` | The station adapter `firmware/net/station.c` (N22) against the pinned CYW43 headers and lwIP DHCP client: power before association, stale and fresh leases, down edge, changed address, driver refusal, a leave with the driver down, RSSI failure, the rate of the RSSI and BSSID commands and lock ownership, plus an Arm compile and mutants. See [`test/station/README.md`](test/station/README.md). |
| `nix build .#checks.x86_64-linux.netnative-ap-tests` | The access point adapter `firmware/net/ap.c` (N49) against the pinned CYW43 headers and lwIP core: open only by an omitted password, invalid keys refused without downgrade, configuration before activation, interface bits, 192.168.4.1/24, the firmware station limit and teardown, plus an Arm compile and mutants. See [`test/ap/README.md`](test/ap/README.md). |
| `nix build .#checks.x86_64-linux.netnative-wifi-native-tests` | The native Settings and time surface `firmware/runtime/zeniba_wifi_native.c` (N43): the modules `zeniba_wifi` and `zeniba_wifiscan` and the system time query on their own unix port, over the Rust profile and trial rules, the real profile adapter and a scripted service, with the real Wi-Fi, Date & time, Power and System pages as callers. See [`test/wifi_native/README.md`](test/wifi_native/README.md). |
| `nix build .#checks.x86_64-linux.netnative-ipconfig-tests` | Station IPv4 addressing `firmware/net/ipconfig.c` (N48) with the station adapter and the resolver over the pinned lwIP and the N23 flush patch: DHCP to static and back, refusal before any change, address, netmask, gateway, DNS and resolver invalidation, static across leave, rejoin and power cycle, a differential of the checks, an Arm compile and mutants. See [`test/ipconfig/README.md`](test/ipconfig/README.md). |
| `nix build .#checks.x86_64-linux.netnative-scan-tests` | The scan tables `firmware/net/scan.c` (N25): the SET05 16-row table unchanged, by the SET05 host test and a differential against the SET05 source, plus the 24-row BSSID projection with hidden networks, raw SSIDs, merging, sorting, overflow, security bits, stale tokens and cancel and drain, an Arm compile with a reference check, and mutants. See [`test/scan/README.md`](test/scan/README.md). |
| `nix build .#checks.x86_64-linux.netnative-profile-tests` | The N18 profile storage adapter, `firmware/net/profile_vfs.c`: the fixture `test/profile/profile_vfs.py` passes on the `netprofile` unix port, which carries the S06 FAT patch, and its control run on the same port without the patch shows the late close that the patch prevents. |
| `nix build .#checks.x86_64-linux.netnative-trust-tests` | The N34 trust anchor reader, `firmware/net/trust.c`: the fixture `test/trust/trust.py` passes on the `nettrust` unix port. |
| `nix build .#checks.x86_64-linux.netnative-dhcp-tests` | The N50 AP-only DHCP server, [`patches/n50-ap-dhcp-server.patch`](patches/n50-ap-dhcp-server.patch) on the pinned netutils server and lwIP core: bind failure, AP scope, option selection, lease reuse, saturation, identifier redaction, deinit, malformed input and four lwIP DHCP clients, plus a differential against the stock server, an Arm compile and mutants. Only the CTF images apply the patch. See [`test/dhcp/README.md`](test/dhcp/README.md). |
| `nix build .#checks.x86_64-linux.netnative-portal-dns-tests` | The N77 optional AP-only portal DNS responder `firmware/net/portal_dns.c` on the N27 UDP endpoints over the pinned lwIP core: A/IN answers with the AP address and a short TTL, NOERROR without an answer for AAAA, MX, ANY and non-IN classes, NOTIMP for other opcodes, FORMERR for malformed headers and truncated questions, refused compression pointers and reserved label types, the 512-byte query and 255-octet name limits, enable only on an up AP netif, AP-netif-only binding, queue-full drops, disable and interface-epoch teardown, balanced pbufs and a random query run, plus an Arm compile and 25 mutants. It also exposes the DHCP `send_dns` hook for N78; no image includes it. |
| `nix build .#checks.x86_64-linux.netnative-portal-tests` | The N78 optional captive-style portal binding `firmware/runtime/znet_portal.c` with its hook in `firmware/runtime/znet_http_server.c` over the real N65 to N68 HTTP server rules, `firmware/src/net/portal.rs` and `firmware/src/net/ffi/portal.rs`: atomic enable with port 80, UDP 53 and DHCP DNS rollback, fixed local redirects for Android, Apple, Windows and generic probes and foreign Host headers (including body-bearing requests on the Head path), app routes still reaching the app, DHCP offer/ACK/renewal DNS advertisement on and off, AP-only DNS state, no TLS port 443, queued `PortalOp` requests from either core with all service callbacks on core 0, pending cancel/close and finaliser release with bounded request reuse, one port-lock section across validation and publication with core 0 server revalidation, queued-enable refusal after a published mode switch or epoch change, stale results refused after server restart or slot reuse, slow redirected bodies hitting N67 deadlines, pipelined bytes after a redirected body, and teardown on explicit disable, server close, owner stop, mode switch, epoch change, shutdown and reset, plus 17 cases, 26 mutants, and a native real-lwIP DNS and N50 DHCP advertisement check. No image includes it. |
| `nix build .#checks.x86_64-linux.netnative-socket-tests` | The N57 socket objects `firmware/runtime/znet_socket.c`: nonblocking stream and datagram sockets, address methods, partial I/O, EOF, multicast, accepted ownership and the error table, over a model of the service on a unix port with ASan and UBSan, plus 22 mutants. The model is checked against the service headers, not the transport code. Target admission stays gated. See [`test/native/socket`](test/native/socket). |
| `nix build .#checks.x86_64-linux.netnative-poll-tests` | The N58 poll ioctl and poller `firmware/runtime/znet_poll.c` over those sockets: object-valued results, masks, zero-time passes, error and hangup, no writable spin, refusal of every blocking wait, stale handles and lifecycle, on a unix port with ASan and UBSan, the vendor `select.poll` run over the same sockets for the same answers, and 21 mutants. The service model answers `poll()` from the readiness contract in `znet_socket.h`; the transport rows are not run. See [`test/native/poll`](test/native/poll). |
| `nix build .#checks.x86_64-linux.netnative-http-server-tests` | The N68 HTTP server binding `firmware/runtime/znet_http_server.c`: `http_listen`, REQUEST and CLOSED events, method/path/bounded header access, REQUEST delivered after the head with chunked and Content-Length bodies streamed through a bounded 2 KiB per-peer buffer via readinto() (None readiness, watch re-signal, full-buffer backpressure and explicit short reads), empty Content-Type and body-limit 413 checks, keep-alive and pipelining through the 8-request cap, Request/Server finalisers (including a dropped open Server wrapper and real gc.collect) and streamed close, owner_stopped/shutdown/reset teardown, bounded event overflow, cross-core transport re-entry during send and recv with worker write/close/Server.close, peer slot reuse with stale generation rejection, small/HEAD/bodyless replies and length-declared streamed writes with short transport writes, malformed request rejection, four concurrent peers and the transient one, connections that stay queued until a session is free, stale replies across a service restart and peer close, port-lock coverage at every guest and step mutation point, deferred listener close overflow beyond 32 servers and its orphaned listen_open path, event requeue on a failed record build including a concurrent full-queue fill, and server close freeing peers, over the real N65 to N67 Rust rules on a unix port with ASan and UBSan, plus 41 mutants. The TCP transport is a scripted model, not the lwIP rows. See [`test/native/http_server`](test/native/http_server). |
| `nix build .#checks.x86_64-linux.netnative-ws-tests` | The N72 inbound WebSocket server binding `firmware/runtime/znet_ws.c` and `Request.upgrade_websocket` of the HTTP server peer slot: the RFC 6455 handshake vector through the binding, frame bytes carried across the upgrade in the same segment, the same PCB/slot reused across upgrades checked through `tstats`/`hstats` and the original transport token, the 2048/2049 message limit with exact payload copies and 1009 close, 16-entry data queue overflow with WRITABLE/CLOSED controls emitted from per-peer state and a 12-cycle control-full reproducer keeping every CLOSED, mixed HTTP and WebSocket event requeue on a forced MemoryError, a re-entry hook during unlocked record allocation that stops the owner or queues a control event, queue and 8 KiB payload-pool full backpressure without closing the peer, stale-event re-signal, four concurrent upgraded peers echoing text and binary independently, one slow reader's EAGAIN and WRITABLE recovery plus stall deadline without delaying the other three, a reader paused before the 101 drains still hitting the stall deadline or an explicit Peer.close() close deadline with one CLOSED, capacity refusal before the 101 commits with HTTP 503 and Connection: close, OSError(EAGAIN) and a stale Request for a full closed ring or payload pool, fragmented text with UTF-8 across fragments and invalid UTF-8 closing 1007, unmasked client frames closing 1002, native ping/pong with interleaved controls, close handshake and close deadline, explicit-close then remote-close and remote-close then explicit-close both ending once with idempotent Peer.close while closing, every failed upgrade reason including a body and no common subprotocol leaving an error reply, stale Request and no peer, stale sends after close, service restart and peer slot reuse, Server.close CLOSED events for upgraded peers, live Peer finaliser close/free, orphan listener fallback, a no-outbound-client grep, over the real N65 to N71 Rust rules on a unix port with ASan and UBSan, plus 27 mutants. No image links the binding while `ZNET_WITH_WS` is off. See [`test/native/ws`](test/native/ws). |
| `nix build .#checks.x86_64-linux.netnative-guest-resolver-tests` | The N60 guest resolver seam [`patches/n60-guest-resolver.patch`](patches/n60-guest-resolver.patch), staged onto `zeniba_loader.c` with `--fuzz=0` and kept out of every image: managed `network`, `socket` and `select` imports in both slots, `usocket`/`uselect` aliases, package shadowing where the pin allows it, unbound stock imports, per-instance module and package cache isolation, numeric getaddrinfo and pending named lookup over the real N23 resolver, and 12 mutants. The patch comment inventories the vendor-only names and aliases it maps. See [`test/native/guest_resolver`](test/native/guest_resolver). |
| `nix build .#checks.x86_64-linux.netnative-examples-tests` | The N61 example apps in [`examples/tcp`](examples/tcp) and [`examples/udp`](examples/udp) through the staged N60 guest resolver seam, the real N14 `znet` module and the N57/N58 socket and poll bindings over the N57 service model: TCP echo with forced short writes and kept tails, several peers, EOF and reset, a stalled peer closed at its idle deadline while another keeps echoing, setup failure cleanup with no leaked socket, bounded EAGAIN attempts, UDP unicast and multicast echo with join and leave counts, an explicit leave on stop, a bounded poll count per idle callback with no call without a notification, and mutants dropping the tail, spinning on EAGAIN, forgetting the leave and disabling the deadline. The apps use the standard `socket`, `select`, `time` and `znet` calls; no image carries the test port. See [`test/native/examples`](test/native/examples). |
| `nix build .#checks.x86_64-linux.netnative-live-example-tests` | The N73 live WebSocket example app in [`examples/live`](examples/live) over the real N68 HTTP server and N72 WebSocket bindings, the N65 to N71 Rust rules and the shared N72 scripted TCP transport: the self-contained page with no external http(s), script, link or import reference, text and binary echoes, an ordered slow-drain burst with kept EAGAIN pending tails, a deterministic bound on send attempts during EAGAIN, reconnect after close, four concurrent peers plus a bounded 503 refusal of a fifth without eviction, slow-reader isolation with periodic ticks through the stall deadline, Origin and route refusals, clean stop teardown, and eight example mutants (dropped unsent tail, EAGAIN spin, fifth-peer eviction, skipped Origin check, skipped tick broadcast, text/binary kind swap, stale peer not removed on reconnect, teardown leaving the server and peers open). See [`test/native/live`](test/native/live). |
| `nix build .#checks.x86_64-linux.netnative-walkup-tests` | The N79 walk-up example app [`examples/walkup`](examples/walkup) on a plain unix port (`test/native/walkup`, variant zeniba-walkup): claim with takeover, open or protected hotspot, port 80 listener, portal enable and disable, link loss, listener close, direct stop() with clean release and saved network restore, release retry and reboot-needed path, refused claim, watch and timer refusal and busy port with unwind, refused and failed portal requests, and sixteen mutants. The Processes call site is not wired: the N80 gap in the README. The radio, HTTP and portal bindings are not run here; see [`examples/walkup/README.md`](examples/walkup/README.md). |
| `nix build .#checks.x86_64-linux.netnative-walkup-preview` | The walk-up status screens rendered from `examples/walkup` by [`walkup-preview/render.py`](walkup-preview/render.py): every state fits the 160 by 120 panel, and the committed SVGs in `walkup-preview/previews` match the render byte for byte. |
| `nix build .#checks.x86_64-linux.netnative-lifecycle-tests` | The N80 native owner lifecycle [`test/native/lifecycle`](test/native/lifecycle) on the `zeniba-netlifecycle` unix port: the radio binding with the real claim, mode and scan rules, the walk-up stop through `znr_owner_stopped`, Home holding the claim beside a worker, stale generations and callbacks after a reset, a forced takeover switch, failed cleanup, USB handoff and wake with scripted clients, and eleven mutants that must each fail their case. The Processes stop does not reach the radio: the gap and its chain are in that directory's README. |
| `nix build .#checks.x86_64-linux.netnative-lifecycle-replays` | The N01 legacy replay and the N02 system replays (`test/native/run.py` with `legacy`, `clock_sync`, `handover_queue`, `owner_stop`, `home`, `sleep`, `reconnect`, `save_during_download`, `trial_failed` and `usb`), with their ten replay mutants, run on their own for the N80 row. |
| `nix build .#checks.x86_64-linux.netnative-mdns-publish-tests` | The mDNS publication module `firmware/net/mdns_publish.c` (N74) over the pinned lwIP responder with [`patches/lwip-mdns-pending.patch`](patches/lwip-mdns-pending.patch) applied to a copy: host name and one DNS-SD service per table, collision renames, bounded TXT with the 63-byte item limit, release, withdrawal, interface epochs and pending-question timer cleanup, with ASan and UBSan, a model differential, an Arm compile and mutants. No image applies the patch. See [`test/native/mdns_publish`](test/native/mdns_publish). |
| `nix build .#checks.x86_64-linux.netnative-mdns-browse-tests` | The mDNS browse module `firmware/net/mdns_browse.c` (N75) over the pinned lwIP core with IGMP, the real mDNS responder and [`patches/lwip-mdns-search.patch`](patches/lwip-mdns-search.patch) plus the N74 pending-question patch applied to a copy: bounded PTR/SRV/TXT/A collection and resolution for one service type per owner, duplicate updates in place, sequence numbers, TTL expiry and TTL 0 goodbye, a full instance table with overflow count, malformed/oversized records (compression loops, out-of-range pointers, label and name limits, truncated headers, over-large header counts and rd_length past the packet end), case-insensitive DNS-SD names, cancel with pending timers, interface epoch and netif address invalidation, owner stop/reset and the concurrent browse limit, with ASan and UBSan, plain builds, 50 mutants, an Arm compile and source greps for a second stack. No image applies the patches. See [`test/native/mdns_browse`](test/native/mdns_browse). |
| `nix build .#checks.x86_64-linux.netnative-http-client-tests` | The N64 `znet.request` HTTP/HTTPS client binding `firmware/runtime/znet_http_client.c` with the N62 request serializer and N63 response parser through `firmware/src/net/ffi/http.rs`: a real plain HTTP and verified-TLS lwIP/Mbed TLS fixture, partial upload writer and download, chunked and close-delimited bodies, cancel, timeout, header validation and mutation during upload, malformed and truncated bodies, parser slot release across owner stop/reset/shutdown, object lifetime cases, all methods, one request per call and fail-closed TLS/clock/anchor cases, on a unix port with ASan and UBSan, plus mutants. See [`test/native/http_client`](test/native/http_client). |
| `nix build .#checks.x86_64-linux.netnative-discovery-tests` | The N76 discovery binding `firmware/runtime/znet_discovery.c` with the real N74 `mdns_publish.c` and N75 `mdns_browse.c` over the pinned lwIP core with IGMP, the mDNS responder and search and both staged mDNS patches applied to a staged copy with `--fuzz=0`: `Server.advertise(name, service_type, txt=None)` and `Server.withdraw()`, `znet.browse(service_type)` and Browse objects, the announced PTR/SRV/TXT/A on the wire from the design example, collision renames and exhaustion, refused advertise on a closed server or without a live listener, withdrawal on server close, owner stop, VM reset, interface epoch, address and listener loss, capacity refusals that keep existing state, re-registration after stop or withdraw, browse results, updates, expiry and goodbye, invalidation and close, a foreign owner cannot advertise, withdraw or close, worker/core 0 deferral with no lwIP call off core 0 and no step off core 0, ending events never dropped on a full queue, a failed batch requeued in full, the design example watch callback with zero-room re-signal, lock coverage, mutants and source greps for automatic publication data. `-DZNET_WITH_DISCOVERY` stays off in both images. See [`test/native/discovery`](test/native/discovery). |

The image audit (`audit.py`) compares this image with the V1 candidate it
derives from, without rewriting either image:

* **Identity**: picotool names the netnative version string in the UF2 and
  no V1 string; the netnative ELF carries the netnative board name and not
  the candidate's, and the candidate keeps its own.
* **Layout**: `layout.py` accepts both images' ELF and UF2 pairs against
  the V1 flash layout, `zeniba_layout.h` still holds the exact 2 MiB
  firmware partition and the V1 volume offsets, and the audit reports the
  table.
* **V1 digest stability**: the candidate UF2 still digests to the value
  the current-build table of `docs/v1-qualification.md` records, so the
  frozen sources keep building the qualified image. A mismatch fails the
  audit. The netnative digest differs from the candidate's. Both digests
  and sizes are recorded. A change to the frozen sources changes the
  candidate digest and is a V1 change to review here, not a netnative one.
* **Size**: the netnative image is bounded by the V1 flash layout and the
  native-only 320 KiB reserve, not by the rename size; both ELF and UF2
  sizes are reported.
* **Final module audit (N46)**: the built ELF's `mp_frozen_names` table
  has none of the nine replaced V1 Python modules, while the candidate
  still freezes each of them; the ELF defines the native module symbols
  and names `zeniba_netsvc`, `zeniba_wifi`, `zeniba_wifiscan` and the
  `zeniba_net` facade (`znlg_facade` and the handover); the full sorted
  input set of each image is derived from the Nix string context of all
  its `drvAttrs` (every phase, `postUnpack`, `patches`, flags, env vars,
  build inputs, ...) plus the build-root derivation and recorded in the
  report and `budget.txt`. The SDK and dependency pins (MicroPython,
  pico-sdk, lwIP, Mbed TLS, cyw43-driver) must be present in both images
  by exact reference drvPath/outPath; every input present only in
  netnative must be on an explicit allow-list with a one-line reason. An
  allow-listed source file (the N45/N23 `.patch` files) is pinned by the
  plain SHA-256 of its regular-file bytes, names the repo file it comes
  from, and the audit hashes the actual store path. An allow-listed input
  derivation is matched by store name and must equal the repo-built
  reference drvPath recorded in the input manifest (the native runtime
  source and the Rust net runtime archive). Any other new input fails (a
  second lwIP or mbedTLS source, a fetcher, or a patch file). V1-only
  inputs are reported and fail if they are a pinned dependency, and an
  empty `drvAttrs` manifest is a failure. Each pin revision, input
  derivation and source store path is reported, with the identifiers each
  ELF embeds (MicroPython banner and upstream version, Pico SDK binary
  info, Mbed TLS version, cyw43 firmware ID) as additional evidence.
  Every attribute of `drvAttrs` (strings, lists, numbers, booleans and
  nested sets) is serialized and diffed per attribute; the report counts
  allowed added and removed lines per attribute and emits every
  added/removed line. Every changed line must match an exact
  `(attribute, line)` entry in the reviewed allow-list
  `experiment/netnative/audit_allow.json` with a one-line reason and a
  count (a string item allows one occurrence, `{line, count}` allows that
  many); the lookup is a multiset, so a duplicated allowed line fails.
  There is no regex or substring matching. Store-path hashes are
  normalized narrowly before diffing and lookup (only
  `/nix/store/<32-char hash>-` becomes `/nix/store/HASH-`, path names are
  unchanged), and the report says so. The 384 KiB V1 floor and the 320 KiB
  native reserve pass exactly at their boundaries and fail one byte below;
  and the report states the net flash cost or savings, GC heap delta,
  frozen module delta and margin above the native floor.

### Budget report (N06)

`audit.py` also writes `budget.txt`: each figure for the netnative image,
the candidate and the difference. `test/audit/test_audit.py` runs first in
the same check. It builds small ELF files and header trees and shows that
each budget check passes at its limit and fails one step past it.

| Figure | Source |
| --- | --- |
| lwIP defines (`MEM_SIZE`, `TCP_MSS`, `TCP_WND`, `MEMP_NUM_*` and others) | `lwipopts.h` and `lwipopts_common.h` in the image source tree, through a small preprocessor that follows only those two headers |
| lwIP pools: element bytes, count, array bytes | the `memp_<pool>` descriptors and `memp_memory_<pool>_base` arrays in the ELF |
| lwIP heap | the size of `ram_heap` in the ELF |
| TLS record content (`MBEDTLS_SSL_IN_CONTENT_LEN`, `OUT`) | `mbedtls_config_port.h` and `mbedtls_config_common.h` |
| static SRAM | `.ram_vector_table`, `.uninitialized_data`, `.data` and `.bss` |
| GC heap and stack boundaries | `__GcHeapStart`, `__GcHeapEnd`, `__StackBottom`, `__StackTop`, `__psram_end__` and their neighbours |
| firmware partition use and free bytes | `layout.py` |
| frozen modules | `mp_frozen_names` in the ELF |

The check fails when:

* static SRAM or the C heap runs into the SRAM GC heap, the GC heap is
  empty or runs into the stack, or the stacks end past SRAM;
* an lwIP pool is not its `memp_memory` array in `.bss`, an array is too
  small for its count, or `ram_heap` is not in `.bss`;
* `MEM_SIZE`, `MEMP_NUM_TCP_SEG` or `MEMP_NUM_UDP_PCB` in the headers
  disagrees with the ELF;
* two TLS clients' record content does not fit the SRAM GC heap;
* the V1 candidate keeps less than 384 KiB free, or the netnative image
  keeps less than its 320 KiB reserve (327,680 bytes);
* `zeniba_layout.h` moves the 2 MiB firmware partition or any volume
  offset from the V1 table;
* the netnative frozen modules differ from the candidate's other than by
  `FROZEN_ADDED` and `FROZEN_REMOVED`; a replaced V1 Python module is
  still frozen in the ELF, or the candidate no longer freezes one of them;
* a native built-in (`zeniba_netsvc`, `zeniba_wifi`, `zeniba_wifiscan`)
  or the `zeniba_net` facade is missing from the ELF symbols or names;
* an SDK or dependency pin (MicroPython, pico-sdk, lwIP, Mbed TLS,
  cyw43-driver) differs between the native image and V1;
* a netnative-only input is not on the explicit input allow-list with
  its reason, an allow-listed source's regular-file SHA-256 differs from
  its pinned value, an allow-listed derivation's drvPath differs from its
  repo-built reference, or a pinned dependency is missing from either
  image's input set;
* an `drvAttrs` manifest is empty;
* an added or removed line in any differing `drvAttrs` attribute (string,
  list element, number, boolean or nested set) is not on the exact
  attribute-line allow-list with its reason, or appears more times than
  its allow-listed count (an allowed line is a multiset entry);
* the V1 candidate UF2 digest differs from the rollback digest in
  `docs/v1-qualification.md`. A row that freezes or drops a module updates
  `FROZEN_ADDED` and `FROZEN_REMOVED`.

The board enables PSRAM with `MICROPY_GC_SPLIT_HEAP` 0, so on a badge with
PSRAM the GC heap starts at `__psram_end__` and the SRAM range is the
fallback. The PSRAM size is read at boot and is not in the ELF. The TLS
figure is record content only, before handshake, certificate and
allocator overhead. The headers test two macros that come from the MicroPython
configuration: `MICROPY_PY_NETWORK_PPP_LWIP` and `MICROPY_PY_SSL_DTLS`.
Preprocessing the full configuration needs the generated build headers,
which the image does not install, so `TARGET_MACROS` in `audit.py` pins
both to 1. For each one the audit checks the source lines that set it
(`mpconfigport.h`, `mpconfig.h`, the board's `mpconfigboard.cmake`) and
that the ELF agrees: `memp_PPP_PCB` for PPP, `mbedtls_ssl_cookie_*` and
`mbedtls_ssl_dtls_replay_*` for DTLS. A live `#if` or a live, not yet
taken `#elif` that still names an undefined macro fails the audit; it
never picks a branch. Conditions inside an inactive group or after a
taken branch are not evaluated, as in C.

The ABI check (`tufty2350-netnative-abi` in `default.nix`) verifies the image
carries the Rust runtime library for its recorded target, byte for byte
and with every export defined, and that the ELF header and attributes
match the candidate's: Arm, EABI v5 and the soft-float ABI like the
vendor port.

The crate check (`netnative-crate`) needs no firmware image, so an edit to
the network sources does not rebuild one for it. It uses the pinned Rust
toolchain offline to run host tests with `net_native` and build a release
archive with `vm,net_native` for `thumbv8m.main-none-eabi`. Both builds must include `src/net/abi.rs` in
Cargo's dependency files. The archive stays in the build directory.
The V1 runtime and `supervisor-tests` cover builds with the feature off.
See `result/report.txt` after running either check.

CI runs the image audit and the ABI check in the `native` job, where the
images are built anyway, and the crate and host test checks in
`host-network` and `host-transport`; see
[`ci/groups.nix`](../../ci/groups.nix).
The audit stores only short text and digests, never the image.

## ABI layout probes

The crate check also runs `test/abi/check.sh`. The script compiles
`test/abi/layout.c` as C11 and C++11, and `test/abi/layout.rs` as Rust, for
the host and for soft-float Arm. Each probe emits the record sizes,
alignment, field offsets and constant values its compiler computed. The
check fails unless all six outputs are byte-identical. To run the script
alone:

```sh
nix develop -c bash experiment/netnative/test/abi/check.sh
```

The probes cover only what they list. A new record or constant in
`net_abi.h` and `abi.rs` must be added to both probes.

## Host tests

The `netnative-host-tests` check runs `test/native/run.py`. It needs no
firmware image. The runner has two tables: native fixtures and replays.

### Native fixtures

They run on the `netnative` entry of
[`experiment/unix-ports.nix`](../unix-ports.nix). No other check uses that
port, so a change to its variant leaves the V1 checks alone. It has no
socket, TLS or thread module. It links the `_netfake` C module from
`test/native/usermod/netfake` and is built with AddressSanitizer and
UndefinedBehaviorSanitizer, so a memory error or undefined behaviour in
native code ends the run with status 1.

Each fixture runs in its own directory, which holds only the fixture and
`harness.py`. It passes if it exits with status 0 and its last line is
`<name>: ok`. To add one, put its file beside `smoke.py`, call `check()` for
each assertion and `finish()` last, and add its name to `FIXTURES` and at
least one row to `MUTANTS` in `run.py`. Then update the expected names and
mutant count in `hostTests` in `default.nix`.

Two fixtures run so far:

- `smoke.py` checks the port and its isolation.
- `fake.py` checks the fake clock and port in `netfake.c` (N05b). The clock
  is a u32 millisecond counter that moves only when a test advances or sets
  it, and wraps at 2^32. The port is two 64-byte rings: the device writes
  and reads, the test plays the peer. A full ring accepts a partial write,
  and `fail_next(err)` makes the next device operation raise `OSError(err)`.
  `netfake.c` has no MicroPython dependency, so later C rows can link it.

Five mutants plant a defect into the C fake itself through
`_netfake.defect(n)`: a saturating clock, a lost byte and an overcounted
write fail fixture checks; a write past the ring buffer and an undefined
shift are stopped by the sanitizers.

### Replays of V1 traces (N05c)

The N01 suite in `test/legacy` and the N02 traces in `test/system` freeze
V1 behaviour that the native stack must keep. `REPLAYS` in `run.py`
registers ten of them. Each replay runs in a fresh, writable copy of a
repository subset: the fixtures and the V1 sources, fakes and harnesses
they load, at their repository paths. `hostSrc` in `default.nix` lists
that subset. The environment holds only `PATH`, `TMPDIR`, `HOME` and
`PYTHONDONTWRITEBYTECODE`. Each replay uses the interpreter V1 used for it:

| Kind | Interpreter | Replays |
| --- | --- | --- |
| `python` | CPython in isolated mode (`-I`), with `openssl` on `PATH` for the P06 fixture's certificates | `legacy` (good, chunked, refused and cancelled HTTPS transfers over loopback), `clock_sync`, `handover_queue`, `owner_stop`, `home`, `sleep` |
| `log` | the same, reading the S06 `wifi_network.log` that the `netconfig-tests` check keeps | `reconnect`, `save_during_download` |
| `fat` | the pinned `netcfg` unix port, staged on the S06 FAT harness by `system/fat_fixture.py` | `trial_failed`, `usb` |

A replay passes if it exits with status 0 and its last line matches its
row: `PASS: <n> checks, 4 scenarios` for `legacy`, and the JSON trace with
its case name for the others.

Ten replay mutants prove that a broken V1 contract is caught. Each edits
one file in the copy and must exit with status 1 and print the line its row
names:

| Mutant | Edit | Line the replay must print |
| --- | --- | --- |
| facade ring halved | `zeniba_netapi.BUFFER` 1024 to 512 | `"check": "facade-ring-1024"` |
| time reply rtt lost | the service sets `rtt_ms` to 0 | `'rtt_ms': 0` |
| hand-over retried | the facade retries a refused EV_NET post, closing the known gap | `space opens but the same generation is never retried` |
| owner stop cancels | a stopped owner's transfer ends `ERR_CANCELLED` | `the stop ends it with ERR_STOPPED` |
| Home does not hold | `Shell.home` no longer holds the foreground | the failing `held` assertion |
| quiesce reports failure | `Shell.quiesce` reports failure with the network off | `quiesce succeeded` |
| log without success | the S06 log loses `wifi_network: ok` | `fixture success: expected one line, found 0` |
| log with a FAIL line | the S06 log gains a `FAIL` line | `the log contains a FAIL line` |
| failed trial keeps credentials | a failed trial join leaves the key configured | `FAIL credentials gone` |
| released volume refuses with EIO | the released public volume refuses with errno 5 | `FAIL released: save, select and forget are refused with ENODEV` |

The log replays read a log, not a live run. The `netconfig-tests` check
produces that log from the real service over loopback sockets, and fails
itself if the run fails.

### Running the suite alone

```sh
ports='let f = builtins.getFlake (toString ./.);
           pkgs = f.inputs.nixpkgs.legacyPackages.x86_64-linux;
       in import ./experiment/unix-ports.nix {
         inherit pkgs;
         reference = import ./reference/tufty2350 { inherit pkgs; };
       }'
upy=$(nix build --no-link --print-out-paths --impure --expr "($ports).netnative")
cfg=$(nix build --no-link --print-out-paths --impure --expr "($ports).netcfg")
log=$(nix build --no-link --print-out-paths .#checks.x86_64-linux.netconfig-tests)
nix develop -c python3 experiment/netnative/test/native/run.py \
  --upy "$upy/bin/micropython" --netcfg-upy "$cfg/bin/micropython" \
  --netconfig-log "$log/logs/wifi_network.log"
```

`--only` selects fixtures and replays by name; then only the options they
use are required. Without `--repo` each replay copies the whole checkout
(about 7 MB, without `.git` and `result` links); the check passes the subset.

## Hardware gates

None yet. This row is host-only: no badge is needed and none was flashed.
The first netnative behavior that needs a badge arrives with a later row
and its own explicit request.

## Profile storage adapter (N18)

`firmware/net/profile_vfs.c` reads and writes `/system/wifi.json` and
`/system/wifi.new` through the mounted MicroPython VFS. Its internal header,
`profile_vfs.h`, is the contract for N19. Callers name one of the two files,
never a path. The volume owner attaches the FAT object after mounting it at
`/system` and detaches it before unmounting; each attach and detach advances
a mount generation. A transaction records the generation when it begins,
and every call fails with `ZPV_ESTALE` once it changed and with
`ZPV_ENODEV` when `/system` holds another object. Each read or write closes
its file exactly once and drops it, even when the close fails.
The adapter names the files from the volume's root (`/wifi.json`), so an
`os.chdir()` into a subdirectory of `/system` cannot redirect it. The owner
must detach before a soft reset, because the attached object is a GC root
(N45). `profile_vfs.h` lists where results differ from V1 `_write`: `None`
from `write()` is `EIO`, and when a write or flush fails and the close fails
too, the first error is the result.

The fixture runs on its own unix ports, `netprofile` and
`netprofileControl` in `experiment/unix-ports.nix`, through a test binding
`_zpvtest` with a RAM block device in C. It covers ownership, the volume's current directory, unmount and
stale generations, short reads and writes on a scripted VFS, failed flush
and close, and the deferred finaliser: a writer whose close failed, dropped
by the adapter, does no I/O when the collector finalises it after a
release, a host edit and a remount. The control run repeats that case
without the patch and must see the late write.

## Trust anchor reader (N34)

`firmware/net/trust.c` loads the TLS trust anchor `/system/ca.der` into
caller storage and gates TLS on the clock. Its internal header, `trust.h`,
is the contract for N35 and N36. It reads through the volume the profile
adapter (N18) has attached, inside a profile transaction, so the mount
generation, the root check and the single transaction slot are shared. As
in V1 `Shell.read_trust`, a file whose stat size is above 4,096 bytes is
ignored without being opened. The reader then reads one byte more than the
limit and fails with `ZT_CHANGED` when the count differs from the stat size;
V1 would keep what it read. A loaded anchor records the mount generation
and is stale after a detach. On any failure the storage is zeroed. Results
carry an OSError number at most, never a path or content.

The form follows the pinned `load_verify_locations`: data with
`-----BEGIN ` before its first NUL byte is PEM and is passed with its NUL;
anything else is DER and must have the outer shape of a certificate. Bytes
after the certificate are kept, because the pinned Mbed TLS ignores them.
The shape check is not certificate validation: it reads four tags and
their lengths, and PEM is not checked at all. Real parsing and chain, name
and date checks belong to Mbed TLS in N35 and N36, which must fail closed
with `ERR_TLS` on any reader failure or parse error and never connect
without a verified anchor.
The clock gate is V1's: a year before 2025 means the clock is unset.
`trust.h` maps each result to the V1 transfer error N36 must report.

The fixture runs on the `nettrust` unix port with a test binding,
`_zttest`. It covers the clock gate, the shape and form rules, missing,
empty, truncated, oversized and 4,096 byte files, PEM, the volume's current
directory, ownership, detach and reattach, a profile transaction in
progress, and short reads, a changed size, failed stat, open, read and close
and a remount during the read on a scripted VFS.

## Native service wiring (N45)

`nix build .#tufty2350-netnative` now builds the experimental image with
the native network service. The V1 default image and its derivation are
unchanged. `renamed` (the rename-only image) is kept for the port lock
check and for isolation.

**What the image contains.** The runtime library is built with
`--cfg zeniba_net_service`, which enables the production C ABI layer
`firmware/src/net/ffi` (`znx_wifi_*`, `znx_scan_*`, `znx_time_*`,
`znx_station_*`, `znx_xfer_*`). The C service
`firmware/runtime/zeniba_net_service.c` binds it to the leaves (station,
resolver, UDP, TCP, N36 verified TLS), to the legacy facade (N41), to the
handover (N44) and to the Settings and time module (N43), and registers
the module `zeniba_netsvc`: `start(z)`, `attach_volume(fs)`,
`detach_volume()` and `LINK_NAMES`. The runtime patches
`patches/n45-*.patch` start the service after `vm_ready`, stop it in
`soft_reset_begin` and tell the facade when an owner stops.

**Replaced Python.** `zeniba_net`, `zeniba_net_device`, `zeniba_netapi`,
`zeniba_wifi`, `zeniba_wifiscan` and the lab drivers `zeniba_p08`,
`zeniba_s02`, `zeniba_net_cases` and `zeniba_net_experiment` are not
frozen in this image. Nor are the bench modules `zeniba_experiment`,
`zeniba_p05`, `zeniba_p08_apps` and `zeniba_p08_trace` (83 to 70 frozen
modules). A bench procedure that needs one of them uses V1 or the image of
its own task (P04, P05, P08), or a copy of the file on the volume. The names `zeniba_net`,
`zeniba_wifi` and `zeniba_wifiscan` are native modules. The shell keeps its
order and its offline recovery: a service that fails to start leaves the
badge offline, as before. The shell and volume owner differ from V1 only by
`patches/n45-shell-native-service.patch`, `n45-volumes-attach.patch` and the
K09 patches below.

**Shell waits (K09).** `patches/k09-shell-tick.patch` applies on the N45
shell, without fuzz. The launch, stop and registration waits poll the network
with the same tick as the main loop, so it stays serviced during a 3 s wait.
If the service's `shutdown()` raises, the shell keeps the service:
`quiesce()` returns False, disk mode and the app-volume format are refused,
and a later stop retries it. `patches/k09-power-message.patch` changes Sleep's
refusal to "Shutdown incomplete". The netnative, full and CTF images take both
patches. The V1 images keep their shell. `netnative-shell-workflow` runs the
cases in `test/shell/k09_tick.py`.

**Formats in recovery.** `patches/format-stops-apps.patch` applies after
`launch-pending-shell.patch`. The format of the settings volume stops both
slots first, and is refused if one does not stop. Both formats then close the
[files that the stopped apps left open](../../docs/file-access.md#files-that-a-stopped-app-left-open),
and make the old volume read-only. `patches/readonly-erase.patch` changes
MicroPython so that a read-only volume refuses an erase too. The netnative,
full and CTF images have both patches. V1 never had them. `netnative-shell-workflow` runs
`test/shell/format_apps.py` and its seven mutants.

**Settings serialization.** Every call into the Settings rules takes a
recursive cross-core lock (`zwn_port_lock`). The order is the lock, then
the transfer table, then CYW43. The test case `serialization` and the
mutant `unlocked` cover it.

**Stale queries and scanners.** `zwn_attach` and `zwn_reset` advance a
service epoch. A time query or scanner remembers its epoch and never calls a
service of another epoch, so a repeated ID from a new service cannot be read
or cancelled through an old wrapper. Test cases `stale_ids`, `stale_scanner`
and `stale_scanner_cancel`, and mutants `stale`, `stale_poll` and
`stale_cancel`.

**Service restart.** `stop_service()` publishes the offline snapshot before
it ends the service. `start_service()` continues the last published
interface epoch and sequence through `znb_last()` and `znx_station_resume()`
instead of seeding 1, 1, so watchers of the old service never see them
repeat. On a VM reset `znb_reset()` runs after `zns_vm_end()`. Test
`netnative-service-restart-tests` stops and restarts the production service
in one VM with stubbed leaves; its mutant seeded at 1, 1 must fail.

**Clock and TLS.** Nothing writes the RTC. The TLS client is the N36
verified client with the earliest clock check; the trust anchor is read on
the first TLS start.

**Cost.** Firmware use 1,758,908 B (+77,532 B over the candidate), free
338,244 B, SRAM GC heap 221,284 B (candidate 279,252 B). The audit uses a
reserve of 320 KiB (327,680 B) for this image only, as the flash row of
`docs/network-design.md` allows when the 384 KiB floor fails, and this
image fails it at 338,244 B free. Exact headroom is 10,564 B. 320 KiB is
not the tightest round figure
(330 KiB would leave 324 B); it is a 64 KiB step under the V1 floor that
leaves room for one small row. The same audit proves that the partition
table and every volume offset equal the V1 ones, that both images fit the V1
layout and that the V1 candidate UF2 digest is unchanged. The audit tests
cover both floors at their boundary: the V1 floor passes at 393,216 B and
fails one byte below, the netnative reserve passes at 327,680 B and fails one
byte below, and an image that does not ask for the reserve is still held to
the V1 floor.

**Final module audit (N46).** The same `tufty2350-netnative` check now
audits the built ELF and UF2 directly. It reads `mp_frozen_names` from the
ELF and requires the nine replaced Python modules to be absent and the
candidate to keep them, while the native module symbols and names
`zeniba_netsvc`, `zeniba_wifi`, `zeniba_wifiscan` and the `zeniba_net`
facade (with `znlg_facade` and the handover) are present. It takes the Nix
string context of all `drvAttrs` and of the build-root derivation for each
image and records the full sorted set of input `.drv` and source paths;
both images must contain the five reference pins by exact
drvPath/outPath, every netnative-only input must be on the explicit input
allow-list with a reason, and every other new input fails. The
allow-listed source files (`lwip-dns-flush.patch`,
`n45-shell-native-service.patch`, `n45-volumes-attach.patch`,
`k09-shell-tick.patch`, `k09-power-message.patch`) are pinned
by the plain SHA-256 of their regular-file bytes, name the repo file
under `experiment/netnative/patches/`, and the audit hashes the actual
store path found in the input set. The allow-listed input derivations
(the native runtime source directory and the Rust net runtime archive) are matched by
store name and must equal the repo-built reference drvPath recorded in
the input manifest; each is described in the allow-list reason. V1-only
inputs are reported and fail only if one is a pinned dependency. An
empty `drvAttrs` manifest fails rather than skipping the diff. The pins
also carry each revision, input derivation and source store path, with
the ELF identifiers (MicroPython banner/upstream version, Pico SDK
binary info, Mbed TLS version, cyw43 firmware ID) as additional evidence.
Every attribute of `drvAttrs` (strings, lists, numbers, booleans and
nested sets) is serialized and diffed per attribute between V1 and
netnative. The report prints the count of allowed added/removed lines per
attribute and emits every added and removed line; every changed line must
match an exact `(attribute, line)` entry in
`experiment/netnative/audit_allow.json` with a one-line reason and a
count, and the lookup is a multiset, so a duplicated allowed line fails
when its occurrences exceed the count. There is no regex or substring
matching and no alias or dependency-path heuristic: list-valued
hooks/flags, `$mp/...` edits, removed inherited blocks and any other
changed line fail unless the exact line is reviewed. Store-path hashes
are normalized narrowly before both diffing and allow-list lookup: only
`/nix/store/<32-char hash>-` becomes `/nix/store/HASH-`, with path names
unchanged; the report states this.
The check also mutates one real ELF's Mbed TLS version string, re-extracts
its manifest with the same command and requires the manifest to differ and
the pin audit to fail; creates a netnative image copy with a different
lwIP input injected through an env attribute (not `src`) and requires only
the input allow-list rule to fail; creates a copy with a new patch file
added through `patches = [ ... ]` and requires only the input allow-list
rule to fail; creates a copy with a `sed -i` line in `postPatch`
touching `micropython/lib/lwip` and requires only the added-line
allow-list rule to fail; adds a line through the list-valued `cmakeFlags`
attribute and requires only the added-line rule to fail; adds a `$mp/...`
edit line and requires only the added-line rule to fail; removes the
inherited `modlwip-nonblocking-send.patch` block from the real netnative
attrs and requires only the removed-line rule to fail; replaces the real
`lwip-dns-flush.patch` source in the input manifest with a same-named file
of different content and requires only the source content-hash rule to
fail; and duplicates an allowed postUnpack line in the real netnative
attrs and requires only the added-line multiset rule to fail. It keeps the V1
384 KiB floor and the native 320 KiB reserve, tests each at exactly the
boundary and one byte below, and reports the net flash cost (1,758,908 B
used, +77,532 B over V1), GC heap delta (-57,968 B), frozen module delta
(-9) and margin above the native floor (10,564 B). The V1 candidate UF2
digest must still equal
`1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695`; a
mismatch fails. Negative tests in `test/audit/test_audit.py` cover a fake
frozen table that still contains `zeniba_netapi`, a missing native symbol
or name, a moved volume offset, a 2 MiB firmware partition mutation, both
floors one byte below the boundary, a changed or missing pin, a changed
ELF version string, extra or missing input paths, a same-named source
with different content, a same-named derivation not at the reference
drvPath, added and removed lines in string and list attributes, `$mp/...` alias edits, exact versus regex
allow-list matching, store-path hash normalization, a changed allow-listed
line, a duplicated allow-listed line over its count, an empty drvAttrs
manifest, grouped removed-line failures and a V1 digest mismatch. The parity
comparison is the separate N46 branch and check.

**Not in this image.** The N52 radio claim binding and
`ZNET_WITH_RADIO`, the access point, listeners, multicast (N57) and the
N56 target limits.

**Checks.** `tufty2350-netnative-service-link` proves the image defines
every service symbol, leaves no network symbol undefined, carries none of
the gated symbols and no V1 `_zeniba_net`. `netnative-shell-workflow` runs
the candidate and console fixtures and their mutants on the patched shell
and volume owner with an adapter behind `zeniba_netsvc`. It proves the
shell side only. `netnative-service-restart-tests` runs the production
service, modznet and Rust station code on the host with stubbed leaves,
covering the restart epoch and sequence. `netnative-service-host-tests`
runs the production service on the host over the real station rules,
resolver, lwIP and Mbed TLS with only board I/O substituted, covering the
saved network, association, DHCP, DNS for `tls.test`, the published up link
and shutdown. Radio, TLS transfers and clock behaviour on the badge need
hardware evidence.

**Evidence by kind (N45).** Adapter-only host evidence:
`netnative-shell-workflow` passes both fixtures (`candidate`, `console`) with
28 and 29 mutants, and records that `zeniba_netsvc.start`, `attach_volume`
and `detach_volume` were called. The service behind it there is the V1
Python service; no native service code runs in that check. Real service
evidence: `tufty2350-netnative` builds the Arm image from
`zeniba_net_service.c` and the `znx_*` Rust layer, and
`tufty2350-netnative-service-link` reads its ELF: every service, facade,
handover and `znx_*` symbol is defined and no network symbol is undefined,
while the N52, N59, N57 and N58 bindings stay out. The unix test ports cover
the Settings and time surface (`netnative-wifi-native-tests`, 192 checks)
over the production `ffi/wifi.rs`, and `netnative-service-restart-tests`
covers the service restart transition with its mutant.
`netnative-service-host-tests` runs the production service on the pinned
unix port against DHCP and DNS test peers and a RAM FAT volume, proving the
service's station, resolver, lwIP and Mbed TLS path up to the published up
link and clean shutdown. `netnative-service-workflow` also calls every
state-changing `zeniba_netsvc` and `zeniba_wifi` entry from a foreground app and
a worker, which must be refused, and checks that the service reads the trust
anchor under the files lock
([who may call the service](../../docs/network-native-reference.md#who-may-call-the-service)).
Nothing yet runs the native service against a radio; that is hardware
evidence.


## N46 parity and expected differences

`nix build .#checks.x86_64-linux.netnative-parity` reuses the N45
`service_workflow` port build, usermod and staged shell fixture: one unix
port build serves every native scenario, each in its own process. It never
uses a V1 Python network module on the native side. Every V1 trace is
regenerated inside the check by `test/parity/v1_run.py`; no V1 value is
written by hand and no V1 fixture is committed:

* N01 legacy: `experiment/netnative/test/legacy/run.py --json` (real V1
  service, facade, Minutely worker and P06 fixture).
* N02 system traces: `experiment/netnative/test/system/*.py` (real V1
  modules, the scripted V1 network-service and shell harnesses, and the S06
  FAT harness on the netcfg unix port for the trial and USB traces). The
  CPython N02 scripts run unchanged through `test/parity/v1_observe.py`,
  which calls their own `main()` (assertions included) and appends the
  observations of the live V1 `Service` instances they created.
* Reconnect and save during download read the log of the real S06
  `wifi_network.py` fixture, run by the existing
  `experiment/netconfig/test/run.py` harness on the V1 netcfg unix port.
* Time beside a transfer and two transfers: `test/parity/v1_time_two.py`
  drives the real V1 `zeniba_net.Service` through the existing V1
  network-service test harnesses (`test_network_time.QueryTests` and
  `test_service`).
* TLS fail-closed: `test/parity/v1_tls_mpy.py` runs the real V1 network
  service, `zeniba_net_device.Port` and mbedTLS on the V1 netcfg unix port
  against the P06 good, wrong-host and untrusted servers.
* Settings mutants: `test/parity/v1_settings_mpy.py` runs the real V1
  `zeniba_wifi` on the netcfg unix port through the S06 FAT harness.
* Wake: `test/parity/v1_wake_mpy.py` runs the real V1 `zeniba_shell`,
  `zeniba_wifi`, `zeniba_net` and `zeniba_netapi` on the V1 shell unix port
  through the existing launcher shellkit fake board.

The native trace reads only what the native run observed: worker event
listeners, `_nsvctest` counters, peer state and server SHA, persisted files,
shell logs and link snapshots. V1 harness-only fake-port internals (for
example `close_calls` and `sockets_open`) are not part of the normalized
schema; the schema records ordered events, results, errors, events delivered
after close, resource cleanup, request counts and persisted state.

### Error, post-close and cleanup observations

Every trace records the events observed after close/cancel and the resource
cleanup observed at the end of the scenario:

* `errors`: on V1, the N01 raw `open_error`/`event_error`/`pump_timeout`
  events (unknown N01 events fail instead of being dropped) and the N02/extra
  error list or worker failures; on native, exceptions/errors observed by the
  worker observers (including an event delivered to the closed cancel worker)
  or the TLS fail-closed code.
* `after_close`: on V1, the N01 `after_close` raw events (and the tracking
  hooks in the extra V1 scripts); on native, the events the workers actually
  received after closing or cancelling, including any stale `EV_READABLE` or
  `EV_END`.
* `cleanup`: on V1, the live `Service`/port observations from the raw trace
  or the tracked `Service` instances (`open_handles`, `open_sockets`,
  `active_transfers`, `dns_pending`; N01 also `double_end` and
  `event_errors`). The log-derived reconnect and save traces report the V1
  fixture's own cleanup assertion lines (`no_socket_open`, `no_double_end`,
  `every_handle_socket_dns_released`); the native side evaluates the same
  predicates from its observed counters and duplicate-end count. On native,
  `_nsvctest.cleanup()` observes open operation handles from
  `zo_count(0)+zo_count(1)`, open client TCP sockets (peer listener/accepted
  sockets and time-wait excluded), live transfers from
  `znx_xfer_live_count()`, and pending service DNS operations by probing both
  service slots' `zns_dns_poll()` state. Trial, USB and Settings report the
  observed harness failure count (and trial's observed transfer count), as
  those S06 fixtures have no V1 network Service to clean up.

### Normalized fields

These are the only normalized things, applied identically to both sides:
`normalize.py` is imported and called by both `test_parity.py` and
`v1_run.py` before traces are written. No error, after-close event, cleanup
counter, resolved address or cookie value is rewritten.

* Transfer ids (`tid`, and the first element of `result.ends` entries):
  remapped in first-seen order to 1..n within each scenario trace, because
  V1 N01 reuses one service across four replays and the native run starts a
  fresh service per scenario.
* The two concurrent reconnect `first_bytes` events: sorted by `peer`
  label, because either transfer may observe its first bytes first.
* The N02 `handover_queue` script emits an initial `attach` event for its own
  test step hook; it is fixture setup, not a handover action, so both
  normalized traces start at `queue_full`.

The SNTP cookie is random and is not written into either trace: both sides
validate the full 48-byte request, its first 40 bytes and a nonzero 8-byte
cookie in `well_formed`. The resolved peer IPv4 IS compared: V1 sends to
10.0.0.2 from the scripted DNS and the native single-stack wire sends to
10.0.0.100 from its DHCP/DNS fixture, which is the exact expected difference
below, not a normalization.

Scenarios: `legacy_good`, `legacy_chunked`, `legacy_refused`,
`legacy_cancelled`, `clock_sync`, `time_beside_transfer`, `owner_stop`,
`home`, `sleep`, `handover_queue`, `trial_failed`, `usb`, `wake`,
`reconnect`, `save_during_download` (a save during a transfer does not
reconnect; the transfer finishes on the old association), `two_transfer`,
`tls_unset_clock`, `tls_wrong_name`, `tls_untrusted` and
`settings_mutants`.

### Expected differences from V1

Every other difference fails the check. Each row is an exact
`(scenario, path, V1 value, native value)` tuple in `EXPECTED_DIFFS` of
`test/parity/compare.py`; a different value at a listed path fails too, and
a listed difference that disappears fails as stale. The Nix check greps the
exact `(V1=..., native=...)` note lines, not just the paths.

| Scenario / path | V1 trace | Native trace | Reason |
| --- | --- | --- | --- |
| `clock_sync` `/events/1/peer/0` | `"10.0.0.2"` | `"10.0.0.100"` | Fixture DNS topology: the V1 scripted `QueryTests` DNS answers its fixed 10.0.0.2, while the native single-stack wire resolves through its DHCP/DNS fixture to its leased 10.0.0.100. Port 123 and the full request bytes are compared; a wrong resolver answer is a failure. |
| `handover_queue` `/events/2/posts` | `1` | `2` | N44 intentional fix over the V1 known gap: the native handover installs the facade, keeps it in the `INSTALLED` stage when the worker's queue is full, and retries `EV_NET` on the next step; V1 marked the generation handed over and never retried, so the drained generation stayed without `EV_NET`. The drain step therefore observes the refused attempt plus the retry on the native side. |
| `handover_queue` `/result/posts_same_generation` | `1` | `2` | Same fix: V1 made one refused post attempt for generation 1; the native handover makes the refused attempt and then one accepted retry. |
| `handover_queue` `/counters/posts` | `2` | `3` | Same fix: total `EV_NET` attempts (one refused and one accepted for generation 1, one accepted for generation 2). |
| `handover_queue` `/counters/accepted` | `1` | `2` | Same fix: accepted `EV_NET` posts (generation 1 after the retry and generation 2). |

The check proves the comparison and the observations with five mutants:

1. Edit one regenerated V1 value (`legacy_good.result.status` 0 to 7):
   fails at `/result/status`.
2. `zns_notify()` in `zeniba_net_service.c` duplicates every `EV_END`:
   `legacy_good` fails because the extra delivery arrives after close, in
   `/after_close/`.
3. The handover retries `EV_NET` a second time after the queue drains:
   `handover_queue` fails on the pinned expected-difference values at
   `/counters/accepted` (`expected V1=1 native=2, got V1=1 native=3`),
   proving paths alone would not pass.
4. `transfer_close()` in `zeniba_net_legacy.c` delivers one stale
   `EV_READABLE` after close: `legacy_cancelled` fails in `/after_close/`.
5. The staged native shell starts the service twice at wake: the cumulative
   observed `start_sequence` (`boot`, `wake`, `wake`) fails at
   `/counters/start_sequence/len` (V1 2, native 3).

Every scenario is compared, so a changed result, an extra request, a leaked
resource or a changed persisted record also fails.
