# Flash of the CTF image (CTF20)

This page says what the image `tufty2350-ctf` leaves out or builds differently
to stay above its flash reserve, how that is checked, and what else could go.
The image is described in [ctf-network.md](ctf-network.md). Nothing here was
measured on a badge.

## Rule

The reserve is 393,216 bytes (384 KiB) free in the 2 MiB firmware partition, the
floor of V1. CTF19 raised it from the 327,680 bytes (320 KiB) of the other native
networking images. The tables up to CTF19 count against 327,680.

From this change on, every change to this image either keeps it above the
reserve or says by how much it is short. The audit computes the free space from
the linked image and compares it with `CTF_SHORT` in
`experiment/netnative/audit.py`, which is 0. An image below the reserve fails
until `CTF_SHORT` states the exact shortfall. An image above the reserve fails
if `CTF_SHORT` still states one. A shortfall needs the maintainer's agreement.

## Result

| Step | Firmware use | Free | Distance to the reserve |
| --- | --- | --- | --- |
| CTF11 image | 1,824,612 B | 272,540 B | -55,140 B |
| Session table in `.bss`, Rust library with `opt-level = "s"` | 1,751,588 B | 345,564 B | +17,884 B |
| 48 frozen Python modules left out | 1,621,884 B | 475,268 B | +147,588 B |
| Rust library as one unit with link-time optimization (the image of CTF20) | 1,609,376 B | 487,776 B | +160,096 B |

Saved in total: 215,236 bytes.

Later tasks:

| Build | Free | Distance to the reserve |
| --- | --- | --- |
| The image of CTF20 | 487,776 B | +160,096 B |
| With the access point of CTF12 | 466,472 B | +138,792 B |
| With the store and the mailbox of CTF19, against 393,216 B | 450,112 B | +56,896 B |
| With the launcher icon grid of GH03 (the current image), against 393,216 B | 442,972 B | +49,756 B |

The [access point](ctf-radio.md) takes 21,304 bytes, the store and the mailbox
of CTF19 together 16,360.

## What changed

### Rust library

Three settings and one patch apply to this image's library only
(`ctfRustProfile` and `ctfRuntimeLib` in `experiment/netnative/default.nix`):

- `opt-level = "s"`, `codegen-units = 1` and `lto = "fat"`. The other images
  keep the profile in `firmware/Cargo.toml`.
- `patches/ctf20-session-zero.patch`. A free slot of the HTTP session table is
  now all zeros, so the 22,264-byte table is in `.bss` and flash has no copy of
  it. A reset frees the slots in place.

`opt-level = "z"` in place of `"s"` makes the library 3,844 bytes smaller. It
needs more stack in the Wi-Fi calls (about 11,270 bytes against 9,824), so it is
not used.

### Frozen Python

The image freezes the shell and what it imports, and nothing else. Left out:

| Group | Modules |
| --- | --- |
| Vendor launcher library and helpers | `badgeware` (with its parts), `board`, `easing`, `fetch`, `lsm6ds3`, `pimoroni`, `qwstpad`, `screenshot`, `secrets`, `wifi`, `hardware_test` |
| `micropython-lib` | `requests`, `mip`, `ntptime`, `webrepl`, `ssl`, `urllib.urequest`, `umqtt.simple`, `aioble`, `datetime` |
| `extmod/asyncio` | `asyncio` |
| Launcher icons, until the shell imports them | `zeniba_icons` |

`CTF_UNFROZEN` in the audit lists all 44 files. The four bench modules
`zeniba_experiment`, `zeniba_p05`, `zeniba_p08_apps` and `zeniba_p08_trace` are
not in that list, because `tufty2350-netnative` no longer freezes them.

Why this is safe:

- An app never sees a frozen module. The
  [author guide](author-guide.md#imports-and-files) promises that, and the
  loader enforces it. No V1 app can have used one of these.
- `experiment/netnative/ctf/frozen.py` follows every import from the boot files
  and the shell through the frozen sources of the built image. It fails if an
  import cannot be resolved, or if a frozen module is never reached. It also
  fails on a computed import, `exec`, `eval` or `compile` that it does not know.
- No C source of the image imports one of the names.
- `badgeware` could not run before either. It imports the vendor's `st7789`
  module, which no ZenibaOS image has.

One difference remains. **At the USB console** of this image, `import requests`,
`mip`, `asyncio`, `aioble` and the others now raise `ImportError`. `rp2` and
`_msc` stay.

## Checks

`nix build -L .#checks.x86_64-linux.tufty2350-ctf` fails when:

- a frozen module that was left out is back, or one is frozen that nothing
  reaches
- the Rust session table is not in `.bss`
- a pinned figure moved
- the image is below the reserve and `CTF_SHORT` does not say so, or the other
  way round

The unit tests of the audit and six planted defects for `frozen.py` show that
each of these rules fails when it should. The CTF tests also run with a stated
shortfall, and a throwaway image with 170,000 bytes of padding passed the whole
check once its shortfall of 9,920 bytes was stated.

`nix build -L .#checks.x86_64-linux.netnative-ctf-rust-tests` builds the crate
with this image's patch and settings. It runs the crate's 707 tests and the six
C host tests of the supervisor, relay, safepoint, heap sampling, operation table
and IPC table. `netnative-http-transport-tests` uses the same settings.

Every other host check that builds Rust code also ran once with these settings,
in a throwaway copy, and passed. Among them are the service workflow with TLS,
the V1 parity replay, the transfer, scan and restart tests, and the launcher
tests. They are not part of CI in that form.

## What depends on the optimization level

The library also holds the supervisor. These are the places where speed or stack
use matters:

| Assumption | Depends on the Rust build | Finding |
| --- | --- | --- |
| Watchdog cover of the network shutdown, 12 s | Hardly | The bound is three radio commands of 2 s each in C. Rust adds table work. |
| `REBOOT_DELAY_MS`, 100 ms | No | C code only |
| `WORKER_START_MS`, 1,000 ms | Slightly | The time goes into reading and compiling the worker in C. The supervisor calls on the way grew from 114 and 375 instructions to 438 and 664 (`spawn_worker`, `acknowledge`; static count over all branches). |
| Sections with interrupts off | No | The runtime's lock protects the C mailbox and operation table. No supervisor call runs inside it. |
| Rust's spin locks (`firmware/src/net/ffi/sync.rs`) | Slightly | They do not mask interrupts. The other core waits longer if a call takes longer. |
| HTTP request parsing and copying | Yes | Runs on core 0 in the shell's step. Throughput and frame time need the bench. |
| Stack depth | Yes | See below |

### Stack

Core 0 has 12 KiB of stack. Core 1 has 16 KiB. The table has the deepest path
through the Rust code of each call, from the disassembly. The C and Python
frames above it, and the C callbacks below it, are not counted. A function that
frees its frame before it jumps on, as the `memcpy` stub does, adds nothing. The
access point of CTF12 did not change these figures.

| Call | CTF11 build | This build |
| --- | --- | --- |
| `znx_http_server_reset` (frame of 22,264 B and the memory copy) | 22,344 B | 8 B |
| `znx_wifi_join_network` | 11,192 B | 9,144 B |
| `znx_wifi_forget_network` | 11,056 B | 9,816 B |
| `znx_wifi_forget_all` | 11,040 B | 9,824 B |
| `znx_wifi_poll` | 10,200 B | 9,056 B |
| `znx_wifi_reset` | 56 B | 6,816 B |
| `znx_http_server_open` | 112 B | 3,488 B |
| `zeniba_sv_launch_foreground` | 88 B | 240 B |
| `zeniba_sv_acknowledge` | 96 B | 232 B |

Two findings:

1. The CTF11 build put a whole session table (22,264 bytes) on the stack in every
   HTTP server reset. That is more than core 0 has. The patch now frees the slots
   in place, so no build setting can bring the copy back.
2. **Forgetting a saved network in Settings overflows the stack of core 0,** by
   the static count, in this image and in `tufty2350-netnative`. This change does
   not fix it. Task [CTF21](ctf-interfaces.md#tasks) does, for this image.

The count for the second finding:

| Part | `tufty2350-netnative` | This image |
| --- | --- | --- |
| Port startup | 216 B | 216 B |
| Nine Python frames, at least 208 B each | 1,872 B | 1,872 B |
| C binding of `zeniba_wifi` | 624 B | 624 B |
| Rust | 11,056 B | 9,816 B |
| Sum, at least | 13,768 B | 12,528 B |
| Core 0 stack | 12,288 B | 12,288 B |

Interrupts use the same stack, and they are not in this sum. PendSV runs the radio's
poll (`cyw43_poll_func`) with lwIP. On the station it can add up to 4,528 bytes: 3,504
for one packet, and more if others come in while the driver waits for the radio. About
2,600 bytes of that are the stock mDNS responder. One more interrupt can add 288. The
processor saves 108 bytes for each of the two.
[ctf-radio.md](ctf-radio.md#stack-of-core-0) has the measurement.

Nothing reports the overflow:

- Core 0 has no stack limit register set, so the processor does not fault.
- MicroPython checks its recursion limit when it enters Python code, not inside C
  or Rust.
- Below the stack is the SRAM range of the fallback heap. With PSRAM that range is
  unused and the overflow does no harm. Without PSRAM it holds the end of the
  Python heap, and the overflow overwrites objects there.
- `stack_peak` in `_zeniba.stats()` cannot show more than 12,288. That value means
  that the stack was used to its end or overflowed. A lower value does not rule an
  overflow out: it is the deepest word that was changed, and a function does not write
  to every word of its frame.

No V1 image has this path. V1's Wi-Fi settings are Python code. V1 badge runs used
up to 4,864 bytes of this stack.

### The store and the mailbox

Both run on core 0 and write files: the store in the shell's step, the mailbox in
the step, in Citizen's calls and on the Settings page. Their deepest call is a rename
on the private volume. From `os.rename` down it takes 2,576 bytes: through the VFS,
`mp_vfs_lfs2_rename`, `lfs2_rename`, the repair of orphans
(`lfs2_fs_deorphan`), a compaction with a split (`lfs2_dir_split`,
`lfs2_dir_compact`), a program with its read back (`lfs2_bd_prog`, `lfs2_bd_cmp`)
and the block device. A rename on the public FAT takes 2,296.

The deepest ways to that rename:

- Set PIN in Settings: 15 Python frames, from `main.py` to the mailbox's `_put`.
- An award: 12 Python frames, through the store's `step` hook.
- `unlock()` and `delete()` in [Citizen's inbox](ctf-citizen.md#the-inbox): 12 Python
  frames, from `main.py` to the mailbox's `_put`. `mark()` takes 11. Citizen's
  `main.py` makes each of these calls from its timer callback.

| Part, in bytes | Set PIN | Award | Citizen |
| --- | --- | --- | --- |
| Port startup | 216 | 216 | 216 |
| Python frames, 184 to 248 each | 3,056 | 2,504 | 2,504 |
| Closure, method and `fn(*args)` calls, and for Citizen the C under its callback | 240 | 328 | 600 |
| The rename | 2,576 | 2,576 | 2,576 |
| One other interrupt, with what the processor saves | 396 | 396 | 396 |
| PendSV on the station, with what the processor saves | 4,636 | 4,636 | 4,636 |
| **Sum on the station** | 11,120 | 10,656 | 10,928 |
| Free of 12,288 on the station | 1,168 | 1,632 | 1,360 |
| Sum with the hotspot up, where PendSV takes 3,068 | 9,552 | 9,088 | 9,360 |
| Free of 12,288 with the hotspot up | 2,736 | 3,200 | 2,928 |

The audit of the access point asks for 3,072 free bytes. Only an award with the hotspot
up leaves more, by 128 bytes. V1 writes its settings with the same rename.

Citizen's 12 frames are taken at the award's figure for 12 frames, not one by one.
At 248 bytes each they would take 472 bytes more. One branch of `delete()`, which
removes a file left from an earlier write, is 13 frames deep and only opens a file.
Citizen's `list()`, `read()` and `unread()` are up to about 19 frames deep, write
nothing and are not summed. The [inbox test](../tests/citizen/test_inbox.py) checks the
number of frames down to the write, not the bytes.

This is a hand count from the disassembly and the compiled Python of this image. No
check repeats it. It leaves out a garbage collection inside the call, its finalisers,
and raising or printing an exception. None of these sums has room for much of that.
Core 0 does not fault on an overrun: it writes below its stack, and nothing reports it.
Nothing was measured on a badge.

### Open bench runs

None of these has run:

- Boot, launcher, Clock and Minutely with this image, and the stack watermarks of
  both cores.
- The stack watermark after a settings save, an award, a PIN change, and an unlock
  and a delete in Citizen.
- Join, save, forget one and forget all networks in Settings, then the core 0
  watermark, `stack_peak`. 12,288 means the end was reached. Less proves nothing.
- Worker start times against `WORKER_START_MS`.
- Soft reset, Sleep and USB entry during a transfer, with the watchdog cover
  armed.
- Frame time and HTTP throughput with two clients.

## When the trust anchor is read

The native image does not read `/system/ca.der` at boot or at wake. The network
service reads it on core 0, inside its step, when a transfer starts TLS after
its TCP connection is up (`zns_tls_start()` in
`firmware/runtime/zeniba_net_service.c`). It reads again:

- at the first TLS start after the service was shut down, so after Sleep, a USB
  session or a soft reset
- at the first TLS start after the public volume was unmounted or mounted again
- at every TLS start while no usable anchor is loaded, for example because the
  file is missing

Only a transfer starts TLS. Setting the clock over the network does not. Only the
worker gets `zeniba_net`, there is one worker slot, and stopping a worker ends
its transfers. So no such read can happen while the CTF worker loads or runs,
unless the CTF worker itself starts an HTTPS transfer. System code that starts a
transfer of its own would change this and must be checked again.

The load still works with the size build. `netnative-service-host-tests` and
`netnative-service-workflow` read a test anchor from a mounted volume and verify
a server with it. `netnative-parity` covers a wrong name and an untrusted
certificate. No test measures the moment of the read. The order above follows
from the source.

## Further options

The image does not need these today. Each saving is a local link of this image
with only that part removed. Any of them is a maintainer decision, because an app
or the console can import what goes. The author guide names only `_zeniba`,
`_zeniba_board` and `zeniba_ipc` as built-ins for apps, but the loader does not
stop an app from importing the others.

| Left out | Saves | Cost |
| --- | --- | --- |
| Stock lwIP PPP | 22,296 B | `network.PPP` is gone. The badge has no modem. |
| Stock mDNS responder | 11,224 B | The badge no longer answers for its own name under `.local`. |
| IPv6 | 25,040 B | No IPv6 for stock sockets. The native service uses IPv4 only. |
| PPP, mDNS responder and IPv6 together | 54,488 B | All three |
| DTLS | 5,888 B | No DTLS in the stock `tls` module. The HTTPS client does not use it. |
| Stock `tls` module, TLS server and DTLS | 24,680 B | `import tls` fails. The native HTTPS client stays. It needs a replacement for the module's entropy hook. |
| WebREPL's C module | 1,072 B | None known. Its Python part is already out. |
| Breakout and sensor drivers | 89,052 B | No `breakout_*` modules for hardware on the QwST port |
| `ulab` | 109,680 B | No `ulab` numeric arrays |
| Bluetooth, radio firmware kept | 66,400 B | No `bluetooth` module |
| Bluetooth with the Wi-Fi-only radio firmware | 73,680 B | As above, and another firmware file for the radio, which this task must not touch |
| PicoVector | 193,928 B | No `picovector` drawing. The `powman` module borrows its buffer and would need its own. |

If space gets short, PPP, the mDNS responder and IPv6 are the first to consider.
Their cost to the wearer is the smallest.

Not possible as a switch: link-time optimization of the C code. The link fails,
because the runtime and the Pico SDK replace functions with `--wrap`.
