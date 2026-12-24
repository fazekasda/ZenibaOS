# Badge emulator

[rp2350sim](https://github.com/akhenakh/rp2350sim) is an RP2350 emulator written
in Go. This folder builds it at commit
`1caf8014d22ab30d4ee0a10a3b568c9fd20d7938` with the patches in `patches/`, each
of which fixes or adds something the firmware depends on and has a test. One of
them calculates PWM counters, so that the backlight PWM no longer stops the
emulator from skipping idle time. No firmware image depends on the emulator.

```bash
nix build .#sim                        # result/bin/rp2350sim
nix build .#checks.x86_64-linux.sim-tests
cat result/test-log.txt
```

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
  `VisualGeneration()` until the next RAMWR, so a live view can show the old
  picture. `-lcd-png` and `screenshot:` are not affected.

## Smoke check

`tufty2350-sim-smoke-v1-candidate` and `tufty2350-sim-smoke-netnative` boot the
image in the emulator with `apps/clock` installed, press buttons and compare the
screen.

```bash
nix build -L .#checks.x86_64-linux.tufty2350-sim-smoke-v1-candidate
cat result/report.txt   # wall and virtual time of every run
```

Each check does three runs on one flash file:

| Run | Steps | What it shows |
| --- | --- | --- |
| first | Fresh flash. Launcher, A opens the clock ("clock not set"), HOME. Ctrl-C, then save a boot selection and a marker file at the Python prompt. | The image boots, formats the blank private volume, shows the three screens and takes a save. |
| second | Boot again. Then save a named worker selection. | The boot reads `(saved)` instead of `(default, no saved selection)`, the marker file is there and the private volume is `mounted`, not `formatted`. |
| recovery | C held at reset. | The recovery screen shows both volumes `mounted`. The named selection and `apps/clock` are still there. |

A run also fails if a screenshot is missing, if the badge booted more than
once, if one of the shell extensions did not attach, or if one failed to import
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
- Screens other than the four above, and buttons other than A, C and HOME.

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
