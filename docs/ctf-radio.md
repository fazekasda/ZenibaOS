# CTF access point (CTF12)

The image `tufty2350-ctf` has the code for a small WPA2 network of its own, for
the hotspot mode of the [CTF](ctf.md). This page describes who can start it, how
it ends, what it costs and what a badge still has to show. The HTTP server that
runs on it is in [ctf-network.md](ctf-network.md).

**The image that is built by default cannot start it.** The start is left out at
build time. A separate bench build has it. Whether an access point may be used at
an event is a question for the people who run the network there, and it is open.
[ctf.md](ctf.md#can-we-run-it-at-congress) has the rules of the venue. Nothing on
this page is an answer to it.

Nothing here has run on a badge. All of it is host work.

## In short

- The access point starts only when the worker of the package folder `ctf` asks
  for it. It never starts after a boot, a wake, a soft reset or a crash.
- It needs a WPA2 key. There is no open network.
- It ends with the worker, however the worker ends, and on Sleep, USB disk mode,
  shutdown and soft reset.
- Off means that the radio chip has no power, and the firmware reads that back. If
  it cannot, the badge restarts with the radio's power off.
- Afterwards Wi-Fi stays off until the wearer selects Reconnect, or the badge
  wakes or restarts.
- It takes 17,680 bytes of flash and 26,392 bytes of SRAM. Of the SRAM, 24,484
  bytes are for more connections and network memory.
- With it the image is 142,416 bytes above its [flash reserve](ctf-flash.md#rule),
  and the bench image 141,000 bytes.

## The build-time lock

| Package | Can start an access point | For |
| --- | --- | --- |
| `tufty2350-ctf` | No | Everything |
| `tufty2350-ctf-bench-ap` | Yes | The bench runs of H02 and CTF13, each at the maintainer's request |

The bench image has its own board name, version and file names
(`zenibaos-ctf-bench-ap.*`). No other package, image list or default uses it.

Without `ZENIBA_AP_UNLOCKED=1` three things are different, and each is enough:

- `Radio.hotspot()` raises `OSError(EOPNOTSUPP, "this image cannot start an
  access point")` before it looks at its arguments.
- The driver's function that configures an access point is not compiled, so the
  image does not contain it.
- The driver's function that turns the access point on refuses to.

`experiment/netnative/ctf/ap.py` reads the linked image and says which of the two
it is: `this image cannot start an access point` or `this image CAN start an
access point`. The check `tufty2350-ctf` fails if the normal image can, and it
proves that by giving the bench image the normal image's name.

## For the worker (CTF19)

The calls are those of the general radio binding, `znet`. In this image it has only
what the access point needs: there is no `connect()` and no `configure()`.

```python
import znet

radio = znet.claim_radio(takeover=True)     # changes nothing yet
radio.hotspot("ParcelDesk-7", key=key, channel=5)

i = znet.info()
up = i["mode"] == znet.MODE_HOTSPOT and i["phase"] == znet.PHASE_UP
server = znet.http_listen(80)               # after it is up

radio.off()
i = znet.info()
down = i["mode"] == znet.MODE_OFF and i["phase"] == znet.PHASE_DOWN
server.close()
radio.release()
```

| Call | Meaning |
| --- | --- |
| `znet.claim_radio(takeover=False)` | The right to use the radio. `EPERM` for anyone but the worker of the folder `ctf`. `ENODEV` while the network service is stopped or the radio could not be set up. With `takeover=True` the start may end an HTTPS transfer of another app. Without it `hotspot()` raises `EBUSY` while one runs. |
| `radio.hotspot(ssid, key=…, channel=…)` | Starts it. `ssid` has 1 to 32 bytes, `key` 8 to 63 printable characters, `channel` is 1 to 13. All three are needed. The station leaves its network first. |
| `znet.info()` | A `dict` with `mode`, `phase`, `cause`, `epoch`, `ssid`, `channel`, `address` and more. |
| `radio.clients()` | The hardware addresses of the phones in the network |
| `znet.capabilities()` | `max_clients` is what the radio took as its limit. `hotspot_protected` is `False` in the locked image. |
| `radio.off()` | Ends it |
| `radio.release()` | Gives the right back, and ends the access point if it is up |

Rules for the caller:

- **Ask `info()` whether it worked.** `hotspot()` returns `None` when the start was
  carried out, even if the radio then failed. In that case `info()` has the mode
  off and the cause `DRIVER` (8).
- **`EBUSY` can also mean that core 0 was busy** for more than 200 ms. The start was
  then not carried out and will not be later. Wait a second and try again.
- `hotspot()` keeps core 0 busy while the radio's own firmware loads, so the
  foreground stands still for that time. H02 measures it.
- **The answer that it is down is `info()`** with the mode off and the phase down.
  `off()` alone is not the answer. Report a failure if it does not come. Usually
  the badge then restarts before the worker can report anything.
- Close a `Server` yourself after `off()`. Its listener and its connections end
  with the network, but the object stays open.
- To start again, call `hotspot()` again. Each network has a new epoch and needs a
  new `http_listen()`.
- Do not keep the key. The firmware copies it for the start and overwrites its
  copies. It is never in `info()`, in a log or in a file. The driver keeps it in
  its own memory until the power goes off.

The address is always `192.168.4.1/24`. Phones get `192.168.4.16` to `.23` for 24
hours. The answer names no router and no DNS server, so a phone may warn that the
network has no internet.

**Clients.** The limit is four: two players, a visitor and one more. It is set in
the radio, and the start fails if the radio does not take it. Whether the radio
keeps to it is a question for H02. Behind it stands the DHCP server with eight
addresses.

**Not yet possible.** Rates, beacon interval, width and power are the radio's
defaults. CTF13 sets and reads them back in `zeniba_ap_before_up()` in
`znet_ctf_radio.c`. The driver calls it when the access point is configured and
not yet on the air. Any error it returns stops the start.

## How it ends

| What happens | What ends the access point |
| --- | --- |
| `off()`, `release()` | The call |
| The worker returns, crashes or is replaced | Core 0 looks at every step whether the holder still runs. It takes the radio back at the next step, whether or not the worker cleaned up. |
| Stop in Processes | The same, as soon as the worker is told to stop and before it has ended |
| Sleep, USB disk mode, shutdown | The network service stops the radio first, before anything else of it |
| Soft reset | The same |

A stop takes the power of the radio chip first. It sends no command to the radio, so a
radio that no longer answers cannot prevent it. The phones see the network vanish
without a goodbye. The listener, the connections, the DHCP server and the interface
end in the same step.

**A stop that cannot be shown.** The firmware reads the power pin and the driver's
state back. If either is wrong, or a teardown was refused or did not finish, the
badge restarts: the pin is driven low first, interrupts are off, and nothing
starts the radio after the boot except the saved Wi-Fi network. This is never
reported as done.

**A failed board start.** This is item 6 of the list below. The setup of the radio
runtime takes a lock and fills tables. It does not touch the chip. So a failure
leaves nothing half up. The claim then raises `ENODEV`, and Wi-Fi and Settings work
as before. The next end of the network service (Sleep, USB disk mode, soft reset,
shutdown) restarts the badge with the radio off, because a runtime that never
started cannot prove a quiet radio. An immediate restart would be worse: the
failure would come back at each boot, and the badge would never get to its
launcher.

**A failed start of the access point.** Ten commands go to the radio. If the
firmware download, the configuration, the security, the client limit or the last
command fails, the radio loses its power and `info()` says `DRIVER`. The start also
reads the security settings back and stops if the radio does not report WPA2 with
AES. The driver ignored such errors before. Its patch is
`ctf12-cyw43-ap.patch`.

The host test runs every end in every state: claimed, the call just before the
mailbox, the call in the mailbox, a failed start, up, playing with three phones,
phones gone with data on the way, and an `off()` in the mailbox.

## What the wearer sees

- While the access point is up, each Settings call that would change Wi-Fi is
  refused: "An app uses the radio for its own network. Stop the app in Processes,
  then try again."
- After it, Wi-Fi is off. **Reconnect** in Settings brings the saved network back.
  A wake or a restart does too.
- Item 7 of the list below is not changed here. No function gives C the key of a
  newly selected network, and that boundary is the maintainer's. An app that asks
  for the saved network after such a selection is refused in images that have
  `connect()`. This image has none, so its wearer never sees that refusal.

## How it is built

The network service keeps the station, as in every image. The radio runtime
(`firmware/runtime/znet_radio_*.c`) drives only the access point. The switch between
them is `experiment/netnative/ctf/znet_ctf_radio.c`. Four patches connect it, on this
image's copies only:

| Patch | What it does |
| --- | --- |
| `ctf12-service-radio.patch` | The network service starts, steps and stops the radio and lends it the interface |
| `ctf12-runtime-radio.patch` | The restart path of the runtime takes a message, so the radio can use it |
| `ctf12-cyw43-ap.patch` | The lock, checked errors at the start, the hook before the air, one interface at a time, no DHCP server and no mDNS responder of the driver's on the access point, and events of phones that no longer count as events of the station |
| `ctf12-network-cyw43.patch` | `network.WLAN` offers no access point and no raw command to the radio |

`n50-ap-dhcp-server.patch` replaces the DHCP server. The build defines
`ZNR_HOTSPOT_ONLY`, `ZNR_RADIO_LIFECYCLE` and `ZNET_WITH_RADIO` for the whole image.
`ap.py` checks in the linked image that only the radio runtime starts a DHCP
server and that nothing else binds port 67.

## Memory of the network

`experiment/netnative/ctf/znet_ctf_lwip.h` sets lwIP's memory for this image alone. The
figures come from the host test with the same values. Its headers are larger than
the badge's, so the badge has a little more left.

| | Other images | This image | SRAM |
| --- | --- | --- | --- |
| TCP connections | 5 | 10 | |
| Receive buffers | 16 | 38 | |
| Segments | 32 | 48 | |
| lwIP heap | 8,000 B | 12,000 B | |
| Together | | | 24,484 B |

What the test measures:

| Case | With the values of the other images | With these |
| --- | --- | --- |
| One connection full of small, late and unordered segments | All 16 buffers taken, 82 frames lost | 19 of 38, none lost |
| One phone fills every connection it can open | All 16 taken, 387 frames lost, no connection left | 25 of 38, none lost, 6 of 10 connections |
| Clients that stopped reading | Four take 7,808 of 8,000 B | All five places take 9,760 of 12,000 B and 20 segments |
| Three browsers with four connections each | First page after 55 ms, last after 6,055 ms | The same |

- **One client cannot fill the receive pool.** Its size is the sum of all that can
  wait: 16 buffers for data that the app did not read yet, two for each connection
  and two more. lwIP holds nothing else. Segments out of order are dropped on the
  connections of the server, and the phone sends them again. HTTPS connections keep
  four. Fragments of packets are dropped, and lwIP's reassembly is left out.
- **Five readers that stopped leave 2,240 bytes.** That is enough for a lease, for
  the answer to the next client and for TCP's own replies. The next page comes when
  the first of them is cut, after about 15 s.
- The last page of the three browsers waits because the listener takes four new
  connections at a time and a phone repeats its attempt after 1, 3 and 6 s in the
  test. Memory is not the limit there.

**What each mode needs.** Station and access point are exclusive. HTTPS on the station
needs what the other images have: 5 connections, 16 buffers, 32 segments and 8,000
bytes. The access point needs the larger values. lwIP's pools are fixed at build time, so
station mode has them too and does not use them.

`firmware/src/net/admission.rs` names 10 connections, 48 buffers, 64 segments and
16,000 bytes for its full model. This image has fewer servers and clients than that
model. The full values would cost about 13,000 bytes more.

## Stack of core 0

Core 0 has 12,288 bytes of stack and nothing stops at its end. The access point runs
there. `experiment/netnative/ctf/stack.py` reads the disassembly of the linked image,
so C, Rust, inlining and link time optimization are all as they are in the image. It
follows every branch and every call, knows where each call through a pointer goes, and
fails for one it does not know.

| Path | Deepest | Deepest where PendSV can come in |
| --- | --- | --- |
| Boot and wake | 5,144 B | 1,120 B |
| Each step, with the start and the stop of the access point | 5,008 B | 984 B |
| Sleep, USB disk mode, shutdown | 5,088 B | 1,064 B |
| Soft reset | 5,088 B | 1,064 B |

PendSV runs the driver, lwIP and the DHCP server on the same stack:

| On top | Deepest |
| --- | --- |
| PendSV, station | 4,528 B |
| PendSV, access point, the DHCP server included | 2,960 B |
| Another interrupt | 288 B |

**The largest chain takes 8,760 of 12,288 bytes.** It is 2,608 bytes for the runtime
and nine nested Python calls above the service, 1,120 bytes at boot or wake, 4,528
bytes of PendSV, 288 bytes of one more interrupt and twice the 108 bytes that the
processor saves when an interrupt comes in. The check fails if less than
3,072 bytes are left, or if one part grows past its limit in `LIMITS`.

- The deepest point of the first table lies inside a driver call that holds PendSV
  off, so the two are not added.
- 616 bytes of the access point's part are one frame of the DHCP server. It holds a
  whole message of 548 bytes. A static buffer would take as much SRAM for good.
- **The stock mDNS responder takes about 2,600 bytes of the station's part**, in
  every image of the native networking line. It answers packets inside PendSV. On
  the access point this image leaves it out, since it has nothing to say there. For the
  station it stays, because leaving a stock feature out is the maintainer's
  decision.
- Not counted: a third IPv6 packet about a duplicate address that comes in while two
  others are at work. This is so on the station of each image.

### What CTF21 can use

The check covers the access point's paths and nothing else of core 0. The Settings
calls for Wi-Fi take up to 9,824 bytes in Rust alone and do not fit
([ctf-flash.md](ctf-flash.md#stack)). [CTF21](ctf-interfaces.md#tasks) owns them, the
stack limit and the check of all call chains. This task did not change those calls,
except that attach and reset take admission first.

These parts hold for any path of core 0 in this image:

| Part | Bytes | Holds for |
| --- | --- | --- |
| PendSV, station | 4,528 | Every path on which PendSV can come in while the station is on. 3,504 of it are one packet, the rest are packets that come in while the driver waits. |
| PendSV, access point | 2,960 | The same while the access point is up |
| Another interrupt | 288 | Every path |
| Saved by the processor | 108 | Each of the two interrupts |
| Above a call of the service | 2,608 | Port startup 216, nine Python calls of 264, one builtin 16. Another binding has its own frame in place of the last one. |

- They change with lwIP, the driver or the mDNS responder. Without the responder about
  2,600 bytes of the first row go away.
- `stack.py` reads the image after link time optimization, Rust included. A new path
  is an entry in `ROOTS`, and its calls through pointers go into `CALLS`.
- The first table is not for reuse. It holds for the access point's paths only.

## The list of CTF11

The numbers in brackets are the requirements in
`firmware/runtime/znet_radio_lifecycle.h`.

| Item | State | Evidence or gate |
| --- | --- | --- |
| 1. Name clash in the dispatch | Closed | Both images link |
| 2. `znr_port_reboot()` | Closed | `znet_ctf_radio.c`. Test: with a power pin that stays high, each of the seven ends restarts the badge |
| 3. Sources and build flags for the whole image | Closed | `ctfRuntime` in `default.nix`. The WLAN aliases stay out, and the audit rejects them |
| 4. DHCP server and port 67 [8] | Closed | `ap.py` on the linked image. Renewal with real phones: H02 |
| 5. Boot, step, stop and VM reset on core 0 [5] | Closed | `netnative-ctf-radio-tests`: every end in every state |
| 6. Failed board start [6] | Closed | [Above](#how-it-ends). Test: `failed_board_start` |
| 7. Saved key for C [1] | The maintainer's decision | Not changed. The refusal stays |
| 8. Settings attach and reset [3] | Closed | They take admission. A swap beside a radio that is not down restarts the badge |
| 9. A Settings write beside a start [4] | Closed | The start takes admission before it reads the busy flags, and a Settings write holds it. Tests: `settings_race`, `settings_during_start` |
| 10. The idle step [10] | Closed | It takes no admission. Test: `idle_step_and_settings` |
| 11. Budgets [9] | Closed for this image | Items 12 to 14. The managed socket and the portal stay out |
| 12. Epoch and address for HTTP | Closed | Test: `one_epoch_per_network` |
| 13. Teardown | Closed on the host | Test: `ends`. On a badge: H02 |
| 14. Memory | Closed on the host | [Above](#memory-of-the-network). With real phones: H02 |
| 15. Move out of `experiment/` | Open | When the image is no longer an experiment |
| 16. Reserve, pins and absent symbols | Closed | 142,416 bytes above the reserve, `CTF_SHORT` is 0. See [ctf-network.md](ctf-network.md#figures) |
| Mailbox and step times [7] | Gate | H02, step 11 |

## H02: the bench run

H02 needs the maintainer's request for that run and a place where a test network
disturbs nobody. A shielded box or a room away from other users is best. It is not
a run for the venue. Restore the normal image at the end.

The worker for it is `experiment/netnative/ctf/bench/ctf`. It starts one access point
when it is launched, says the key on the USB console, serves a few pages and reports
every five seconds. The host test runs the same file.

You need the badge, a USB cable, four phones or laptops, a fifth client, and a Linux
laptop with a Wi-Fi adapter that can capture (`$IF` below, channel 1).

**Prepare**

1. Build both images and note their digests and the commit:
   ```sh
   nix build .#tufty2350-ctf -o ctf
   nix build .#tufty2350-ctf-bench-ap -o ctf-bench-ap
   sha256sum ctf/*.uf2 ctf-bench-ap/*.uf2
   nix build .#checks.x86_64-linux.tufty2350-ctf -o ctf-audit
   cat ctf-audit/ap.txt ctf-audit/ap-bench.txt
   ```
2. Back up the badge as in the [bench procedure](v1-bench.md#before-any-run).
3. Copy `experiment/netnative/ctf/bench/ctf` to `/system/apps/ctf` in USB disk mode.
   Move an installed `ctf` package away first. Do not select it in Boot apps.
4. Start a capture on the laptop and leave it running for the whole session:
   ```sh
   sudo iw dev $IF set type monitor && sudo ip link set $IF up
   sudo iw dev $IF set channel 1
   sudo tcpdump -i $IF -w h02.pcap
   ```

**The locked image**

5. Flash `tufty2350-ctf` and launch the worker. Expected on the console: `no access
   point: OSError(95, …)`. Expected in the capture: no frame of `ZenibaOS-bench`.
   Wi-Fi goes on. If this step fails, stop here.

**The bench image**

6. Flash `tufty2350-ctf-bench-ap`. Start it without a saved network, then with one.
   Wait two minutes each time. Do the same after Sleep and wake, after USB disk mode
   and after Ctrl-C and Ctrl-D on the console. Expected: no beacon from the badge in
   any case.
7. Launch the worker. Note the times of `claim_radio()` and `hotspot()`, and how long
   the foreground stands still. Expected: `mode 2 phase 2`, then `listening on
   192.168.4.1`. From the first beacon note the channel, the beacon interval, the
   rates and the security elements. This is what CTF13 has to change.
8. Security. Join with the key. Expected: WPA2 with CCMP in the association. Then try
   a wrong key, no key, and a client set to WPA with TKIP. Expected: none of the
   three gets in. If a client that offers WPA with AES gets in, record it: the
   driver allows that suite.
9. Clients. Join four phones and then the fifth client. Expected: `limit of the
   radio: 4`, `clients 4`, and the fifth is refused. Each phone has an address from
   `.16` to `.23`. Let one phone leave and join again. Expected: the same address.
   On a Linux client renew the lease (`sudo dhcpcd -n $IF`) and read the answer in
   its log. Expected: the same address, 24 hours, no router and no DNS server.
   Note what each phone says about a network without internet and whether it stays.
10. Pages. Open `http://192.168.4.1/` on each phone, then `/big` on all four at once,
    and reload ten times. Expected: every page arrives. Then switch the Wi-Fi of one
    phone off in the middle of `/big`. Expected: the others go on.
11. Times [7]. Leave Citizen in the foreground and let it draw for ten minutes with
    the phones reloading. Note the largest `slowest clients()`. Expected: far below
    200 ms. Above that, calls fail with `EBUSY`.
12. Ends. For each row launch the worker, join two phones, load `/big` on one and
    cause the end during the load. In the capture note the last beacon and the time
    from the action to it. Watch for ten more minutes after the last row. Expected:
    the beacons stop at once and do not come back until the next launch.

    | End | How | Expected on the console |
    | --- | --- | --- |
    | The call | `/off` | `verified down: True` |
    | A crash | `/crash` | The error of the worker |
    | Stop | Processes, the worker, B | |
    | Sleep | Launcher, Sleep | |
    | USB disk mode | Launcher row 900 | |
    | Soft reset | Ctrl-C, then Ctrl-D on the console | |
    | Power | Pull the cable and switch the battery off | |

13. Settings. While the access point is up, select Reconnect in Settings. Expected:
    the text under [What the wearer sees](#what-the-wearer-sees). End the worker and
    select it again. Expected: the saved network comes back.
14. Channels. Set `CHANNEL` in the worker to 5, 9 and 13, and launch it each time.
    Expected: beacons on that channel, or no beacons and `mode 0` with cause 8 if the
    radio refuses the channel. With 14: no access point, an error from `hotspot()`.
    A beacon on any other channel is a failure.
15. Takeover. Let a foreground app load something over HTTPS and launch the worker
    during the transfer. Expected: the access point starts and the transfer ends with an
    error in its app. Set `TAKEOVER = False` and do it again. Expected: `no access point:
    OSError(16,)` and the transfer finishes.
16. Repeat. Launch the worker and end it with `/off` twenty times. Expected: twenty times
    `verified down: True` and no restart of the badge.
17. Stack. Before step 7, after it and after step 12 press Ctrl-C on the console and
    read `stack_peak` of core 0 with `import _zeniba; print(_zeniba.stats())`. Expected:
    the access point does not raise it above 8,760. Read it before step 13, since the
    Settings calls go deeper. 12,288 means that the stack was used to its end. A
    lower value does not prove that nothing overran.
18. Look for the line `ZenibaOS: the radio was not shown to be off; rebooting` in the
    console log of the whole session. Each one is a finding, although the badge did
    the right thing.

**Finish.** Flash the image the badge had, restore its files and remove the worker.
Record the board, the commit, both digests, the captures and the console log with the
keys removed.

The open mode in the text of H02 cannot be tested with this image, since it has none.
It stays with the general network image.

## Tests

| Check | What it shows |
| --- | --- |
| `netnative-ctf-radio-tests` | The network service, the radio runtime, the Rust rules, the HTTP server, lwIP, the DHCP server and the CYW43 driver, with the patches of the image, on a model of the radio chip with five phones: 113 scenarios on the unlocked build, 24 planted defects that they catch, and the locked build. The model refuses any access without power, on the wrong core or without the driver's lock, and any access point without WPA2. |
| `tufty2350-ctf` | `ap.py` on both images, and three images that it must reject: the bench image under the normal name, a frame of 4,000 bytes in the DHCP server, and a call through an unknown pointer. |
| `netnative-radio-runtime-tests`, `-lifecycle-tests`, `-service-tests`, `-admission-tests`, `-board-tests` | The parts of the runtime by themselves, with their planted defects |

What the tests cannot show: the model answers each command at once or fails it. Real
timing, the power pin, the radio's own firmware and two cores that really run at once
need the badge. The reader of the stack was compared with the compiler's own figures
(`-fstack-usage`) for 5,763 C functions, in a build before CTF20. 5,744 agree. The other 19 are
functions with a variable number of arguments, one name used twice and three that the
reader cannot follow. None of those three is on a path of the access point.

```sh
nix build -L .#checks.x86_64-linux.netnative-ctf-radio-tests
nix build -L .#checks.x86_64-linux.tufty2350-ctf
nix build .#tufty2350-ctf-bench-ap     # only for a bench run
python3 experiment/netnative/ctf/stack.py ctf/zenibaos-ctf.dis ctf/zenibaos-ctf.elf chains
```
