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
refused.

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
- pygame and SDL add about 760 MiB to what `nix run .#sim` downloads and keeps.

`window.py` runs as a process of its own, outside the sandbox, and is the only
part that connects to the display. The emulator (`-panel-fd`, patch 0016) sends
it frames and takes button events over an inherited socket. A slow or stopped
window never stops the badge: one unsent frame is kept and a newer one replaces
it.

`tufty2350-sim-window-v1-candidate` (`windowcheck.py`) runs the V1 candidate
with `badgesim.py` under Xvfb and presses keys with `xdotool`: it opens the
clock, goes home, holds C over a reset and compares what the window shows with
the screens of the smoke check. It then closes the window and finds in the
flash file what the badge saved last. It takes about half a minute on a desktop
PC, most of it the first boot.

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

Each of these two does four runs on one flash file. The V1 candidate then does
two more ([both slots](#both-slots-on-v1)).

| Run | Steps | What it shows |
| --- | --- | --- |
| first | Fresh flash. Launcher, A opens the clock ("clock not set"), HOME. Ctrl-C, then save a boot selection and a marker file at the Python prompt. | The image boots, formats the blank private volume, shows the three screens and takes a save. |
| reset | `machine.reset()` at the Python prompt. | The badge boots twice. The script goes on over the restart and the launcher comes back. |
| second | Boot again. Then save a named worker selection. | The boot reads `(saved)` instead of `(default, no saved selection)`, the marker file is there and the private volume is `mounted`, not `formatted`. |
| recovery | C held at reset. | The recovery screen shows both volumes `mounted`. The named selection and `apps/clock` are still there. |

### Both slots on V1

After its four runs, `tufty2350-sim-smoke-v1-candidate` makes a new flash file
with the drive of `nix build .#ctf-drive`, saves `citizen` and `ctf` in the boot
slots and boots with a PSRAM delay of 20 (task HF16). Both apps are compiled at
the same time, one on each core. The run needs the worker to finish loading
(`zeniba_net handed to worker 1`), Citizen to draw its name card and the Python
prompt to answer, with no failed or raising app. The small reference apps do not
show the fault: they booted at every delay tried. The CTF app is not meant for V1
and its worker is only loaded here, not used.

The V1 candidate without the parser fix (UF2 SHA-256 `e14e78a3…`) fails this run.
To see it, give the check that file:

```bash
nix run .#sim-smoke -- v1-candidate --uf2 /path/to/zenibaos-v1-candidate.uf2
```

The two runs take about 2 minutes more on a desktop PC.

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
a screen changes both sides. Both images use the screens of the V1 candidate's
shell sources. The native image's shell patches do not change these screens; if
one ever does, this check fails and needs its own reference. Pictures are
compared in RGB565 with no tolerance. The four screens have no changing parts:
the emulated clock is unset.

A failure prints the screen's name, the box around the differing pixels, a text
view of that region (expected and found), the last console lines and the command
that runs it again. To keep the flash file and the screenshots:

```bash
nix run .#sim-smoke -- v1-candidate --keep /tmp/sim-smoke/v1-candidate   # or netnative
```

rp2350sim is third-party code, so this command runs it in
[bubblewrap](https://github.com/containers/bubblewrap): no network, and of your
files it sees only `/nix/store`, read-only, and the kept folder. `/tmp` is
private. If your system does not allow unprivileged user namespaces, the
command stops with a message and does not run the emulator. The kept files
contain the firmware: do not publish them. `--fault wrong-reference`,
`--fault no-public` and `--fault fresh-second-boot` break one thing on purpose,
to see the check fail.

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

## USB serial

`nix run .#sim` offers the emulated badge's USB serial port as a
pseudo-terminal, next to the board file with its screen and buttons, and prints
its path. `usbserial.py` makes the terminal and a symlink to it beside the state
folder, and the emulator (`-usb-serial-fd`, patch 0010) sends it the console
over a socket. The emulator stays in its sandbox and never gets the host's
`/dev`.

The symlink is not in the state folder, because the emulator can write that
folder and could point the link at a real device. Its own folder is not in the
sandbox.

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
python3 tools/hwbench/hwbench.py run H5 --only H5.08
python3 tools/hwbench/hwbench.py mux stop
```

`mpremote connect auto` and `id:` do not find a pseudo-terminal, and they could
find a real badge. Wait for the launcher before the first command: the port
appears as soon as USB is up, and a Ctrl-C during the boot is lost. `H5.08`
expects the clock as the saved foreground app and no worker, which the first
command saves. A fresh badge has nothing saved. Keep the hwbench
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

`tufty2350-sim-usb-v1-candidate` (`usbcheck.py`) runs the V1 candidate with
`badgesim.py`, the program of `nix run .#sim`. It uses `mpremote exec` and `cp`,
moves 256 KiB of random bytes in each direction, stops endless output with
Ctrl-C, runs `hwbench` step H5.08, closes the port while the badge waits and
input is left, and ends the badge while it waits for a
reader. It takes about 1 minute on a desktop PC. For the 1 MiB
figures, run `usbcheck.py` by hand with the arguments of `usbcheck.nix`, plus
`--sandbox "$(command -v bwrap)" --size 1048576 --cp-size 1048576
--cp-target /system/usbcheck.bin`.

## USB host socket

`-usb-host-fd N` replaces the emulator's built-in USB host (patches 0014 and
0015). A program outside the sandbox then drives the badge's USB controller
over an inherited `SOCK_STREAM` socket. It submits transfers, as a Linux kernel
does with URBs, and gets the result of each. The USB/IP server of task E11 is
meant to be that program; `nix run .#sim` does not use the flag yet. The
message format is in the comment at the top of `internal/devices/usbhost.go`.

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
- The socket is read only while a device is attached. A program treats every
  open transfer as gone when the device detaches.
- The program must read while it writes. While it does not read, virtual time
  stops, as for [USB serial](#usb-serial).
- The fused scanline engine has no test with this host. The Tufty board does
  not reach it: it needs an RGB display with a data-enable signal, and the V1
  candidate engaged it 0 times in 25 virtual seconds.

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
