# Native networking design for Tufty 2350

**Status** — Post-V1 proposal. The [research](network-research.md) identifies source constraints, the [task plan](network-implementation-plan.md) sequences delivery, and the [V1 author guide](author-guide.md) remains the contract for the current firmware.

## Design goals

A MicroPython app can host a small page or TCP service on the badge's existing LAN, or take control of the radio and create a local network for a phone. An independent worker running the existing Minutely code continues across ordinary foreground changes. A deliberate mode switch is observable to every affected owner.

The requested radio modes are **station or hotspot, exclusively**. Apps are trusted to request full radio control. Include per-access-point scan results, radio controls, link events, local MAC and IP information, DHCP or static IPv4, DNS, multicast, TCP/UDP, HTTP/HTTPS and familiar MicroPython `network` and `socket` interfaces where feasible. Preserve the supported V1 APIs alongside them.

### Maintainer decisions

| Topic | Chosen behavior |
| --- | --- |
| App authority | Both slots can use the network. A trusted app explicitly claims control. Deliberate takeover may interrupt ordinary traffic without prompting. It cannot steal another claim. |
| Radio lifecycle | Run one mode at a time. Open hotspot by default, password optional. On normal release use the saved selection or stay offline. No crash checkpoint. Reboot only if cleanup fails. |
| Services | Serve up to four clients, including persistent TCP and inbound text and binary WebSockets. HTTP and verified HTTPS clients support headers and bodies. Local HTTP now, inbound TLS separately. |
| Discovery | mDNS and DNS-SD, optional captive landing on the app's page, always a direct URL. |
| Language and compatibility | Native profiles, persistence, protocols, policy and bindings. Python remains for UI and apps. Support nonblocking MicroPython calls and document blocking-example ports. |
| Storage budget | Measure the full build first. A revised reserve can apply to the new image only. Keep V1, user files and the 2 MiB partition intact. |

The API spelling, component split, memory allocations and traffic tests below are engineering proposals.

## Native boundary

Use the existing pinned CYW43, lwIP raw API and Mbed TLS implementations. Keep one instance of each underlying subsystem. Add no second radio driver, IP implementation, executor or interpreter. Rust owns portable state transitions. C owns code that must understand the vendor ABI, the MicroPython heap or the interrupt context. C++ is unnecessary for these interfaces. Keep the existing radio firmware blob and its distribution rules.

| Proposed location | Responsibility | Forbidden dependency |
| --- | --- | --- |
| `firmware/src/net/` behind `net_native` | `no_std` types, limits, admission, link policy, claims, retry and timeout logic, HTTP/1 parsing and serialization, SNTP, service state and error mapping | Python objects, sockets, interrupts, heap allocation in parser paths |
| `firmware/net/` | C port for CYW43, lwIP PCBs, scan and DNS tables, mDNS, DHCP, TCP/UDP callbacks, Mbed TLS BIO and measured allocation | Guest callbacks and filesystem access |
| `firmware/runtime/` | C user module, per-instance bindings, buffer checks, callback roots, operation dispatch, explicit cleanup and reset hooks | Parsing the wire or making a second policy decision |
| `experiment/netnative/` | Separate image, isolated unix port, host adapters, differential runners, image audit and integration with existing shell hooks | Changes to the shipped V1 package or its audit expectations |
| Shell, apps and fixtures | Draw pages, collect user input, schedule app work, handle requests and choose content | Implementing a transport, retry loop, HTTP framing or radio state machine in Python |

### Native call and callback boundaries

1. A binding derives the current slot and generation from the runtime. System calls use a distinct internal entry point. Validate lengths and permissions before allocating. Reserve the handle, any callback root and bounded storage, copy the arguments and publish last. On failure roll back all reservations. No Python buffer pointer survives a call.
2. Guest calls on either core enqueue commands or consume snapshots. Use a short critical section for queue indices and fixed-size descriptors. Copy bulk bytes through reserved buffers outside spin locks. Closing sets a cancellation flag even when the ordinary queue is full.
3. Core 0 advances the service where `Shell.poll_network` runs today. Retire cancelled work first, check deadlines and link state, then rotate among active resources. Start with one action per resource per pass, at most 512 bytes per stream step and one TLS handshake step globally per pass. Rotate who goes first. A 5 ms shell slice is a scheduling input, not a latency guarantee.
4. Only the C port enters lwIP under the RP2 lock. PendSV callbacks may execute on either core. They update fixed native slots or copy bounded data in the already serialized context. No Python allocation, file access, TLS, reentrant Rust state mutation or supervisor post there. Snapshot callback state under the port lock, release it and then call Rust. Never nest the mailbox, service and lwIP locks. The Mbed TLS BIO performs bounded transport operations and releases the lwIP lock before cryptographic work resumes.
5. The runtime translates readiness to a coalesced signal outside locks. Guest handlers run through the normal dispatcher. A thrown exception follows the existing supervisor path. MicroPython exceptions are raised in C after Rust returns. No non-local jump through Rust frames, no Rust panic across the ABI.

Use a versioned C header and matching `#[repr(C)]` Rust records. Pass fixed-width lengths, explicit integer tags, byte arrays in network order for addresses and host-order ports. Verify sizes and offsets for the host and the soft-float Arm target. Each core 0 transition consumes a typed input and returns a bounded action, for example `DnsStart`, `TcpWrite`, `ArmDeadline` or `Notify`. Report completion as a new input. The mutable Rust engine has no live borrow across an FFI call into a driver that might call back.

### Identity and cleanup

A resource belongs to a VM epoch, slot, instance generation, resource index and sequence. A network operation also captures the interface epoch. Keep these fields in a native record and give the guest an opaque object. Use immutable callback identities for asynchronous results. Reusing an address is insufficient proof of identity. On sequence exhaustion retire the index until a safe reset. Use wrap-safe monotonic differences for bounded deadlines and UTC only for wall-clock operations.

New apps can watch several resources with one `ZO_KIND_NATIVE` registration per instance. Use the existing callback root and `zo_signal`. Keep ready flags per resource until the guest acknowledges them. Recheck after acknowledgement to avoid missing arrivals during dispatch. Signal writable only after a blocked writer regains capacity or a connect completes. Events carry a handle, never payload bytes. A full event queue retries through the runtime. A stale signal releases the corresponding subscription. Also support polling without a watch. The registered cancel hook must multiplex existing users, filter handles and only mark cancellations. Explicit close, slot teardown and VM reset must also retire unregistered resources.

| Event | Policy |
| --- | --- |
| User closes a handle | Invalidate immediately, suppress future delivery, release once on core 0. Repeated close is harmless. |
| Home holds the foreground | Keep the instance and its radio claim. Bound buffered data, let deadlines run and stop admitting new clients for held foreground listeners. Resume rechecks level readiness. Independent workers keep running. |
| Exit, crash or replacement | Retire that generation's resources including pending accepts. Apply the supervisor's owned-worker rule. Preserve unrelated workers and the station unless the outgoing instance was controlling it. |
| Link or address loss | Advance the interface epoch, invalidate affected endpoints and resolver results, drop memberships and announcements. Report one terminal reason to live owners. Only station association retries. Apps explicitly reopen endpoints. |
| Screen off | Continue servicing active owners. |
| Sleep, USB, shutdown, safe start or VM reset | Quiesce before giving up storage or the heap. Stop admissions, stale tokens, detach callbacks, release TLS and buffers, withdraw services, stop DHCP/AP and station as applicable, wipe ephemeral secrets. Keep networking off throughout quiescence. Wake or a normal boot starts new generations and joins the saved selection if present. Safe start stays offline. |

A reset hook must run on core 0 after the peer stops and before tracked memory is swept. A deferred poll alone is insufficient because no poll may follow a soft reset. Exercise repeated teardown and a late DNS answer after VM recreation.

## Preserve V1 first

The C adapter in `firmware/runtime/zeniba_net_handover.c` installs a native facade object from `zeniba_net_legacy.c` in the current worker's module cache under the existing name. Do this on the owning dispatcher or under a runtime-proven safe point before posting readiness. Keep the worker-only `zeniba_net` handover after `start()` and service creation. Preserve `EV_NET=0x4E10`, `EV_READABLE=0x4E01`, `EV_END=0x4E02`, 16-bit transfer IDs and terminal code in bits 16–23. Retry a refused handover post without reinstalling a different facade. Recheck generation on both installation and post. Keep direct delivery for ordinary legacy transfers so a full operation table cannot consume their capacity. Keep the optional callback path separately.

Freeze the [legacy code table](author-guide.md#the-network-workers), detail values, exceptions, URL validation, header lookup, counters, result shape, `ticks_ms`, `ticks_diff` and `transfer(id)`. Legacy `readinto` returns zero when empty. Signal success only after the owner has drained the body. A blocked consumer pauses the idle deadline, while the overall deadline continues. Keep two transfer records, 256-byte URLs, 2,048-byte response heads, 16 remembered headers, 128-byte values, chunk line and trailer limits, and the existing status-200 and length/chunk rules. Preserve one wire request, no redirect, implicit retry or silent fallback. Codes 14–16 stay silent.

Replace private access by `zeniba_wifi._interrupt` with a core 0 system operation that ends affected resources once and returns the legacy interrupted-transfer count. System callers execute it between dispatcher runs. Guest reconnect requests enter the native command queue and receive a numbered result. Prevalidate before disruption. Preserve `LINK_RECONNECT`, queued reconnect result history, saved versus live state, trial joins, explicit disconnect, reset and forget semantics. A saved change alone leaves the live link intact. Retain the [four-profile format and power-loss protocol](network-config.md), including `wifi.new` recovery and the patched FAT close. Do not copy station keys into scan results, public summaries, logs or exception text.

Keep [SNTP](network-time.md) system-owned, including random cookie, peer checks, rate and freshness. A join, leave, mode switch or shutdown cancels its pending DNS and UDP work. Keep manual and daily synchronization, the clock application and clock-unset HTTPS failures. Network time remains unauthenticated.

## Native profiles and shell integration

The final image has **no Python networking implementation or networking glue**. Existing apps and UI can call built-ins. Host-only V1 code remains a test oracle. Move the Wi-Fi profile codec, storage transactions, boot/trial/reconnect decisions, DER loading, facade installation, power application and scan lifecycle into native code. The general OS still owns mounts, scheduling and presentation. Give it native start, step, instance-stop and quiesce hooks. The UI reads snapshots and submits commands. It must not maintain a second network state machine.

* Implement a bounded Rust profile codec using a pinned, offline-capable parser or the existing native JSON implementation behind a C boundary with Rust schema validation. Check the dependency and size delta before choosing. Match V1 input behavior including optional BOM, escapes, default values, UTF-8 byte lengths and key rules. Classify unknown fields, duplicate SSIDs, a fifth network or records over 2,048 bytes as malformed. Test invalid and ambiguous encodings against both host oracles. Keep static IPv4 and AP configuration session-local so V1 can read the same files after rollback.
* A C storage adapter uses the existing mounted VFS and its patched close behavior. Query mount availability and generation under the volume owner's exclusion protocol. Serialize whole profile transactions, coordinate with disk release and never hold a network or supervisor lock during VFS calls. Catch VFS exceptions in C. Recheck the mount before committing. Keep current synchronous settings results, measure flash stalls and queue new guest mutations onto core 0.
* Read at most 2,049 bytes, retry transient reads up to three times, consult `wifi.new` only when `wifi.json` is absent. Promote a sole valid temporary record before reusing its name. Write, check byte count, flush, close once, rename and verify by reread. Preserve the existing failure states and the distinction between ordinary and strict edits. An unreadable record is never an empty profile list. No automatic format or new data partition.
* Preserve four reconnect-history entries, coalescing, expiry, failure reasons, post-address save and the connected-but-unsaved outcome. The app profile API exposes names and security flags, never saved keys. Never log SSIDs, credentials, packet contents, client identifiers or raw exceptions. Erase temporary native copies when no longer needed. Files visible to a USB host and trusted apps are not a secret store.

## Radio control

Both slots may open services on the current interface. No per-app prompt or manifest permission is needed. Reading status, sharing a compatible scan and using sockets do not claim the radio. A trusted app requests exclusive **configuration** authority with `znet.claim_radio(takeover=False)`. The return value belongs to the calling instance. Acquisition is atomic. Repeated acquisition by that instance returns its current claim. A competing claim always gets `EBUSY`, even with takeover. Settings identifies the owner and can stop it through the existing process controls. Shutdown and USB retain system priority.

A claim alone leaves traffic intact. Without `takeover=True`, applying an operation that would interrupt ordinary users fails with `EBUSY` before changing anything. With it, a deliberate change can interrupt ordinary traffic without a prompt. Recheck authority, live resources and configuration when committing the command. A concurrent Settings trial or an active write must finish or cancel first. Only the owner can release a claim. A foreign release fails with `EPERM`. A process-manager stop needs no guest approval and follows the clean exit path once the supervisor stops that generation. An unrelated profile save does not alter the claim. An explicit Settings disable/forget must not resurrect old credentials on release.

| Operation | Behavior |
| --- | --- |
| `znet.info()`, `znet.capabilities()` | Snapshot mode, phase, cause, epoch, local six-byte MAC, IPv4, mask, gateway, DNS, DHCP state, SSID bytes, associated BSSID, channel, RSSI and power policy when available. Missing readings are `None`. Expose compiled and measured limits separately. |
| `znet.scan(passive=False)` | Asynchronous, one physical scan. A compatible concurrent reader gets its own result token. Reject during joining, AP, drain or a conflicting scan. Temporarily activate an idle station and restore it only if its epoch is unchanged. |
| `radio.connect(ssid, key, bssid=None, channel=None)`, `disconnect()`, `off()` | Volatile station control. Apply address and power policy before admitting sockets. Use the existing country configuration, reject unsupported combinations and report observed channel. No write to saved profiles. |
| `radio.ipconfig(dhcp=True)` or `radio.ipconfig(address=…, prefix=…, gateway=…, dns=…)` | Validate a complete IPv4 configuration before applying. Stop DHCP before static addressing. Check subnet, unicast host, prefix and gateway. Clear stale routes and resolver state. Restore DHCP explicitly. |
| `radio.configure(…)`, `radio.clients()` | Expose supported power management, hostname, country and AP channel/security settings. Apply changes needing restart as explicit disruptions. AP returns associated MACs separately from DHCP leases. Validate country/channel combinations against the board policy. |
| `radio.hotspot(ssid, key=…, channel=…)`, `radio.release()` | Asynchronous exclusive switch and release. A claim cannot transfer between process generations. |
| `znet.resolve(name)`, link subscription | Bounded async IPv4 resolution, numeric fast path, typed errors. Snapshot at subscription and coalesce state changes with a sequence so consumers can detect missed transitions. |

The low-level interface is for the local radio and IP stack. MAC addresses are binary identifiers. Expose actual observed values and supported settings, with no promise of arbitrary MAC rewriting. Generic driver commands, frame injection, traffic capture, routing, simultaneous STA/AP and Bluetooth are outside the selected feature set.

Maintain two scan projections during the driver callback. Keep the original Settings table exactly. Separately keep up to 24 strongest BSSIDs, merging duplicate observations by BSSID, sorting by RSSI then BSSID and reporting overflow. Preserve raw SSID bytes and a hidden flag, channel, RSSI, BSSID and only known security information. Validate driver lengths, do no heap allocation and avoid UTF-8 assumptions. Suppress stale completions and retain the existing cancel-and-drain behavior. A scan draining after a cancellation can delay a mode switch. Report pending or busy and never start another scan over it.

**Native binding (N52).** `firmware/runtime/znet_radio.c` binds `znet.info()`, `znet.capabilities()` and `znet.claim_radio(takeover=False)`, which returns a `Radio` with `hotspot(ssid, key=None, channel=None)`, `connect(ssid=None, key=None, bssid=None, channel=None)`, `off()`, `release()`, `clients()` and `configure(power=None, country=None)`. A switch returns at acceptance; its result is the link snapshot published through `znr_publish_link()`, which `info()` and `znet.events()` both read. A switch that ended without a change publishes the unchanged snapshot with `ZN_STATUS_BUSY`, a failed setup publishes the settled snapshot with `ZN_STATUS_IO`. Refusals raise `OSError` (`EBUSY`, `EPERM`, `EINVAL`, `ENOMEM`, `ENODEV`). Omitting `key` selects an open hotspot; an explicit empty or invalid key is a `ValueError` and never an open network. `connect()` without a name joins the saved selection. Keys are copied to the stack, passed once and overwritten. Claims, mode switches and drivers stay in the service behind `znr_service_t`. The N45 image does not build `modznet.c` with `-DZNET_WITH_RADIO`: N45 wires the station service only, and the radio claim entries stay out until a row enables them. The host test is `netnative-radio-tests`; the station start, access point start, teardown deadlines and reboot path still need the retail badge (H02).

### Exclusive mode transition

1. Validate and reserve the target resources before disconnecting. Serialize one change at a time. Reject invalid or conflicting requests without touching live traffic.
2. Enter switching, fence new operations, suspend station retries and SNTP, finish affected requests with one link-change result and retire memberships, listeners, accepted sockets, portal and service advertisements. Never silently migrate a listener to a different LAN.
3. Release leases, stop DHCP and tear down the old interface. Verify down, clear addresses, default route and stale DNS data and advance the interface epoch. Check resolver cache behavior across networks, including a late answer for the same name. The driver must never have both interface bits raised.
4. For STA, configure power and addressing, associate and wait for fresh address evidence. For AP, configure SSID, security and channel before activation. Start at 192.168.4.1/24 with the existing DHCP implementation adapted for checked, AP-scoped binding. Suppress default-router and DNS advertisements for services that are absent. Verify interface, DHCP and required endpoints before reporting ready.
5. On setup failure unwind in reverse order. Stop admission, remove any partial registration and report the cause. Never fall back to an open hotspot. Preserve no transient claim, listener, packet or session across a reboot. A crash of the controller may be recovered by rebooting from existing saved defaults. Other app failures retain V1 isolation.

**Hotspot defaults and release.** Calling `hotspot(ssid)` intentionally creates an **open** AP for walk-up users. Show “Open network” and the local URL on the badge. A supplied password selects protected mode. Reject empty, invalid or unsupported supplied passwords, including an explicit empty string. Start with 8–63 printable ASCII characters for the protected AP and verify negotiated security on retail clients. Keep the key in RAM only. Do not expose a credential-collection page. The AP provides local services with no forwarding or Internet sharing.

On clean release or ordinary owner exit after a configuration change, stop that app's AP and temporary settings. Reapply the latest saved selection, or stay offline if none is usable. A read-only claim releases without a reconnect. For an owner crash, discard ephemeral state and attempt the same cleanup. If teardown fails or exceeds its measured deadline, perform a controlled reboot through the existing recovery path. No crash checkpoint. Do not reboot for another app's exception or for an ordinary failed rejoin. Suppress automatic rejoin during an explicit system disable, Sleep, USB handoff or recovery.

## App APIs

These are proposed interfaces for the new image. A small built-in `znet` works from both slots, including before the station comes up. `watch(callback)` registers a single callback with the usual `(ctx, handle)` signature. Its first notification delivers a snapshot once the service is available. A boot failure produces an offline/error snapshot. `events(handle, limit=8)` returns a bounded batch of records with `source`, `kind`, `value` and `error`. Remaining work rearms the callback. Also offer `poll(0)` for manually driven code. Each new async operation supports `done()`, `result()`, `cancel()` and `close()`. Reading a pending result raises `OSError(EAGAIN)`. The old transfer API stays unchanged.

### A web service

This proposed app serves a small page on the current interface. The server owns HTTP parsing, queuing, output and closing. A handler can reply with small bytes in one call. Large bodies use `readinto` and length-declared partial writes on readiness.

```python
import znet

server = None

def start(ctx):
    znet.watch(ready)

def ready(ctx, handle):
    global server
    for event in znet.events(handle):
        if event.kind == znet.LINK_UP and server is None:
            server = znet.http_listen(port=8080, clients=4)
        elif event.kind == znet.REQUEST and event.source is server:
            req = event.value
            if req.method == "GET" and req.path == "/":
                req.reply(200, b"Hello from Tufty", content_type="text/plain")
            else:
                req.reply(404, b"Missing")
        elif event.kind == znet.CLOSED and event.source is server:
            server = None
```

For a walk-up service, claim with `takeover=True`, start `radio.hotspot("Tufty")`, wait for AP ready, then bind port 80. Call `server.portal(path="/")` and optionally `server.advertise("Tufty", "_http._tcp")`. A portal exposes only the app's chosen local routes. For a live browser, call `req.upgrade_websocket()` on a dedicated route after checking the route and allowed origin. The returned peer produces text, binary, writable and closed events. Call `peer.send_text(text)` or `peer.send_bytes(data)` and handle backpressure per peer; a capacity refusal queues HTTP 503 with Connection: close and raises OSError(EAGAIN), and `peer.close()` is idempotent while a close handshake is already in progress. The examples describe the happy path. Shipped examples must also handle rejection, partial progress, deadlines and teardown.

### Standard MicroPython calls

Resolve managed `network` and `socket` at the existing built-in lookup points for bound guests. In the pin, `network` is non-extensible, while `socket` and `select` are extensible. Preserve package shadowing where allowed, unbound system imports and per-instance caches. Never swap process-global modules. Inventory existing vendor-only uses and aliases first. Provide an explicit, documented migration path before changing default guest resolution if a supported app would regress. The trust model is cooperative. A private module name is no sandbox.

| Surface | First supported behavior |
| --- | --- |
| `network.WLAN(IF_STA/IF_AP)` and port aliases | `active`, `isconnected`, `status`, `config`, `ifconfig`, `ipconfig`, `connect`, `disconnect`. Setters use the calling instance’s active claim and fail with `EPERM` without it. AP configuration is staged before activation. Queries read snapshots. |
| Scan and name lookup | Provide `scan_start` plus `scan` for the completed six-field tuple projection. Start a missing scan once and return `EAGAIN` until ready. Preserve raw bytes and use a documented unknown security value. Numeric `getaddrinfo` is immediate. Named lookup reuses a single pending operation per query until completion. |
| `socket.socket(AF_INET, SOCK_STREAM/SOCK_DGRAM)` | Nonblocking `bind`, `listen`, `accept`, `connect`, `send`, `recv`, `sendto`, `recvfrom`, `readinto`, `write`, `getsockname`, `getpeername`, `close`. Accepted streams inherit nonblocking behavior. Support the poll stream ioctl, multicast membership and bounded socket options. |
| `setblocking(False)`, `settimeout(0)`, `select.poll().poll(0)` | Immediate calls. Connection in progress gives `EINPROGRESS`. `accept`, `recv`, `recvfrom`, `send` and `sendto` raise `EAGAIN` when blocked. Stream `readinto` and `write` return `None` when blocked. TCP EOF is zero bytes, a zero-byte UDP packet is data. Expose error and hangup and a way to read the pending socket error. |
| Compatibility limits | No positive or infinite waits, nested event loop, blocking scan or blocking resolver. Reject requested blocking modes and unsupported options with documented errors. Guard positive waits on managed sockets in the poll bridge. IPv6 remains a vendor capability outside the first public socket API. |

**Native binding (N59).** `firmware/runtime/znet_wlan.c` binds `znet.WLAN(znet.STA_IF | znet.AP_IF)` with `active`, `isconnected`, `status`, `config`, `ifconfig`, `ipconfig`, `connect`, `disconnect`, `scan_start` and `scan`, and the `STAT_*`, `SEC_*` and `PM_*` values of the pinned CYW43 port; N60 points `network` at these names. Queries read the snapshot that `znet.info()` reads. Every setter (`active`, `connect`, `disconnect`, `config` with a setting, `ifconfig` and `ipconfig` with a value, `status('stations')`) needs the calling instance's own live claim (N52) and raises `EPERM` without it, before its arguments are looked at. A released, replaced or earlier-generation claim never matches. An AP is staged with `config(ssid=, key=, channel=, security=)` and started by `active(True)`; the staged key stays in RAM until that claim ends and never opens the hotspot. `scan()` never blocks: it starts one scan per instance through the N26 scan service, raises `EAGAIN` until it is ready, and returns one six-field tuple per BSSID (SSID bytes, BSSID, channel, RSSI, security, hidden). Security is `SEC_OPEN` or `SEC_UNKNOWN` (-1): the driver cannot tell WPA2 from WPA3. The instance's stop, a new generation of its slot and a VM reset cancel its scan. `znet_wlan.h` lists the differences from the vendor class. N45 enables the entries with `-DZNET_WITH_WLAN`. The host test is `netnative-wlan-tests`; the CYW43 behavior of these calls still needs the retail badge (H02).

Porting a blocking server means moving setup into the link-ready callback, setting nonblocking mode and keeping the listener and clients in app state. Register interest once. In each callback take a bounded batch, accept only when ready, keep unsent tails for the next writable notification and return promptly. Do not spin on `EAGAIN`. The [pinned poll implementation](https://github.com/pimoroni/micropython/blob/41d1e007537f9b15cf13a9436228dd59d6485eca/extmod/modselect.c) returns the registered object in tuple position zero. A typical accept step after binding and listening looks like this.

```python
import select
import socket

def listen(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setblocking(False)
    listener.bind(("0.0.0.0", port))
    listener.listen(4)
    poller = select.poll()
    poller.register(listener, select.POLLIN)
    return listener, poller

def accept_one(listener, poller):
    for item in poller.poll(0):
        if item[0] is listener and item[1] & select.POLLIN:
            return listener.accept()
    return None
```

Reserve the requested local endpoint before returning from bind. Process the actual PCB bind/listen on core 0 in order. Report delayed bind failures through readiness and socket error. A wildcard binds to the current interface epoch only. Prohibit conflicting binds to system DHCP, DNS and discovery endpoints. Recheck readiness after accept races.

### Transport and protocols

* **TCP.** Keep client, listener, pending accept and established peer states separate. Store each accepted PCB in a fixed slot before notifying. Balance backlog accounting on accept, refusal and close. A receive callback either copies a whole offered chain and frees it, or returns `ERR_MEM` without consuming it. Size the receive window to fit the largest admissible chain or retain one bounded chain with a cursor and explicit pool accounting. Never retry a permanently oversized chain. Return `tcp_recved` credit as space becomes available. Use copied writes, check segment and byte pressure, and resume after ACK or poll. Handle FIN, reset and timeout. An error callback has already lost its PCB. Detach handlers before retirement, retry a refused graceful close within a deadline and use a deliberate abort when necessary. Do not reference a PCB after successful close. In this pin, `tcp_listen_input` allocates a PCB before the accept callback and `tcp_alloc` can evict lower-priority sessions. Enforce the reserved headroom at admission before allocation, with a narrow experiment-only hook if required. Test pending handshakes alongside the worker.
* **UDP and IP.** Provide connected and unconnected datagrams, source address, broadcast opt-in, multicast join/leave and TTL, plus local IPv4, mask, gateway and DNS access. Reference count shared group membership per netif and generation. Preserve packet boundaries, expose truncation, drop and count overflow, release pbufs promptly and reject oversize sends. No arbitrary IP or Ethernet frame API is required for these operations.
* **TLS client.** Use native Mbed TLS with nonblocking BIO, required chain, identity, validity dates, SNI and the existing DER trust source. Use TLS 1.2 or newer as supported by the pin. Fail closed on missing trust or unset clock. Use verification flags for detail mapping. Test SAN and hostname cases against [RFC 9525](https://www.rfc-editor.org/rfc/rfc9525.html) and [TLS guidance](https://www.rfc-editor.org/rfc/rfc9325.html). Record any difference from V1 before promotion. On WANT_READ or WANT_WRITE keep the same unsent buffer, length and offset until a positive write. Verify errors, short writes and repeated cleanup. Measure each handshake step including allocations. No unverified fallback.
* **HTTP client.** Add `znet.request(method, url, headers=…, body=…)` for HTTP and HTTPS. Support GET, HEAD, POST, PUT, PATCH and DELETE. Expose status, bounded headers and streaming bodies including non-200 responses. Accept bytes or a declared-length upload writer. Generate Host, framing and connection headers internally. Validate names, lengths and control characters. No redirects, retries, automatic decompression or credential forwarding. Keep legacy GET behavior separate.
* **HTTP server.** Incrementally parse HTTP/1.1 origin-form requests. Require one valid Host. Validate CRLF, method, target, header count and size. Reject folded fields, conflicting or duplicate request lengths, transfer coding plus length, unsupported codings, overflow and premature EOF. Decode chunked input with bounded metadata. Never pass a partial malformed request as a second request. Generate lengths and status lines natively and enforce HEAD and bodyless response semantics. Default to closing after a response. Support bounded sequential keep-alive when requested. Respect [RFC 9112](https://www.rfc-editor.org/rfc/rfc9112.html). No automatic file serving, proxying or access to the settings volume.
* **WebSocket server.** Support inbound `ws://` text and binary for four clients. Validate the HTTP/1.1 GET upgrade, version 13, key, Host, Origin policy and selected subprotocol. Compute the accept value in native code. No compression or extensions. Carry already-read frame bytes across upgrade. Require client masking, send unmasked server frames, enforce lengths before allocation, reassemble bounded fragments, validate UTF-8 across fragments, process interleaved ping/pong and close, validate close codes and enforce a close deadline per [RFC 6455](https://www.rfc-editor.org/rfc/rfc6455.html). Automatic control replies run natively. Disconnect a persistently stalled peer without delaying others. An open AP and plain HTTP/WS provide no application authentication or confidentiality. Examples serve public demo data only.
* **Discovery.** Reuse the port's mDNS responder. Expose collision-aware hostname, service registration, bounded TXT, browse, resolve and withdrawal via the pinned DNS-SD API. Tie advertisements to live listeners. Publish only by explicit request. Start with one service per interface and expose capacity errors. Resolve PTR, SRV, TXT and A with expiry and a bounded result set. Withdraw on stop and address changes. Never publish IPC names, profile data or wearer identity automatically. `firmware/net/mdns_publish.c` (N74) holds the publish half: it renames the host name for one owner, registers one TCP service for one live N54 listener, renames on conflict up to eight times, and withdraws on owner release, interface epoch or VM reset. The pinned lwIP responder has no goodbye record, so peers drop a withdrawn service when its TTL expires, and `mdns_resp_remove_netif` leaves reply timers armed, so the module cancels them before it removes a netif it added. A pending truncated-question timer is cancelled through `experiment/netnative/patches/lwip-mdns-pending.patch` before service, host or netif responder state is released; the N74 host check applies that patch to a copy of the pinned tree and no image applies it yet. The port's own netif is never removed by it. `firmware/net/mdns_browse.c` (N75) holds the browse half: it starts one PTR search per owner for a validated service type, resolves each instance with a named ANY query (SRV and TXT) and its host with an A query into a bounded table of eight instances, keeps the SRV host and port, bounded TXT and IPv4 address in place, refreshes TTLs, removes PTR-expired or TTL 0 goodbye entries (SRV/TXT/A expiry clears that record), refuses a ninth instance with an overflow count, and stops every lwIP search and timer on cancel, interface epoch or netif address change and VM reset. Snapshots carry a sequence number that bumps only on visible changes. The N75 host check applies `experiment/netnative/patches/lwip-mdns-search.patch` (named instance ANY queries, host A search, per-record request matching) to a copy of the pin after `lwip-mdns-pending.patch`; no image applies either patch yet, and the stack that later enables browsing must size lwIP's `MDNS_MAX_REQUESTS` for one PTR request plus its instance and host resolution requests.
* **Optional portal.** The controlling app supplies the page. Bind an AP-only DNS responder and plain HTTP port 80 for that listener. Reserve both before enabling the option. Configure DHCP to advertise only the available local DNS service and renew affected leases or require rejoin. Handle local IPv4 landing and common HTTP connectivity probes with a fixed local destination. No external redirects, HTTPS interception, credential collection or Internet forwarding. Stop DNS and probe handling when the portal closes. Show the direct address, normally `http://192.168.4.1/`, including when the phone suppresses its captive browser. A normal browser is the fallback for persistent WebSockets. Do not advertise DHCP option 114 for this HTTP page. A standards-based CAPPORT API needs authenticated TLS.

Incoming HTTPS and WSS are a separate future milestone with certificate and key provisioning, key storage, rotation, trust UX and handshake capacity. Outbound WebSockets, NAT, a built-in provisioning page and blocking execution are outside this first delivery.

## Capacity and release criteria

**Four concurrently served clients** is the target in each mode. Association count, DHCP leases, browser connections and application peers are different counters. A shared server can have four WebSockets or a mix of TCP, HTTP and WebSocket peers. Four peers per listener without a global cap would oversubscribe the board. Allow a short-lived HTTP/probe slot even at four persistent peers. A fifth durable peer gets a bounded refusal without evicting existing sessions. Count stalled handshakes and partial requests. A second listener may share the same four-peer budget.

The initial values below are **experiment inputs**. Publish measured values with the build. No traffic rate, payload size or latency target was supplied.

| Budget | Starting experiment and decision |
| --- | --- |
| TCP | Compare stock with 10 active PCBs, 2 app listeners, aggregate pending admission of 2. Model 4 durable peers + 2 legacy HTTPS + 1 transient HTTP + 2 pending + 1 closing. Protect legacy capacity even when SYNs arrive before accept. Check lwIP allocation priority and backlog behavior with real stack tests. Keep normal clients out of reserved capacity. |
| UDP and name service | Try 8 UDP PCBs, reserve system demand first, offer up to 2 guest endpoints when available. Model DHCP, mDNS, DNS source ports and SNTP in station mode, DHCP, portal DNS and mDNS in AP mode. Bound guest DNS at one outstanding lookup until simultaneous resolver use is proven. |
| lwIP pressure | Measure 8,000 and 16,000 B heap configurations at fixed MSS first. Determine pbuf, segment, timeout and window settings together. Use a bounded pending chain per receiving stream with a shared pool ceiling, advance credit only on consumption and never hold a pbuf in Python. If the pool cannot sustain four stalled peers alongside V1, lower the receive window or copy into preallocated staging. |
| Application bytes | Start with 1 KiB receive + 1 KiB transmit per durable peer and 2 KiB per-peer scratch for HTTP headers **or** WebSocket reassembly. Four peers cost 16 KiB before descriptors, transient slots, UDP and lwIP. Offer 2 KiB complete WS messages, segment outgoing messages through the TX ring, queue at most one pending message per peer. Budget any extra retained payload explicitly. Start with two 1,200-byte packets per UDP endpoint. |
| HTTP | Start with 2 KiB headers, 24 fields, 256-byte target, 64 KiB streamed request body limit, 1 KiB one-shot reply, 5 s head deadline, 15 s body idle and 60 s absolute request deadline. Limit sequential keep-alive to eight requests or 15 s idle. Bound slow writes and WebSocket close separately. Keep legacy constants independent. |
| TLS and VM | Two existing TLS clients must still fit. The pin configures 16 KiB inbound and 4 KiB outbound TLS record content per connection, before handshake, certificate and allocator overhead. Account for tracked allocations, both stacks, GC, UI buffers and external PSRAM separately. Do not equate PSRAM capacity with interrupt-safe memory. |
| Flash | Build and measure a full new image after removing superseded frozen modules. Keep V1 unchanged, the 2 MiB partition fixed and all volume offsets intact. First try the 384 KiB free floor. If needed, set a separately justified, measured reserve for this image only. Preserve an enforced floor with boundary tests. Never enlarge the partition or weaken V1 checks. |

### Qualification

* Compare the same V1 workload on the old and new builds. Require identical user-visible events, terminal results, persisted data and request counts, including two verified transfers, full queues, Minutely and foreground replacement. Preserve offline recovery, input, display, time, power, USB and wake behavior. Identify divergences before promotion.
* Host fixtures use scripted drivers, the actual pinned raw lwIP core with a test netif, deterministic packet and time inputs, both C sanitizer builds, Rust tests and the pinned unix MicroPython port. Real TCP and TLS loopback tests supplement the deterministic cases. A host socket shim alone cannot qualify PCB pressure or callbacks.
* Retail AP test uses four distinct phones or equivalent physical clients, with open and protected runs. Check observed station limit, DHCP assignment, peer list, direct URL, portal fallback, multicast and discovery, then four persistent browser peers. LAN test adds both paced worker downloads, DNS and time. A four-connection test on one laptop cannot prove four associations.
* Proposed repeatable load is ten minutes at one 256-byte echo per second per peer, alternating text and binary, then simultaneous 2 KiB bursts. Freeze one receiver, exercise a fifth connection, and repeat 100 connect/close cycles. Require correct bytes and ordering, progress for healthy peers, no hidden rejoin, no repeated GET and no growing resource count after close timeouts and GC. Report delivery latency, input-to-display time, poll and radio-service gaps, stack minima, per-pool peaks, GC and allocation failures. Compare to V1 on the same board. Flag any new stall over 100 ms for investigation before promotion.
* If four AP associations fail on the pinned radio, record the actual limit, firmware and client evidence. Do not market four AP clients based on a LAN result. Keep the release decision open and offer the LAN path while the AP limit is resolved.
