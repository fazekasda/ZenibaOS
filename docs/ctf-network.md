# CTF networking image (CTF11)

This page answers whether the native networking image can carry an HTTP server
for the [CTF](ctf.md) within its flash reserve, and what is left of SRAM. It covers the
image `tufty2350-ctf`: the native networking candidate (`tufty2350-netnative`)
with the HTTP server and the transport behind it. The image has no radio
binding, WebSocket, mDNS, portal or discovery code. The radio is CTF12.
CTF20 then reduced its flash. [ctf-flash.md](ctf-flash.md) has the steps, what
was left out and the rule for later changes.

Nothing here was measured on a badge.

## Answer

- **Flash: it fits.** The image leaves 487,776 bytes free, 160,096 more than the
  reserve of 327,680 bytes (320 KiB). As CTF11 delivered it, it was 55,140 bytes
  short. With the radio parts of CTF12, the CTF store and the mailbox, about
  116,000 bytes above the reserve are expected to remain. See
  [ctf-flash.md](ctf-flash.md#result).
- **SRAM: 173,676 bytes are not taken by static data,** 47,568 fewer than in the
  networking candidate. The linker calls this range the GC heap. On a badge with
  PSRAM the Python heap is in PSRAM instead and this range is only the fallback,
  so apps do not lose these bytes. The runtime heap has not been measured.
- **No image had a production HTTP transport.** The full image links the server
  code, but nothing binds it to TCP, so `znet.http_listen()` always raises
  `OSError(ENODEV)` there. This image adds that transport. It serves real TCP
  clients in the host tests.

## Figures

Measured from the linked image by `experiment/netnative/audit.py --ctf`, which
pins each value in `CTF_PINS`. A different value fails the check.

| Figure | `tufty2350-ctf` | `tufty2350-netnative` | Difference |
| --- | --- | --- | --- |
| Firmware use | 1,609,376 B | 1,760,220 B | -150,844 B |
| Free in the 2 MiB partition | 487,776 B | 336,932 B | +150,844 B |
| Distance to the 327,680 B reserve | +160,096 B | +9,252 B | +150,844 B |
| Static SRAM | 338,320 B | 290,752 B | +47,568 B |
| SRAM GC heap range (linker symbols) | 173,676 B | 221,244 B | -47,568 B |
| HTTP server static SRAM | 43,888 B | 0 | +43,888 B |
| HTTP transport static SRAM | 3,664 B | 0 | +3,664 B |

UF2 SHA-256:
`e15e9ab04e09b625cb372b92a437513b1b46492989c5916339ac4adcf75749d5`.

The image names itself `Pimoroni Tufty 2350 (ZenibaOS CTF)`, version
`bw-1.29.0-gc-zenibaos-ctf`, and its files are `zenibaos-ctf.*`. The V1
candidate, the networking candidate and the full image keep the digests in
[network-native-reference.md](network-native-reference.md#images).

### Where the added bytes are

Flash of the CTF11 image, before the reductions, from the link maps of the two
images, by object file:

| Object | Bytes |
| --- | --- |
| Rust library: request parser, sessions, reply writer | 28,079 |
| Load image of the Rust session table (`.data`) | 22,264 |
| `znet_http_server.c` | 9,435 |
| `tcp_listen.c` | 1,716 |
| `znet_http_lwip.c`, the transport | 2,354 |
| `tcp_rx.c`, names, argument tables and the rest | about 730 |

The parts do not add up exactly to the image difference because of alignment.

The session table is 22,264 bytes of SRAM that started almost entirely as zeros.
Six bytes of its initial value were not zero, and these put the whole table into
`.data`, so flash held a copy of it. CTF20 moved it to `.bss`.

SRAM: the Rust session table takes 22,264 bytes and `znet_http_server.c` takes
21,584, mostly the per-peer read, body and send buffers. The transport takes
3,664.

### Largest parts of the CTF11 image

| Part | Flash |
| --- | --- |
| Frozen Python modules | 284,499 B |
| CYW43 driver with the radio's own firmware | 240,516 B |
| Rust library | 169,634 B |
| Mbed TLS | about 119,000 B |
| Stock lwIP PPP | about 18,700 B |
| IPv6 | about 12,900 B |
| Stock lwIP mDNS responder | about 11,000 B |

### Reductions

CTF20 applied the session table in `.bss` and a Rust library built for size, and
left out 48 frozen Python modules. [ctf-flash.md](ctf-flash.md) has the measured
steps and the savings of what could still go, such as stock PPP, the stock mDNS
responder and IPv6. The reserve did not change.

## Radio estimate

This is CTF11's estimate for the image before its reductions. With the size
build the radio parts take 21,408 bytes, and the image with them stays 138,688
bytes above the reserve ([ctf-flash.md](ctf-flash.md#result)).

It comes from a throwaway local link, not from object sizes alone. The link
added these parts to the image, with calls to the lifecycle's boot, poll, quiesce
and VM reset so the linker keeps them:

- `ap.c`, the seven `znet_radio*.c` files and `znet_saved_join.c`
- the Rust claim and mode rules (`--cfg zeniba_radio_ffi`)
- the N50 DHCP server patch, with the driver's own DHCP start removed

| Throwaway build | Firmware use | Added flash | Added static SRAM |
| --- | --- | --- | --- |
| Radio parts | 1,849,084 B | 24,472 B | 1,828 B |
| Radio parts and the WLAN aliases (`znet_wlan.c`) | 1,855,260 B | 30,648 B | 2,008 B |

By object, the radio parts are 9,256 bytes of Rust, about 11,300 of
`znet_radio*.c`, 948 of `ap.c`, 422 more in the DHCP server and about 2,700 of
names, argument tables and hooks. With them the unreduced image would leave
248,068 bytes free, 79,612 short of the reserve, and 171,888 bytes of SRAM
outside static data.

The estimate covers the code as it stands today. The open items for CTF12 will
add to it. No radio code is in the delivered image, and the audit rejects it.

The throwaway link needed three changes that CTF12 must make properly. They are
listed [below](#work-left-for-ctf12).

## The transport

`experiment/netnative/ctf/znet_http_lwip.c` fills the transport table that
`firmware/runtime/znet_http_server.h` describes. It uses the existing TCP leaves
`tcp_listen`, `tcp_rx`, `tcp_tx` and `tcp_close`. Two patches connect it, applied
only to this image's copy of the runtime:

- `ctf11-service-http.patch` starts, steps and stops it with the network
  service, reports the link's address to it and resets the server binding with
  the VM.
- `ctf11-runtime-http.patch` closes an instance's servers when the supervisor
  stops that instance.

The sources in `firmware/runtime` and `firmware/net` are unchanged, which is why
the other images stay byte-identical.

**Cores.** lwIP runs on core 0 only. Accepting, reading, sending and closing
already run there. `znet.http_listen()` is the exception, since it runs on the
caller's core and a worker is on core 1. The transport passes that call to core 0
through a one-place mailbox and waits at most 200 ms. After that it withdraws the
request and raises `OSError(EIO)`, with nothing opened.

What an app and its author must know:

- `http_listen()` raises `OSError(EIO)` in two cases: the badge has no address,
  or core 0 was busy for 200 ms. Only the first is followed by a link up event.
  So a worker must try again after link up, and also after a pause of its own,
  such as one second.
- When the link or its address goes away, the listener ends. The `Server` object
  stays open but serves nothing. Close it and listen again after link up.
- There are at most four servers. All of them together have four lasting clients
  and one short one.
- The whole badge has five TCP connections (`MEMP_NUM_TCP_PCB`). HTTP clients,
  two HTTPS transfers and closing connections share them. When none is free, a
  new client gets no answer. Its TCP repeats the attempt after a few seconds,
  and that succeeds once a connection was freed. A connection that a client
  holds without using it is freed at the
  [deadlines](#deadlines-of-a-connection) below.
- Each client moves at most 512 bytes each way per service step. The shell runs a
  step about every 5 ms when it is not busy, so about 100 KB/s is an upper bound
  and drawing lowers it.
- Read the body before replying. After a reply the transport discards what the
  client still sends until the client has the whole reply, then it closes. More
  bytes after that are answered with a reset. This affects an early error reply,
  such as a 413 in the middle of a long body: a browser may show a connection
  error instead of the reply. CTF14 must check the size in the page before it
  sends, and must not count on the 413 being seen. A request closed without a
  reply and with unread bytes is reset at once.
- **Give every request a time limit of your own.** When it is over, answer the
  request or call `close()`. A request that the app neither answers nor closes,
  or a reply that it stops writing halfway, keeps its client's place until the
  instance stops.
- **Never wait in a loop** for `write()` to return more than 0 or for
  `readinto()` to return something other than `None`. Go on with other work and
  try again later, within the time limit.
- **Limit the total time of a long reply** as well. The transport only checks
  that the client makes progress.
- The end of a reply is sent at once. On the simulated link the last byte of
  700 bytes arrives after 30 ms and that of 7,400 bytes after 95 ms, with a client
  that delays its acknowledgments by 250 ms. Kept connections have the same
  times.

### Deadlines of a connection

Every connection has a clock in each state in which the client could keep it
waiting. The first three rows are the session rules in
`firmware/src/net/http/session.rs`. The others are the transport's, since lwIP
alone lets a client that still answers hold a connection for ever.

| State | What ends it |
| --- | --- |
| Handshake not finished | 10 s, whatever the client sends |
| Request head | 5 s from its start |
| Request body | 15 s without a byte, 60 s for the whole request |
| Waiting for the app's reply | The app. Nothing here notices that the client left |
| Reply bytes on their way, or lwIP has no memory for the first one | 15 s without progress |
| The app pauses in its reply, nothing is on its way | The app |
| Kept connection between requests | 15 s, and eight requests at most |
| Closed, sent bytes not acknowledged | 15 s without progress, 20 s in all |
| Closed, waiting for the client's end | 15 s, and 20 s in all since the close |

A connection that both sides closed can stay in lwIP for two more minutes, but
gives its memory to the next one that needs it. A link change or a service stop
resets all of them at once.

The constants are in `znet_http_lwip.h`.

| Constant | Value | Meaning and reason |
| --- | --- | --- |
| `ZNHL_STALL_MS` | 15 s | Longest time without progress. It lets a phone come back that was [away for a moment](#a-phone-that-is-away-for-a-moment). |
| `ZNHL_HANDSHAKE_MS` | 10 s | Longest time for a handshake. lwIP repeats its part after 3 s and after 9 s. |
| `ZNHL_PROGRESS` | 800 bytes | Newly acknowledged bytes that count as progress. If fewer were on their way at the last progress, those are enough. A client that takes one byte at a time makes none while the app keeps writing. |
| `ZNHL_CLOSE_MS` | 20 s | Longest time from the close to the end of the connection. At most 1,600 bytes are on their way at the close, so a client that takes a little over 80 bytes a second still gets all of them. |
| `ZNHL_SEND_MAX` | 1,600 bytes | Most bytes on their way to one client. See [below](#shared-memory). |
| `ZNHL_QUEUE_MAX` | 8 | Buffers in lwIP's send queue from which on a client has to wait. |
| `ZNHL_SEGMENT_MIN` | 536 bytes | A client is refused when lwIP would cut its data into smaller segments: its MSS is lower, or its window never reached twice this value. 536 is what IPv4 assumes for a client that names no MSS. A client that changes its MSS later is reset at the next send. Only a segment with SYN may carry that option, but lwIP takes it from any. |

What one client can reach, from the host test. It never closes its side:

| Client | Holds a connection for |
| --- | --- |
| Sends nothing | 20.0 s |
| Sends a head byte a second | 5.0 s |
| Sends rubbish instead of a request | 15.3 s |
| Sends a body byte a second | 60.0 s |
| Stops halfway through its body | 20.5 s |
| Leaves a kept connection idle | 20.4 s |
| Reads nothing of a finished reply | 15.9 s |
| Reads 800 bytes of a finished reply every 14 s | 20.9 s |
| Reads 800 bytes of a 30,000-byte reply every 14 s | 412.1 s |

The body that stops halfway and the idle connection end earlier than the sum of
their deadlines, because lwIP itself drops a closed connection 20 s after the
client's last byte.

- **These limits hold for a connection, not for a client.** A laptop that
  connects again at once can keep all five connections of the badge busy.
  Nothing in this image prevents that.
- While a reply is written, only its progress is checked. A client that takes 54
  bytes a second holds its place for as long as the reply lasts, so keep replies
  small. If the app keeps connections, one client can do this for eight requests
  in a row, with 15 s before and 60 s for each. That is ten minutes plus the
  replies.
- **A healthy client can be cut too.** If other connections keep lwIP's heap full
  for 15 s, a client that is waiting for its first bytes looks the same as one
  that refuses them.
- When the app writes to a client that was cut, its request ends as for a client
  that reset the connection.
- The transport has six places for clients and closing connections, and the
  badge has five TCP connections. lwIP usually runs out first, and the next
  client gets no answer until a connection is free. But a place can outlive its
  connection: when a client resets while the app works on its request, the place
  stays taken until the app answers or closes the request. New clients can then
  connect and wait for a place. In the host test five clients left like this and
  five silent ones followed. The server ended the last of them after 20.9 s.

### A phone that is away for a moment

lwIP repeats lost bytes after about 2.5, 7.5 and 17.5 s on a new connection. On a
kept connection it knows the round trip and repeats after 1.5 to 2, 4.5 to 6 and
10.5 to 14 s. A phone that comes back in between still has to wait for the next
repeat, and the stall limit must not end the connection before it. The host test
takes a client away while its 2,000-byte reply is sent, ten times for each
length:

| Away for | New connection | Kept connection |
| --- | --- | --- |
| 5 s | 10 of 10 get the reply | 10 of 10 |
| 7 s | 10 of 10 | 10 of 10 |
| 8 s | none | 10 of 10 |
| 10 s | none | 10 of 10 |
| 12 s | none | 2 of 10 |
| 14 s | none | none |

With a limit of 10 s only 2 of 10 kept connections survived 5 s. New ones were the
same as now. They would survive 16 s with a limit of 20 s, but then every client
that stops reading also blocks the others for longer.

### Shared memory

All sends on the badge take their memory from one lwIP heap of 8,000 bytes
(`MEM_SIZE`): HTTP replies, HTTPS requests, DNS, DHCP and TCP
acknowledgments. They also share 32 segments. lwIP would let one connection
queue 6,400 bytes, or all 32 segments. The limits above stop that for HTTP
clients. The other images and the HTTPS transfers keep lwIP's.

The host test measures this with the heap at 8,000 bytes. Its headers are
larger than the badge's, so the badge has slightly more left:

| Clients that stopped reading | Heap left | Without the two send limits |
| --- | --- | --- |
| None | 7,424 B | 7,424 B |
| One | 5,760 B | 384 B |
| Two | 3,840 B | not reached |
| Three | 2,048 B | not reached |
| Four | 256 B | not reached |

- Without the limits, one stalled client took nearly the whole heap, and the next
  client got no answer. An HTTPS transfer sends from the same heap and would have
  had to wait too.
- With them, the next client is answered beside one stalled client. A
  30,000-byte reply on the simulated link takes 315 ms with either limit, because
  the 512 bytes per step are the tighter one.
- Four stalled clients use up the heap. Then every connection waits, HTTPS
  included, until the first deadline frees memory after 15 s. The transport
  cannot prevent that. Only a larger heap can, see item 14
  [below](#work-left-for-ctf12).

**Received data is not limited well enough.** It waits in a pool of 16 buffers
(`PBUF_POOL_SIZE`), while the network service lets its connections keep 24. A
client that sends many small segments after its request can fill the pool while
the app works on the reply. The badge then receives nothing, acknowledgments
included, until that connection is closed. The transport discards what a closed
connection received, so it ends there.

Segments that arrive out of order wait in the same pool and do not count
against the 24. They also take from the 32 segments. lwIP is built without a
limit for them (`TCP_OOSEQ_MAX_BYTES` and `TCP_OOSEQ_MAX_PBUFS` are 0). Relief
comes only after the pool ran empty: the network timer calls
`sys_check_timeouts()`, which then drops the out-of-order segments of one
connection. The frame that found the pool empty is lost.

All this follows from the source. The simulated link does not use the pool, so
no test shows it.

## Evidence

| Evidence | Where | What it shows |
| --- | --- | --- |
| Host | `netnative-http-transport-tests` | 442 checks with the real network service, server binding, Rust rules, TCP leaves and pinned lwIP on the unix port, with TCP clients on a simulated link: requests, 5,000-byte bodies, a 30,000-byte reply to a client that stops reading for a while, clients that never read on or take one byte a second, tiny segments and windows, a late MSS option, clients that are away for a moment, a full heap, unfinished handshakes, each deadline and one over the wrap of the clock, reused lwIP memory, the time to the last byte, client limits, no free connection, listening from core 1 with and without an answer and with a stop during the wait, instance stop, link loss, shutdown, restart and VM reset. 15 more checks run with lwIP's heap at the badge's 8,000 bytes. 47 planted faults are caught. |
| Image audit | `tufty2350-ctf` | Identity, flash layout, linked and absent symbols, frozen modules, the pinned figures and the computed reserve verdict. It rejects a left-out frozen module that is back, the networking candidate and the full image in this image's place, and a map with 1 KiB more HTTP SRAM. |
| Rust build | `netnative-ctf-rust-tests` | The crate's 707 tests and the C host tests of the supervisor, with this image's patch and size settings. |
| Local measurement | Not in CI | The radio estimate above and the options in [ctf-flash.md](ctf-flash.md#further-options). |

The host tests simulate the second core by the core number the transport reads
and by running the other side inside the wait. They do not run two cores at
once.

Two places have no planted fault:

- A stop while core 0 is answering core 1 (`TAKEN`). Both run on core 0, so it
  cannot happen, and the test cannot produce it.
- The reset of leftover connections in `znhl_stop()`. The service leaves the
  network right after it, and lwIP then ends every connection of the lost
  address itself. The test checks that none is left, but passes without that
  loop.

### What needs a badge

- Boot, and two requests at once while Citizen runs in the foreground.
- `http_listen()` from a worker on the real core 1, and its longest wait.
- Where the Python heap is, how large it is and its lowest free size with the
  shell, Citizen and the CTF worker running.
- Latency and throughput during drawing, flash writes and garbage collection.
- Phone browsers, which open several connections at once against the five that
  exist.
- The lwIP heap of 8,000 bytes with several phones, one of them leaving the
  network in the middle of a reply, while an HTTPS transfer runs.
- Shutdown, Sleep, USB entry and soft reset with clients connected.
- H01 of the [network plan](network-implementation-plan.md) for the station
  path. H02 follows with CTF12.

## Work left for CTF12

The numbers in brackets are the remaining requirements in
`firmware/runtime/znet_radio_lifecycle.h`.

Before linking:

1. Rename the static `time_reached()` in `znet_radio_dispatch.c`. It collides with
   the Pico SDK function of that name, so the file does not compile for the
   badge. The host tests do not see this.
2. Define `znr_port_reboot()`. No production source has it. The WLAN aliases, if
   wanted, also need `znw_port_now_ms()`.
3. Link the seven `znet_radio*.c` files, `ap.c`, `znet_saved_join.c` and the Rust
   library with `--cfg zeniba_radio_ffi`. Build with `ZNET_WITH_RADIO`,
   `ZNR_RADIO_LIFECYCLE=1` and `shared/netutils` as an include directory.
   `firmware/net/profile_vfs.c` needs `ZNR_RADIO_LIFECYCLE=1` too, so set it for
   the whole image and not only for the radio files.
4. Apply `n50-ap-dhcp-server.patch`, remove the driver's own DHCP server start
   from `cyw43_lwip.c` and only then define `ZRB_STOCK_AP_DHCP_OFF`. Audit that
   nothing else listens on port 67. [8]

Wiring and rules:

5. Call the lifecycle's boot, poll, quiesce and VM reset from core 0. A failed
   quiesce must not count as done. [5]
6. Decide what happens after a failed board start, when the radio may be half
   up. [6]
7. Decide whether C may read the saved key of a newly selected network. Until
   then, joining the saved network is refused after such a selection. [1]
8. Put the Settings attach and reset under radio admission. [3]
9. Close the gap where a Settings write starts just after the radio read the busy
   flags. [4]
10. Stop an idle radio step from refusing Settings calls. [10]
11. Settle the memory and socket budgets. The managed socket and the portal stay
    out of this image. [9]

HTTP over the access point:

12. Report the access point's epoch and address through `znhl_interface()`. Today
    only the station's link does this.
13. Take down the listeners and the access point on worker exit, crash, Processes
    stop, Sleep, USB entry and soft reset. The listener half exists and is host
    tested for instance stop, service shutdown and VM reset.
14. Decide the TCP connection and memory budget. Two players and a visitor with
    ordinary browsers can want more than five connections, and four clients that
    stopped reading fill the 8,000-byte lwIP heap. The receive pool has 16
    buffers against the 24 that the service allows, and one client can fill it.
    Segments out of order take from the same pool without any limit. lwIP has
    `TCP_OOSEQ_MAX_PBUFS` for that, which this build leaves at 0.
    `firmware/src/net/admission.rs` names what was enough for its full model in
    host tests: 10 connections, 48 receive buffers, 64 segments and a heap of
    16,000 bytes. All of it costs SRAM, and changing it in this image alone keeps
    the others as they are.
15. Move the transport and its patches from `experiment/netnative` into
    `firmware/` when the image is no longer an experiment.
16. Update `CTF_PINS` and the list of absent symbols in the audit. The image must
    stay above the reserve, or `CTF_SHORT` states the shortfall
    ([rule](ctf-flash.md#rule)).

On a badge: measure the mailbox wait and the poll interval of the radio
dispatch [7], then run H02.

## Commands

```sh
nix build .#tufty2350-ctf
nix build -L .#checks.x86_64-linux.tufty2350-ctf
nix build -L .#checks.x86_64-linux.netnative-http-transport-tests
```

The check writes `ctf-report.txt` and `ctf-budget.txt`. Flash the image only when
the maintainer asks for it.
