# Badge emulator

[rp2350sim](https://github.com/akhenakh/rp2350sim) is an RP2350 emulator written
in Go. This folder builds it at commit
`1caf8014d22ab30d4ee0a10a3b568c9fd20d7938` with the patches in `patches/`, each
of which fixes or adds something the firmware depends on and has a test. One of
them calculates PWM counters, so that the backlight PWM no longer stops the
emulator from skipping idle time. No firmware image depends on the emulator.

One patch adds the FPv5 instructions that the images use and fixes some that
gave wrong results. A chip reset restarts the cycle counter, as on the badge.
Scripts, the summary, `-snapshot-at`, `-touch-at` and the RTC count from the
start of the run, so a wait or a held button goes on over a restart.

The Rust image in `rust/` needs two more things. Patch 0020 models the salts and
the canary status of the redundancy coprocessor, which the start-up code of
embassy-rp uses. Every other instruction of that coprocessor still halts the
core. On the badge the boot ROM has already written the salts, so embassy-rp
skips its own writes. Here it always writes them, and the badge's branch is not
run. Patch 0021 puts the boot ROM's copy of `FLASH_DEVINFO` at `0x400e033c`, its
place in boot RAM on the chip, where the Rust flash driver accepts it. The
emulator does not check CPACR for any coprocessor, so an image that does not
enable one passes here. Patch 0022 gives a device the 10 ms after a USB bus
reset that the specification gives it. Without them the Rust image did not
enumerate again after a watchdog reset.

With the 10 ms, the first USB request of a start reaches the native image while it
sleeps 250 ms for its display, and the image answers after that sleep. The
emulator skips idle time in the 10 ms and while such a request is unanswered.
The first request keeps its cycle. The host polls on the same cycles as without
skipping, and takes a packet that the firmware or a DMA channel arms at a given
cycle at the same cycle. The firmware itself can answer a few cycles later or
earlier: a core that a skip wakes starts one cycle late, as after every skip.
If the firmware turns the start-of-frame interrupt on, both waits run cycle by
cycle, which is slow but exact. See
[issue 409](https://github.com/fazekasda/ZenibaOS/issues/409).

One older limit stays. While the fused display engine runs, it raises no
start-of-frame interrupt of its own once the device is enumerated. The frame
number and the raw status are right when the firmware reads them. The Tufty
board does not use that engine.

## Clock and speed

The emulated clk_sys is 250 MHz, as on the badge. It is a constant: the
emulator does not follow the PLL registers. A firmware that runs clk_sys from
PLL_SYS at another frequency gets one warning in the log, and its timing is
wrong. On these images that includes `machine.freq(48_000_000)`. Other sources
are not checked and give no warning, for example the step to 48 MHz from the USB
PLL before the badge powers itself off. Loading a snapshot does not repeat the
warning.

Memory delays are fixed numbers of cycles, so they are shorter in time than at
150 MHz. A flash cache miss (16 cycles) went from 107 to 64 ns, a PSRAM access
(4) from 27 to 16 ns, and the PSRAM delay of 20 in the CTF check from 133 to
80 ns.

Instruction timing is still not cycle exact. Do not take timing measurements
from the emulator. A snapshot saved by an emulator that ran at 150 MHz is
refused, and so is one from before patch 0021.

Computer time of the V1 candidate, measured when the clock changed, on an
i7-12700H that also did other work:

| | 150 MHz | 250 MHz |
|---|---|---|
| First boot, fresh flash | 36.9 s | 43.7 s |
| Boot from saved flash | 2.4 s | 2.5 s |
| Launcher after HOME, per virtual second | 2.33 s | 2.45 s |
| Busy code, per virtual second | 4.2 s | 6.3 s |
| Whole smoke check | 122 s | 124 s |

Busy code does the same work in the same computer time. It passes for less
virtual time.

## Run a badge

```bash
nix run .#sim
```

This runs the V1 candidate on an emulated Tufty 2350 until Ctrl-C, or until you
close its window. You need
Nix, with the `nix-command` and `flakes` features enabled, and a Linux user
namespace. Nothing else. The first run builds the image
and the emulator, which takes long. The badge's console appears in the
terminal. With a display (`WAYLAND_DISPLAY` or `DISPLAY`) a [window](#the-window)
shows the screen and takes the keys. Without one, open `screen.png` in the
state folder, whose path the command prints. It is rewritten up to once a
second, also beside the window. The Python prompt and files are reached over
[USB serial](#usb-serial).

```bash
nix run .#sim -- --image ctf           # v1-candidate (default), netnative, ctf
nix run .#sim -- --image my.uf2        # any UF2 of this flash layout
nix run .#sim -- --apps ./myapps       # apps folder for a new public volume
nix run .#sim -- --state ~/badge2      # another badge
nix run .#sim -- --fresh               # new flash file; the badge's data is lost
nix run .#sim -- --no-window           # as without a display
nix run .#sim -- --usbip               # offer the USB device to a Linux VM
```

- **State.** The default folder is `~/.local/state/zenibaos-sim/IMAGE`, under
  `XDG_STATE_HOME` if set, and `uf2-NAME` for a file. It holds `flash.bin`,
  `screen.png`, `console.log` (the last run) and `state.json`. It contains the
  firmware: do not publish it. While the badge runs, its
  [serial port](#usb-serial) is beside the folder, at `STATE.usb`.
- **Saving.** The flash file is written at Ctrl-C, SIGTERM, a closed terminal,
  a closed window and a badge reset. If the program is killed with SIGKILL or the computer goes
  down, what the badge saved since then is lost. The file is never half
  written.
- **Apps.** By default `apps/clock` and `apps/minutely`, and for `ctf` the files
  of `.#ctf-drive`. They go into a new flash file only.
- **Another image** on the same state: the new firmware and recovery
  partitions are written into the flash file, and both volumes are kept.
- **Other apps** named with `--apps`: the command stops and names `--fresh`.
  If only the default apps changed, it says so and keeps the state.
- **Folders.** `--state` takes a new, empty or state folder, and never your home
  folder or one above it, because the emulator can write all of it.
- **Output.** On a terminal, control characters of the console are left out.
  `console.log` keeps every byte.
- **A failed save** is reported, and the command ends with an error.
- **Speed.** The emulated clock never runs ahead of yours. It can fall behind,
  mostly during a boot.

The emulator is third-party code. It runs in the same sandbox as the
[smoke check](#smoke-check): no network, and of your files only `/nix/store`,
read-only, and the state folder. A UF2 of yours is read outside the sandbox.

## The window

| Key | Button |
| --- | --- |
| Up, Down | UP, DOWN |
| A, B, C | A, B, C |
| H, Escape, Home | HOME |
| R | RESET |

The key list is also in the window's margin. Keys are read by the character the
layout gives, and A, B, C, H and R are in the same place on US and Hungarian
keyboards. A held key holds the button, and key repeat presses nothing again.
When the window loses the focus, all buttons are released, and keys count
only while it has it. A key pressed with Ctrl, Alt or the Super key does nothing.
The mouse does nothing.

- **Hold at reset.** Hold C, press R and keep C until the recovery screen.
- **Disk mode.** Press R twice within a second, as on the badge. The badge
  shows its disk mode screen, but no computer sees a drive ([limits](#usb-serial)).
- **Close.** Closing the window ends the badge as Ctrl-C does: the flash file is
  saved and a failed save is reported.
- **A window that fails**, for example because the display goes away, leaves
  the badge running without it, with a message. Ctrl-C then ends it.
- **Picture.** The window shows the badge's picture at a whole multiple of
  320 x 240 with sharp pixels, two or three times at the start. It can be
  resized. With the backlight off it is black. Any other backlight level shows
  the picture at full brightness.
- **A dark screen** has a text in the window. Until the badge first turns its
  backlight on, it says that the badge is starting. A first boot takes about 35
  seconds on a desktop PC. Later, once the backlight was off for a second, it
  says that the screen is off. `screen.png` never has these texts.

Limits:

- The badge often runs slower than your clock, mostly during a boot. A press or
  release lasts at least 30 ms of the badge's time, so that a short tap counts.
  Times that the badge measures, such as the second for a double press of
  RESET, are in its own time, which gives you longer.
- There is no real boot ROM. HOME held at reset shows no `RP2350` drive, and the
  badge starts as usual.
- Holding RESET for about two seconds of the badge's time turns the badge off,
  as on the badge. The window goes black. Only R wakes the emulated badge. The
  other buttons and the clock's alarm are not wired to wake it.
- While the badge waits for a slow reader of the [serial port](#usb-serial), R,
  the other keys and the picture wait too.
- A soft reset, as `mpremote exec` does first, stops the backlight's PWM. The
  pin keeps the level it had at that moment, so the window can turn black while
  `screen.png` has the old picture, or stay lit. A badge does the same.
- On Wayland, monitors with different scales can make the window open too small.
  It then asks for its size once more. No automatic check has such monitors:
  `test_window.py` uses sizes measured with KWin. A window moved to a monitor
  with a smaller scale gets fewer pixels, so the picture can become smaller.
  Resize the window then.
- pygame and SDL add about 760 MiB to what `nix run .#sim` downloads and keeps.

`window.py` runs as a process of its own, outside the sandbox, and is the only
part that connects to the display. The emulator (`-panel-fd`, patch 0016) sends
it frames and takes button events over an inherited socket. A slow or stopped
window never stops the badge: one unsent frame is kept and a newer one replaces
it.

`tufty2350-sim-window-netnative` (`windowcheck.py`) runs the native image
with `badgesim.py` under Xvfb and presses keys with `xdotool`: it opens the
clock, goes home, holds C over a reset and compares what the window shows with
the screens of the smoke check. It then closes the window and finds in the
flash file what the badge saved last. It takes about half a minute on a desktop
PC, most of it the first boot. If the window fails while the check waits for a
screen, the check ends at once. [Planted faults](#planted-faults) show that it
can fail.

## The emulator itself

`nix run .#sim` is the command above. `nix build .#sim` builds the emulator
alone:

```bash
nix build .#sim                        # result/bin/rp2350sim
nix build .#checks.x86_64-linux.sim-tests
cat result/test-log.txt
```

The flags that serve `nix run .#sim` are off by default: `-realtime`,
`-stop-on-signal`, `-lcd-png-every`, `-usb-serial-fd` and `-panel-fd`. In such a run, flash and the picture are
written to a temporary file and renamed, and a failed last save of the flash
file ends with code 7.

## Tufty 2350 board

`tufty.yaml` describes the badge: PSRAM, the display, the six buttons, the RTC
and the two inputs the firmware reads at boot (USB power and the power
button). The package installs it as `share/rp2350sim/tufty.yaml`.

```bash
nix build .#sim
result/bin/rp2350sim -boards result/share/rp2350sim/tufty.yaml -board tufty \
  -flash flash.bin -seconds 5 -lcd-png screen.png -sensors
```

- `flash.bin` is a flash image. The emulator writes it back on exit.
- Screenshots are the 320 x 240 picture as the wearer sees it, in full
  colour. `-sensors` logs the backlight duty.
- The clock starts unset, so screens do not depend on the time of day.
- The tearing signal is 60 Hz with a 1.2 ms pulse. The real pulse width is not
  known.
- Known gap: while CS stays low, a new frame does not change the model's
  `VisualGeneration()` until the next RAMWR. The window, `-lcd-png` and
  `screenshot:` read the framebuffer and are not affected.

## Smoke check

`tufty2350-sim-smoke-v1-candidate` and `tufty2350-sim-smoke-netnative` boot the
image in the emulator with `apps/clock` installed, press buttons and compare the
screen. `tufty2350-sim-smoke-ctf` does the same for the CTF image with its own
apps ([below](#the-ctf-image)).

```bash
nix build -L .#checks.x86_64-linux.tufty2350-sim-smoke-v1-candidate
cat result/report.txt   # wall and virtual time of every run
```

Each of these two does four runs on one flash file. The native image then does
two more ([both slots](#both-slots-on-the-native-image)). It is the release
image and has the full set of checks; the V1 candidate has only these four runs.

| Run | Steps | What it shows |
| --- | --- | --- |
| first | Fresh flash. Launcher, A opens the clock ("clock not set"), HOME. Ctrl-C, then save a boot selection and a marker file at the Python prompt. | The image boots, formats the blank private volume, shows the three screens and takes a save. |
| reset | The screen is painted red, then `machine.reset()` at the Python prompt. | The badge boots twice. The script goes on over the restart and the launcher comes back. |
| second | Boot again. Then save a named worker selection. | The boot reads `(saved)` instead of `(default, no saved selection)`, the marker file is there and the private volume is `mounted`, not `formatted`. |
| recovery | C held at reset. | The recovery screen shows both volumes `mounted`. The named selection and `apps/clock` are still there. |

### Both slots on the native image

After its four runs, `tufty2350-sim-smoke-netnative` makes a new flash file
with the drive of `nix build .#ctf-drive`, saves `citizen` and `ctf` in the boot
slots and boots with a PSRAM delay of 20 (task HF16). Both apps are compiled at
the same time, one on each core. The run needs Citizen to draw its name card,
the Python prompt to answer and the worker to finish loading, with no failed or
raising app.

The native image prints no line when a worker has loaded or has its network
object, so the run reads both elsewhere:

1. After the name card it presses HOME, which holds Citizen, while the worker
   still loads for about 2 s ([why](#home-while-a-worker-loads)). Then it opens
   **Processes**. That page must
   show `running` for the worker; if it still shows `starting`, the run waits.
   The shell draws the page again when the supervisor reports the start.
   The page also counts the events that wait for the held Citizen. That number
   depends on the moment, so each one from 0 to 8 has its own expected picture.
2. The shell polls the network service in its loop. The first poll with the
   worker running opens the hand-over, and the worker's dispatcher on core 1 then
   puts `zeniba_net` into its modules. Later polls only send the worker an event
   about it. The run presses DOWN and waits for the new picture, by which time
   all of that is long done.
3. Then it stops the shell with Ctrl-C and asks at the prompt. The worker must
   be the instance that the shell spawned, in phase 2 (running), started once
   and never stopped, and `zeniba_net` must be in its modules.

What Citizen does when Ctrl-C comes does not count. `--fault no-handover` stops
the shell right after the name card and lets the worker load without the shell's
polls. The worker then runs without its network object, and the check fails.

The small reference apps do not show the HF16 fault: they booted at every delay
tried. The CTF app is made for the CTF image and its worker is only loaded here,
not used.

The native image without the parser fix fails this run. No package builds that
image. To make it from a checkout, in the repository's root:

```bash
nix build --impure -o arena --expr '
  let f = builtins.getFlake (toString ./.); in
  f.packages.x86_64-linux.tufty2350-netnative.overrideAttrs (old: {
    postUnpack = old.postUnpack + "\npatch -R -s -p1 --fuzz=0 -d micropython < ${f}/experiment/candidate/patches/hf16-parse-arena.patch\n";
  })'
nix run .#sim-smoke -- netnative --uf2 "$(realpath arena)/zenibaos-netnative.uf2"
```

It has the name of the real image, so do not flash it. Until task E19a the V1
candidate did these two runs, and its image without the fix (UF2 SHA-256
`e14e78a3…`) failed them. The two runs take about 110 s on an i7-12700H.

### HOME while a worker loads

The two-app run found a fault in the firmware on 26 December 2026. **It is fixed
in the native image, and since 31 December 2026 in the CTF image.** [File access
from two cores](../../docs/file-access.md) has the cause, the lock and the runs before
and after it.

HOME opens the launcher, and the shell then reads the packages on core 0. A
worker that is still loading reads its modules from the same FAT volume on core 1.
Without the lock, the worker then fails with a random error. These runs are of the CTF
build for 40C3 (UF2 `42460fca…`):

| Image | PSRAM delay | HOME after `worker CTF Controls spawned` | Console |
| --- | --- | --- | --- |
| CTF | 20 | 6.30 s | `failed to start: OSError at line 13` |
| CTF | 20 | 4.725 s | `failed to start: an exception at line 336` |
| CTF | 40 | 5.0 to 6.6 s | `failed to start: an exception at line 46` |
| CTF | 40 | 9.8 s | The worker starts, then `raised: AttributeError at line 489` |

Most other moments pass: 3 of 59 runs failed at a delay of 20, two of them
at the same moment, none of 26 at 22, and 6 of 22 at 40. No run without HOME or with HOME after the
worker ran failed. The native image without the lock passed 38 runs at 20
and 22 and failed at 22 and 40. The public volume was unchanged after every run, and Citizen
never failed. **B** on CTF Controls in the launcher starts the worker again, and so does a
reset. All of this is from the emulator, whose timing is not a badge's.

To see it, build `tufty2350-ctf` at commit `7ab229d8` and save `citizen` and `ctf` in its
boot slots with the
drive of `ctf-drive`. Start `rp2350sim` as `smoke.py` does, with the PSRAM delay
in the board file and this scenario:

```yaml
- { wait_console: { text: "worker CTF Controls spawned", timeout: 60s } }
- { wait: 6300ms }
- { button: { id: home, hold: 200ms } }
- { wait: 5s }
```

### The CTF image

`tufty2350-sim-smoke-ctf` (task CTF32) boots `tufty2350-ctf` with the drive as
`nix build .#ctf-drive` makes it: Citizen, the CTF app and their example
settings. It is the case that froze a badge
([Boot freeze](../../docs/ctf-stability-performance.md#boot-freeze)).

| Run | Steps | What it shows |
| --- | --- | --- |
| save | Fresh flash. Ctrl-C, then save `citizen` and `ctf` in the boot slots. | The image boots and takes the selection. |
| boot | Both apps start. Name card, B, the games menu, **Capture the flag**, HOME, CTF Controls, then the row **Rounds**. | The worker is spawned and Citizen launched, the worker has its store, Citizen draws, and the worker answers: **NO GAME YET** in Citizen and **6 of 6 can be played** in Controls. |

The boot run also fails on `failed to start`, `raised: `, `Traceback` or
`MemoryError` on the console, and on a core that halts. No
game is started, so the radio stays off; the example settings are for the
hotspot and are used unchanged. `smoke_ctf_screens.py` draws the expected
screens with the shell of this image and the files of `ctf-drive`. The name
card moves, so any one of its frames matches.

The boot run uses a PSRAM delay of 20 (`psram: { ..., latency: 20 }` in the
board file). Without a delay the old image did not fail. The number is a guess
that made the fault show. It is not a measured timing of the badge's PSRAM, and
a pass is no proof that the badge boots. The check takes about 2 minutes on a
desktop PC, most of it the boot run.

The hotspot is not part of the check. In a trial on 24 December 2026 with the
emulator's CYW43439 model in the board file, **Start game** asked its question
and the start then failed at the driver (`access point: the start failed at the
driver (-3)`). Controls showed the failure and the badge went on. The model
has a network that the badge can join, and nothing was found in it for an
access point of the badge's own.

To see the check fail, give it the same image with the parser's shared memory
back, which CI does not build:

```bash
nix build .#ctf-test-parse-arena -o arena
nix run .#sim-smoke -- ctf --uf2 "$(realpath arena)/zenibaos-ctf-test-parse-arena.uf2"
```

It is a separate package and not a `--fault` kind, so that neither CI nor the
other runs of `sim-smoke` build a second image.

A run also fails if a screenshot is missing, if the badge booted more often
than the run asks for (once, or twice in `reset`), if one of the shell extensions did not attach, or if one failed to import
or attach. `smoke.py` lists the extensions of each image. An extension that
attaches and is not listed fails too, so a change to an image's set needs the
same change there. Each run has a limit in
virtual time, so a failing run ends early.

`smoke_screens.py` draws the expected screens with our own shell on the unix
port, and `preview/replay.c` turns the draw calls into pictures, so a change to
a screen changes both sides. The V1 candidate's screens come from its own shell
sources. For the native image the same sources get the patches of its build
(`patchNativeShell` in `smoke.nix` reads them from there) and a stand-in for its
network service (`native_netsvc.py`). `smoke.nix` also has a digest of
the build commands and attributes in which the native image differs from V1.
When it changes, the evaluation stops until somebody has looked whether the
drawn shell needs the same change, and has set the new digest. The digest does
not see changed content of a file under the same name, V1's own part of the
build, or the CTF image's list of patches in `ctfScreens`. There the comparison
of the pictures is the guard. `smoke_pair_screens.py` draws the shell's pages of
the two-app run. Pictures are
compared in RGB565 with no tolerance. The four screens have no changing parts:
the emulated clock is unset.

A failure prints the screen's name, the box around the differing pixels, a text
view of that region (expected and found), the last console lines and the command
that runs it again. To keep the flash file and the screenshots:

```bash
nix run .#sim-smoke -- netnative --keep /tmp/sim-smoke/netnative   # or v1-candidate, ctf
```

rp2350sim is third-party code, so this command runs it in
[bubblewrap](https://github.com/containers/bubblewrap): no network, and of your
files it sees only `/nix/store`, read-only, and the kept folder. `/tmp` is
private. If your system does not allow unprivileged user namespaces, the
command stops with a message and does not run the emulator. The kept files
contain the firmware: do not publish them. `--fault wrong-reference`,
`--fault no-public`, `--fault fresh-second-boot` and `--fault no-reset` break
one thing on purpose, to see the check fail.

What it does not cover:

- `ACCESSCTRL.DMA` has no model in the emulator. It reads as zero, so an image
  that forgot to write it passes here and fails on a badge.
- Timing and speed. No result here is a measurement.
- Radio and USB behaviour. The check uses USB serial only to reach the Python
  prompt.
- The real boot ROM, flashing, power, battery and the backlight.
- Float corner cases. Some `.F32` values and FPSCR flags differ from an M33:
  NaN payloads and signs, and some exception flags. About 30% of `VNMLA` and
  `VNMLS` results with random operands have other flags, mostly inexact and
  underflow. Arithmetic, `VNMUL` included, ignores FPSCR.FZ and the rounding
  mode. `VCVT.F32.S32` and `.U32` ignore the rounding mode. Our three images
  have no instruction that writes FPSCR, so they run with the reset values.
- Screens other than those above. The buttons pressed are A, B, C, UP, DOWN and
  HOME.
- A running game: the hotspot, DHCP, DNS, the web server and the rounds.

## Native image and V1 candidate

What differs between the two images in the emulator (task E19a, 25 December
2026). Both ran the smoke check's first four runs, the workflow check and the
CI part of the power cuts, from one commit before task E18, and their console logs were compared
line by line.

| | V1 candidate | Native image |
| --- | --- | --- |
| Extensions | Also `zeniba_netapi` | Has none. Its built-in `zeniba_net` takes its place. |
| A worker gets the network | `netapi: zeniba_net handed to worker 1 (post 0)` | No line. The two-app run looks for `zeniba_net` in the worker's modules. |
| Python heap in use at HOME, smoke check | 165,024 bytes | 142,240 bytes |
| Python heap in use at HOME, workflow check | 124,672 bytes | 113,024 bytes |
| Shell | As in the sources | Patched, so tracebacks have other line numbers and one more function, `_tick` |
| Python banner | `ZenibaOS V1 candidate` | `ZenibaOS netnative` |

These are the same:

- Every other console line that the firmware prints in these runs.
- The expected pictures, drawn by each image's own shell: 4 of the smoke check
  and 106 of the workflow check. The patches add screens for a stuck app or
  worker and change texts after a failed shutdown. No check shows those.
- The flash writes: the number of erase and program calls in each run that has
  `-flash-busy`, and the units and outcomes of the power cuts.
- Virtual times, to 0.1 s. No run reported an access to flash or PSRAM during an
  erase or program.

The network is off in all of these runs, so nothing here compares the two
network services.

The [USB serial](#usb-serial), [window](#the-window) and [USB/IP](#usb-over-ip)
checks found these (task E19b, 25 and 26 December 2026):

| | V1 candidate | Native image |
| --- | --- | --- |
| USB product name, as in the path under `/dev/serial/by-id/` | `..._Tufty_2350__ZenibaOS_V1_candidate__...` | `..._Tufty_2350__ZenibaOS_netnative__...` |
| A soft reset before the network has started | Works | Works since 26 December 2026. Before that it stopped core 0, see below |

These are the same: the reasons for the two broken `wifi.json` files, on the page
and on the console, the 33 expected screens of the disk and host tests, what the
badge makes on a formatted drive, and the times, to a few seconds. The first soft
reset after a disk eject does not restart the native image.

### Soft reset before the network has started

A firmware fault that task E19b found. It is **closed for the native images** since
26 December 2026 ([what
changed](../../docs/network-native-reference.md#a-scan-while-the-service-does-not-run))
and for the CTF image since 31 December 2026. The [fault of
HOME while a worker loads](#home-while-a-worker-loads) is another one.

On the fixed native image (UF2 `40950324…`) the USB serial and window checks pass.
The window check does the first case of the table below: recovery is open, so the
network has not started when `mpremote` does its soft reset. The USB serial check may
miss the second case. It sends its first command after the console's
`launcher: 1 packages`, and the network service can start before the soft reset arrives.

A saved app and a saved worker that scan in `start()` were run by hand for the fix
(pull request 347): the scan is refused as busy, and the next try is accepted. No check
does those, and the other cases with a scan were not repeated. No scan completes in the
emulator, because its radio does not work: an accepted scan ends as `radio`.

The rest of this section describes images without the fix. The scan service
(`firmware/net/scan_service.c`) uses a port that only the start of the network
service sets. Until the network service has started since the badge's last hardware
reset (a soft reset does not count), two calls use a null pointer and stop the core:

- `zn_scansvc_reset()`, at every soft reset: the end of the Python VM
  (`zns_vm_end()`) calls `zwn_reset()`, and that calls it.
- `zn_scansvc_request()`, when an app calls `zeniba_wifiscan.Scanner().start()`.

The emulator then ends with

```text
msg="core0 halted" reason="execution from unmapped bootrom address 0x00000000" pc=0x00000000 lr=0x100c6a99
sim: the emulator ended with code 3: a core halted
```

`lr` is in `station()`, here of the native image. Seen on the emulator with the native image `6dfdeed9…`:

| What | Result |
| --- | --- |
| C held at a reset, so recovery opens and the network is not started. Then `mpremote connect <state>.usb exec 'print(1)'` | Halts |
| The same command right after the console's `launcher: 1 packages`, before `Wi-Fi stays off` | Halts |
| C held at a reset, **Open the launcher**, then an app that starts a scan | Halts. This needs only the buttons |
| Ordinary boot, saved boot app that scans in `start()` or 1 ms after it | Halts, and again at every boot |
| Ordinary boot, saved worker that scans in `start()` | Core 1 halts |
| Ordinary boot, saved boot app that scans 50 ms or 1 s after `start()` | Works |
| The scanning app opened from the launcher after `Wi-Fi stays off` | Works |

A delay in the app only wins a race with the start of the network. It is no fix.
After a C-held boot the launcher has no Settings, so the Wi-Fi page is not a way
to the fault.

The CTF build for 40C3 (UF2 `42460fca…`) has the same fault: a saved boot app that scans in
`start()` halts it at every boot. Its own two apps, saved as boot app and
worker, started twice without a halt, and neither calls the scan.

**Way out.** When a saved app halts the badge at each boot, hold C at a reset.
Recovery opens. Then one of these, each run once on the native image:

- **USB disk mode**: delete the app's folder. In the run, disk mode started and the
  folder was deleted in the flash file, not over USB.
- **Format the app volume**: buttons only, but it erases all apps.
- `mpremote connect PORT resume exec "import zeniba_settings as s; s.save(None, None)"`.
  The run saved another app in place of `None`.
  Without `resume`, `mpremote` does a soft reset first, and that halts core 0.

The next ordinary boot then came up. The boot apps cannot be changed with the
buttons there, because **Open the launcher** shows no Settings after a C-held boot.

No badge was tried. What a badge does is not known, because its boot ROM has
other data at address 0.

## Recovery and the wearer's workflow

`tufty2350-sim-workflow-netnative` (task E13b, `workflow.py`) does these
steps of the [hardware plan](../../docs/v1-hardware-validation.md) with the
native image, `apps/clock` and `apps/minutely`. Until task E19a it ran on the V1
candidate.

```bash
nix build -L .#checks.x86_64-linux.tufty2350-sim-workflow-netnative
cat result/report.txt
nix run .#sim-workflow -- --keep /tmp/sim-workflow   # keeps flash files and screenshots
```

There are seven runs on the flash files A, B and a copy of A. Two chains of runs go
at the same time.

| Run | Steps | What the check needs |
| --- | --- | --- |
| keep | H4.02 on a copy of A. The first 8 KiB of the settings partition are `0x5A`, so it is not erased and does not mount. Recovery, **Format settings volume**, B twice and C, then again with UP. | The flash file is byte for byte as before the run. |
| format | H4.02: the same row, B three times. | The launcher says "Boot apps and preferences erased. Apps kept." The volume reads `formatted`, no selection is saved, and the public partition is as before. |
| boot | After a restart: H5.02, Settings, Boot apps. A picks clock, B picks Minutely, Save. | The volume reads `mounted`. The console and `load()` have `clock` and `minutely`. B is a copy of A after this run. |
| held | H4.03 and H5.11: B with C held at reset. | The recovery screen. No console line of a launch, spawn, extension, selection or join. The runtime was never started: `_zeniba.occupant()` raises `call init() first`. The flash file is unchanged. |
| busy | B without C, then H5.07 with the worker running: HOME, Files, delete `apps/minutely`. | Both start. The question lists the worker. The worker is stopped and the package deleted, the clock stays held, and core 1 counts one start and one stop. |
| wear | H5.05 to H5.07 on A: HOME, Processes, stop the worker, Files, delete. | `procman: Home` names the clock's instance. After the stop the same clock instance is held, the worker slot is free and core 1 counts one stop. The delete finds nothing running. The selection keeps clock and has no worker, and `main.py` of clock has the same hash. The run ends with H5.09 at the prompt: the first half of clock's `main.py`. |
| broken | H5.10, then H5.13. | `clock failed to start: AttributeError`, on the console and in the launcher, both slots free, **USB disk mode** and **Storage and recovery** still listed. Then the file is put back and the RTC set at the prompt, and the badge is reset. The clock starts from the saved selection, and two screenshots 3 s apart show two times about 3 s apart. |

`workflow_screens.py` draws the expected screens with our own shell on the unix
port. It presses the same buttons (`workflow_walks.py`). The check takes about
100 s on an i7-12700H, as it did on the V1 candidate, which took 179 s on GitHub's runner.

`--fault KIND` breaks one thing on purpose, to see the check fail:

| Kind | Run that must fail | What is broken |
| --- | --- | --- |
| `third-press` | keep | Three more presses are added after the walk. They format the private volume. |
| `public-file` | format | A file written to the public volume |
| `no-worker` | boot | The selection saved again without a worker |
| `no-gesture` | held | C is not held |
| `package-kept` | busy | The package's folder is there after its delete |
| `clock-changed` | wear | One more byte in clock's `main.py` |
| `not-repaired` | broken | The clock stays cut in half |
| `wrong-reference` | wear | Four pixels of one expected screen |

What it does not show:

- The panel. A screen is compared with our own drawing of it, in RGB565.
- The network. There is no Wi-Fi file, so no join and no fetch. That no request
  follows a stop (H5.06) cannot be shown. That the worker no longer runs is the
  supervisor's slot and core 1's stop count. No counter of a worker's timer
  calls exists.
- Times: how long a stop or a delete takes on a badge.
- A stock LittleFS on the settings partition. The `0x5A` bytes only stand for a
  volume that does not mount.
- The copy over USB that breaks and repairs the clock. Here the Python prompt
  writes the file. The [disk mode test](#host-format-file-names-and-broken-wi-fi-files)
  covers a copy over USB and a start of the copied app.
- One line of H5.10's screen: the unix port's stand-in for the runtime gives this
  failure a line number, and the badge gives none. `workflow_screens.py` removes
  it from the drawing.
- One screen is not compared: the Settings menu with **System** selected, on the
  way to Boot apps. It names the board and the image.

## Power cuts

`tufty2350-sim-powercut-netnative` cuts the power while the badge writes its flash, then boots the unmodified native image from what is left (emulator task E14). Until task E19a it ran on the V1 candidate.

The emulator writes every flash erase and program to a file with `-flash-log FILE` (patch 0018), also those that change nothing. [`powercut.py`](powercut.py) splits them into units, a 4 KiB sector erase or a 256-byte page program. A cut is a number N and a state of unit N. All units before N are complete, and none after it happened.

| State of unit N | Content of the flash |
| --- | --- |
| `not-begun` | As after unit N-1 |
| `half` | The first half of the sector is erased, or the first half of the page is programmed |
| `torn` | Each bit that the unit changes has its old or its new value, chosen by a generator with a fixed seed |

The script writes that flash file and starts a new emulator on it, so the cut badge starts cold. Before it cuts anything, it replays each whole log onto the flash file from before the run and compares the result with the flash file that the emulator saved, byte for byte. That proves the end state only. A log that leaves out an operation which changes nothing, or lists the programs of a sector in another order, passes it. The patch's own Go test covers that the log keeps the order and the operations that change nothing. The script also checks that a boot writes nothing, so that every unit of a save run belongs to the save.

Every cut badge's screen must show more than one colour. The first format's last boot must show the smoke check's launcher screen. Each sweep checks that a cut before unit 1 leaves the flash as it was before the save, and boots one more image after the last unit, which must give the new state. Where a cut badge shows the launcher, its screen must equal the screen of a boot without a cut, before the save or after it.

| Scenario | What is cut | What must hold after each cut |
| --- | --- | --- |
| `first` | The first format of the private partition | Launcher. A new selection save survives a boot. If the private volume is not mounted, `zeniba_recovery.format_private()` gives one. |
| `select` | A selection save | Launcher, the old or the new selection with source `saved`, and a new save survives a boot. Each sweep must give the old and the new one at least once. |
| `erase` | A selection save that erases a sector | As `select` |
| `wifi` | `zeniba_wifi.save()` of `wifi.json` | Launcher or recovery, a button changes the screen and the private partition is unchanged. After a cut that loses one of six other files, leaves the volume unmounted or takes more than one cluster, `zeniba_recovery.format_public()` gives a volume with the free space of a new one, on which a new file survives a reset. The cuts must give the old file, the new one and an unmounted volume at least once each. |

The report counts the `wifi` cuts that left the old file, the new one or neither, and those that lost another file. It lists the free clusters of the public volume where they differ from a save without a cut.

A cut in the FAT can leave the volume mounted with files gone or space marked as used. The badge then shows the launcher and offers no recovery. `format_public()` also works on a mounted volume, from the console.

A lost file is not erased by the cut. The FAT has one copy, at flash 0x301000 to 0x302fff, and the root directory starts at 0x303000. When one of them is cut, the files lose their names or their places, and their contents stay in the flash until a format or a later write. The review of this check ran `fsck.vfat -a` on a copy of such a volume and got the contents of all six files back, without their names. So a computer in USB disk mode can probably rescue them before a format. The disk mode part is not tried.

A full sweep cuts every unit of all four scenarios in all three states, about twelve minutes on a 14-core laptop, and 12 and 20 minutes in two runs on GitHub runners with 4 CPUs. It is too slow for a pull request, where each boot costs GitHub's runner about 2.5 times the laptop's CPU time. The check runs a named part (`--ci`, `ci_cuts` in the script), a few cuts that give each outcome once:

| Scenario | Cuts in CI | What they give |
| --- | --- | --- |
| `first` | The first program, `torn` | Unmounted |
| `select` | Before the second program, the last program `half` | Old, new |
| `erase` | The erase of the old block `half`, the last program `half` | Old, new |
| `wifi` | Root directory 0x303000 erased and nothing programmed, in its first rewrite | The volume does not mount |
| `wifi` | The first erase of the FAT sector 0x301000, `torn` | The old file, others lost on a mounted volume |

Each sweep in the part also has the image after the last unit and keeps every check on every cut. For the first format, the recording run that boots the formatted badge stands for that boot: it must show the smoke check's launcher, the mounted volumes and the default selection. The part does not boot the flash from before a save. The recording run of the save takes that screen.

The [nightly job](../../CONTRIBUTING.md#at-night) runs the full sweep on `main` unless its latest run with the same image, script and emulator passed. Run it by hand before the merge of a change of the flash service, the volumes, the boot selection, the boot or recovery code, the Wi-Fi save, or the pinned MicroPython or pico-sdk, and before a release. Only the full sweep cuts torn and half-erased directory sectors. Both runs fail on a `wifi` cut that leaves neither file on a mounted volume, but not on one that leaves the volume unmounted. After a change of the save, compare the counts with those in the plan.

```sh
nix run .#sim-powercut -- --report /tmp/report          # the full sweep
nix run .#sim-powercut -- --ci                          # what CI runs
nix run .#sim-powercut -- --scenario wifi --at 2 --state torn --keep /tmp/powercut
```

The last form boots one cut, prints what the badge reports, leaves the cut flash file in `--keep` and prints the command to run it again. `--keep` must not be under your home folder, as for the smoke check. A flash file holds firmware, so it stays on your computer. The check stores only a text report.

`--fault ignore-state`, `--fault drop-op` and `--fault in-place` break the cut, the log and the save on purpose, to see the check fail.

The full sweep passed on both images, with the same counts. On 28 December 2026 it also passed on the native image of the [station RC](../../docs/network-implementation-plan.md#rc1--verify-and-freeze-the-image), after the file lock and the change of the two formats: the same counts as in the table, in 651 s.

| Sweep | V1 candidate, 25 December 2026 | Native image, 25 December 2026 |
| --- | --- | --- |
| `first`, 2 erases and 2 programs | Unmounted after 1 of 12 cuts | The same |
| `select`, 3 programs | 8 old, 1 new | The same |
| `erase`, 2 erases and 3 programs | 14 old, 1 new | The same |
| `wifi`, 7 erases and 112 programs | 191 old, 138 new, 28 neither. 36 cuts lost other files. | The same |
| `wifi`, recovery's format | After 128 cuts | The same |
| `wifi`, fewest free clusters on a mounted volume | 336 of 3065 | The same |
| Time with 4 jobs on a 14-core laptop | 670 s | 657 s |

Limits:

- No bit reads differently from one read to the next.
- Nothing outside the cut unit is damaged.
- No brown-out. The supply does not fall slowly, and no operation is stopped by a falling voltage.
- No wear and no real timing.
- `half` and `torn` are two models of a stopped operation. A real sector can hold other contents.
- Only the native image, and only these four saves. No app writes, no format of the public volume, no USB disk mode.
- The cut boots run without `-flash-busy`. An access during an erase is looked
  for in the runs that save, not in the boots after a cut.

### Flash access during an erase

While the badge erases or programs its flash, it cannot read it. Without
`-flash-busy` the emulator does not care: a boot ROM call takes no time and code
goes on running from flash. Patch 0019 adds `-flash-busy ERASE,PROGRAM`:

- Each boot ROM erase call takes ERASE of virtual time, each program call
  PROGRAM. The calling core waits in the call. The other core, unmasked
  interrupts, timers and DMA go on.
- The window opens at `flash_exit_xip`. It closes at `flash_enter_cmd_xip` or a
  write of QMI `M0_RFMT`, and for PSRAM at the write that sets
  `XIP_CTRL.WRITABLE_M1`. While an erase or program runs, nothing closes it.
- A fetch, read, write, vector read, DMA transfer or XIP stream read that needs
  flash or PSRAM in the window stops the run with exit code 9:

```
time=... level=ERROR msg="flash access during erase or program" detail="read of 0x10000000 by DMA channel 1 during an erase or program"
```

A core access names the core and the PC. It reads "while XIP was off around an
erase or program" when it came before the erase started or after it ended. The
run ends with `msg="flash busy" erases=N programs=M faults=K`.

The switch is on in these runs:

| Runs | Durations |
| --- | --- |
| The four saves that `powercut.py` records | `1ms,100us`. Short, because CI time is the limit and nothing else runs. |
| `first`, `second`, `pair-save` and, in the CTF image, `save` of the [smoke check](#smoke-check) | `45ms,1ms` |
| `busy` and `wear` of the [workflow check](#recovery-and-the-wearers-workflow) | `45ms,1ms` |

Each of them fails if it timed no erase or program.

**What these runs show is little.** The review of this change counted what ran
during each erase and program. In the recorded saves and the smoke runs, core 1
was never started or was asleep, no DMA channel was active and no interrupt was
taken. So nothing there could have made an access. In `busy` and `wear`, core 1
has a worker and is parked in SRAM during 173 and 272 calls. No run made a
report. The display's DMA was never active in any window.

So a run without a report means that none was seen in that run. It does not show
that the firmware cannot make such an access.

`--fault dma-reads-flash` plants a real one: in front of each save, the console
starts a DMA channel that reads flash and calls the boot ROM's erase itself,
around the flash service, which would refuse.

Limits:

- The durations are fixed values, not those of the badge's flash chip.
- The boot ROM's `flash_op` and `explicit_buy` take no time and open no window.
- PSRAM counts as reachable again only after `WRITABLE_M1` is set. A boot2 that
  never sets it would be reported.
- A snapshot does not keep the window or the running erase.
- Cache hits are not modelled: a fetch or read that the badge's XIP cache would
  still answer is reported too.
- A watchdog or chip reset in the window drops the erase or program without a
  report.
- A second erase, or `flash_enter_cmd_xip`, by the other core during an erase is
  not reported.
- After the erase, a write of `M0_RFMT` or `XIP_CTRL` by anyone closes the
  window.
- QMI direct mode is not checked.

## USB serial

`nix run .#sim` offers the emulated badge's USB serial port as a
pseudo-terminal, next to the board file with its screen and buttons, and prints
its path. `usbserial.py` makes the terminal and a symlink to it beside the state
folder, and the emulator (`-usb-serial-fd`, patch 0010) sends it the console
over a socket. The emulator stays in its sandbox and never gets the host's
`/dev`.

The symlink is not in the state folder, because the emulator can write that
folder and could point the link at a real device. Its own folder is not in the
sandbox. With `--usbip` there is no pseudo-terminal: the whole USB device is
offered [over IP](#usb-over-ip) instead.

Use the port as you use a badge's, always by its path. It is the state folder's
path with `.usb`, by default
`~/.local/state/zenibaos-sim/v1-candidate.usb`:

```bash
mpremote connect <state>.usb exec 'import zeniba_settings as s; s.save("clock", None)'
mpremote connect <state>.usb exec 'import sys; print(sys.implementation._machine)'
mpremote connect <state>.usb cp file.py :/file.py

export HWBENCH_SESSION=/tmp/sim-bench/s BENCH=/tmp/sim-bench/b
install -d -m 700 "$BENCH"
python3 tools/hwbench/hwbench.py init --note emulator
python3 tools/hwbench/hwbench.py mux start --device <state>.usb
python3 tools/hwbench/hwbench.py run H5 --only H5.08 --emulated
python3 tools/hwbench/hwbench.py mux stop
```

`mpremote connect auto` and `id:` do not find a pseudo-terminal, and they could
find a real badge. Wait for the launcher before the first command: the port
appears as soon as USB is up, and a Ctrl-C during the boot is lost. `H5.08`
expects the clock as the saved foreground app and no worker, which the first
command saves. A fresh badge has nothing saved. `--emulated` waits four times
longer than for a badge, 120 s for the boot in place of 30 s. It refuses a port
that is not a pseudo-terminal. Keep the hwbench
session in a short path, because it holds a Unix socket. The other hwbench
steps that flash or use the USB drive do not work here.

- **Reset.** A badge reset removes the symlink and hangs up the terminal. When
  the badge is back, the symlink leads to a new terminal. `hwbench`'s mux opens
  it again by itself.
- **Slow reader.** While a program has the port open and does not read, virtual
  time stops, and no output is lost. After 3 s the emulator says `the client
  does not read, so the badge is stopped`.
- **No reader.** While nothing has the port open, output goes only to the
  emulator's own console, and nothing waits. A new port keeps its first output
  for half a second, so that a watcher gets the boot lines.
- **Unplug.** At a reset and at the end, a port keeps output that its program
  has not read for at most 1 s. A program that reads later than that loses the
  last lines. The emulator's console has them.
- **Close.** Output that the program did not read is dropped when it closes the
  port, also while the badge has not taken all its input.
- **Input.** Nothing is dropped. The badge takes it at the speed of its own
  program.
- **End.** Ctrl-C saves and ends the badge, also while it waits for a reader.
  When the relay closes, the emulator saves the flash file and ends.

Limits:

- Only the serial port. No drive, so no disk mode, no `lsblk` and no flashing.
- The terminal has no modem lines. The badge sees a host with DTR set from the
  start, whether or not a program has the port open.
- Speed depends on the emulator, not on USB. Measured on an i7-12700H on 24
  December 2026, with the V1 candidate, the clock at 250 MHz and patch 0014:

  | 1 MiB | Time | Rate |
  | --- | --- | --- |
  | `sys.stdout` to the host | 3.3 s | 321 kB/s |
  | `sys.stdin` to the badge | 34 s | 31 kB/s |
  | `mpremote cp` to `/system` | 149 s | 7.0 kB/s |
  | `mpremote cp` from `/system` | 99 s | 11 kB/s |

  The private volume at `/` is too small for 1 MiB.
- The relay looks every 20 ms whether a program has the port open. A program
  that opens it less than 20 ms after another one closed it can get the old
  one's unread output and terminal mode. The mode also stays when the earlier
  session itself lasted under 20 ms and no output flowed, however late the next
  program comes. `stty -F <link> echo` is such a session.
- A program that sets `TIOCEXCL` on the port keeps it to itself. When it closes
  the port, the link leads to a new terminal within a second.
- `usbcheck.py` refuses a port that is not the terminal the relay made.

`tufty2350-sim-usb-netnative` (`usbcheck.py`) runs the native image with
`badgesim.py`, the program of `nix run .#sim`. It uses `mpremote exec` and `cp`,
moves 256 KiB of random bytes in each direction, stops endless output with
Ctrl-C, runs `hwbench` step H5.08, closes the port while the badge waits and
input is left, and ends the badge while it waits for a
reader. It takes about 1 minute on a desktop PC. For the 1 MiB
figures, run `usbcheck.py` by hand with the arguments of `usbcheck.nix`, plus
`--sandbox "$(command -v bwrap)" --size 1048576 --cp-size 1048576
--cp-target /system/usbcheck.bin`.

### Planted faults

The USB serial, window and [USB/IP](#usb-over-ip) checks can break one thing on
purpose, to see the check fail. Such a run is the attribute `faults.NAME` of the
check. No check and no CI job builds it. Each must end with the error text of its
row. Any other error is not a pass:

```bash
nix build -L .#checks.x86_64-linux.tufty2350-sim-usbip-netnative.faults.no-format
```

| Check | Name | What is broken | Error text |
| --- | --- | --- | --- |
| `tufty2350-sim-usb-netnative` | `nothing-sent` | The badge sends nothing, so it never waits for the late reader | `no message that the badge is stopped` |
| | `lost-input` * | The badge leaves out a byte that it got | `the data to the badge differs` |
| | `no-ctrl-c` * | The badge does not stop for Ctrl-C | `no KeyboardInterrupt after Ctrl-C` |
| | `no-selection` * | The clock is not saved before `H5.08` | `FAIL H5.08` |
| `tufty2350-sim-window-netnative` | `wrong-key` | B in place of A | `the window does not show clock-unset` |
| | `c-not-held` | R without C | `the window does not show recovery` |
| | `no-line` | The console loses the line of the recovery gesture | `no recovery gesture in the console` |
| | `other-reset` | The badge resets itself while C is held | `the reset was not from the RESET button` |
| | `other-marker` * | The badge writes another marker | `the flash file does not hold what the badge saved last` |
| `tufty2350-sim-usbip-netnative` | `copy-byte` | One byte of the copy changes | `differ on the drive: ['assets/disktest.bin']` |
| | `reset-after-pull` | The badge restarts after the cable pull | `the badge restarted: N resets before the pull` |
| | `private-file` | A file is written to the private volume | `the private volume changed` |
| | `reset-to-disk` | The last reset of the disk mode test goes into disk mode, not to the shell | `no launcher and no recovery screen after RESET` |
| | `double-reset` | A double tap of RESET, where the test asks for one reset | `N resets of the badge, the test asked for` |
| | `no-reset-line` | The check looks for a reset line that never comes | `no 'msg=no-such-reset ' (number 1)` |
| | `not-red` | The screen is painted blue before a reset | `the screen did not turn red` |
| | `no-format` | The drive is not formatted | `the file system was not made again` |
| | `private-after-format` | A file is written to the private volume after the format | `a boot after the format changed the private partition` |
| | `cafe-without-accent` | `Cafe` in place of `Café` | `the screen did not show the names-1` |
| | `clock-lower-case` | `Clock` in place of `CLOCK` | `the screen did not show the names-3` |
| | `wifi-valid` | A good `wifi.json` in place of the first broken one | `the screen did not show the names-10` |
| | `wifi-byte` | A byte is added to `wifi.json` | `Linux finds other files` |
| | `no-reader` | No program reads the serial port at a soft restart | `no program reads the serial port` |

\* On an image without the fix of the [soft reset
fault](#soft-reset-before-the-network-has-started) these four end with `a core
halted`, as the check itself does, and show nothing about the planted fault.

The last seven leave out the disk mode test, to save time. No other run leaves
anything out.

## USB host socket

`-usb-host-fd N` replaces the emulator's built-in USB host (patches 0014 and
0015). A program outside the sandbox then drives the badge's USB controller
over an inherited `SOCK_STREAM` socket. It submits transfers, as a Linux kernel
does with URBs, and gets the result of each. The [USB/IP server](#usb-over-ip)
is that program. The message format is in the comment at the top of
`internal/devices/usbhost.go`.

The program does everything a host does above the packets: `SET_ADDRESS`,
`SET_CONFIGURATION`, the descriptors, the serial line state and the drive's
SCSI commands. The emulator only resets the bus when a device attaches.

Measured on an i7-12700H on 24 December 2026 with the V1 candidate and
`-realtime`, in three hand runs, as wall time at the program:

| | Time |
| --- | --- |
| The first control transfer after an attach: boot, disk-mode boot, boot after eject | 3.2 to 3.8 s |
| Later control transfers at the launcher (median, longest) | 0.6 ms, 1.3 ms |
| Control transfers while the drive is written (median, longest) | 50 ms, 65 ms |
| Write of 4 KiB to the drive | 25 ms |
| Write of 120 KiB to the drive | 0.70 to 0.80 s |
| Read of 120 KiB from the drive | 0.09 s |

Linux ends a control transfer after 5 s. The firmware enables the pull-up long
before it first services USB, so send the first request with no such limit,
and only then give the device to a kernel. A slower or busier computer makes
all of these longer. The write times say nothing about a badge: the emulator's
flash does not take the time of the real one.

Limits:

- No `-usb-serial-fd`, `-input`, `-input-file`, `-stdin`, MCP, USB HID, USB
  MIDI, USB serial over TCP, snapshots or `send` steps in a script. They need
  the built-in host, and the emulator refuses them.
- Data toggles are not checked, and there is no suspend, resume or remote
  wakeup. A firmware that gets these wrong passes here.
- A program treats every open transfer as gone when the device detaches.
- With this flag `-expect`, and `wait_console` and `assert_console` of a
  script, see only the UART.
- Closing the socket ends the run and saves the flash file, also while the
  device is detached.
- A message that breaks the protocol ends the run with exit code 8. The flash
  file is saved first.
- The endpoint's enable bit in `EP_CONTROL` and the device address are not
  checked. A firmware that gets these wrong passes here.
- A stall does not end the transfers queued behind it at once. Each ends when
  it is tried.
- The program must read while it writes. While it does not read, virtual time
  stops, as for [USB serial](#usb-serial).
- The fused scanline engine has no test with this host. The Tufty board does
  not reach it: it needs an RGB display with a data-enable signal, and the V1
  candidate engaged it 0 times in 25 virtual seconds.

## USB over IP

`nix run .#sim -- --usbip [PORT]` offers the emulated badge's whole USB device,
the serial port and the drive, over USB/IP, the protocol that Linux has for USB
devices on another computer. It takes the place of the
[pseudo-terminal](#usb-serial). `usbip.py` is the server. It listens on
127.0.0.1 only, on port 3240 unless you name another one (0 takes a free one).
The bus id is `1-1`.

Use it from a Linux virtual machine. With QEMU's user network the machine
reaches the host's 127.0.0.1 as 10.0.2.2. In the virtual machine, as root, once
the command says `the badge is ready`:

```bash
modprobe vhci-hcd
usbip attach -r 10.0.2.2 -b 1-1    # another port: usbip --tcp-port N attach ...
ls /dev/serial/by-id/              # ..._eeeeeeeeeeee2350-if00 is the serial port
lsblk -S                           # the drive; without a medium outside disk mode
usbip port                         # then: usbip detach -p NUMBER
```

Attaching the badge to the Linux system of your own desktop needs root, and it
has not been tried.

- **Console.** The terminal and `console.log` show the emulator's messages and
  the UART only. What the badge prints, its boot lines included, goes to its USB
  serial port, and is lost while nothing has the port open.
- **Restart.** Every restart of the badge (a reset, disk mode, eject) is an
  unplug for Linux. Attach again once `the badge is ready` shows. Nothing does
  that by itself. The unplug reaches Linux a second or so after the restart, see
  the next point.
- **A hang in Linux.** `vhci_hcd` of Linux 6.18 has a race. A transfer that it
  has not sent yet when the connection ends can get lost if something cancels
  it. Then the program that closes the serial port and the kernel's USB hub
  worker hang in state D until that Linux restarts. No signal ends them. A
  restart of the badge while a program closes the port did this in the check.
  The server now keeps the connection until the client has been quiet for 1 s,
  at most 5 s, so that nothing is left to lose. It does not do this when the
  command ends (Ctrl-C, or the emulator stops) while a client is attached, and
  `usbip detach` is Linux's own. Close the port and unmount the drive before
  those. This is one more reason not to attach the badge to your own desktop.
- **An attach soon after a detach.** Linux keeps a transfer that was open when
  the connection ended until something cancels it. If the port is attached again
  by then, `vhci_hcd` sends the cancel to the new connection, which never had
  the transfer. The server waited for that transfer and did not answer, so the
  hub worker hung in state D and Linux did not see the badge. `usbip detach`
  ended it. This happened when the detach hit the first request of
  `usb-storage`, about 1 s after an attach. Now the server answers such a cancel
  after 1 s. Linux itself cancels that request only after 10 s, so such an
  attach still takes about 11 s until the serial port is there.
- **A cancel that comes first.** `vhci_hcd` can also send the cancel of a
  transfer before the transfer itself, for example when a program closes the
  serial port. The server keeps such a cancel until the transfer comes. Then it
  answers the cancel only, and the badge never sees the transfer. Before the
  first transfer of a connection it waits 1 s at most, see the point above. If
  the transfer comes later than that, the server ends it as cancelled, and the
  badge does not see it either.
- **Detach.** After `usbip detach` the server resets the USB bus and enumerates
  the badge again. The badge does not restart. An attach is refused until `the
  badge is ready` shows again.
- **Disk mode.** Ask for it over the serial port with
  `zeniba_disk.request()` (see [USB disk mode](../../docs/usb-disk.md)), attach
  again, and eject the drive to go back. Raise the drive's SCSI timeout on a
  slow computer: `echo 300 > /sys/block/sdX/device/timeout`.
- **Serial number.** The emulated chip's ID is `eeeeeeeeeeee2350` (patch 0017).
  `machine.unique_id()` and the USB serial number both show it. A real badge
  has 16 random hex digits.
- **It looks like a badge.** Only the serial number differs. The product name
  and the IDs `2e8a:1101` are those of a real badge. On a system where it is
  attached, `mpremote connect auto`, or `tools/hwbench` without a serial number,
  can take the emulated badge for a real one and record its results as hardware
  results. Name the port by its serial number: the path under
  `/dev/serial/by-id/`, or `mpremote connect id:eeeeeeeeeeee2350`.
- **First attach.** The server enumerates the badge before it offers it,
  because the first control transfer takes seconds in the emulator and Linux
  ends one after 5 s.

Limits:

- Any user of your computer can connect to the port while the badge runs, and
  so can a virtual machine or a container that reaches your 127.0.0.1. There is
  no authentication. A client can read and write the drive and run code on the
  emulated badge.
- One client at a time, one device.
- A reset of the port that Linux asks for is not passed to the badge, and a
  SCSI or USB error that would need one does not recover.
- No isochronous transfers. The badge has none.
- Speed depends on the emulator. See the figures of the
  [USB host socket](#usb-host-socket).

`tufty2350-sim-usbip-netnative` (`usbipcheck.nix`, with the scripts
`usbipcheck.py`, `diskcheck.py` and `hostcheck.py`) is a NixOS virtual machine test of the
above, on the native image: the serial port, the drive without a medium, disk
mode, eject, and detach and attach again. The first soft reset after the eject
must not restart the badge ([why](../../docs/evidence/station-rc1-h01-report.md#spent-watchdog-fault)). It needs KVM. Its output is a text report. The check
ends with a failure after 40 minutes, so that a hung guest cannot hold it. Then
there is no report, and the log has the steps so far and the stacks of the
stuck processes. If no serial port or drive appears within 120 s of an attach,
the check fails too, and the log has the guest's blocked tasks with their
stacks, the ports and the power state of the virtual hub and the last lines of
the kernel.

### Disk mode test

The same check then tests [disk mode](../../docs/usb-disk.md) as a user would
use it (task E12):

- The guest mounts the drive read-write and copies an app that the flash image
  does not hold (`disktest/`, with four 60 KiB assets) and a 1.5 MiB file. A
  fresh mount must show the same SHA-256. After the eject, DOWN and A in the
  launcher start the app, whose screen shows a sum of its assets. The badge's
  own Python then checks every hash.
- A cable pull: `usbip detach` once the badge has written 256 KiB of a new
  copy. The badge must stay in disk mode: the emulator shows no reset from
  before the pull until the drive has been read again. The guest attaches again, runs
  `fsck.vfat`, repairs, removes the partial copy and copies again.
  No program has the serial port open at a pull, and the test fails if one has.
  The drive is busy, which is the point of the test. By reading the kernel, the
  [race above](#usb-over-ip) then needs something to cancel usb-storage's
  transfer in the moment of the pull: a SCSI command that is already 30 s old,
  or another part of the same request that failed. Neither happens in this test.
  103 pulls in one virtual machine with both CPUs busy did not hang (25
  December 2026).
- A cable pull and then RESET. The badge must show the launcher or recovery
  and follow DOWN and UP. The report lists what the badge has of the cut copy.
  After one more reset, so that the flash file also holds what that boot wrote,
  the private partition must be as before the first copy.

The buttons go over the [panel socket](#the-window): `panelbuttons.py` stands in
for `window.py`. The expected screens are drawn by the shell of the native image
(`disk_screens.py`).

What it does not cover:

- `usbip detach` is a bus reset for the emulated badge. VBUS stays, and nothing
  loses power. It is not a power cut.
- The emulator does not model the time or the wear of flash.
- The guest is Linux with `mount`, `cp` and `eject`, not a desktop's file
  manager, and not macOS or Windows.
- Where the pull lands, and so what is broken after it, changes from run to run.
- A pull that leaves the FAT unusable, and so the recovery screen, was not seen.
- Disk mode is asked for over the serial port, not with the launcher's row.
- After RESET only the title of the screen is compared. What the launcher
  shows for the half-copied app is not checked.
- Double-tap RESET is not tried.

### Host format, file names and broken Wi-Fi files

After the disk mode test the check does the disk steps H8.3, H8.4 and H8.6 of
the [hardware plan](../../docs/v1-hardware-validation.md) (task E13a,
`hostcheck.py`):

- **Host format.** The boot selection `clock` is saved. The guest runs
  `mkfs.fat -S 4096` on the drive and ejects it. The launcher shows no package
  and says that `clock` is missing. That boot made `apps` and `assets`, the
  badge reads `clock` back, and the private partition of the flash file is byte
  for byte as before the format.
- **File names.** The guest writes `Café` (a copy of the clock), `CLOCK` and
  the test app to the empty drive, with the mount options of a desktop. The
  saved selection starts `CLOCK`. The launcher lists `Caf?` with `!`, and A
  says to rename the folder. The test app starts. Files lists `CLOCK` and
  `Caf?` and refuses to open the latter. The badge's own listing holds the
  names in code page 437, and its SHA-256 of each file matches. Linux then
  finds every file unchanged under the name that it wrote.
- **Malformed `wifi.json`.** Two files: one that is not JSON, and one with a
  `password` field where `key` belongs. For each, the clock, the launcher,
  Settings, the Wi-Fi page and Files open, and the page says "Saved file
  malformed" with the reason. At a soft restart at
  its prompt the badge prints the reason and not the key, and Linux finds
  every file unchanged.

The screens are drawn by the shell of the native image (`host_screens.py`). `host_walks.py`
holds the button presses for both sides.

What it does not cover:

- The guest is Linux with `mkfs.fat`, `cp` and `mount`. A desktop's format tool
  may write a partition table, another sector or cluster size or a label, and
  a file manager adds files of its own. macOS and Windows are not tried.
- The line that names the broken file comes from a soft restart of the badge's
  Python at its prompt. The lines of a boot after a reset are lost, because
  nothing has the serial port open then. The reset into disk mode follows,
  before Linux compares the files.
- A format or a copy that is cut off, and a drive that is not ejected, are not
  tried here.
- Real cable and flash timing, and the radio. No network is joined.

## Repeat the checks

[`sim-repeat.yml`](../../.github/workflows/sim-repeat.yml) runs every emulator
check many times on one commit, to find failures that come by chance (task
E20). It starts only by hand, for a branch or tag:

```sh
gh workflow run sim-repeat.yml --ref main -f jobs=1 -f sets=2    # a trial
gh workflow run sim-repeat.yml --ref main -f jobs=20 -f sets=15  # 300 repeats
```

A set is each check whose name starts with `tufty2350-sim-`, once. The defaults
are 5 jobs with 15 sets, because a slow runner may not fit 20. The limits are 20
jobs and 30 sets, and 5 jobs run at a time. A second run waits for the first,
and a third would cancel the waiting one. Each job builds the images itself,
because no image may leave a runner.

[`ci/sim-repeat.py`](../../ci/sim-repeat.py) does the work:

- **A repeat is the check with one more environment variable**, `SIM_REPEAT`,
  so Nix sees another derivation and has to run it. Before the first set the
  script compares each repeat with its check. Nothing else may differ but the
  output path. A pass needs an output that did not exist before the set, and
  Nix's own record that it ran the builder in that set. The repeats are no flake
  output, so `nix flake check` and the CI groups do not see them.
- **The checks of a set run at the same time**, in one `nix build` with the
  flags and Nix settings of `check.yml`. The summary names the settings. The
  load is not the same: `check.yml` spreads the checks over four jobs, so fewer
  of them run beside each other there, but an image build or an audit may.
- **A failure counts and is never repeated.** The other checks and sets go on,
  the log is kept, and the job ends red. GitHub's "re-run" of a job is refused.
  Start a new run instead.
- **Time.** GitHub ends a job after 6 hours. The script starts no set that could
  end later than 330 minutes after its own start. A set that takes over 55
  minutes is stopped. The checks that still ran then count as unfinished.

The summary of the run has passes, failures, the median and the slowest time of
each check, and its limit if the whole check has one. Only the USB/IP check has,
the others limit each of their steps. The time of a check is that of its
builder. The summary lists every result that is not a pass with the end of its
log, and says which jobs are missing, built no images or ran fewer sets. Any of
these makes the run red. The artifacts `sim-repeat-N` hold `results.json` and
the logs of the failures for 90 days. `ci/results.sh verify-text` refuses to
upload anything else. It cannot recognise encoded content in text, so a check
must not print any.

Try it on your computer with a fast check. `--only` is a regular expression for
the names:

```sh
nix shell nixpkgs#python3 -c ci/sim-repeat.py run --out /tmp/sim-repeat --sets 2 --only usb-
nix shell nixpkgs#python3 -c ci/sim-repeat.py total --jobs 1 --sets 2 /tmp/sim-repeat
```

## Refresh a patch

1. Clone rp2350sim outside this repository and check out the pinned commit.
2. Apply the patches with `git am /path/to/tools/sim/patches/*.patch`.
3. Change the commit, with its test (`git commit --fixup`, then
   `git rebase --autosquash`).
4. Write the patches again with
   `git format-patch --zero-commit --no-signature 1caf8014` and copy them over
   the old ones. Keep the file names and the
   `From: ZenibaOS <noreply@zenibaos.invalid>` header.
5. Run the tests.

To move to a newer upstream commit, change `rev`, `hash`, `version` and, if the
Go modules changed, `vendorHash` in `default.nix`.

rp2350sim is third-party code. Run it outside Nix only in a sandbox without
network access.

## Licence and upstream

rp2350sim is under Apache-2.0, and the package installs its `LICENSE`. The
patches in this folder change its source and are offered under the same
licence. Nothing has been reported or sent to the rp2350sim author.
