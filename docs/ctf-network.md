# CTF networking image (CTF11)

This page answers whether the native networking image can carry an HTTP server
for the [CTF](ctf.md) within its flash reserve, and what is left of SRAM. It covers the
image `tufty2350-ctf`: the native networking candidate (`tufty2350-netnative`)
with the HTTP server and the transport behind it, and the code for the game's own
access point, which this image cannot start. [ctf-radio.md](ctf-radio.md) describes
that part. The image has no WebSocket, mDNS publishing, portal or discovery code.

Nothing here was measured on a badge.

## Answer

- **Flash: it does not fit yet.** The image leaves 251,772 bytes free. The
  reserve is 327,680 bytes (320 KiB), so it is 75,908 bytes short.
- **Two build changes would bring the image without the radio above the reserve,**
  by 12,700 bytes. CTF20 applies them and more. See [reductions](#possible-reductions).
- **SRAM: 147,324 bytes are not taken by static data,** 73,920 fewer than in the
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
| Firmware use | 1,845,380 B | 1,760,220 B | +85,160 B |
| Free in the 2 MiB partition | 251,772 B | 336,932 B | -85,160 B |
| Distance to the 327,680 B reserve | -75,908 B | +9,252 B | -85,160 B |
| Static SRAM | 364,672 B | 290,752 B | +73,920 B |
| SRAM GC heap range (linker symbols) | 147,324 B | 221,244 B | -73,920 B |
| HTTP server static SRAM | 43,848 B | 0 | +43,848 B |
| HTTP transport static SRAM | 3,668 B | 0 | +3,668 B |

UF2 SHA-256:
`7855dd784eecc8271369e8c89ac636a499b17baa0a9c09ea1041d1c7d3bc1915`.

The access point takes 20,704 bytes of flash and 26,388 bytes of SRAM of these. Of the
SRAM, 24,484 bytes are the [larger memory of the
network](ctf-radio.md#memory-of-the-network).

The image names itself `Pimoroni Tufty 2350 (ZenibaOS CTF)`, version
`bw-1.29.0-gc-zenibaos-ctf`, and its files are `zenibaos-ctf.*`. The V1
candidate, the networking candidate and the full image keep the digests in
[network-native-reference.md](network-native-reference.md#images).

### Where the added bytes are

Flash of the HTTP part, from the link maps of the image before the access point and
of the networking candidate, by object file:

| Object | Bytes |
| --- | --- |
| Rust library: request parser, sessions, reply writer | 28,079 |
| Load image of the Rust session table (`.data`) | 22,264 |
| `znet_http_server.c` | 9,435 |
| `tcp_listen.c` | 1,716 |
| `znet_http_lwip.c`, the transport | 2,354 |
| `tcp_rx.c`, names, argument tables and the rest | about 730 |

The parts do not add up exactly to the image difference because of alignment.

The session table is 22,264 bytes of SRAM that starts almost entirely as zeros.
Only six bytes of its initial value are not zero, and these put the whole table
into `.data`, so flash holds a copy of it.

SRAM: the Rust session table takes 22,264 bytes and `znet_http_server.c` takes
21,584, mostly the per-peer read, body and send buffers. The transport takes
3,668.

### Largest parts of the whole image

| Part | Flash |
| --- | --- |
| Frozen Python modules | 284,499 B |
| CYW43 driver with the radio's own firmware | 240,516 B |
| Rust library | 169,634 B |
| Mbed TLS | about 119,000 B |
| Stock lwIP PPP | about 18,700 B |
| IPv6 | about 12,900 B |
| Stock lwIP mDNS responder | about 11,000 B |

### Possible reductions

None is applied. The first two were measured with throwaway local builds of this
image. The rows after them are object sizes from the map, not links.

| Change | Free | Distance to the reserve |
| --- | --- | --- |
| The image with HTTP and without the access point | 272,540 B | -55,140 B |
| Session table that starts as zeros (`.bss`) | 293,704 B | -33,976 B |
| Rust library built with `opt-level = "s"` instead of 3 | 318,832 B | -8,848 B |
| Both | 340,380 B | +12,700 B |

`opt-level = "z"` was worse than `"s"`: 315,460 bytes free.

- The `.bss` change is a small edit in `firmware/src/net`: store the empty
  states as zero. It changes no behavior.
- `opt-level = "s"` applies to the whole Rust library, the supervisor included.
  Its timing needs a new bench run. Limiting the setting to this image keeps the
  other images as they are.
- Leaving out stock PPP (about 18,700 bytes) would cover the last gap. The stock
  mDNS responder is another 11,000 bytes. Both remove stock
  networking features from this image and need a check that nothing uses them.

Whether to take these changes or to set another reserve is a maintainer
decision. This task does not change the reserve.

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
- The whole badge has ten TCP connections (`MEMP_NUM_TCP_PCB`), five in the other
  images. HTTP clients, HTTPS transfers and closing connections share them. When
  none is free, a new client gets no answer. Its TCP repeats the attempt after a few seconds,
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
waiting. The session rules are in `firmware/src/net/http/session.rs`. The
transport adds its own, since lwIP alone lets a client that still answers hold a
connection for ever.

| State | What ends it | Whose rule |
| --- | --- | --- |
| Handshake not finished | 10 s, whatever the client sends | Transport |
| Request head | 5 s from its start | Session |
| Request body | 15 s without a byte, 60 s for the whole request | Session |
| Waiting for the app's reply | The app. Nothing here notices that the client left | None |
| Reply bytes on their way, or lwIP has no memory for the first one | 15 s without progress | Transport |
| The app pauses in its reply, nothing is on its way | The app | None |
| Kept connection between requests | 15 s, and eight requests at most | Session |
| Closed, sent bytes not acknowledged | 15 s without progress, 20 s in all | Transport |
| Closed, waiting for the client's end | 15 s, and 20 s in all since the close | Transport |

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
| `ZNHL_SEGMENT_MIN` | 536 bytes | A client is refused when lwIP would cut its data into smaller segments: its MSS is lower, or its window never reached twice this value. 536 is what IPv4 assumes for a client that names no MSS. After that the MSS of a connection stays. Only a segment with SYN may carry that option, but lwIP takes it from any, even from a forged one that it drops. So the transport puts the accepted value back in every step and before every send. A client beside somebody who forges the option every 100 ms gets its 30,000 bytes in the same 315 ms. |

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
  connects again at once can keep all places of the server busy.
  Nothing in this image prevents that.
- While a reply is written, only its progress is checked. A client that takes 54
  bytes a second holds its place for as long as the reply lasts, so keep replies
  small. If the app keeps connections, one client can do this for eight requests
  in a row, with 15 s before and 60 s for each. That is ten minutes plus the
  replies.
- **A healthy client can be cut too.** If other connections kept lwIP's heap full
  for 15 s, a client that is waiting for its first bytes would look the same as one
  that refuses them. In this image five readers that stopped do not fill it.
- When the app writes to a client that was cut, its request ends as for a client
  that reset the connection.
- The transport has six places for clients and closing connections. A place can
  outlive its connection: when a client resets while the app works on its request,
  the place stays taken until the app answers or closes the request. New clients can
  then connect and wait for a place. In the host test five clients left like this
  and five silent ones followed. The server ended the last of them after 20.9 s.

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

All sends on the badge take their memory from one lwIP heap: HTTP replies, HTTPS
requests, DNS, DHCP and TCP acknowledgments. They also share the segments. lwIP would
let one connection queue 6,400 bytes, or 32 segments. The limits above stop that for
HTTP clients. The other images and the HTTPS transfers keep lwIP's.

This image has a heap of 12,000 bytes and 48 segments, where the other images have
8,000 bytes and 32. [ctf-radio.md](ctf-radio.md#memory-of-the-network) has all sizes,
the reasons and what the test of the access point measures. In short: five clients
that stopped reading take 9,760 bytes, so the next client is still answered, and no
client can fill the pool for received data.

The transport's own test keeps the smaller heap of 8,000 bytes. It shows what the
limits do by themselves:

| Clients that stopped reading | Heap left | Without the two send limits |
| --- | --- | --- |
| None | 7,424 B | 7,424 B |
| One | 5,760 B | 384 B |
| Two | 3,840 B | not reached |
| Three | 2,048 B | not reached |
| Four | 256 B | not reached |

- Without the limits, one stalled client took nearly the whole heap, and the next
  client got no answer.
- A 30,000-byte reply on the simulated link takes 315 ms with either limit, because
  the 512 bytes per step are the tighter one.
- With a heap of 8,000 bytes four stalled clients use it up, and every connection
  waits until a deadline frees memory. In that test the first of the four ends 8.8 s
  after the last one stalled and the last one after 25.0 s. A healthy fifth client
  that asked for 2,000 bytes meanwhile waited at most 15.0 s.
- With the memory of this image the wait is for a place instead: five clients that
  stopped take all five, and the next page comes when the first of them is cut, about
  15 s later.
- **For the pages of CTF14:** a page can take that long, or its connection can be
  cut, while other clients stall. Neither means that the badge is gone. So a page
  must try again by itself, with a pause between two tries, and must not show an
  error after the first one.

## Evidence

| Evidence | Where | What it shows |
| --- | --- | --- |
| Host | `netnative-http-transport-tests` | 457 checks with the real network service, server binding, Rust rules, TCP leaves and pinned lwIP on the unix port, with TCP clients on a simulated link: requests, 5,000-byte bodies, a 30,000-byte reply to a client that stops reading for a while, clients that never read on or take one byte a second, tiny segments and windows, a changed or forged MSS option, clients that are away for a moment, a full heap, unfinished handshakes, each deadline and one over the wrap of the clock, reused lwIP memory, the time to the last byte, client limits, no free connection, listening from core 1 with and without an answer and with a stop during the wait, instance stop, link loss, shutdown, restart and VM reset. 16 more checks run with lwIP's heap at 8,000 bytes, the size in the other images. 49 planted faults are caught. |
| Access point | `netnative-ctf-radio-tests` | The same parts over the game's access point, with this image's memory: [ctf-radio.md](ctf-radio.md#tests). |
| Image audit | `tufty2350-ctf` | Identity, flash layout, linked and absent symbols, frozen modules, the pinned figures and the reserve verdict. It rejects the networking candidate and the full image in this image's place, and a map with 1 KiB more HTTP SRAM. |
| Local measurement | Not in CI | The reductions above. |

The host tests simulate the second core by the core number the transport reads
and by running the other side inside the wait. They do not run two cores at
once.

Three places have no planted fault:

- A stop while core 0 is answering core 1 (`TAKEN`). Both run on core 0, so it
  cannot happen, and the test cannot produce it.
- The reset of leftover connections in `znhl_stop()`. The service leaves the
  network right after it, and lwIP then ends every connection of the lost
  address itself. The test checks that none is left, but passes without that
  loop.
- The accepted MSS that `t_send()` puts back. Only a segment that arrives between
  the turn of a connection and the send in the same step needs it, and the
  simulated link delivers none there.

### What needs a badge

- Boot, and two requests at once while Citizen runs in the foreground.
- `http_listen()` from a worker on the real core 1, and its longest wait.
- Where the Python heap is, how large it is and its lowest free size with the
  shell, Citizen and the CTF worker running.
- Latency and throughput during drawing, flash writes and garbage collection.
- Phone browsers, which open several connections at once.
- The lwIP heap with several phones, one of them leaving the
  network in the middle of a reply, while an HTTPS transfer runs.
- Shutdown, Sleep, USB entry and soft reset with clients connected.
- H01 of the [network plan](network-implementation-plan.md) for the station
  path. H02 for the access point has [its own steps](ctf-radio.md#h02-the-bench-run).

## What CTF12 closed

CTF11 left a list of 16 items for the access point.
[ctf-radio.md](ctf-radio.md#the-list-of-ctf11) has the state of each with its
evidence. Open are:

- Item 7: whether C may read the saved key of a newly selected network. That changes a
  documented boundary and is the maintainer's decision. Joining the saved network after
  such a selection stays refused.
- Item 15: the transport, the access point and their patches move from
  `experiment/netnative` into `firmware/` when the image is no longer an experiment.
- Item 16: the reserve. The pins and the list of absent symbols are up to date. The
  image is above the reserve only with the reductions of CTF20.
- What needs a badge: requirement 7 and all of H02.

## Commands

```sh
nix build .#tufty2350-ctf
nix build -L .#checks.x86_64-linux.tufty2350-ctf
nix build -L .#checks.x86_64-linux.netnative-http-transport-tests
nix build -L .#checks.x86_64-linux.netnative-ctf-radio-tests
```

The check writes `ctf-report.txt` and `ctf-budget.txt`. Flash the image only when
the maintainer asks for it.
