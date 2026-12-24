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
