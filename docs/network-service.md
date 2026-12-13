# Network service and worker events (P07)

Task P07 in the [V1 plan](v1-implementation-plan.md#1-reference-build-and-lifecycle-experiment) puts the vendor CYW43, lwIP and mbedTLS stack behind one service. The badge owns the station association. Each guest instance owns its HTTPS transfers and hears about them through supervisor events tagged with its generation. The service validates the certificate chain and host name against the badge clock, enforces deadlines and streams through a bounded buffer. It never resends a request on its own; it rejoins the network after an outage (HF11).

The code lives in [`experiment/network-service/`](../experiment/network-service). It extends the [P04 threaded VM image](threaded-vm.md) and changes nothing P04 builds. The P07 image adds one patch to the pinned vendor tree, described under [Non-blocking send](#non-blocking-send). The [P06 fixture](paced-transfer-fixture.md) is the server for every test.

| File | Role |
| --- | --- |
| `zeniba_net.py` | The service: association state, transfer table, ring buffers, event delivery. Runs unchanged under MicroPython and CPython. |
| `zeniba_net_device.py` | The badge port: `network.WLAN`, non-blocking `socket`, `tls`, `time.gmtime()`. |
| `c/zeniba_dns.c`, `c/modzeniba_net.c` | `_zeniba_net`, a non-blocking wrapper of lwIP `dns_gethostbyname()`. |
| `c/zeniba_scan.c`, `zeniba_wifiscan.py` | The non-blocking Wi-Fi scan in `_zeniba_net` and its optional helper (task SET05, [Wi-Fi scan](wifi-scan.md)). |
| `c/modlwip-nonblocking-send.patch` | Makes a non-blocking lwIP TCP send return `EAGAIN` under queue pressure instead of waiting. |
| `zeniba_net_cases.py` | The acceptance cases. The same code runs on the badge and on the host. |
| `zeniba_net_experiment.py`, `main.py` | The badge experiment, run at boot. |
| `test/` | Host tests: DNS table, patched `lwip_tcp_send()`, service unit tests, fixture cases under CPython and under the MicroPython unix port. |
| `audit.py` | Artifact checks of the built image against the P04 image. |

## Commands

From the repository root:

```sh
nix build .#tufty2350-p07-experiment
nix build .#checks.x86_64-linux.tufty2350-p07-experiment
nix build .#checks.x86_64-linux.network-service-tests
nix flake check
```

The first builds the image into `result/`: `zenibaos-p07-experiment.uf2`, the ELF, its link map and disassembly. The second runs `audit.py` on it. The third runs the host tests. `nix build` without an attribute still builds the LED image, and `tufty2350-p04-experiment` is unchanged.

To run the host tests directly, enter `nix develop` and add a MicroPython unix binary to `PATH` for the device-port test, which is skipped otherwise:

```sh
cd experiment/network-service
python3 -m unittest discover -s test -v
```

## Threading model

The service is system code on core 0. Only `Service.poll()`, `join()`, `leave()` and `shutdown()` touch the radio, sockets or TLS objects, and system code calls them between the adapter's `run()` calls. Guests normally run on core 1. Their calls (`open()`, `Transfer.readinto()`, `Transfer.close()`) take the service lock, change Python state and return. They never block on the network and never touch a socket.

`poll()` makes one non-blocking step for the link and for every transfer. The badge experiment calls it every 10 ms between dispatcher runs. The longest step is reported as `poll_max_us`.

### Non-blocking send

The pinned `extmod/modlwip.c` has one path where a non-blocking socket blocks. When `tcp_write()` returns `ERR_MEM` while the send buffer still has room (the segment queue or pbuf pool is exhausted), `lwip_tcp_send()` retries up to 200 times with a 50 ms sleep, whatever the socket's timeout. On core 0 that is up to 10 s inside one `poll()`, during the TLS handshake or the request write, and every other transfer and deadline waits with it.

`c/modlwip-nonblocking-send.patch` changes only that loop. After the failed `tcp_write()` and a successful `tcp_output()`, a socket with timeout 0 leaves with `EAGAIN`, the same result as a full send buffer. modtls turns it into `WANT_WRITE`, the TLS `write()` returns `None`, and the service tries the same bytes at its next `poll()`. Blocking and timed sockets keep the vendor loop unchanged. The image build applies the patch and fails if it does not apply. `host_lwip_send` runs the patched function cut from the same patched file, and the audit checks the linked instructions.

DNS needed its own module because the pinned `socket.getaddrinfo()` spins in `poll_sockets()` until lwIP answers, which can last the whole lwIP retry schedule. `_zeniba_net` starts `dns_gethostbyname()` and lets the service poll a four-entry table instead. A token carries the table index and a 16-bit sequence number. A late lwIP callback for a cancelled or reused entry changes nothing and counts as `late`. `_zeniba_net.init()` forgets the requests of an earlier VM and cancels any [Wi-Fi scan](wifi-scan.md). Every table access holds the lwIP lock. The connect step passes the resolved numeric address to `getaddrinfo()`, which lwIP parses without a query.

## Association

`Service.configure(config, ca_der)` takes the station credentials and the DER trust anchor and keeps them in memory. `join()` starts an association and returns. `poll()` moves the link through `off`, `joining`, `up`, `failed` (join did not finish within the timeout or the driver reported failure) and `lost` (was up, went down). From `lost` or `failed` the link goes back to `up` as soon as the driver reports it up, without a join and without moving `joins` or `link_lost`. Radio power saving is off unless system code calls `set_power_save(True)`, so radio servicing gaps stay measurable on the bench.

The association belongs to the badge. Only system code may call `join()` and `leave()`, and no guest stop or transfer end changes it. A transfer that needs the link while it is down ends with `link`. A transfer opened while the badge is still joining waits in `wait-link` until the link is up or its deadline passes. A transfer that ended with `link` stays ended; nothing is sent twice.

The service joins again by itself (HF11). While the link is `lost` or `failed`, the service is configured and system code has not called `leave()` or `shutdown()` since its last `join()`, `poll()` starts a new join after a pause: 5 s, 15 s, 30 s, then every 60 s (`RETRY_PAUSES_MS`). Each pause counts from the moment the link entered `lost` or `failed`, so from the end of the previous attempt. The sequence starts over once the link is `up`. A retry calls `port.leave()` right before it joins, then joins like `join()`: the link is `joining`, so a new transfer waits in `wait-link` until its own deadline, `joins` moves, and the 30 s deadline applies. A retry that reaches its deadline goes to `failed` without calling `port.leave()`, so the driver's own recovery keeps running until the next retry. A first `join()` that times out still leaves the radio. If the port raises during a retry, the attempt counts as failed, the link is `failed`, the next pause applies, and the same `poll()` still steps the transfers. A wrong key is retried on the same schedule, because the device port cannot tell it from a missing access point. `stats["retries"]` counts the retries started. Sleep and USB disk mode shut the service down and wake builds a new one; a `zeniba_wifi` reconnect that fails calls `leave()` first, and one with no network selected turns the link `off`, so neither is retried.

SET03 adds what the Wi-Fi settings screen needs ([network configuration](network-config.md#trial-joins-and-status)):

- `join(timeout_ms, once=True)` is a single attempt. If it fails or times out, the service leaves the radio as after `leave()` and never retries it. Once the link has been up, a later loss is retried like any other.
- After a `leave()`, a join counts the link as up only once the port has reported it down since the join started. CYW43's `disconnect()` returns before the driver drops the link, so without this the old association could pass for the new one. A link that never drops ends the join at its deadline. A join that followed no `leave()` is unchanged.
- `failure` names why the last join ended in `failed`, from the port's `join_status()` when it has one: `rejected` (CYW43 -3; the key may be wrong, which the driver cannot confirm), `not-found` (-2), `failed` (-1), `no-address` (timed out with status 2), `timeout`, or `radio` (a retry's port call raised). A new join clears it.
- `network()` is the configured SSID, `details()` the signal and address while the link is up (`None` each when the port lacks `rssi()` or `ip()`), and `live_transfers()` the transfers that have neither ended nor been closed.
- `set_power_save(on)` switches CYW43 power saving (`PM_POWERSAVE`) at once and for every later join. It is off by default.

The badge port's `leave()` also releases the DHCP lease after `disconnect()` and starts DHCP again, so lwIP does not keep the old network's address into the next association. Ports without the optional methods (`join_status`, `rssi`, `ip`, `set_power_save`), such as the test ports of other tasks, keep working.

## Transfers

```python
t = svc.open("https://host[:port]/path", buffer=2048, deadline_ms=60000, idle_ms=15000)
n = t.readinto(buf)   # bytes copied, 0 when nothing is waiting
t.close()             # cancel if running, then forget the handle
t.status, t.header("content-length"), t.result()
```

`open()` queues one HTTP/1.1 GET with `Connection: close` and `Accept-Encoding: identity`. The owner is the calling instance, `(slot, generation)` from `_zeniba.current()`. System code must name an owner, either an instance or `zeniba_net.SYSTEM` for a transfer it polls with `result()`. An instance cannot open on behalf of another, and `readinto()` or `close()` from another instance raises `NetError`.

`open()` validates its arguments synchronously. A bad URL, buffer size or deadline raises `ValueError`. A full table raises `NetError`. Neither creates a transfer. Only `https://` URLs with a DNS name or IPv4 address are accepted, up to 256 characters.

Each transfer then moves through `new`, `wait-link`, `resolving`, `connecting`, `handshake`, `head`, `body` and `drain` and ends once. At most one DNS request and one socket exist per transfer at any time.

| Limit | Value |
| --- | --- |
| Transfers, all instances | 2, each with one TLS session |
| Transfers per owner | 2 |
| Buffer per transfer | 256 to 8192 bytes, default 2048 |
| Response head | 2048 bytes. `header()` keeps 16 headers with values cut to 128 bytes; framing is decided before that cut |
| Overall deadline | up to 600 s, default 60 s |
| Idle deadline | up to the overall deadline, default 15 s |
| TLS read per poll step | 512 bytes |

### Streaming and backpressure

Body bytes go into a ring buffer of the requested size. `poll()` reads from TLS only as much as the ring has room for. When it is full, the service stops reading, and the bytes wait in mbedTLS and lwIP until TCP flow control slows the server. The owner gets one `READABLE` event when bytes arrive, and another only after it has called `readinto()`. The service therefore never queues more than one `READABLE` per transfer.

The idle deadline counts only time the service spends waiting on the network. A full ring or the `drain` phase waits on the owner, which only the overall deadline bounds. The response must carry `Content-Length`, or `Transfer-Encoding: chunked` alone on an HTTP/1.1 status line. A chunked body is decoded in the service and pushed into the same ring under the same backpressure, so only chunk data reaches `readinto()`. Chunk extensions and trailer fields are ignored. Three limits bound decoding: a chunk-size line of at most 64 bytes, a trailer section of at most 512 bytes including the CRLFs, and at most 0x3FFFFFFF decoded bytes, decided from the size line before any data arrives. The service checks the whole head byte by byte before it reads the status code or any field. Lines end only at CRLF, so a lone CR or LF cannot start a hidden `Content-Length` or `Transfer-Encoding` that another parser would honour. That check also runs before the status code, so a 404 with a lone LF in a header ends with `protocol`, not `http`. The service reads framing from every header line before it stores the capped copy that `header()` returns, so a header past the 16th or a value past 128 bytes still counts. The response ends with `protocol` when:

| Detail | Reason |
| --- | --- |
| 1 | The head is longer than 2048 bytes |
| 2 | A byte in the status line or a header line other than visible ASCII, space or tab: a lone CR or LF, NUL, another control, DEL or any byte above 0x7E |
| 3 | The status line does not start with `HTTP/1.0 ` or `HTTP/1.1 ` |
| 4 | The status code is not three digits followed by the end of the line or one space, for example `+200`, `2000` or a tab after `200` |
| 5 | A header line has no name, a space before the colon or a folded continuation |
| 6 | A `Transfer-Encoding` other than a single `chunked` on HTTP/1.1 |
| 7 | A `Content-Encoding` other than `identity` |
| 8 | Neither `Content-Length` nor `Transfer-Encoding: chunked` |
| 9 | A `Content-Length` value that is not 1 to 10 ASCII digits, such as `3, 3`, `+3` or `-1` |
| 10 | Two `Content-Length` values that differ, for example `9` and `3` |
| 11 | `Transfer-Encoding: chunked` together with `Content-Length`, in either order |
| 12 | A chunk-size line that is not hex, is empty, ends in a bare LF or carries a control byte |
| 13 | A chunk-size line longer than 64 bytes, CRLF excluded |
| 14 | Chunk data not followed by CRLF |
| 15 | A trailer section over 512 bytes including the CRLFs, a trailer line ending in a bare LF, or a control byte in it |
| 16 | More than 0x3FFFFFFF decoded bytes, decided from the size line |

Repeated identical `Content-Length` lines are accepted. A body shorter than `Content-Length` ends with `truncated`, never `ok`. When all bytes are in the ring, the service closes the socket and the transfer stays in `drain` until the owner has read them, then ends with `ok`.

### Certificates and the clock

Before it opens a socket, the service checks that `time.gmtime()` reports a year of 2025 or later. The stock firmware resets the always-on timer to 2021 on every hard reset, so an earlier year means the wearer has not set the clock. The transfer then ends with `clock`, and no request reaches the network.

The TLS context uses `CERT_REQUIRED` with the provisioned DER anchor as the only trust root. `server_hostname` sets SNI and the name mbedTLS checks against the certificate. mbedTLS reads the same always-on timer for validity. The port maps its verify failures to `cert-name`, `cert-time` or `cert-chain`. With the service's own clock check disabled (`check_clock=False`, used only by the experiment), an unset clock must still fail the handshake with `cert-time`.

### Terminal codes and events

Every transfer ends exactly once, through one function that releases the DNS entry, the socket, the TLS object and the ring, and records the code. `stats["double_end"]` counts any second attempt and must stay 0.

The service closes the TLS object and then the TCP socket it saved at connect. Closing TLS normally closes the socket too, but when an asynchronous handshake fails (for example a certificate rejected inside `write()`), the pinned modtls clears its socket reference before it raises, and its `close()` no longer reaches the socket. The second close releases it. Both closes are idempotent in lwIP and in the unix port. `sockets_open` drops once per socket, and a `close()` that raises is counted in `close_errors` without stopping the release.

`Transfer.close()` is idempotent. Only the first call on a handle the service still holds puts it on the close queue, and core 0 removes a handle from that queue whenever it removes it from the table. The queue therefore never holds more than two entries, however often or in whatever order the worker and core 0 run.

| Code | Name | Meaning | Detail |
| --- | --- | --- | --- |
| 0 | `ok` | All body bytes delivered to the owner: every `Content-Length` byte, or every chunk up to the terminating chunk | byte count |
| 1 | `clock` | Clock before 2025, nothing sent | year |
| 2 | `link` | No association when needed, or it was lost | link state |
| 3 | `dns` | Lookup failed | lwIP or table error |
| 4 | `connect` | TCP connect failed | errno |
| 5 | `cert-chain` | Chain does not lead to the trust anchor | |
| 6 | `cert-name` | Certificate does not name the host | |
| 7 | `cert-time` | Certificate not valid at the badge clock | |
| 8 | `tls` | Other handshake or record failure | mbedTLS error |
| 9 | `timeout` | Overall or idle deadline passed | phase |
| 10 | `protocol` | Malformed or unsupported response | reason |
| 11 | `http` | Status other than 200 | status |
| 12 | `truncated` | Connection ended early, including EOF before the terminating chunk | bytes received |
| 13 | `io` | Socket error after the handshake | errno |
| 14 | `cancelled` | The owner called `close()` | |
| 15 | `stopped` | The owner instance stopped | |
| 16 | `shutdown` | System code shut the service down | |

The owner receives two event kinds through `_zeniba.post()`, addressed to its exact `(slot, generation)`:

| Kind | Argument |
| --- | --- |
| `EV_READABLE` 0x4E01 | transfer ID |
| `EV_END` 0x4E02 | transfer ID in bits 15 to 0, terminal code in bits 23 to 16 |

Codes 14 to 16 send no event, because the owner either caused the end or no longer exists. Every other code sends exactly one `EV_END`. A full queue (`ERR_FULL`) is retried at the next poll and never dropped. A stale or stopping target ends a running transfer silently with `stopped` and forgets an ended one. When system code sees a stopped notice, it calls `instance_stopped(slot, generation)`, which ends and forgets that instance's transfers. `poll()` also compares each owner with `_zeniba.occupant()`, so a missed notice cannot keep a handle alive. Transfer IDs are 16-bit and unique among live transfers. A replacement instance in the same slot has a new generation and never receives the old instance's events.

### No hidden retries

The service sends each request at most once. It never resends a request, follows a redirect or reopens a transfer after a failure. The association is rejoined after an outage ([Association](#association)), but a transfer that ended is not retried. Any retry is the owner's decision and appears to the server as a new request. The cases check the fixture's request count for every case that reached HTTP.

## Tests

`network-service-tests` runs three groups.

- `host_dns` builds `zeniba_dns.c` against a scripted lwIP stub at `-O0` and `-O2` with AddressSanitizer and UBSan. It covers cached answers, pending lookups, failures, table exhaustion, cancel followed by a late callback, reuse of an entry while lwIP still holds the old request, stale tokens and malformed names.
- `host_lwip_send` builds `lwip_tcp_send()` cut from the pinned `modlwip.c` with the P07 patch applied, against a scripted lwIP, at `-O0` and `-O2` with the same sanitizers. Under `ERR_MEM` a non-blocking socket returns `EAGAIN` after one `tcp_write()` and no sleep, then sends the same bytes once the pressure is gone. A full send buffer, an output error and a socket error are reported as before. Blocking and timed sockets still wait in 50 ms steps, up to 200. The unpatched function fails the first case.
- `test_service.py` drives the service with a scripted port and supervisor: drain before `ok`, `END` surviving a full queue, backpressure, ring wraparound, truncation, I/O errors, HTTP errors, an empty body, an unset clock, DNS and connect failures, both deadlines, a full buffer that is not idle, link loss while waiting and while running, join timeout, stopped owners in every phase, stale posts, cancel, limits, owner checks, ID reuse, system-owned transfers and shutdown. Regressions for the review fixes: a transfer under send pressure gets one send attempt per poll and ends at its idle or overall deadline while a second transfer completes; a failed asynchronous handshake still closes the TCP socket; conflicting, malformed and capped framing headers, including `9` then `3` with a three-byte body; a lone CR or LF hiding a second `Content-Length` or a `Transfer-Encoding` in a header value or the status line, other control and non-ASCII bytes, and malformed status lines such as `HTTP/1.abc +200 OK`, each ending with one `protocol` END, no `READABLE`, nothing delivered or stored and the socket closed, also when the head arrives a byte at a time; valid heads (`HTTP/1.0`, no reason phrase, tabs in values) fed a byte at a time and followed by a body that fills the ring; repeated close, close after removal, removal after close and a worker thread closing while core 0 polls, with the close queue never above two. The chunked transfer-coding tests cover a body whose SHA-256 matches its header, ignored extensions and accepted trailers, bad size lines and the 64-byte size line limit, a missing CRLF after chunk data, EOF before the terminating chunk, the trailer and total-size limits, accepted and rejected `Transfer-Encoding` codings, backpressure with a full ring, and one END with the socket released on every error path. `SingleAttemptTests` (SET03) cover a single attempt that fails with each driver status or times out and is never retried, an ordinary join that is still retried, a single attempt that succeeded and is retried after a loss, a link still up after `leave()` that does not count until it has dropped and that ends the join at its deadline if it never drops, the first join without `leave()` unchanged, `details()`, `network()` and `live_transfers()`, power saving on and off with and without port support, and a retry that raises reported as `radio`.
- `test_fixture_cases.py` starts three P06 servers on loopback, one per certificate variant, and runs `zeniba_net_cases.py` with CPython's `ssl` module. It runs once with callbacks on the polling thread and once on a second thread, as on core 1. Extra cases kill the server mid-body (`truncated`), connect to a closed port (`connect`), resolve an unknown name (`dns`), request a missing path (`http` 404) and fail the join (`link`). The fixture logs confirm one request per case that reached HTTP, none for the clock and certificate cases, and a `tls_error` on both bad-certificate servers.
- `test_micropython_port.py` runs the same cases under the MicroPython 1.29 unix port with `zeniba_net_device.Port` unchanged. Its socket, `select` and `tls` calls are real, so the certificate failures come from mbedTLS's verify path as on the badge. Only `network` and `_zeniba_net` are stand-ins. The unix port's mbedTLS reads the host clock, so this run cannot check `clock-unset-tls`. This run adds `cert-wrong-host-tcp-closed`, `cert-untrusted-tcp-closed` and `all-tcp-closed`: every TCP socket the port created reports `fileno() == -1`, so the close reached the operating system. A second run, `mpy_head.py`, feeds 14 heads straight to the head parser under the same binary: valid heads, lone CR and LF, NUL, non-ASCII, bad versions and bad status codes.

### Acceptance cases

`zeniba_net_cases.py` runs these against the fixture in order. Each spawns a fresh worker generation, records every event it receives and checks the fixture's request count through a system-owned transfer.

| Case | What happens | Passes when |
| --- | --- | --- |
| `join` | Station association | Link up within 30 s |
| `good` | 65,536-byte paced body, 1 KiB ring, 256-byte reads | One `ok` END, 65,536 bytes, SHA-256 matches the manifest and the response header, ring peak at most 1 KiB, handles released, server count 1 |
| `chunked` | The same body with `framing=chunked`: 100-byte HTTP chunks, smaller than the service's 512-byte read step | One `ok` END, byte count and digests as in `good`, ring peak at most 1 KiB, handles released, server count 1 |
| `clock` | Clock set to 2021 | One `clock` END, server count 0. On the badge, also with the service check off: one `cert-time` END, server count 0 |
| `cert-wrong-host` | Server presents a certificate for `wrong-host.invalid` | One `cert-name` END, no bytes, handles released, no request |
| `cert-untrusted` | Server certificate from an unprovisioned CA | One `cert-chain` END, as above |
| `idle-deadline` | 1 s idle deadline against a 4 s first-chunk pause | One `timeout` END after the first chunk, server count 1 |
| `cancel` | Owner closes after the first bytes | No END, one `cancelled`, handles released, server count 1 |
| `stopped-worker` | Worker holds bytes unread and is stopped mid-transfer, a new worker takes the slot | Old instance gets no END, the replacement gets no network events but keeps receiving ticks, one `stopped`, handles released, server count 1 |
| `link-drop` | Association left at the port after the first bytes, then rejoined; the service may rejoin by itself first | One `link` END with fewer than 65,536 bytes, handles released, rejoin succeeds, server count 1 |
| final | | `double_end` 0, no transfer, socket or DNS entry open |

On the badge the experiment adds `dns-released` (no `_zeniba_net` entry in use) and `adapter-clean` (no rejected acknowledgements or lock violations in P04's adapter).

## Static evidence

`audit.py` checks the built image without running it.

- The UF2 names the P07 experiment and ends below the ROMFS partition. The ELF keeps P04's soft-float flags.
- The `_zeniba_net` symbols, the P04 wrapper symbols and all six frozen modules are linked. The board name is the P07 one.
- In the link map, `zeniba_dns.c` reaches lwIP only through `dns_gethostbyname`, the lwIP lock and `ipaddr_ntoa_r`, and only `modzeniba_net.c` calls the table. `gc.c` and `modgc.c` still reach P04's `__wrap_gc_collect`, and nothing references the port's `gc_collect`.
- All 116 functions that the P04 adapter pattern matches, `main()` and the P05 loader's `zeniba_import` among them, have the same normalized instructions as in the P04 image. The comparison ignores addresses and the immediates of literal loads, address arithmetic and `movw`/`movt`, which shift when P07 adds code and qstrs. Every other immediate must match, `mov.w` included. One instruction is the exception. P07's extra qstrs move `__path__` from qstr 879 to 880, and `zeniba_import` loads it for `mp_load_method_maybe()` with `movw r1, #879` in the P04 image and `mov.w r1, #880` in the P07 image, because 880 fits a Thumb-2 modified immediate. The audit reads each image's number for `__path__` from its qstr pools in the ELF, starting at `mp_qstr_const_pool`, and compares a `movw` or `mov.w` into `r1` by name only when its immediate is that number and the next call, with no other use of `r1` in between, is `mp_load_method_maybe()`. It requires that load once in each image. `test/test_audit.py` checks that a changed unrelated immediate, a different number or another callee still counts as a difference.
- `lwip_tcp_send()` differs from P04 only where the patch says. It calls `tcp_write`, `tcp_output` and `mp_hal_delay_ms` as often as in P04, and between the first `tcp_output()` call and the 50 ms wait it tests the socket timeout and branches out.
- P07 adds at most 1,024 bytes of static SRAM. Built on the runtime with the P05 loader, it added 288 (`.data` +152, `.bss` +136), 952 bytes of `.text` and 22,696 bytes of `.rodata`, mostly frozen bytecode, and the UF2 ended at `0x1015ec1c`. The digests of that build are in [per-instance loader](instance-loader.md#static-evidence). With the Wi-Fi scan of SET05 it adds 984 bytes (`.data` +152, `.bss` +832), 3,064 bytes of `.text` and 29,432 bytes of `.rodata`, and the UF2 ends at `0x10162abc`. The `.rodata` figure includes the service changes since the P05 build, SET03's among them. [Wi-Fi scan](wifi-scan.md#tests) lists the audit's scan checks.

The build also fails if the patch to `modlwip.c` does not apply, or if the pinned vendor tree stops providing the calls the device port relies on: mbedTLS hostname and `VERIFY_REQUIRED` setup in `modtls_mbedtls.c`, the RTC time source in the rp2 mbedTLS configuration, non-blocking lwIP sockets, the lwIP lock with PendSV suspension, `dns_gethostbyname()` and CYW43 networking.

## Test provisioning

Credentials and the trust anchor never enter the repository or the image. The experiment reads them from the badge's filesystem at boot:

```json
{"ssid": "...", "key": "...", "host": "zeniba-fixture.test",
 "ports": {"good": 8443, "wrong-host": 8444, "untrusted": 8445},
 "ca": "/zeniba-ca.der"}
```

Save this as `/zeniba-net.json` and copy the fixture's `ca.der` to `/zeniba-ca.der`. Use a throwaway test network. Without the file, the experiment prints `RESULT SKIP` and leaves the radio off. The log shows only the fixture host name and ports. Delete both files after the bench.

`host` must be a DNS name the test network's resolver answers with the fixture host's address, and the same name must be in the `good` certificate (`certs --hostname`). lwIP does not resolve mDNS names. An IPv4 literal skips DNS, but whether the pinned mbedTLS matches it against an IP address SAN is untested.

## Bench procedure

The procedure needs a retail Tufty 2350 on stock 3.1.1, a USB data cable, a Linux host with this repository and a 2.4 GHz test network shared by both. Run it only with the maintainer's explicit approval to flash that badge.

1. Build the image and record its digest:
   ```sh
   nix build .#tufty2350-p07-experiment
   sha256sum result/zenibaos-p07-experiment.uf2
   ```
2. On the host, inside `nix develop`, create certificates for the fixture name and start one server per variant:
   ```sh
   python3 tools/paced-fixture/fixture.py certs --hostname zeniba-fixture.test
   python3 tools/paced-fixture/fixture.py serve --variant good --port 8443 --log p07-good.jsonl
   python3 tools/paced-fixture/fixture.py serve --variant wrong-host --port 8444 --log p07-wrong-host.jsonl
   python3 tools/paced-fixture/fixture.py serve --variant untrusted --port 8445 --log p07-untrusted.jsonl
   ```
3. Back up the badge's files. Double-tap RESET to open the `TUFTY` drive, copy everything, then add `zeniba-net.json` and `zeniba-ca.der` as described above.
4. Set both badge clocks with `fixture.py rtc` (see [Setting the Tufty clocks](paced-transfer-fixture.md#setting-the-tufty-clocks)). The `clock` case moves the always-on timer to 2021 and restores it afterwards. It does not touch the PCF85063A.
5. Hold HOME (BOOT), press RESET and copy `result/zenibaos-p07-experiment.uf2` to the `RP2350` drive.
6. Capture the console:
   ```sh
   nix shell nixpkgs#mpremote -c mpremote connect /dev/ttyACM0 repl --capture p07-run1.log
   ```
   Press Ctrl-D for a soft reset. The run prints `P07 <ms> ms CHECK ...` lines, `STAT` lines and `RESULT PASS n/n checks passed` or the failed checks. Repeat twice more, then once after a cold boot. Set the clocks again first if the always-on timer reset.
7. Delete the provisioning files and restore the stock firmware as in the [P04 procedure](threaded-vm.md#bench-procedure).

Record for each run: firmware commit and UF2 digest, soft or cold boot, the full log and the three fixture logs. In the fixture logs, each request ID of the run must appear exactly once in a `request` event on the `good` server and never in `repeat_detected`, and the `good` case's `complete` event must carry the expected digest. Report `join_ms`, `poll_max_us`, `max_callback_us`, `buffer_peak`, `sockets_peak`, `heap_peak_used` and `mem_free`. Remove Wi-Fi details before sharing a log.

## Open hardware gates

No part of P07 has run on a badge yet. The host runs prove the service logic against real TLS stacks, including the device port under mbedTLS. They cannot show these, which need the bench:

- CYW43 association, loss and rejoin timing, and `WLAN.status()` codes during a real drop. Session 2 (H7.06) saw the driver rejoin by itself 8 s after a 60 s outage (`WLAN.status()` 3) and give up after an 81 s one (`WLAN.status()` -2). In [session 3](evidence/v1-hw-session-3.md), the service recovered after 60 s and 180 s outages and an offline boot. A fresh request succeeded in all three cases.
- lwIP DNS through `_zeniba_net` against a real resolver, and late callbacks after cancel.
- mbedTLS rejecting the certificate on an unset badge clock (`clock-unset-tls`).
- How long a TLS handshake step blocks core 0 inside `poll()`, and its effect on worker dispatch and radio servicing.
- Heap use of two concurrent TLS sessions in the GC heap.

P08 runs the full lifecycle matrix on top of this image.

## Known limits

- The handshake runs inside the first `send()`. mbedTLS performs each handshake step synchronously, so one `poll()` can take as long as one ECDSA operation. Only the bench can say how long that is.
- Two TLS sessions at once is a guess at what the heap holds. P08 measures it.
- Only HTTPS GET with `Content-Length` or `Transfer-Encoding: chunked` is supported. No redirects, compression, IPv6 or client certificates.
- One trust anchor, held in memory. The [saved network configuration](network-config.md) (S06) stores the station credentials in `/system/wifi.json` and adds an explicit reconnect on top of `leave()` and `join()`. This page's service is unchanged by it.
- The service runs in the system code of this experiment. Without a callback it delivers through `_zeniba.post()`. P08 added the operation-handle path: `open(..., callback=cb)` takes a `listen()` handle for the calling instance, `poll()` completes it with `signal()`, and a stale handle ends the transfer silently as a stale post does. The [lifecycle gate notes](lifecycle-gate.md#network-events-through-operation-handles) describe it. Neither path adds a hook to the shared runtime.
