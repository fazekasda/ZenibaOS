# CTF access point (CTF12, CTF13)

The image `tufty2350-ctf` can start a small WPA2 network of its own, for the hotspot
mode of the [CTF](ctf.md). This page describes who can start it, how the radio is set,
how it ends, what it costs and what a badge still has to show. The HTTP server that
runs on it is in [ctf-network.md](ctf-network.md).

The maintainer decided on 22 December 2026 that the hotspot is allowed and that
everything is hosted on the badge. The [rules of the
venue](ctf.md#can-we-run-it-at-congress) still hold for how the radio is used, and
[the radio profile](#radio-profile) follows them.

A retail Tufty 2350 failed the rate check during startup on 23 December 2026.
The ZenibaOS CTF console identified MicroPython bw-1.29.0-gc-zenibaos-ctf.
The exact installed image digest was not verified.

With the saved CTF worker running, open CTF Controls, select Start game in
hotspot mode and confirm with UP. The button simulator reproduced the reported
error with Model Citizens skipped for that boot. The USB console printed
`[CYW43] access point: the radio did not keep the rates`. The driver accepted
`WLC_SET_RATESET` and answered `WLC_GET_RATESET`, but the count or rate bytes
differed from the requested list. Startup stopped before the access point went
on air. The console did not report the returned bytes, and no setting after the
rates was read. CTF26 changed the check: see [the rates](#the-rates) and
[the retry on a badge](#retry-on-a-badge). No badge has run the change.

## In short

- The access point starts only when the worker of `/system/apps/ctf` asks for it. It
  never starts after a boot, a wake, a soft reset or a crash.
- It needs a WPA2 key. There is no open network and no WPA.
- Channels 1, 5, 9 and 13 at 20 MHz, no rate below 12 Mbit/s in what the radio
  reports, power limit set to 6 dBm. Only a capture shows what is on the air. Each setting is read back. If one is refused or reads back wrong, nothing
  goes on the air. The rates get up to [three attempts](#the-rates), and are read once
  more when the network is up.
- It ends with the worker, however the worker ends, and on Sleep, USB disk mode,
  shutdown and soft reset. If core 0 stops looking after it, a timer ends it after
  20 seconds. A hard fault on either core ends it at once, with a restart.
- Off means that the radio chip has no power, and the firmware reads that back. If
  it cannot, the badge restarts with the radio's power off.
- Afterwards Wi-Fi stays off until the wearer selects Reconnect, or the badge
  wakes or restarts.
- It takes 21,304 bytes of flash and 26,704 bytes of SRAM. Of the SRAM, 24,484
  bytes are for more connections and network memory.
- With it the image was 138,792 bytes above the [flash reserve](ctf-flash.md#rule) of that time. The store and the mailbox came with CTF19.

## Which image can start it

Only `tufty2350-ctf`. There is no separate bench image and no lock in the build. What
keeps an access point from starting unasked is in the firmware:

| Safeguard | Where |
| --- | --- |
| Only a worker that runs from exactly `/system/apps/ctf` can claim the radio | `znr_port_may_claim()` |
| Only a call of `hotspot()` starts it. No boot, wake or restart does | The host test looks for one after each |
| WPA2 with AES or nothing | The binding, the driver's start and the check before the air |
| Every setting is read back before it goes on the air | `zeniba_ap_before_up()` |
| The rates in use are read again once the network is up | `zeniba_ap_after_up()` |
| Off is shown by the power pin | `zrb_radio_off()` |
| A timer that core 0 renews, and the same way out of a hard fault | `znet_ctf_guard.c` |

`experiment/netnative/ctf/ap.py` looks at the linked images. The V1 candidate,
`tufty2350-netnative` and `tufty2350-netnative-full` have none of this code, and this
change leaves their files as they were.

One thing is not new and not changed here: those images have
MicroPython's own `network.WLAN`, as Pimoroni's firmware does. It includes the stock
access point. No code of ZenibaOS uses it. In `tufty2350-ctf` it is taken out.

**A crash that repeats.** Boot apps can start the worker at each boot. A worker that
starts the access point by itself and crashes the badge would do so again after each
restart. The game's worker starts in `off`. If another version ever does it, hold C while
the badge starts. The recovery screen then opens and no worker runs.

## For the worker (CTF19)

The calls are those of the general radio binding, `znet`. In this image it has only
what the access point needs: there is no `connect()` and no `configure()`.

```python
import znet

radio = znet.claim_radio(takeover=True)     # changes nothing yet
radio.hotspot("ParcelDesk-7", key=key, channel=9)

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
| `znet.claim_radio(takeover=False)` | The right to use the radio. `EPERM` for anyone but the worker of `/system/apps/ctf`. `ENODEV` while the network service is stopped or the radio could not be set up. With `takeover=True` the start may end an HTTPS transfer of another app. Without it `hotspot()` raises `EBUSY` while one runs. |
| `radio.hotspot(ssid, key=…, channel=…)` | Starts it. `ssid` has 1 to 32 bytes, `key` 8 to 63 printable characters, `channel` is 1, 5, 9 or 13. All three are needed. The station leaves its network first. |
| `znet.info()` | A `dict` with `mode`, `phase`, `cause`, `epoch`, `ssid`, `channel`, `address` and more. |
| `radio.clients()` | The hardware addresses of the phones in the network |
| `znet.capabilities()` | `max_clients` is what the radio took as its limit, and 0 before the first start. `hotspot_protected` is `True`. |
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
- After `EBUSY` from `hotspot()`, do not call it again while `info()` has the hotspot
  mode, and give every call of one start the same key. The CTF's worker does both.
- Do not keep the key. The firmware copies it for the start and overwrites its
  copies. It is never in `info()`, in a log or in a file. The driver keeps it in
  its own memory until the power goes off. Then that and the buffer of the bus are
  overwritten.

The address is always `192.168.4.1/24`. Phones get `192.168.4.16` to `.23` for 24
hours. The answer names no router and no DNS server, so a phone may warn that the
network has no internet.

A phone keeps its address while it is in the network. Behind the eight addresses is
no list of eight phones for a day: when all are given out, a new phone gets the oldest
one whose phone is no longer in the radio's client list. The first request of the new
phone starts that search, and its next one gets the address.

**Clients.** The limit is four: two players, a visitor and one more. It is set in
the radio, and the start fails if the radio does not take it. Whether the radio
keeps to it is a question for H02.

**Errors**, for the texts of Controls:

| Call | Error | Meaning |
| --- | --- | --- |
| `claim_radio()` | `EPERM` | Not the game's worker |
| | `ENODEV` | The network service is stopped, or the radio could not be set up at boot |
| | `EBUSY` | Core 0 was busy, or somebody has the claim |
| `hotspot()` | `ValueError` | No key, a key or a name of the wrong length, or a channel outside of 1 to 14 |
| | `EINVAL` | Any channel but 1, 5, 9 and 13 |
| | `EBUSY` | Core 0 was busy, an HTTPS transfer runs and the claim has no `takeover`, or Settings is changing Wi-Fi |
| `hotspot()`, `off()`, `clients()` | `EPERM` | The claim was given back or taken away |
| `off()`, `release()`, `clients()`, `capabilities()` | `EBUSY` | Core 0 was busy |
| `http_listen(80)` | `EADDRINUSE` | A server on port 80 is still open. Close the old one first |

If core 0 took a call just before the 200 ms were over, the call raises `EBUSY` and
still runs to its end. So after any `EBUSY`, look at `info()` before the next step.

## Radio profile

CTF13. The driver's hook `zeniba_ap_before_up()` in `znet_ctf_radio.c` sets these when
the access point is configured and not yet on the air. Then it reads all of them back,
since one setting can change another. A refusal, no answer or a wrong value ends the
start: the radio loses its power, `info()` has the cause `DRIVER`, and the console names
the setting.

| Setting | Value | Set with | Read back |
| --- | --- | --- | --- |
| Channel | 1, 5, 9 or 13, others raise `EINVAL` | `WLC_SET_CHANNEL` (30) | `WLC_GET_CHANNEL` (29) |
| Width | 20 MHz | Follows from the channel command | `chanspec`, which has channel, band and width |
| 802.11n | Off. Its lowest rate is 6.5 Mbit/s | `nmode` 0, with the radio's MAC down | `nmode` |
| 802.11b rates | None, see [the rates](#the-rates) | `WLC_SET_GMODE` (110), 2 for G only, and the rate list | `WLC_GET_GMODE` (109) and the rates |
| Protection for 802.11b neighbors | Off. It would send at 802.11b rates | `WLC_SET_GMODE_PROTECTION_OVERRIDE` (151), 0 | 150 |
| Rates | 12 and 24 Mbit/s basic, 18, 36, 48 and 54 | `WLC_SET_RATESET` (72), `rateset` | `WLC_GET_CURR_RATESET` (114), `cur_rateset` or `WLC_GET_RATESET` (71) |
| Multicast rate | 12 Mbit/s. The driver used 11, an 802.11b rate | `2g_mrate` | `2g_mrate` |
| Beacon interval | 100 units of 1.024 ms, 102.4 ms | `WLC_SET_BCNPRD` (76) | `WLC_GET_BCNPRD` (75) |
| Power limit | 6 dBm, as 24 quarters. The bit that lifts the limits of the country and the board stays 0 | `qtxpower` | `qtxpower`. 6 dBm or a lower step passes |

The rules of the venue ask for the channels, the width, the rates, the interval and the
power. 802.11n, the protection and the multicast rate had to be set as well, because
each of them brings in rates below 12 Mbit/s. The fastest rate is then 54 Mbit/s.
The badge sends about 100 KB/s at most, so nothing is lost.

**G only is not a proof.** In Broadcom's open driver `brcmsmac`, the G mode "G only"
keeps the 802.11b rates in the rate set and only makes the OFDM rates basic. So reading
back `gmode` 2 does not show that 802.11b is off. What shows it on the badge is the rate
list, and what proves it is a capture.

### The rates

One rule holds for every set of rates that the radio reports: 1 to 16 rates, each of
them 12, 18, 24, 36, 48 or 54 Mbit/s, and at least one of them basic. The order and
which ones are basic do not matter. No rate below 12 Mbit/s ever passes.

The rates **in use** are read with `WLC_GET_CURR_RATESET` (114). If the radio refuses it,
with the variable `cur_rateset`, and if it refuses that too, with `WLC_GET_RATESET`
(71). The reason is that command 71 may keep the old list on this chip while the radio
uses the new one, as reported for another Infineon chip in
[wifi-host-driver issue 23](https://github.com/Infineon/wifi-host-driver/issues/23).
That is not proven for the CYW43439. If 114 or `cur_rateset` passes and 71 says
something else, the start goes on and the console says `accepted, but rates(71) …`.

Up to three attempts are made in one start, all before the network is on the air. After
each, the rates in use have to pass:

1. `WLC_SET_RATESET` with the list above.
2. The variable `rateset` as the `wl` tool sets it: a count, 16 rates and 16 MCS bytes.
3. `WLC_DOWN`, `nmode` 0, `gmode` 2, `WLC_SET_RATESET`, `WLC_UP`. Down and up may put
   settings back, so then every other setting is made again, the key included, and
   read back.

`gmode` stays 2 in all three. After a command that got no answer no other is sent, so
there is no further attempt. If all attempts fail, the radio loses its power and
`info()` says `DRIVER`.

**Once on the air.** A radio could rebuild its rates when the network comes up. So the
rates in use are read once more then. If they fail the rule, or nothing answers, the
radio loses its power at once and the start ends with `DRIVER`. After that the console
says which reads failed or which rates were wrong. Every other setting had passed
before the network came up. The guard timer and the
teardown cover this window. **A few beacons may already have been sent by then.** So the
independent capture of H02 stays a gate before any use at a venue.

**The console.** A start that fails at a later part, the DHCP server or the interface for
example, has the line `access point: the start failed at …`, which names that part.
Each failed attempt prints one line with the rates that were read, in
hex, in the radio's units of 500 kbit/s with bit 7 for a basic rate. Before a start
gives up, the console gets one line for each setting with what was wanted and what the
radio says, and one for each of the three rate reads. It has no key and no network name.
For example:

```
[CYW43] access point: rates, attempt 2: the variable rateset
[CYW43] access point: gmode want 0x2 got 0x2
[CYW43] access point: nmode want 0x0 got refused
[CYW43] access point: want rates count 6: 98 24 b0 48 60 6c
[CYW43] access point: got rates(114) count 8: 82 84 8b 96 0c 12 18 24
```

If the check reached its time limit, the line `access point: the check reached its time
limit` comes before the settings.

If a command got no answer, these lines stop there. A radio that is only slow has its
own time for this log: the line then says `out of time`, and the log stops.

### Time

Each radio command can block about 2 s when the chip is silent: 1 s for room on the bus
and 1 s for the answer. The first command without an answer ends the check, and nothing
else is sent, so a chip that goes silent adds at most 2 s. A chip that answers but
slowly gets no command from the check once it has run for 10 s. The third attempt can
then still be inside the driver's seven settings of an access point, at most 14 s more,
so the check takes at most 24 s plus the 50 ms after `WLC_UP`. The log of a failed check
then has up to 3 s, and none of its commands starts later than 26 s after the check
began, so check and log together take at most 28 s, apart from the time to print. A
print does not wait while the 2 KiB buffer of the USB console has room, or while no
program on the computer has the port open. If a program has it open and does not read,
each piece of a line can wait 500 ms once the buffer is full. From the code, a failed
start could then hold core 0 for about 30 s. It ends by itself. So keep the reading
program running, or close the port. A start that passes the check has no
log, and its read on the air takes at most 6 s. Core 1 waits up to 30 s for `hotspot()`.
That wait also covers the radio's firmware load and the driver's own commands, so a chip
that answers every command slowly can still make `hotspot()` raise `EBUSY`. The call
then runs to its end. The shutdown cover is not affected, since a stop sends no command
to the radio. The guard timer is armed after the check, and the read on the air takes at
most 6 of its 20 s.

**The rate of the beacon.** No command that we found covers it: neither Infineon's
driver nor the `wl` tool has one that sets or reads it. The radio should take the lowest
basic rate, 12 Mbit/s. Only a capture shows it.

**The power at the antenna.** `qtxpower` is a limit that the image asks for, and reading
it back shows that the radio holds the request, not what it sends. The radio may have a
higher minimum of its own: Broadcom's open driver for other chips, `brcmsmac`, raises
its target to at least 8 or 10 dBm (`phy_cmn.c`, `phy_int.h`). The `wl` tool has three
commands that report power, `curpower` (command 256, also in `whd_wlioctl.h`),
`txpwr_target_max` and `txinstpwr`. The image uses none of them, and it is not known
whether this firmware has them. `curpower` is left out on purpose: the tool's own source
warns that it can crash the firmware. So only the measurement in H02, step 6, counts.

**What is not proven.** The radio's own firmware is a binary, and its table of commands is
in the chip's ROM. So the host cannot see whether this version (7.95.61) accepts every
command above. If it refuses one that has no stand-in, no access point starts and the
console says which: `access point: the radio refused …` or `the radio did not keep …`. That is the first
thing that H02 shows.

The image uses the worldwide country code `XX`. The radio may restrict channel 13 under
it. Phones set to a North American region may not see channel 13.

Sources:

- Commands, their numbers and formats: `whd_wlioctl.h` and `whd_wifi_api.c` in
  [Infineon's wifi-host-driver](https://github.com/Infineon/wifi-host-driver), release
  2.3.0, which supports this chip.
- What the values mean: `wlu.c` of the Cypress `wl` tool, in the
  [published sources of the Nest thermostat](https://nest-open-source.googlesource.com/nest-learning-thermostat/5.10/cypress-utility):
  `gmode`, `gmode_protection_override`, `rateset`, `bi`, `2g_mrate`, `chanspec` and
  `txpwr1`, which uses `qtxpower`.
- The order: Linux's `brcmfmac` sets the beacon interval before the access point is
  up, and `brcmsmac` puts the default rates back when the G mode changes. So the rates come
  after the mode.
- `nmode`: Broadcom's `bcmdhd` sets it to 0 before the interface is up. The `wl` tool
  has no text about it. That it needs the MAC down is taken from there and is the
  least certain part.

## How it ends

| What happens | What ends the access point |
| --- | --- |
| `off()`, `release()` | The call |
| The worker returns, crashes or is replaced | Core 0 looks at every step whether the holder still runs. It takes the radio back at the next step, whether or not the worker cleaned up. |
| Stop in Processes | The same, as soon as the worker is told to stop and before it has ended |
| Sleep, USB disk mode, shutdown | The network service stops the radio first, before anything else of it |
| Soft reset | The same |
| Core 0 makes no step for 20 s | A timer. Its interrupt takes the radio's power, and the badge restarts |
| A hard fault on either core | The fault handler takes the radio's power at once, and the badge restarts |

A stop takes the power of the radio chip first. It sends no command to the radio, so a
radio that no longer answers cannot prevent it. The phones see the network vanish
without a goodbye. The listener, the connections, the DHCP server and the interface
end in the same step.

**The timer.** Core 0 looks after the access point once per step of the shell. After a
Ctrl-C on the console, or while an app's callback never returns, there are no steps, and
the worker on core 1 would go on with nobody to stop it. So a hardware timer (TIMER1)
runs while the access point can be on the air, and each step sets it back. After 20 s
without a step its interrupt drives the power pin low and restarts the badge. The next
boot says: "core 0 stopped or a core faulted with the access point up; its power was
cut and the badge rebooted".

- 20 s is longer than what the shell can take with nothing wrong, about 15 s if all of
  its waits come together.
- On the console this means: after a Ctrl-C you have 20 s for the prompt while the
  access point is up. Take it down with `/off` first.
- The interrupt runs from SRAM and calls nothing, so it needs neither the flash nor the
  other core. It has to wait while core 0 has its interrupts off, which is a fraction of a
  second for a flash erase.
- Two calls of an app are not covered. After `machine.disable_irq()` on core 0 without an
  end the interrupt never comes. `machine.lightsleep()` stops the timer with the core.
- It does not use the watchdog until it is due. After USB disk mode, after a start that
  the watchdog caused and after its own restart, the watchdog reads as enabled with no time
  left. The timer neither reads nor changes that, and still ends the access point. The host
  test has these three cases.

**A hard fault.** A fault runs at priority -1, above the timer's interrupt, and both
cores use one vector table, in SRAM. The SDK's handler is a `bkpt`, so a fault on core
0 would hold the interrupt off for good, and after a fault on core 1 core 0 would go on
renewing the timer. The access point would stay on. So the handler of the native
images, the stack guard's (`stack/zeniba_stack_guard.h`), hands every fault that is
not a stack overflow to this image.
With the guard armed it sets the stack limit to 0 and the stack pointer to a small stack
of its own, since the fault may be a bad stack pointer, and goes on as the timer does.
Without, it stays a `bkpt`, as before. No other fault handler is enabled, so bus,
memory and usage faults end up here too.

- A stack that overruns on core 0 faults at the stack limit (K03). The guard writes
  its record, then, with the radio guard armed, goes on as the timer does, and the
  radio's power is cut before the restart. The next boot reports both.
- The guard is armed late in a start, before the network can be on the air. If core 1
  faults earlier in the start, core 0 can finish it with a dead worker. Sleep, USB disk
  mode or switching the badge off then ends the access point.
- On the way out the pin is driven low first, then the watchdog is set to restart the
  badge after 20 ms.
- After a fault the other core may still run for those 20 ms. The handler drives the pin
  low again and again. If the other core stops or sets back the watchdog, the handler
  asks for the restart outright after 40 ms.
- A second fault inside the handler locks the core up, and nothing ends the access point
  then. Before the pin is low the handler only reads its flag, sets the two stack
  registers, saves a few registers on that stack and reads two words of SRAM.
- `ap.py` checks in the linked image that vector 3 leads to this handler in SRAM, and
  what it does.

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

**A failed start of the access point.** A start is about 50 commands to the radio. The
pinned driver takes every answer for a success. For the access point's part each
refusal, each missing answer and each error of the bus now ends the start, the radio
loses its power and `info()` says `DRIVER`. The start also reads back the security, the
name, the channel, the client limit and the [radio profile](#radio-profile). The patch is
`ctf12-cyw43-ap.patch`. The station treats answers as before.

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
| `ctf12-cyw43-ap.patch` | WPA2 only, checked errors at the start, 802.11n off, the hook before the air, one interface at a time, no DHCP server and no mDNS responder of the driver's on the access point, and events of phones that no longer count as events of the station |
| `ctf12-network-cyw43.patch` | `network.WLAN` offers no access point and no raw command to the radio |

`n50-ap-dhcp-server.patch` replaces the DHCP server. The build defines
`ZNR_HOTSPOT_ONLY`, `ZNR_RADIO_LIFECYCLE` and `ZNET_WITH_RADIO` for the whole image.
`ap.py` checks in the linked image that only the radio runtime starts a DHCP
server and that nothing else binds port 67.

## UDP endpoints

`znet.udp_listen(port)` (CTF16) gives the holder of the claim a UDP endpoint on
192.168.4.1. The calls and their errors are those of
[ctf-live-rounds.md](ctf-live-rounds.md#datagrams-ctf16). The code is
`experiment/netnative/ctf/znet_ctf_udp.c`, and two `ctf16-*.patch` files connect it to the
network service, the supervisor and the `znet` module. No other image has it.

- **Cores.** lwIP's callback on core 0 copies a datagram into the endpoint's ring of two
  and frees the buffer at once, so an endpoint never holds a buffer of the receive pool.
  `recvfrom()` copies it out. `sendto()` puts the datagram into a queue of four, and the
  next step of core 0 sends what was queued before it began, so a guest that sends without
  end does not keep core 0 there. So `True` means that the badge took it, not that it left.
  The guest's heap is in PSRAM, so no copy from or to it happens under the port lock.
- **Signals.** Each queued datagram signals the owner's watch, and so does a `recvfrom()`
  that leaves one behind. A dropped datagram signals nothing, so a flood cannot make more
  signals than the worker reads datagrams.
- **ARP.** A datagram for an address that ARP does not know waits in the queue, not in
  lwIP, and is dropped after 500 ms, the oldest already after 100 ms while the queue is
  full of such. So replies to made up addresses hold no lwIP heap.
- **Memory of lwIP.** A datagram that lwIP has no memory for is tried again in each step
  and dropped after 500 ms.
- **Ends.** `close()` and the finaliser send what was queued before them, in the next step,
  and then free the port. A datagram that waits for ARP or memory then is dropped. Every
  other end drops the queue: the instance's, the claim's, the access point's, a new
  interface epoch and the stop of the service.
- **Memory.** About 5.3 KB of static SRAM for the rings and the queue, and three more UDP
  PCBs (`MEMP_NUM_UDP_PCB` 5 to 8).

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

CTF16 adds three UDP PCBs on top, for 8. The heap stays at 12,000 bytes: an endpoint
keeps nothing in it between two steps. A datagram that finds no room is sent in a later
step.

What the test measures:

| Case | With the values of the other images | With these |
| --- | --- | --- |
| One connection full of small, late and unordered segments | All 16 buffers taken, 82 frames lost | 19 of 38, none lost |
| One phone fills every connection it can open | All 16 taken, 387 frames lost, no connection left | 25 of 38, none lost, 6 of 10 connections |
| Clients that stopped reading | Four take 7,808 of 8,000 B | All five places take 9,760 of 12,000 B and 20 segments |
| Three browsers with four connections each | First page after 55 ms, last after 6,055 ms | The same |

- **The pool has room for everything that connections in use keep**: 16 buffers for data
  that the app did not read yet, two for each connection and two more. Segments out of order
  are dropped on the connections of the server, and the phone sends them again. HTTPS
  connections keep four. Fragments of packets are dropped, and lwIP's reassembly is left
  out.
- **One phone can still fill it if it wants to.** Not in the sum are the first segment of a
  connection that waits to be accepted, more segments after a refused one, and answers
  to pings that wait for an address. In the test, five full connections, four new ones and
  12 pings take all 38, and 5 frames are refused. In a longer run of a review up to 225 were
  refused in 20 s. Lost frames are sent again, so the others see a delay and no outage:
  the player's page came after about 510 ms and a lease after about 1.5 s.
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

Core 0 has 26,624 bytes of stack and a guard below it (K03,
[ctf-flash.md](ctf-flash.md#stack)). It had 12,288 and no guard. The access point runs
there. `experiment/netnative/ctf/stack.py` reads the disassembly of the linked image,
so C, Rust, inlining and link time optimization are all as they are in the image. It
follows every branch and every call. In ZenibaOS's natives, the paths of the access
point, PendSV and the interrupts it knows where each call through a pointer goes, and
fails for one it does not know. The figures are not a bound for everything else:
[ctf-flash.md](ctf-flash.md#what-the-figures-cover) says what they leave out.

| Path | Deepest | Deepest where PendSV can come in |
| --- | --- | --- |
| Boot and wake | 5,672 B | 1,216 B |
| Each step, with the start and the stop of the access point | 5,544 B | 1,088 B |
| Sleep, USB disk mode, shutdown | 5,616 B | 1,160 B |
| Soft reset | 5,616 B | 1,160 B |
| Any call from Python, the Wi-Fi settings included | 7,280 B | 4,256 B |
| The vendor's code outside those calls | 5,696 B | 3,792 B |

PendSV runs the driver, lwIP and the DHCP server on the same stack:

| On top | Deepest |
| --- | --- |
| PendSV, station | 5,040 B |
| PendSV, access point, the DHCP server included | 2,960 B |
| Another interrupt | 296 B |

**The largest chain takes 22,120 of 26,624 bytes.** It is Python at its limit of
12,032 bytes with 280 for the last call over it, 4,256 bytes of a native call where
PendSV can come in, 5,040 bytes of PendSV, 296 bytes of one more interrupt and twice
the 108 bytes that the processor saves when an interrupt comes in. 4,504 bytes stay
free. The check fails if less than 3,072 bytes are left, if one part grows past its
limit in `LIMITS`, or if one function takes a frame over 1,024 bytes that `FRAMES`
does not list.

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

### What holds for any path

These parts hold for any path of core 0 in this image:

| Part | Bytes | Holds for |
| --- | --- | --- |
| PendSV, station | 5,040 | Every path on which PendSV can come in while the station is on. It is one packet and the packets that come in while the driver waits. |
| PendSV, access point | 2,960 | The same while the access point is up |
| Another interrupt | 296 | Every path |
| Saved by the processor | 108 | Each of the two interrupts |
| Python | 12,312 | Its limit of 12,032 and the last call over it |

- They change with lwIP, the driver or the mDNS responder. Without the responder about
  2,600 bytes of the first row go away.
- `stack.py` reads the image after link time optimization, Rust included. A new path
  is an entry in `ROOTS`, and its calls through pointers go into `CALLS` or `stack_natives.py`.
- The first table is not for reuse. It holds for the access point's paths only.

## The list of CTF11

The numbers in brackets are the requirements in
`firmware/runtime/znet_radio_lifecycle.h`.

| Item | State | Evidence or gate |
| --- | --- | --- |
| 1. Name clash in the dispatch | Closed | The image links |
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
| 16. Reserve, pins and absent symbols | Closed | 138,792 bytes above the reserve of CTF12, `CTF_SHORT` is 0. For the image of today see [ctf-network.md](ctf-network.md#figures) |
| Mailbox and step times [7] | Gate | H02, step 10 |

## H02: the bench run

H02 needs the maintainer's request for that run and a place where a test network
disturbs nobody. A shielded box or a room away from other users is best. It is not
a run for the venue. Restore the normal image at the end.

The worker for it is `experiment/netnative/ctf/bench/ctf`. It starts one access point
when it is launched, prints the key on the USB console, serves a few pages and reports
every five seconds. The host test runs the same file.

Each step says who does it:

- **bench**: the bench laptop, with a script. It has the badge's console, a Wi-Fi adapter
  that captures (`$MON`) and one that joins (`$STA`).
- **phones**: the maintainer, by hand, with four phones or laptops and a fifth client.

**Launching the worker takes a person at the badge**, also in a step marked **bench**.
The console gives the laptop a prompt only after Ctrl-C, which ends the shell's loop,
and without that loop core 0 makes no steps. So steps 5, 11, 13 and 15 need somebody
who launches the worker when the script asks.

**What the worker prints.** Each line is `H02 <ms> event=<name>` and then `key=value`
pairs, separated by a space. A value has no space.

| `event` | Keys | When |
| --- | --- | --- |
| `call` | `name`, `ms` | After `claim_radio`, `hotspot` and `off`: how long core 1 waited |
| `state` | `mode`, `phase`, `cause`, `epoch` | At each change. 2 and 2 is up, 0 and 0 is down |
| `start` | `ssid`, `channel`, `key`, or `error`, `errno` | After `hotspot()` |
| `up` | `address`, `channel`, `max_clients` | When it serves pages |
| `clients` | `n`, `slowest_ms`, or `error`, `errno` | Every 5 s |
| `down` | `verified` | After `/off`. 1 if `info()` shows it down |
| `busy` | `name` | A call found core 0 busy (`EBUSY`) and is made again |

**Prepare**

1. **bench.** Build the image and note its digest and the commit:
   ```sh
   nix build .#tufty2350-ctf -o ctf
   sha256sum ctf/*.uf2
   nix build .#checks.x86_64-linux.tufty2350-ctf -o ctf-audit
   cat ctf-audit/ap.txt
   ```
   Back up the badge as in the [bench procedure](v1-bench.md#before-any-run) and flash
   the image.
2. **bench.** Copy `experiment/netnative/ctf/bench/ctf` to `/system/apps/ctf` in USB disk
   mode. Move an installed `ctf` package away first. Do not select it in Boot apps.
   After USB disk mode the first soft reset or Sleep can restart the badge. That is a known
   fault of the shutdown cover and no finding of this run.
3. **bench.** Start a capture and leave it running for the whole session:
   ```sh
   sudo iw dev $MON set type monitor && sudo ip link set $MON up
   sudo iw dev $MON set channel 9
   sudo tcpdump -i $MON -w h02.pcap
   ```

**Nothing by itself**

4. **bench.** Start the badge without a saved network, then with one. Wait two minutes
   each time. Do the same after Sleep and wake, after USB disk mode and after Ctrl-C and
   Ctrl-D on the console. Let the capture go through channels 1 to 13 meanwhile, and set
   it back to 9. Expected: no beacon from the badge in any case.

**The start and the radio profile**

5. **bench.** Launch the worker. Expected: `event=state mode=2 phase=2`, then `event=up
   address=192.168.4.1 channel=9 max_clients=4`. Note `ms` of `claim_radio` and `hotspot`.
   If it says `event=state mode=0 … cause=8` instead, record every line of the console
   with `access point:`, as in [the retry on a badge](#retry-on-a-badge), and stop here.
   Record the same lines after a start that worked: they say which attempt did it.
6. **bench.** Check in the capture, for every frame that the badge sent since the start:
   - Channel 9, 20 MHz. No HT or VHT element in the beacon.
   - The beacon is sent at 12 Mbit/s. This is the value that the radio cannot report.
   - No frame at 1, 2, 5.5, 6, 9 or 11 Mbit/s, data, management and control alike.
   - Supported rates: 12 and 24 as basic, 18, 36, 48 and 54. No other.
   - Beacon interval 100 units, 102.4 ms between two beacons.
   - An RSN element with CCMP and PSK. No WPA element.

   Then measure the power with a spectrum analyzer or a calibrated receiver. Expected: at
   most 6 dBm. Without such equipment, compare the received strength with a device of known
   power at the same place, and record that it is an estimate.
7. **bench.** Security. Join with the key. Expected: WPA2 with CCMP in the association. Then
   try a wrong key, no key, WPA with TKIP and WPA with AES. Expected: none of the four gets
   in.

**Clients**

8. **bench.** Leases. Join, ask for an address and renew it:
   `sudo dhcpcd -n $STA`. Expected: an address from `.16` to `.23`, the same one again,
   24 hours, no router and no DNS server. Leave and join again. Expected: the same address.
   Then change the adapter's hardware address and join, nine times in a row
   (`sudo ip link set $STA address 02:00:00:00:00:01` and so on). Expected: the ninth gets an
   address as well, within a few seconds. If the capture and the join need the same adapter,
   take another Linux client for this step.
9. **phones.** Join four phones, then the fifth client. Expected: `n=4`, and the fifth is
   refused. Leave cellular on. Open `http://192.168.4.1/` on each phone, then `/big` on all
   four at once, and reload ten times. Expected: every page arrives. Then switch the Wi-Fi of
   one phone off in the middle of `/big`. Expected: the others go on. Note what each
   phone says about a network without internet, whether it stays, and whether it needs a
   confirmation. From one client ping the address of another and record whether it
   answers: the image sets nothing that keeps clients apart.
10. **phones.** Times [7]. Leave Citizen in the foreground and let it draw for ten minutes
    with the phones reloading. Expected: `slowest_ms` far below 200. Above that, calls
    fail with `EBUSY`.

**The end**

11. **bench**, with two **phones** if they are there. For each row launch the worker, join,
    load `/big` and cause the end during the load. Read the stack first (step 16), since a
    reset clears it. In the capture note the last beacon and the time from the action to it.
    Watch for ten more minutes after the last row. Expected: the beacons stop at once and do
    not come back until the next launch.

    | End | How | Who | Expected on the console |
    | --- | --- | --- | --- |
    | The call | `/off` | bench | `event=down verified=1` |
    | A crash | `/crash` | bench | The error of the worker |
    | Soft reset | Ctrl-C, then Ctrl-D within 20 s | bench | |
    | Core 0 stops | Ctrl-C and nothing more | bench | The beacons end after 20 s and the badge restarts. The next boot says that core 0 stopped or a core faulted |
    | A hard fault | `/fault` | bench | The beacons end at once and the badge restarts. The next boot says the same line. If the beacons go on, pull the cable and switch the battery off, and record it |
    | Stop | Processes, the worker, B | phones | |
    | Sleep | Launcher, Sleep | phones | |
    | USB disk mode | Launcher row 900 | phones | |
    | Power | Pull the cable and switch the battery off | phones | |

12. **phones.** Settings. While the access point is up, select Reconnect in Settings.
    Expected: the text under [What the wearer sees](#what-the-wearer-sees). End the worker
    and select it again. Expected: the saved network comes back.
13. **bench.** Channels. Set `CHANNEL` in the worker to 1, 5 and 13. Before each launch set
    the capture to that channel (`sudo iw dev $MON set channel 5`), and check as in step 6.
    Then launch once more and let the capture go through all other channels, two seconds
    each. Expected: beacons on the chosen channel, and on no other. A receiver can hear a
    neighbor channel, so read the channel in the beacon and not only the one of the capture.
    With 6: `event=start error=OSError errno=22` and no beacon.
14. **phones.** Takeover. Let a foreground app load something over HTTPS and launch the worker
    during the transfer. Expected: the access point starts and the transfer ends with an
    error in its app. Set `TAKEOVER = False` and do it again. Expected: `event=start
    error=OSError errno=16` and the transfer finishes.
15. **bench.** Repeat. Launch the worker and end it with `/off` twenty times. Expected:
    `verified=1` twenty times and no restart of the badge.
16. **bench.** Stack. Take the access point down with `/off`, press Ctrl-C and read
    `import _zeniba; print(_zeniba.stats()["stack_peak"])`. The first number is core 0. Then
    press Ctrl-D, which starts the shell again and begins a new measurement, and launch the
    worker for the next step. Read it before step 5, after step 10, and before each row of step
    11 that resets the badge. Read it before step 12, since the Settings calls go deeper.
    Expected: at most 22,120, and `_zeniba.stats()["stack_fault"]` is `None`. An
    overflow restarts the badge and `stack_fault` names the address after it.
17. **bench.** Look for the line `ZenibaOS: the radio was not shown to be off; rebooting` in
    the console log of the whole session. Each one is a finding, although the badge did
    the right thing.

**Finish.** Flash the image the badge had, restore its files and remove the worker.
Record the board, the commit, the digest, the captures and the console log with the
keys removed.

The open mode in the text of H02 cannot be tested with this image, since it has none.
It stays with the general network image.

## Tests

| Check | What it shows |
| --- | --- |
| `netnative-ctf-radio-tests` | The network service, the radio runtime, the Rust rules, the HTTP server, lwIP, the DHCP server and the CYW43 driver, with the patches of the image, on a model of the radio chip with phones: 409 scenarios, and 52 planted defects that they catch. Among them are each radio command refused, lost or never answered, each setting that reads back wrong, every end in every state, a stop of the service beside a worker, a scan while the service is stopped, and the timer. The model refuses any access without power, on the wrong core or without the driver's lock, and any access point without WPA2 or outside of the radio profile. |
| `tufty2350-ctf` | `ap.py` on the image, the fault vector and its handler included, and on three others for none of its access point. Two images that it must reject: a frame of 4,000 bytes in the DHCP server, and a call through an unknown pointer. |
| `netnative-radio-runtime-tests`, `-lifecycle-tests`, `-service-tests`, `-admission-tests`, `-board-tests` | The parts of the runtime by themselves, with their planted defects |

What the tests cannot show: the model is a guess at how a chip may behave. Real
timing, the power pin, the radio's own firmware and two cores that really run at once
need the badge. The reader of the stack was compared with the compiler's own figures
(`-fstack-usage`) for 5,763 C functions, in a build before CTF20. 5,744 agree. The other 19 are
functions with a variable number of arguments, one name used twice and three that the
reader cannot follow. None of those three is on a path of the access point.

```sh
nix build -L .#checks.x86_64-linux.netnative-ctf-radio-tests
nix build -L .#checks.x86_64-linux.tufty2350-ctf
python3 experiment/netnative/ctf/stack.py ctf/zenibaos-ctf.dis ctf/zenibaos-ctf.elf chains
```

### Retry on a badge

Start a hotspot game with the [hotspot example settings](ctf-hotspot.example.json)
as they are. `ctf-drive` installs this file as `settings.json`. Build the experimental
image with `nix build .#tufty2350-ctf -o result-ctf`. A settings file alone cannot
change the radio commands.

1. Flash the image and keep the USB console open from before the start.
2. Start the game in hotspot mode from CTF Controls.
3. Save every console line that has `access point:` or `do_ioctl`. One start is enough,
   whether it works or not.
4. If it works, note whether there is a line `rates, attempt 2` or `attempt 3`, or
   `accepted, but rates(71)`. Then check the beacons with a capture as in step 6 of
   [H02](#h02-the-bench-run) before any use.
5. If it fails, the wearer sees "the radio failed, the USB log says why". Do not try
   other rates. Record the lines.
