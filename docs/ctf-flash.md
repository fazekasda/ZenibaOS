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
| With the launcher icon grid of GH03, against 393,216 B | 442,972 B | +49,756 B |
| With the stack guard of K03 | 437,768 B | +44,552 B |
| With the waiting HTTP clients of K10 | 437,424 B | +44,208 B |
| With rate readback diagnostics | 437,232 B | +44,016 B |
| With the kernel fixes of K04, K05 and K07 and the diagnostics | 436,576 B | +43,360 B |
| With K06, K08, K09, K11 and the independent launches | 433,544 B | +40,328 B |
| With the stuck app handling of K16 | 431,136 B | +37,920 B |
| With the reply headers of CTF15 | 430,496 B | +37,280 B |
| Without the parser's shared arena, CTF30 | 430,608 B | +37,392 B |
| With the hotspot start of CTF26 | 428,176 B | +34,960 B |
| With the UDP endpoints of CTF16 | 424,600 B | +31,384 B |
| With the answer deadline of CTF28 (the build for 40C3) | 424,280 B | +31,064 B |
| With the file system lock, the change to the two formats and the scan refusal (the current image) | 421,920 B | +28,704 B |

The [access point](ctf-radio.md) takes 21,304 bytes, the store and the mailbox
of CTF19 together 16,360.

## What changed

### Rust library

Three settings apply to this image's library only (`ctfRustProfile` and
`ctfRuntimeLib` in `experiment/netnative/default.nix`):

- `opt-level = "s"`, `codegen-units = 1` and `lto = "fat"`. The other images
  keep the profile in `firmware/Cargo.toml`.

CTF20 also made a free slot of the HTTP session table all zeros, so the 22,264-byte
table is in `.bss` and flash has no copy of it. A reset frees the slots in place.
That was a patch for this image. K03 moved it into the source, so every native
networking image has it.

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
with this image's settings. It runs the crate's 707 tests and the six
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

Core 0 has 26 KiB of stack, with a guard below it (K03). This holds for this image,
for `tufty2350-netnative` and for the images built from it. Before K03 it had 12 KiB
and no guard. Core 1 has 16 KiB.

The table has the deepest path through the Rust code of each call as CTF20 measured
it, from the disassembly. The C and Python frames above it, and the C callbacks below
it, are not counted.

| Call | CTF11 build | CTF20 build |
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

CTF20 found two problems. The CTF11 build put a whole session table (22,264 bytes)
on the stack in every HTTP server reset. The slots are now freed in place. And
forgetting a saved network in Settings needed at least 13,768 bytes of the 12,288
in `tufty2350-netnative` and 12,528 in this image. Nothing reported the overflow. K03
fixes both.

#### Since K03

- The Wi-Fi records and the peers of the HTTP server are in static memory, not in
  stack frames. So are the buffers of a FAT format and of a request header, which are
  on the heap.
- Python stops itself 12 KiB below the top of the stack, as before. The rest is for
  a native call at that depth and for the interrupts on it.
- The stack limit register of the processor (MSPLIM) marks the end
  (`stack/zeniba_stack_guard.h`). An overflow faults and writes nothing below the
  stack. The badge restarts. The next start prints
  `ZenibaOS: core 0 ran out of stack at 0x........; the badge restarted`, or `in a call
  near` when the processor could not save its registers, and
  `_zeniba.stats()["stack_fault"]` has the address. With the access point on the air,
  [its guard](ctf-radio.md#how-it-ends) cuts the radio's power first.
- The flash service switches to a stack of its own and clears the limit for that
  time. That stack has no guard. The limit also does not watch core 1.
- `ctf/stack.py` reads the disassembly of both images. Their checks fail for a
  function frame over 1,024 bytes that has no listed exception, for a native call
  over 8,192 bytes, and when less than 3,072 bytes would be left in the worst case.
  [What the figures cover](#what-the-figures-cover) says what they leave out.

The deepest static path of a call from Python, in bytes, without the Python above it:

| Call | `tufty2350-netnative` before | after | This image before | after |
| --- | --- | --- | --- | --- |
| Join a network | 11,800 | 6,048 | 10,304 | 6,320 |
| Forget a network | 11,624 | 6,728 | 10,440 | 7,144 |
| Forget all | 11,608 | 6,720 | 10,448 | 7,280 |
| Save | 10,760 | 5,952 | 9,584 | 6,440 |
| Edit | 10,776 | 5,952 | 9,584 | 6,432 |
| Poll | 10,432 | 5,832 | 9,592 | 6,008 |
| Format a FAT volume | 5,232 | 1,144 | 5,232 | 1,144 |

The worst case on core 0, with Python at its limit:

| Part | `tufty2350-netnative` | This image |
| --- | --- | --- |
| Python at its limit, and the last call over it | 12,312 | 12,312 |
| The deepest native call | 6,728 | 7,280 |
| The deepest native call where PendSV can come in, with PendSV | 9,556 | 9,404 |
| One more interrupt | 404 | 404 |
| Sum, with the larger of the two rows above | 22,272 | 22,120 |
| Free of 26,624 | 4,352 | 4,504 |

The stack takes 14,336 bytes more SRAM, and the records about 2,800. Both come from
the SRAM range below the stack. It holds the Python heap only on a badge whose PSRAM
did not come up. That heap shrinks from 221,244 to 204,108 bytes in
`tufty2350-netnative` and from 146,972 to 129,820 in this image.

No V1 image has these paths. V1's Wi-Fi settings are Python code. V1 badge runs used
up to 4,864 bytes of this stack.

#### What the figures cover

The sum is not a bound for all that these images can run. It covers ZenibaOS's own
natives, the entries of the access point, PendSV and the interrupt handlers, as
`ctf/stack.py` reads them. The guard is for the rest. The rest is:

- In the vendor's code the audit follows a call through a pointer only where it has
  an entry for it. In these two images, 353 functions have a call without an entry or
  a frame of a size that is only known when they run, and the audit skips that. It
  skips 22 loops too. It prints both numbers and fails when they change.
- The compiler and an import count as nothing. So do Python callbacks, which Python's
  own limit holds to the upper 12 KiB, a `hard=True` interrupt handler included.
- A native finaliser runs while a native call waits, so it comes on top of that call,
  and counts as nothing.

The finalisers were counted once by hand on these two images, with 296 bytes from the
wait to the finaliser. No check repeats it.

| Finaliser | Bytes | Where PendSV can come in |
| --- | --- | --- |
| `network.PPP` | 4,744 | 1,376 |
| A file of the settings volume (littlefs) | 2,328 | 2,328 |
| An SSL socket | 2,032 | 560 |
| A socket | 1,992 | 40 |
| A file of the app volume (FAT) | 1,136 | 1,136 |

With the deepest of these on top of the deepest wait, the free stack is 3,224 bytes in
`tufty2350-netnative` and 2,756 in this image. So nothing overflows, but this image is
then under the 3,072 bytes of margin. That takes an app that makes a `network.PPP`
and drops it while it is active. Without such an app, 3,224 and 3,440 bytes stay
free.

#### What restarts the badge now

Before K03 an overflow ran into the memory below the stack. On a badge with PSRAM
nothing used that memory, so some programs that overflowed did no harm. They restart
the badge now:

- A filled `framebuf.poly()` with a few thousand vertices. It takes 4 bytes of stack
  for each vertex (`extmod/modframebuf.c`). About 3,500 are enough from deep Python,
  and about 6,000 from anywhere.
- Deep native recursion that does not call `mp_cstack_check()`.

Nothing limits repeated restarts. An app that starts at each boot and overflows
restarts the badge again and again. Hold C while the badge starts. The recovery screen
opens before the saved apps, their extensions and the Wi-Fi join. A double tap of RESET
starts USB disk mode, also before them ([Recovery](author-guide.md#recovery)). Boot
apps cannot be changed after a start with C held, because the launcher then has no
Settings. So copy the app's folder to a computer over USB, delete it on the drive, and
set the boot slots to `none` before you copy it back
([steps](ctf-event-hour.md#when-it-freezes-at-every-start)). This is from the source: the frozen
`boot.py` and `main.py` run, not those on a volume, and the shell reads button C before
it starts an app. It was not tried on a badge with a real overflow. A path of the
firmware that overflows before the shell reads the button would need new firmware:
HOME/BOOT with RESET opens the boot ROM drive before any firmware runs.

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
| One other interrupt, with what the processor saves | 404 | 404 | 404 |
| PendSV on the station, with what the processor saves | 5,148 | 5,148 | 5,148 |
| **Sum on the station** | 11,640 | 11,176 | 11,448 |
| Free of 26,624 on the station | 14,984 | 15,448 | 15,176 |
| Sum with the hotspot up, where PendSV takes 3,068 | 9,560 | 9,096 | 9,368 |
| Free of 26,624 with the hotspot up | 17,064 | 17,528 | 17,256 |

Before K03 the stack had 12,288 bytes and only an award with the hotspot up left the
3,072 free bytes that the audit asks for. V1 writes its settings with the same rename.

Citizen's 12 frames are taken at the award's figure for 12 frames, not one by one.
At 248 bytes each they would take 472 bytes more. One branch of `delete()`, which
removes a file left from an earlier write, is 13 frames deep and only opens a file.
Citizen's `list()`, `read()` and `unread()` are up to about 19 frames deep, write
nothing and are not summed. The [inbox test](../tests/citizen/test_inbox.py) checks the
number of frames down to the write, not the bytes.

This is a hand count from the disassembly and the compiled Python of this image. No
check repeats it. It leaves out a garbage collection inside the call, its finalisers,
and raising or printing an exception. An overrun faults and restarts the badge.
Nothing was measured on a badge.

### Open bench runs

None of these has run:

- Boot, launcher, Clock and Minutely with this image, and the stack watermarks of
  both cores.
- The stack watermark after a settings save, an award, a PIN change, and an unlock
  and a delete in Citizen.
- Join, save, forget one and forget all networks in Settings, then the core 0
  watermark, `stack_peak`, and `stack_fault`. Expected: no restart, `stack_fault` is
  `None` and `stack_peak` of core 0 is below 26,624. A low watermark proves nothing
  about paths that did not run.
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
