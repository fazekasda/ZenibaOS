# CTF networking image (CTF11)

This page answers whether the native networking image can carry an HTTP server
for the [CTF](ctf.md) within its flash reserve, and what is left of SRAM. It covers the
image `tufty2350-ctf`: the native networking candidate (`tufty2350-netnative`)
with the HTTP server and the transport behind it. The image has no radio
binding, WebSocket, mDNS, portal or discovery code. The radio is CTF12.

Nothing here was measured on a badge.

## Answer

- **Flash: it does not fit yet.** The image leaves 272,868 bytes free. The
  reserve is 327,680 bytes (320 KiB), so it is 54,812 bytes short.
- **Two build changes would bring the HTTP image above the reserve,** by 13,028
  bytes. With the radio parts of CTF12 linked as well, the same build is 10,088
  bytes short again. See [reductions](#possible-reductions).
- **SRAM: 173,764 bytes are not taken by static data,** 47,480 fewer than in the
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
| Firmware use | 1,824,284 B | 1,760,220 B | +64,064 B |
| Free in the 2 MiB partition | 272,868 B | 336,932 B | -64,064 B |
| Distance to the 327,680 B reserve | -54,812 B | +9,252 B | -64,064 B |
| Static SRAM | 338,232 B | 290,752 B | +47,480 B |
| SRAM GC heap range (linker symbols) | 173,764 B | 221,244 B | -47,480 B |
| HTTP server static SRAM | 43,848 B | 0 | +43,848 B |
| HTTP transport static SRAM | 3,616 B | 0 | +3,616 B |

UF2 SHA-256:
`7c910e1a5b63f2f278135c2479382b78d1f3a258773ec8613c9adf2c4604b3e8`.

The image names itself `Pimoroni Tufty 2350 (ZenibaOS CTF)`, version
`bw-1.29.0-gc-zenibaos-ctf`, and its files are `zenibaos-ctf.*`. The V1
candidate, the networking candidate and the full image keep the digests in
[network-native-reference.md](network-native-reference.md#images).

### Where the added bytes are

Flash, from the link maps of the two images, by object file:

| Object | Bytes |
| --- | --- |
| Rust library: request parser, sessions, reply writer | 28,079 |
| Load image of the Rust session table (`.data`) | 22,264 |
| `znet_http_server.c` | 9,435 |
| `tcp_listen.c` | 1,716 |
| `znet_http_lwip.c`, the transport | 2,026 |
| `tcp_rx.c`, names, argument tables and the rest | about 730 |

The parts do not add up exactly to the image difference because of alignment.

The session table is 22,264 bytes of SRAM that starts almost entirely as zeros.
Only six bytes of its initial value are not zero, and these put the whole table
into `.data`, so flash holds a copy of it.

SRAM: the Rust session table takes 22,264 bytes and `znet_http_server.c` takes
21,584, mostly the per-peer read, body and send buffers. The transport takes
3,616.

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
| This image | 272,868 B | -54,812 B |
| Session table that starts as zeros (`.bss`) | 294,032 B | -33,648 B |
| Rust library built with `opt-level = "s"` instead of 3 | 319,160 B | -8,520 B |
| Both | 340,708 B | +13,028 B |
| Both, with the radio parts below | 317,592 B | -10,088 B |

`opt-level = "z"` was worse than `"s"`: 315,788 bytes free.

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

## Radio estimate

This comes from a throwaway local link, not from object sizes alone. The link
added these parts to the image, with calls to the lifecycle's boot, poll, quiesce
and VM reset so the linker keeps them:

- `ap.c`, the seven `znet_radio*.c` files and `znet_saved_join.c`
- the Rust claim and mode rules (`--cfg zeniba_radio_ffi`)
- the N50 DHCP server patch, with the driver's own DHCP start removed

| Throwaway build | Firmware use | Added flash | Added static SRAM |
| --- | --- | --- | --- |
| Radio parts | 1,848,756 B | 24,472 B | 1,828 B |
| Radio parts and the WLAN aliases (`znet_wlan.c`) | 1,854,932 B | 30,648 B | 2,008 B |

By object, the radio parts are 9,256 bytes of Rust, about 11,300 of
`znet_radio*.c`, 948 of `ap.c`, 422 more in the DHCP server and about 2,700 of
names, argument tables and hooks. With them the unreduced image would leave
248,396 bytes free, 79,284 short of the reserve, and 171,936 bytes of SRAM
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
  and that succeeds once a connection was freed. The connection of a client
  that stopped reading is freed at the [deadlines](#deadlines-of-a-connection)
  below.
- Each client moves at most 512 bytes each way per service step. The shell runs a
  step about every 5 ms when it is not busy, so about 100 KB/s is an upper bound
  and drawing lowers it.
- Closing a request with unread body bytes resets the connection. Read the body
  before replying. This also affects an early error reply, such as a 413 while
  the client still sends the body: the reply goes out and a reset follows. A
  browser may then show a connection error instead of the reply. CTF14 must
  check the size in the page before it sends, and must not count on the 413
  being seen.
- A reply that the app stops writing halfway keeps its client's place until the
  app closes the request or its instance stops.

### Deadlines of a connection

lwIP alone never gives up on a client that stops reading but still answers.
Such a client could hold one of the five connections for ever, also after the
reply was finished, the server closed or the app stopped. The transport
therefore keeps a closed connection in its own table until lwIP is rid of it and
resets it at a deadline. The constants are in `znet_http_lwip.h`.

| Constant | Value | Meaning and reason |
| --- | --- | --- |
| `ZNHL_STALL_MS` | 10 s | Longest time without progress. It applies while the app still writes, while sent bytes wait for their acknowledgment after the close, and while the client owes the end of the connection. Before lwIP knows a client's round trip, it repeats a lost segment after 3 s and again after 9 s, so 10 s allows two losses in a row. |
| `ZNHL_PROGRESS` | 800 bytes | What counts as progress: one full segment newly acknowledged, or everything acknowledged. A client that takes one byte at a time makes none. The slowest client that is served takes 80 bytes a second. |
| `ZNHL_CLOSE_MS` | 20 s | Longest time from the close to the end of the connection, whatever the client does. At most 1,600 bytes are on their way at the close, so a client that takes a little over 80 bytes a second still gets all of them. |
| `ZNHL_SEND_MAX` | 1,600 bytes | Most bytes on their way to one client. See [below](#memory-for-sending). |

- When the app still writes to a stalled client, the send fails and the
  request ends as for a client that reset the connection.
- When the link changes or the service stops, connections that are still closing
  are reset at once.
- Six places hold clients and closing connections. When all six are in use, the
  next client waits for one of them, so for 20 s at most if they are closing.
- While a reply is written, nothing limits its total time. A client that keeps
  taking 80 bytes a second holds its place for as long as the reply lasts.
  Keep replies small.

### Memory for sending

All sends on the badge take their memory from one lwIP heap of 8,000 bytes
(`MEM_SIZE`): HTTP replies, HTTPS requests, DNS, DHCP and TCP
acknowledgments. Received data has its own pool. lwIP would let one
connection queue 6,400 bytes. The transport limits an HTTP client to 1,600, two
full segments. The other images and the HTTPS transfers keep their limits.

The host test measures this with the heap at 8,000 bytes. Its headers are
larger than the badge's, so the badge has slightly more left:

| Clients that stopped reading | Heap left with the limit | Without it (6,400) |
| --- | --- | --- |
| None | 7,424 B | 7,424 B |
| One | 5,760 B | 768 B |
| Two | 3,840 B | not reached |
| Three | 1,152 B | not reached |

- Without the limit, one stalled client took nearly the whole heap, and the next
  client got no answer. An HTTPS transfer sends from the same heap and would have
  had to wait too.
- With it, the next client is answered beside one stalled client. A 30,000-byte
  reply on the simulated link takes 315 ms with either limit, because the
  512 bytes per step are the tighter one.
- Three stalled clients still leave little, and a fourth can use up the rest.
  Then every connection waits, HTTPS included, until the first deadline frees
  memory after 10 s. The transport cannot prevent that. Only a larger heap
  can, see item 14 [below](#work-left-for-ctf12).

## Evidence

| Evidence | Where | What it shows |
| --- | --- | --- |
| Host | `netnative-http-transport-tests` | 188 checks with the real network service, server binding, Rust rules, TCP leaves and pinned lwIP on the unix port, with TCP clients on a simulated link: requests, 5,000-byte bodies, a 30,000-byte reply to a client that stops reading for a while, clients that never read on or take one byte a second, each deadline, client limits, no free connection, listening from core 1 with and without an answer and with a stop during the wait, instance stop, link loss, shutdown, restart and VM reset. 14 more checks run with lwIP's heap at the badge's 8,000 bytes. 25 planted faults are caught. |
| Image audit | `tufty2350-ctf` | Identity, flash layout, linked and absent symbols, frozen modules, the pinned figures and the reserve verdict. It rejects the networking candidate and the full image in this image's place, and a map with 1 KiB more HTTP SRAM. |
| Local measurement | Not in CI | The reductions and the radio estimate above. |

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
    ordinary browsers can want more than five connections, and three clients that
    stopped reading nearly fill the 8,000-byte lwIP heap. Both cost SRAM. A
    `MEM_SIZE` of 16,000 in this image alone would take 8,000 bytes more and
    hold four stalled clients at the 2,688 bytes that the third one took in
    the test.
15. Move the transport and its patches from `experiment/netnative` into
    `firmware/` when the image is no longer an experiment.
16. Settle the flash reserve, then update `CTF_PINS`, `CTF_RESERVE_VERDICT` and the
    list of absent symbols in the audit.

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
