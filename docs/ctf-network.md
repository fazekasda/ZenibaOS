# CTF networking image (CTF11)

This page answers whether the native networking image can carry an HTTP server
for the [CTF](ctf.md) within its flash reserve, and what is left of SRAM. It covers the
image `tufty2350-ctf`: the native networking candidate (`tufty2350-netnative`)
with the HTTP server and the transport behind it, and the game's own access point. [ctf-radio.md](ctf-radio.md) describes
that part. It also freezes the [store](ctf-store.md) and the [mailbox](ctf-mailbox.md) of the
game, and [ctf-install.md](ctf-install.md) says how to play on it. The image has no WebSocket, mDNS publishing, portal or discovery code.
CTF20 reduced its flash. [ctf-flash.md](ctf-flash.md) has the steps, what was left
out and the rule for later changes.

Nothing here was measured on a badge.

## Answer

- **Flash: it fits.** The image leaves 421,920 bytes free, 28,704 more than its
  reserve of 393,216 bytes (384 KiB). As CTF11 delivered it, without the access
  point, it was 55,140 bytes short of the 320 KiB of that time. The store and the
  mailbox of CTF19 take 16,360 bytes. See [ctf-flash.md](ctf-flash.md#result).
- **SRAM: 123,720 bytes are not taken by static data,** 62,252 fewer than in the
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
| Firmware use | 1,675,232 B | 1,741,328 B | -66,096 B |
| Free in the 2 MiB partition | 421,920 B | 355,824 B | +66,096 B |
| Above its own reserve (393,216 B and 327,680 B) | +28,704 B | +28,144 B | +560 B |
| Static SRAM | 373,940 B | 311,688 B | +62,252 B |
| SRAM GC heap range (linker symbols) | 123,720 B | 185,972 B | -62,252 B |
| HTTP server static SRAM | 43,909 B | 0 | +43,909 B |
| HTTP transport static SRAM | 3,668 B | 0 | +3,668 B |

UF2 SHA-256:
`94d08e39c190deeef61cae424056ca42d62335cf90cd91e5ef894ecd6da556ec`. The image audit
stops at any other digest (`CTF_UF2_SHA256` in `experiment/netnative/audit.py`).
**No badge has run this image.**

Until 40C3 was over the image stayed as it was tested for the event, UF2
`42460fca61a1ab1d380f10dc8f20f4ac0b2a1c26a3f3615bae1abca5ba119cdc`, version
`zenibaos-ctf-20261223.1`. Since 31 December 2026 it has three fixes that the native
image got on 26 December:

- A [scan while the network service does not
  run](network-native-reference.md#a-scan-while-the-service-does-not-run) is refused.
  Before, a saved app that scans in `start()` halted its core at boot in the emulator.
  `Service.shutdown()` now refuses beside a worker.
- The [lock around FatFs and littlefs](file-access.md). Before, HOME while a worker
  loads could make the load fail, and could damage memory.
- The [change to the two formats](file-access.md#files-that-a-stopped-app-left-open).
  Before, a file that a stopped app left open could damage the volume after a format.

Together they take 2,360 bytes of flash and 12 bytes of static SRAM.

Without the access point the image had 487,776 bytes free and 338,320 bytes of static
SRAM. So CTF12 took 21,304 bytes of flash and 26,704 bytes of SRAM. Of the SRAM,
24,484 bytes are the [larger memory of the
network](ctf-radio.md#memory-of-the-network).

The image names itself `Pimoroni Tufty 2350 (ZenibaOS CTF)`, version
`bw-1.29.0-gc-zenibaos-ctf-20261231.1`, and its files are `zenibaos-ctf.*`. The V1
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
21,585, mostly the per-peer read, body and send buffers. The transport takes
3,668.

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

The server binding is in `firmware/runtime` and the listener in `firmware/net`.
Of the images, only this one and `netnative-full` link them.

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
- More clients [wait for a place](#clients-that-wait). They are not turned away.
- The whole badge has ten TCP connections (`MEMP_NUM_TCP_PCB`), five in the other
  images. HTTP clients, HTTPS transfers and closing connections share them. When
  none is free, a new client gets no answer. Its TCP repeats the attempt after a
  few seconds, and that succeeds once a connection was freed. A connection that a
  client holds without using it is freed at the
  [deadlines](#deadlines-of-a-connection) below.
- `reply()` takes `headers`, a tuple or list of `(name, value)` pairs of `str`,
  such as `ETag` or `Content-Range`: at most 8 pairs, and at most 512 bytes of
  names and values together. Each name is at most 64 bytes and each value at
  most 256. The server writes `Content-Length`, `Content-Type` and `Connection`
  itself, so these and the other names of the framing are refused. A refused
  call raises `ValueError` or `TypeError` and sends nothing, so the request can
  still be answered.
  [`znet_http_server.h`](../firmware/runtime/znet_http_server.h) has the rules.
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
| Waiting for a place | 20 s, whether the client sent its request or not | Listener |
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

The constants are in `znet_http_lwip.h`. The 20 s of a waiting client are
`ZN_TCP_LISTEN_WAIT_MS` in `firmware/net/tcp_listen.h`.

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
- A place can outlive its connection: when a client resets while the app works on
  its request, the place stays taken until the app answers or closes the request,
  or until the [answer deadline](#the-answer-deadline). New clients wait
  meanwhile, and are reset after 20 s.

### The answer deadline

The deadlines above and those of the session end a client that is slow. Neither
ends a request that waits for the app: the session has no deadline while it waits
for a reply or writes one, and the transport's run only while bytes are on their
way. A request that the app loses, or never gets to, would keep its place for as
long as the client keeps the connection.

`ZNHT_ANSWER_MS`, 45 s, in `znet_http_server.h` closes that gap. The step of core 0
checks it with the other deadlines.

| State of the request | Who ends it |
| --- | --- |
| Head or body still coming | The session: 5 s, 15 s idle, 60 s in all. The app may hold the request already, and this deadline does not run. |
| Complete, no `reply()` yet, whether or not the app has taken it from `znet.events()` | This deadline, from the completion of the request |
| `reply()` with `length`, bytes left to write | This deadline, from `reply()` or the last `write()` that took a byte |
| Whole reply given, the client reads slowly or not at all | The transport: `ZNHL_STALL_MS` and `ZNHL_CLOSE_MS` |

- At the deadline the server closes the connection. It sends no 503: the page
  already asks again after a request without a reply, every other limit of the
  server ends the same way, and a 503 would be one more reply to deliver, with
  deadlines of its own. A length reply that stopped is short of its
  `Content-Length`, so the client can tell.
- The session and its buffers are free in the same step. The transport keeps its
  place until the client has closed its side too, `ZNHL_CLOSE_MS` at most. It has
  one place more than the server has clients.
- A later `reply()`, `write()` or other use of the `Request` raises
  `OSError(EBADF)`, also when a new client has the place.
- A slow client does not run into it. `write()` takes nothing while the buffer is
  full, and the buffer empties as long as the client makes the progress that the
  transport demands. At the lowest rate that the transport accepts, 800 bytes in
  15 s, the server's whole buffer of 1,024 bytes is gone in under 20 s.
- An app that streams a length reply must give a byte at least every 45 s. A
  `write()` of no bytes does not count.
- Why 45 s: the longest legitimate wait in the CTF is what
  [`web.py`](../apps/ctf/web.py) allows a complete request before its reply: 5 s
  for the buffer of its body while memory is short (`READ_MS`), 5 s to act on it
  while memory is short, 10 s for the store to save an award or a message
  (`ANSWER_MS`) and 5 s more once that has passed. That is 25 s, and the worker
  looks at least once a second. The store's own waits, such as an erase of flash,
  are inside those limits. 45 s is well above it. The page gives up after 15 s
  and asks again, so a player is not kept waiting by it.
- While the worker is dead or stuck for long, every request is closed after 45 s
  and its place serves the next one. A request that the app never took stays in
  its queue of 16 events until `znet.events()` is called. When the queue is full,
  the ended ones are dropped to make room. So new requests are still queued, and
  a server's `CLOSED` event is not lost to them. An app gets `CLOSED` only for
  its own `Server.close()`, and `web.py` does not depend on it: it learns that
  the network ended from `znet.info()`, which it reads on a link event and once a
  second.
- The limit holds only in `tufty2350-ctf` and the host tests that define
  `ZNHT_ANSWER_DEADLINE`. The full image links the server but has no transport,
  and stays as it was.

### Clients that wait

The server takes a connection only while it has a place for it: one of its
lasting clients, or the short one. Every other connection stays in the queue of
its server. lwIP holds up to four per server there, with what they sent.

- A freed place is filled at the next service step. No new connection is needed
  for that. Servers with waiting clients get freed places in turn.
- A connection that still waits after 20 s is reset. Its place in the queue and
  its TCP connection are free again. A client that is being served has no such
  limit.
- While a queue is full, one more client gets no answer. Its TCP repeats the
  attempt after a few seconds.
- Closing the server, a link change, a service stop and a new VM reset all
  waiting clients at once.
- The transport has six places: five for the clients that are served and one for
  a connection that still closes. Six places and four waiting clients take all
  ten TCP connections of the badge. Then a new client or HTTPS transfer gets
  none until one ends. lwIP gives the connection of an ending client to a new
  one, but never that of an established client, so replies on their way are not
  lost.
- 20 s is longer than the 15 s after which a stalled client, an idle body or an
  idle kept connection loses its place. So a client behind five of those gets the
  first place that is freed. A build check keeps this time above `ZNHL_STALL_MS`,
  and the host test keeps it above the idle body limit of the session rules.
- A browser does not repeat a page load. A reset of `/`, the style sheet or a
  script shows an error page, or a page that stays on "Loading the game", until
  the player reloads it.
- Only the page's `/api` requests are repeated. The page gives up after 15 s and
  asks again, while the old request can still wait and is then served too. That
  changes nothing twice: a repeated join gets the session of its cookie, a
  repeated right answer adds no points, and a repeated message is stored once. A
  client that sends a wrong answer twice has two wrong tries. The page sends only
  answers that it has checked.
- While a connection waits, the badge keeps only the first segment that it sent,
  up to 800 bytes. The client sends the rest again, after pauses that grow. The
  5 s for the head, and the 5 s that the CTF gives a body, start when the place is
  taken. So a request that needs a second segment can be closed if it waited more
  than about 5 s. With typical headers, a phone browser's request head for these
  pages is about 450 to 550 bytes, and about 730 in an app's built-in browser.
  This was computed, not captured from a phone. So page loads fit in one segment,
  unless another device left large cookies for 192.168.4.1. A long message, or a
  browser that sends the body apart from the head, does not fit in one. The page
  then asks again.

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
that stopped reading take 9,760 bytes, so the next client is still answered. One
phone can fill the pool for received data. The others then wait longer.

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
  stopped take all five. The next client waits. Its page comes when the first of
  the five is cut, about 15 s after it asked.
- **For the pages of CTF14:** a page can take that long, or its connection can be
  cut, while other clients stall. Neither means that the badge is gone. So a page
  must try again by itself, with a pause between two tries, and must not show an
  error after the first one.

## Evidence

| Evidence | Where | What it shows |
| --- | --- | --- |
| Host | `netnative-http-transport-tests` | 589 checks with the real network service, server binding, Rust rules, TCP leaves and pinned lwIP on the unix port, with TCP clients on a simulated link: requests, 5,000-byte bodies, a 30,000-byte reply to a client that stops reading for a while, clients that never read on or take one byte a second, tiny segments and windows, a changed or forged MSS option, clients that are away for a moment, a full heap, unfinished handshakes, each deadline and one over the wrap of the clock, the answer deadline, reused lwIP memory, the time to the last byte, client limits, seven clients that all get their reply from a slow app, waiting clients and their 20 s, two servers that take turns, no free connection, listening from core 1 with and without an answer and with a stop during the wait, instance stop, link loss, shutdown, restart and VM reset. 16 more checks run with lwIP's heap at 8,000 bytes, the size in the other images. 61 planted faults are caught. |
| Access point | `netnative-ctf-radio-tests` | The same parts over the game's access point, with this image's memory: [ctf-radio.md](ctf-radio.md#tests). |
| Image audit | `tufty2350-ctf` | Identity, flash layout, linked and absent symbols, frozen modules, the pinned figures and the computed reserve verdict. It rejects a left-out frozen module that is back, the networking candidate and the full image in this image's place, and a map with 1 KiB more HTTP SRAM. `ap.py` then looks at the access point: [ctf-radio.md](ctf-radio.md#tests). |
| Rust build | `netnative-ctf-rust-tests` | The crate's 707 tests and the C host tests of the supervisor, with this image's patch and size settings. |
| Local measurement | Not in CI | The options in [ctf-flash.md](ctf-flash.md#further-options). |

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
