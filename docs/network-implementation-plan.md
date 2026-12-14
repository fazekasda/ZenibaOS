# Native networking implementation plan

This is the post-V1 work queue for Tufty 2350. Rows define acceptance criteria. Track delivery in the corresponding PRs and hardware evidence. Read the [design](network-design.md), [baseline research](network-research.md) and [repository workflow](../AGENTS.md). V1 remains the default throughout qualification.

## How to assign work

Give one small row to one Qwen4 author in Pi using the local llama provider. Use the ID in the branch and PR, for example `net/N01-v1-traces`. Use the latest merged target with all dependencies, record its SHA and give the author only the relevant design sections, named files and test fixtures. The historical research checkout is a comparison point, not the base of every future branch. Follow the repository's isolated checkout, independent exact-head review and integration workflow when implementation is requested.

* Each row owns one behavior or interface plus focused tests. The last column is its definition of done. A slash-separated list of cases means cover all of them. Split further before assignment if a change spans two independent behaviors. Keep experimental code disabled outside the new image. A partial stack must not appear in the default build.
* Coordinate edits to shared headers, Nix registries, Cargo features, loader hooks and shell entry points in their own prerequisite rows. Parallelize disjoint leaf modules only. If a dependency changes, rebase on its merged result and repeat review. No author should invent a shared enum or silently raise a limit.
* For every firmware/build PR, stage new files explicitly, run `nix build`, `nix flake check`, the affected focused checks and `git diff --cached --check`. Record the exact command and error for any blocked check. Include the old and new audit deltas for image changes. Keep the toolchain locked, Cargo offline and build inputs pinned. CI outputs contain only short redacted text and digests.
* Record what is proven by host tests, link audit or badge separately. The hardware rows require a separate explicit request to flash and preserve user files. Record board, base and head, image digest, setup, expected and actual results, timing, memory peaks and unresolved gates. Never commit credentials, device images or backups.

### First dispatch

Start **N01**, **N02** and **N03** in parallel. N01 and N02 run as standalone trace-capture tests in the locked development shell using existing fixtures. N05 integrates them into the new host check. After N03 merge N04 for the common ABI. Then profiles, driver adapters, parsers and runtime integration can progress independently. Get one paced HTTPS transfer through the new service before adding UI features. Keep the four-client load fixture early so capacity failures surface before the final app.

### File shorthand and checks

`R/` means proposed `firmware/src/net/`, `C/` means `firmware/net/`, `B/` means `firmware/runtime/`, and `X/` means `experiment/netnative/`. Each leaf owns its same-named test or fixture under the corresponding test directory. N03 and N04 register the skeletons and test targets so leaf authors need not all edit the same registry. Names below are proposed until their enabling PR lands.

| Suite | Command or evidence |
| --- | --- |
| Existing baseline | `nix build --no-link .#checks.x86_64-linux.{network-service-tests,netconfig-tests,runtime-host-abi,runtime-host-loader,lifecycle-tests,refapps-host-tests,setup-host-tests,candidate-host-tests,tufty2350-v1-candidate}` |
| Rust state machines | `nix develop -c cargo test --offline --locked --manifest-path firmware/Cargo.toml --features net_native` |
| Native adapters and integration | `nix build --no-link .#checks.x86_64-linux.netnative-host-tests` with C sanitizers, unix MicroPython and differential traces |
| Image and audit | `nix build --no-link .#tufty2350-netnative .#checks.x86_64-linux.tufty2350-netnative` plus the V1 audit. Compare against a V1 build from the same base. |

## Baseline and independent build

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N01 | — | `X/test/legacy` replay harness over the P07 facade and Minutely | Reuse [P06](paced-transfer-fixture.md) and its throwaway certificate generator. Record ordered events, results, errors, byte counts and request counts for good, chunked, refused and cancelled transfers. Synthetic data only. |
| N02 | — | `X/test/system` V1 settings and lifecycle traces | Reuse the [S06 FAT harness](../experiment/netconfig/test/s06_harness.py) and [time fixtures](../experiment/network-service/test/test_network_time.py). Capture a reconnect, failed trial, clock sync, save during download, Home, owner stop, Sleep and USB. Include a full handover queue as a known gap. |
| N03 | — | `X/default.nix`, flake package and audit skeleton | Derive a separately named candidate variant and expose an Arm build and ABI check target. Check identity, layout, V1 digest stability and CI routing. No change to default, benchmark image list or old audit. |
| N04 | N03 | `firmware/Cargo.toml`, Rust module registry, `C/net_abi.h`, `R/abi.rs` and build registration | Lock typed actions, snapshots, limit field types, statuses, ABI version and feature flag. Numeric capacities remain tunable through N81. Assert C/Rust size and offset parity on host and Arm. Build both feature states. |
| N05 | N01, N02, N04 | `X/test/native`, isolated unix port entry and host runner | Link a minimal C binding to a fake clock and port. Register N01/N02 fixtures. Prove a failing fake is caught. Keep shared unix configurations unchanged. |
| N06 | N04 | `X/audit.py` budget and configuration report | Report actual lwIP defines, TLS sizes, static SRAM, GC boundaries, partition use, frozen modules and deltas. Fail on overflow or changed V1 layout. |
| N07 | N04 | `X/test/lwip` raw stack harness | Run the pinned lwIP core with fake netif, time and allocation failures. Prove packet delivery and a deterministic timer expiry without a board. |
| N08 | N03 | `X/test/peers` multi-client fixture | Four independent local peers, slow reader, transient page request and fifth refusal. Track integrity and latency per peer. Isolate ports and scratch paths. |

## Ownership and scheduling

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N09 | N04 | `R/handles.rs` | Validate VM, slot, generation, index, sequence and interface epoch. Exercise reuse, foreign handles, wrap and exhaustion. |
| N10 | N09 | `R/schedule.rs` | Fair bounded turns, idle/overall deadlines and wrap-safe clocks. A full ring pauses idle only. A stalled peer cannot monopolize turns. |
| N11 | N05, N09 | `C/queue.c` | Reserve, copy and publish commands. Inject allocation failure and full queue. Close and stop always succeed without blocking. |
| N12 | N11 | `B/zeniba_net_ops.c` and operation registration seam | One rooted watch per owner using existing operation handles. Test coalescing, acknowledgement race, full queue retry, stale signal and unrelated IPC/timer cancellation. |
| N13 | N12 | `B/zeniba_runtime.c` stop and soft-reset seam | Cancel all resources, including unwatched ones. Fake a stopped peer and reset with no subsequent poll. Assert cleanup before heap sweep. |
| N14 | N10, N12 | `B/modznet.c` base module and bounded event batch | Register from foreground and worker start before network initialization. Deliver initial offline/up snapshot, error and later changes. Verify callback context and no retained buffer. |
| N15 | N10, N11 | `C/net_step.c` core 0 driver | Fake reentrant port completions. No guest or Rust reentry under port lock. Measure per-step time, queue peaks and cancellation order. |

## Profiles and station

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N16 | N02, N04 | `R/profile.rs` schema and validation | Match SSID, key, selection, full list, malformed, missing and unknown-field fixtures. Verify redacted summaries. |
| N17 | N16 | `R/profile_codec.rs` bounded JSON codec and pin if required | BOM, escape, Unicode, duplicate, 2,048/2,049-byte and round-trip cases against S06. Record dependency size. |
| N18 | N05 | `C/profile_vfs.c` mount and file adapter | Enforce public ownership. Handle unmount, stale mount generation, short I/O, failed close and deferred finalizer using the original FAT patch. |
| N19 | N17, N18 | `R/profile_store.rs` recovery and commit sequence | Three read attempts, temporary-only recovery, promote before rewrite, reread verification and whole/torn-sector fixtures on a second mount. |
| N20 | N19 | `R/profile_edit.rs` serialized mutations | Save, select, replace, edit, rekey, forget and forget-all preserve strict versus ordinary behavior. Save during live traffic performs no join. |
| N21 | N04 | `R/station.rs` association transitions | Match first join, retry pauses, recovery, failed trial, explicit leave, stale address and no retry after shutdown. |
| N22 | N05, N21 | `C/station.c` CYW43 and DHCP adapter | Apply power before association. Force stale GOT_IP, down edge, fresh lease, driver refusal and RSSI failure. Check lock ownership. |
| N23 | N15, N22 | `C/resolver.c` reuse and extend native DNS | Numeric, cached, delayed, cancelled, full and late calls. Check old network cache and in-flight same-name lookup after an epoch change. Add a scoped pin patch if required. |
| N24 | N20, N21 | `R/join.rs` trial and reconnect queue | Join once, save only on address, connected-but-unsaved, cancel, interrupted counts, grouped requests and four-result expiry. |
| N25 | N05, N22 | `C/scan.c` SET05 tables | Preserve all legacy driver tests and 16-row projection while keeping per-BSSID, hidden, byte-exact and overflowing results separately. |
| N26 | N14, N25 | `R/scan.rs` and scan binding | Replace Python scanner lifecycle. Test compatible readers, ownership of temporary STA, power restoration, drain, late data, cancellation and reset. |

## Transport and existing clients

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N27 | N07, N15 | `C/udp.c` | Connected and bound UDP, zero-length datagrams, source validation, truncation, full queues, pressure and balanced pbuf release. |
| N28 | N04 | `R/sntp.rs` | Replay SET09A cookie, peer, era, length, kiss, range, freshness and rate fixtures with a fake clock. |
| N29 | N23, N27, N28 | `C/time_query.c` system binding | Run the existing time fixture beside a simulated download. Repeat with a real transfer in N46. Enforce one query, join/leave cancellation and no automatic RTC write. |
| N30 | N07, N15 | `C/tcp_connect.c` | Raw connect, immediate error, late callbacks, timeout and epoch cancellation. Keep PCB identity out of guest objects. |
| N31 | N30 | `C/tcp_rx.c` | Test chained and oversized pbufs, delayed receive credit, bounded retention, EOF after queued bytes and cleanup under pressure. |
| N32 | N30 | `C/tcp_tx.c` | Short writes, ACK wakeup, segment exhaustion with space left and repeated `ERR_MEM`. No blocking retry or duplicate bytes. |
| N33 | N31, N32 | `C/tcp_close.c` | FIN, reset, refused close, forced abort, stale callbacks and simultaneous stop. Assert no second release or use of freed PCB. |
| N34 | N18 | `C/trust.c` | Native bounded DER read, missing, oversized, changed and invalid files, RTC gate and sanitized errors. |
| N35 | N33, N34 | `C/tls_bio.c` | Nonblocking Mbed TLS I/O, partial records, WANT direction changes, same-argument write retry and allocation failures. |
| N36 | N35 | `C/tls_client.c` | Step the handshake with SNI, chain, name and date validation. Real fixture tests for valid, wrong name, expired, wrong CA, unset clock and no plaintext fallback. |
| N37 | N01, N04 | `R/http/head.rs` | Incremental legacy response parser, status and length rules, split every byte, reject ambiguous framing and overflow. |
| N38 | N37 | `R/http/body.rs` | Bounded fixed and chunked body, trailer limit, early EOF and consumer backpressure against P07 cases. |
| N39 | N01, N04 | `R/http/legacy.rs` | Freeze URL grammar, exact GET construction, limits, error codes, packed events and transfer ID reuse. |
| N40 | N10, N23, N36, N38, N39 | `R/transfer.rs` | Drive one and two verified transfers with exact paced request counts and digest. Exercise idle/full/drain, link loss and silent cancellation. |
| N41 | N12, N40 | `B/zeniba_net_legacy.c` facade | Match transfer methods, properties and results. Default path uses direct events even at eight occupied operation entries. Optional callback path retains operation semantics. |
| N42 | N13, N24, N40 | `R/interrupt.rs` system operation | Replace private transfer-list mutation. Exactly one reconnect error for live owners, silent stops, unchanged transfer counts and no replay. |

## Native cutover in the experimental image

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N43 | N24, N26, N29, N42 | `B/zeniba_wifi_native.c` Settings and time surface | Match boot, trial, scan, status, profile, power, network time and system reset shapes. Run real page callers against native bindings. |
| N44 | N13, N41 | `B/zeniba_net_handover.c` | Install the worker facade once per service/generation after start. Retry full post without double delivery. Test early worker, replacement and wake. |
| N45 | N43, N44 | `X/` native boot, step and shutdown wiring | Run the candidate workflow through the native service. Remove Python orchestration in this image only. Keep UI hooks, shell order and offline recovery. |
| N46 | N01, N02, N06, N45 | `X/test/parity` and final module audit | Compare both implementations on the same fixtures, including settings mutants and time beside a live transfer. Prove replaced Python modules are absent, pin and layout unchanged and V1 still passes. Report net flash savings or cost. |
| H01 | N46 | Retail V1 parity evidence | Same board and peers, paced foreground swap, two TLS, retry, trial, time, scan, flash save, Sleep, USB and GC. Record any divergence and timings. |

## Radio control and IP

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N47 | N09, N21 | `R/claim.rs` | Race both slots. Ordinary claim is nondisruptive, explicit takeover permits interrupting ordinary traffic, no claim stealing, no prompts. |
| N48 | N22, N23 | `C/ipconfig.c` | DHCP to static IPv4 and back. Reject incomplete or invalid settings before disruption. Confirm address, netmask, gateway, DNS and resolver invalidation. |
| N49 | N05, N22 | `C/ap.c` | Configure before activation, open by omitted password only, reject invalid supplied keys without downgrade. Check actual interface bits, default address, firmware station limit and teardown. |
| N50 | N07, N49 | `X/patches/` DHCP and host tests | Single checked AP-only server. Test bind failure, option selection, lease reuse, saturation, identifier redaction and deinit. |
| N51 | N26, N42, N47, N48, N50 | `R/mode.rs` | Exercise both directions including stalled scan, failed setup, station retry suppression, old DNS, fresh address, rollback, forced stop and no dual interface. |
| N52 | N14, N26, N51 | `B/znet_radio.c` | Bind info, capabilities, claims, startup, release, link events, MAC/BSSID, channel, power, country, client list and IP snapshots. Rejoin latest selection on clean release, reboot only on failed cleanup. |
| N53 | N27, N48 | `C/multicast.c` | Shared group reference counting, per-interface joins, TTL, leave on owner stop or address change and multicast receive beside mDNS. |
| H02 | N46, N52 | Retail AP evidence | Verify four physical clients, negotiated protected mode and open mode, DHCP renewal, unsupported-channel behavior, deliberate takeover of a transfer, clean release, crash and offline boot. |

## Services and MicroPython compatibility

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N54 | N33 | `C/tcp_listen.c` | Bind to current interface, listen, accept, backlog accounting, partial handshake cleanup and port reuse. Refuse collisions without affecting established users. |
| N55 | N06, N07, N08, N40, N54 | `X/pools` experimental lwIP configurations | Use raw TCP peers and two actual transfers to compare stock and proposed pools. Simulate an extra page connection, closing and pending traffic. Record heap/PCB/pbuf/segment peaks. Verify no active connection evicted. |
| N56 | N55 | `R/admission.rs` | Enforce per-owner and global caps, reserve legacy and system use, bound slow peers, retain transient capacity and refuse a fifth persistent client predictably. |
| N57 | N14, N53, N56 | `B/znet_socket.c` | Nonblocking stream and datagram objects, address methods, partial I/O, EOF, multicast, accepted ownership and socket errors in unix MicroPython. |
| N58 | N57 | `B/znet_poll.c` | Poll ioctl and readiness bridge. Verify object-valued results, zero-time polling, error and hangup, no idle writable spin and explicit rejection of blocking waits. |
| N59 | N26, N52 | `B/znet_wlan.c` | Familiar WLAN aliases, status and configuration, scan tuples, pending results and authority checks for each setter. |
| N60 | N23, N58, N59 | `B/zeniba_loader.c` guest resolver seam | Inventory vendor names and aliases. Test standard imports in both slots, package shadowing, unbound system imports, cache isolation, numeric and pending named address lookup. |
| N61 | N60 | `X/examples/tcp` and `X/examples/udp` | Run callback-based TCP echo with short writes and UDP service with multicast. Port a blocking example and test no busy loop. |

## HTTP and four browser clients

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N62 | N37, N39 | `R/http/request.rs` | Serialize HTTP/HTTPS methods, Host including nondefault port, safe headers, bytes and declared-length uploads. Refuse conflicting framing, CRLF and length mismatch. |
| N63 | N38, N62 | `R/http/response.rs` | General response semantics including HEAD, bodyless, interim, non-200, chunked, close-delimited and truncated responses. Preserve V1 strict path. |
| N64 | N36, N57, N63 | `B/znet_http_client.c` | Real plain and verified TLS fixtures, partial uploads and downloads, cancellation, timeout, headers and one request per call. |
| N65 | N37, N38 | `R/http/server_parse.rs` | Parse origin-form requests at every split, enforce Host and size limits, chunked input, incomplete bodies and conflicting headers. Reject malformed input before dispatch. |
| N66 | N65 | `R/http/reply.rs` | Native status, safe headers, bounded bytes and streaming lengths, HEAD, bodyless statuses, partial writes and close. |
| N67 | N54, N56, N66 | `R/http/session.rs` | Fair requests on four peers, deadline for slow heads and bodies, explicit keep-alive, no response mix-up and bounded transient slot. |
| N68 | N57, N67 | `B/znet_http_server.c` | `http_listen`, request event, method/path, header and body access, reply and close. Run the design example. Reject late replies from a previous generation. |
| N69 | N65 | `R/ws/upgrade.rs` and native digest adapter | Test RFC handshake vector, Host/Origin checks, version, unsupported options, leftover frame bytes and wrong route. |
| N70 | N04 | `R/ws/frame.rs` | Bounded lengths, masking, split reads, continuation, UTF-8 across fragments, text/binary and interleaved controls. Test oversize before allocation. |
| N71 | N70 | `R/ws/output.rs` | Unmasked server output with partial writes, bounded per-peer queue, ping/pong priority, close codes and deadline. |
| N72 | N68, N69, N71 | `B/znet_ws.c` | Upgrade a live HTTP peer without another PCB. Four independent peers, slow-reader isolation, failed upgrade, stale sends, no outbound WebSocket client. |
| N73 | N08, N72 | `X/examples/live` and host WebSocket fixture | Self-contained app page opens a WebSocket. Use deterministic wire peers in CI and real phone browsers in H03. Test text and binary echoes, burst, reconnect, a fifth peer and clean teardown. No external CDN or credentials. |

## Discovery, portal and integration

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| N74 | N52, N54 | `C/mdns_publish.c` | Reuse existing responder, hostname collision and service registration, constrained TXT and clean withdrawal. No second stack, automatic wearer data or IPC publication. |
| N75 | N74 | `C/mdns_browse.c` | Bounded PTR/SRV/TXT/A browsing and resolution, duplicate changes, expiry, cancellation and address-epoch invalidation. |
| N76 | N68, N75 | `B/znet_discovery.c` | Bind advertise, browse and remove to owner and listener. Surface capacity refusal, test stop and re-registration. |
| N77 | N27, N50, N51 | `C/portal_dns.c` | Optional AP-only local DNS service with bounded queries and no forwarding. Handle unsupported types. No listener or DHCP DNS option in ordinary mode. |
| N78 | N68, N77 | `R/portal.rs` and portal binding | Enable local app route and HTTP probe handling atomically. Test conflicting port, DHCP renewal, fixed local URL, direct fallback, no TLS interception and teardown on mode switch. |
| N79 | N52, N73, N76, N78 | `X/examples/walkup` and display integration | Show the open/protected state, direct URL and control owner. Test portal enabled and disabled, stop via Processes, clean release and saved network restore. Render affected UI previews. |
| N80 | N46, N60, N64, N79 | `X/test/lifecycle` | Exercise Home hold, foreground crash, owned and independent workers, stale callback after reset, forced mode switch, failed cleanup, USB and wake with live peers. Replay N01 and N02. |
| N81 | N55, N61, N80 | `X/audit.py` final full-image limits | Measure all features together, compare V1 digest and storage offsets, audit native symbols and absence of replacement Python glue. Test the reserve boundary. If the floor needs revision, justify a new-image-only value from actual measurements in a separate budget change. |
| H03 | H01, H02, N81 | Retail capacity and interoperability evidence | Run the [qualification workload](network-design.md#qualification) with four physical clients in AP and LAN modes. Include mDNS, DNS-SD, portal fallback, slow peer, two outbound HTTPS transfers on LAN, multicast, power, recovery and GC. |
| N82 | N81 | Author and contributor docs, reference examples | Run all examples against the native unix port. Publish the exact supported compatibility matrix, unsupported calls, build commands, memory profile and rollback procedure. Label unmeasured limits. |
| N83 | N82, H03 | Promotion decision and separate integration PR | Require reviewed head, full checks, measured capacity and parity evidence. Keep V1 buildable, leave media compatible, document remaining gates. Change the default only by maintainer decision. |

## Separate inbound TLS milestone

These rows are outside the first delivery. No outbound WebSocket client is required.

| ID | Needs | Owned change | Acceptance |
| --- | --- | --- | --- |
| T01 | N81 | Server identity design | Decide provisioning, trust UX, storage outside the public USB volume, rotation, deletion and recovery before storing any production key. |
| T02 | T01 | Native TLS server adapter | Use test credentials only. Measure incremental handshake, four-client capacity, stalled peer isolation and key cleanup on reset. |
| T03 | T02 | HTTPS and WSS listener bindings | Verify trusted and rejected sessions, no silent downgrade, plain listener isolation and new image budget. Require independent hardware evidence before enabling. |

## Integration rules

Keep experimental software work independent of deferred hardware runs. H01 and H02 can proceed separately once authorized. H03 and promotion require both. If a hardware limit disproves an assumption, leave the affected feature unqualified, record the observation and revise the dependent acceptance criteria explicitly. Do not mask failures with a smaller test workload.

For rollback select the retained V1 package. Preserve the existing user and private volumes, profile paths and format, and retain the previously qualified image digest. A rollback drill should exercise ordinary boot, profile loading, the original Minutely app, Settings and USB recovery. Reflashing requires separate authorization.
