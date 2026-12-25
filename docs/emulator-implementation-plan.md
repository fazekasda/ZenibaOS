# Emulator implementation plan

This plan adds an emulated Tufty 2350 to the project. It runs the unmodified firmware image on Linux with its memory, flash, screen, buttons and USB port. The base is [rp2350sim](https://github.com/akhenakh/rp2350sim), as [the research](emulator-research.md) recommended. The plan was written on 23 December 2026 against commit `7efbbe95` and checked again the same day against `3a835962`, see [what moved](#what-moved-since-the-first-version).

Phase 0 ran from 23 to 24 December 2026. E01 to E05 are merged, and the [gate](#phase-0-the-real-image-in-ci) was passed. E06, E07 and E09 of phase 1 were merged on 24 December 2026. Phase 2 started on the same day, together with E08 from phase 1. E17 is not started. Nothing has been reported to the rp2350sim author.

## Goal

A developer runs one command and gets a badge on the desktop. CI boots the real image, presses buttons and checks the screen. A physical badge is then needed only for what an emulator cannot show.

| Need | First version | Later |
| --- | --- | --- |
| Memory | 520 KB SRAM, 8 MB PSRAM | |
| Storage | 16 MiB flash file that survives restarts | Power cuts at a chosen write |
| Screen | Screenshots in tests, then a window | |
| Buttons | Scripts, then the PC keyboard | |
| USB | Serial port for `mpremote` and `hwbench` | Disk mode, mounted by Linux |

Timing, current draw, battery and radio range stay badge tests. So does BOOTSEL, because rp2350sim replaces the boot ROM with its own code.

## What was tried for this plan

These runs used rp2350sim `1caf801` with experimental patches, on an i7-12700H.

| Probe | Result |
| --- | --- |
| V1 candidate image | Reaches the launcher. 10 virtual seconds took 36 s on the first boot and 17 s on the second. |
| Recovery, C held at reset | The recovery screen appears. |
| Python prompt on the V1 candidate | Works after Ctrl-C stops the shell. |
| Disk mode | Failed at first: the badge restarted into the launcher. rp2350sim clears the POWMAN flag on a watchdog reset. With two added lines the firmware enters disk mode. |
| `mpremote` through a pseudo-terminal | `exec` worked at once. `cp` hung, because any full 64-byte packet stopped USB input for good. rp2350sim drops the `LAST` bit that the firmware checks. After a one-line fix, a 20,000-byte file went to the emulated badge and back unchanged. |
| rp2350sim's own tests | `internal/rp2350` and `internal/devices` pass with these two fixes. |

This leaves five register fixes, a display input and a PWM change. All are small. Not tried: the desktop window, the debugger port, Wi-Fi, `hwbench`, and mounting the drive in Linux.

### What moved since the first version

`main` gained 126 commits between the two checks. Both current images still work with the experimental patches. Measured on the same computer:

| Probe at `3a835962` | Result |
| --- | --- |
| First boot, V1 candidate | Launcher reached. 10 virtual seconds took 34 s. |
| First boot, native image | Launcher reached. 10 virtual seconds took 35 s. The new stack guard did not get in the way. |
| Second boot, V1 candidate | 14 virtual seconds took 34 s. Boot, launcher, clock and HOME were done after the first 12 s. The launcher then waited for the rest. |

- The launcher is now a paged grid of icons with a short bounce on selection. It draws more, so speed figures from before and after are not comparable.
- The flash layout, `ci/` and the names of the two images for E05 are unchanged. There are new images, `tufty2350-netnative-full` and `tufty2350-ctf`. E05 does not cover them.
- `ui-preview` can serve as the reference for `clock-unset` and `recovery-gesture`. Its launcher screens show made-up packages, so E05 has to draw its own launcher reference with the same tools.
- `ACCESSCTRL.DMA` has no model in rp2350sim. It reads as zero, which is what the firmware's flash check wants. A real image that forgot to write it would pass here and fail on a badge.

Three problems need a task, not only a patch:

- **Scripts lose track of time after a reset.** The cycle counter restarts at zero, so a 12 s wait that spans the reset never ends in a 30 s run.
- **The board file and the USB bridge exclude each other.** The `mpremote` run had no screen or buttons.
- **The USB bridge drops output when its queue is full.** A test could then miss log lines.

## Design

```text
nix run .#sim ──> tools/sim/badgesim.py
                    ├─ builds flash.bin from a UF2 and an apps folder
                    └─ starts the patched rp2350sim with tools/sim/tufty.yaml
                          ├─ flash.bin          storage
                          ├─ window or PNG      screen, buttons
                          ├─ pseudo-terminal    mpremote, hwbench
                          └─ USB socket         to the USB/IP server, a separate program (phase 2)
```

**Where the code lives.** Start with patches in this repository, under `tools/sim/patches`, applied to a pinned upstream commit. This way the work needs no new repository. The first version of this plan was to move the code to a fork at the start of phase 2, because a USB/IP server is too large to review as a patch. The present design should avoid that. The server is a program in this repository, outside the emulator, and talks to it over an inherited socket, as `usbserial.py` has done since E07. The patch should then only have to carry USB transfers and connection events between the socket and the controller. E10 showed that this works: patches 0014 and 0015 add about 500 source lines net, and a program on the [USB host socket](../tools/sim/README.md#usb-host-socket) enumerated the V1 candidate, used its serial port and wrote its drive. The first control transfer after an attach took 3.2 to 3.8 s of the 5 s that Linux allows, so E11 must not leave that one to the kernel. A fork would be public and still needs the maintainer's approval.

**Go stays out of the firmware.** The emulator is its own package. No firmware derivation depends on it, so image digests do not change. The locked nixpkgs has Go 1.27.4, and rp2350sim needs 1.27.3.

**Expected screens come from our own code.** `ui-preview` already renders screens with the badge's font and panel conversion. Tests compare emulator screenshots with those, which avoids approving the emulator's output as its own reference. The references are drawn during the build, so a change to a screen changes both sides and needs no new PNG. A screen that cannot be drawn that way gets a committed PNG that a person has looked at.

**CI keeps text only.** Images contain PicoVector, which has no licence, so no UF2 or flash file may be stored. [`ci/default.nix`](../ci/default.nix) already drops everything except text reports. Emulator checks are named `tufty2350-sim-*`, which puts them in the job that builds the images. A failed screenshot comparison prints the differing region as text and the command that reproduces it locally.

## Work

Each row is one pull request with its own review. Sizes: S is up to about 100 changed lines, M up to 400, L more.

### Phase 0: the real image in CI

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E01 | M | Package the pinned rp2350sim as `packages.sim`. Turn the five fixes into proper patches, each with a Go test: `IO_QSPI` chip select status, `EP_ABORT_DONE`, `TXSTALL`, the `LAST` bit, and POWMAN state kept over a watchdog reset. | The package builds, its tests pass, and each new test fails without its fix. |
| E02 | M | Advance PWM counters by calculation, not one step at a time. | The launcher runs at 0.5 of real time or better on a second boot. First boot is measured and reported too. Upstream's PWM tests pass. |
| E03 | M | Add the Tufty board: the 8-bit display with the right orientation, tearing signal and backlight level, six buttons, and the RTC. | A screenshot of the launcher is upright and equals the panel buffer. |
| E04 | S | Build a flash image from a UF2 and an `apps` folder in `tools/sim/mkflash.py`. Read the layout from `zeniba_layout.h`, skip the RP2350-E10 block and create the public volume. | Unit tests cover the layout, the skipped block and an image that is too large. |
| E05 | M | Add `tufty2350-sim-smoke` for the V1 candidate and the native image: first boot, launcher, open the clock, HOME, second boot with kept data, recovery. | The check passes in CI three times in a row and takes less than 5 minutes. |

**Gate.** Stop after E05 and decide. Continue if the check is stable and the patches stay below about 1,000 lines. Otherwise compare again with rp2350js and QEMU. Even if the plan ends here, CI boots the real image on every pull request.

**Gate result, 24 December 2026.** The smoke check is stable: three passes in a row on fresh runners, about 44 to 65 s for the two checks. The patches were 1,902 lines against the limit of about 1,000. Of these, 394 were added emulator code and 681 added tests. The rest is patch context and headers. The maintainer decided to stay with rp2350sim and to start phase 1 with E06, E07 and E09. E08 and phase 2 were to wait until those three were in use.

### Phase 1: a tool for daily work

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E06 | S | Add `nix run .#sim`. Options: `--image`, `--apps`, `--fresh`, `--state`. The state folder is outside the checkout by default. | A new developer reaches the launcher with one command from the README. |
| E07 | M | Offer USB serial as a pseudo-terminal together with the board file. Slow the badge down when the reader is slow, and never drop output. Reconnect after a badge reset. | `mpremote exec` and `cp` work. `hwbench` runs an automated step with `--device`. A 1 MB transfer matches in both directions. |
| E08 | M | Show the window and map keys to the six buttons. First build rp2350sim's own desktop program with our board and test it for an hour. Write a small window only if that does not fit. | A person can open an app, go Home and hold C at reset using only the keyboard. |
| E09 | M | Close the gaps: `VMAXNM` and `VMINNM`, a system clock of 250 MHz, as on the badge (before: 150 MHz), and one time axis over resets. | No float instruction in our images halts the emulator. A script can wait across a restart. |
| E17 | L | Make the emulator itself faster. Profile the V1 image first (boot, launcher after HOME, busy Python code) and fix the largest costs. Work to a fixed time limit. | After HOME the V1 launcher runs at 0.8 of real time or better on the i7-12700H, with the clock chosen in E09. If that is out of reach, the report shows where the time goes. Cycle counts, screenshots and flash files are the same as before the change. |

**E08 result, 25 December 2026.** rp2350sim's own desktop program (`cmd/simui`) was tried with our board and does not fit: it has no keys for the buttons, no way to hold C over a reset, a black recovery screen, no save of the flash file on quit and no USB serial port. So the window is a small program of our own, `tools/sim/window.py`, in pygame-ce. It runs outside the sandbox and talks to the emulator over an inherited socket (patch 0016), as the USB serial relay does, so the emulator never gets the display. tkinter was tried too and rejected, because a held key arrives there as many releases and presses. See [the window](../tools/sim/README.md#the-window).

**System clock.** clk_sys is a fixed 250 MHz, patch 0013. The maintainer decided this on 2026-12-24, because the emulator is for this hardware only. A clock that follows the PLL registers was prototyped too. It would have been a larger change, an estimated 300 to 400 source lines, for cases our images hardly have. Measured on the V1 candidate, from 150 to 250 MHz: the first boot went from 36.9 to 43.7 s, a boot from saved flash from 2.4 to 2.5 s, the launcher after HOME from 2.33 to 2.45 s of computer time per virtual second, and the whole smoke check from 122 to 124 s. Busy code costs up to 1.5 times more per virtual second.

At the end of phase 0 that launcher ran at 0.41 to 0.44 of real time. E17 is planned and not started.

### Phase 2: USB disk

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E10 | M | Separate the USB controller from rp2350sim's built-in host, so that another host can drive it, also from outside the emulator over an inherited socket. The built-in host stays the default. | The existing USB tests pass through the new interface. A test in another process enumerates the emulated device over the inherited socket. |
| E11 | L | Add a USB/IP server that listens on localhost only. It is a program in this repository and not part of the emulator. The prototype behind the [research result](emulator-research.md#usb-to-the-linux-host) was 168 lines of Python and is not in this repository. Use a serial number of its own, so that tools never confuse it with a real badge. | A Linux virtual machine sees the serial port and the drive. |
| E12 | M | Test disk mode in a NixOS virtual machine: mount, copy an app to the drive, eject, restart, start that app. Also pull the cable during a copy. | The test passes in CI, or runs on demand if the runners cannot do it. |

E11 and E12 are tested in virtual machines only. Attaching the drive to your own desktop needs root, because the kernel creates the device. The virtual machine test does not touch the host. `mkflash.py` still puts apps into a new flash file, before the badge starts.

**E11 result, 25 December 2026.** `nix run .#sim -- --usbip` offers the badge over USB/IP on 127.0.0.1 with `tools/sim/usbip.py`, and `tufty2350-sim-usbip-v1-candidate` shows in a NixOS virtual machine that Linux sees the serial port and the drive, also in disk mode. The server enumerates the badge before it offers it. That first control transfer took 3.3 s of the 5 s that Linux allows on an i7-12700H, and no control transfer that Linux waited for took more than a few milliseconds in that run. Every emulated chip had the same unique ID, so patch 0017 gives it `eeeeeeeeeeee2350`. With `--usbip` the terminal shows the UART only, because no built-in host reads the badge's console. The check once hung on GitHub: `vhci_hcd` of Linux 6.18 can lose a transfer when a connection ends, and then a close of the serial port never returns. The server now ends the connection only once the client is quiet. A `usbip detach` with the port open can still hang a virtual machine. E12 cuts the cable with the drive busy and the port closed, see its result below. See [USB over IP](../tools/sim/README.md#usb-over-ip).

**E12 result, 25 December 2026.** `tufty2350-sim-usbip-v1-candidate` now also [tests disk mode](../tools/sim/README.md#disk-mode-test) in the same virtual machine. The guest copies an app that is not in the flash image and a 1.5 MiB file, a fresh mount shows the same hashes, and after the eject DOWN and A in the launcher start the app. `usbip detach` then cuts a second copy, once with 552 of at least 3,553 sectors written. The badge stayed in disk mode. `fsck.vfat -n` found only the dirty bit, the files that had not arrived were absent, and the app that was there before was whole. After a repair and a new copy the badge started the app again. A third copy was cut and followed by RESET: the badge showed the launcher, followed the buttons and had an unchanged private partition, also after the boot that followed the cut. The longest write command took 0.70 s on an i7-12700H, far from Linux's 30 s. The disk tests add about 110 s to the check there. A pull with the drive busy did not hang Linux in 103 tries in one virtual machine with both CPUs busy, and no program has the serial port open at any pull.

What it does not show: `usbip detach` is a bus reset for the emulated badge, not a loss of VBUS, and not a power cut. The emulator does not model flash timing or wear. The guest is not a desktop's file manager. One place of the pull per run is tried, and no run left a FAT that needed recovery.

### Phase 3: more regression tests

| Task | Size | Work |
| --- | --- | --- |
| E13 | L | Turn suitable steps of the [hardware plan](v1-hardware-validation.md) into emulator tests, see below. |
| E14 | M | Cut power at a chosen flash write and check that both volumes recover. Report code that runs from flash during an erase. |
| E15 | M | Write down how to debug with GDB, after testing the port with our two cores. |
| E16 | L | Try the virtual Wi-Fi chip with the native network service. Give it a fixed time limit, because nothing here has been tested. |

First candidates for E13:

| Steps | Subject |
| --- | --- |
| H4.02, H4.03, H5.11 | Recovery, formatting the settings volume, safe start |
| H4.06 | Punctuation on the recovery screens |
| H5.02, H5.05, H5.06, H5.07 | Boot apps, HOME, stopping a worker, deleting a package |
| H5.10, H5.13 | A broken app returns to the launcher, the repaired app starts |
| H8.2, H8.3, H8.4, H8.6 | Cable pulled during a copy, host format, file names, malformed `wifi.json`. H8.2 to H8.4 need E12, which is done. The emulator covers part of H8.2 only, see [the E12 result](#phase-2-usb-disk). |

An emulator pass finds regressions early. It does not replace the recorded badge run for a release.

## Order

| Task | Starts after |
| --- | --- |
| E01, E04 | Nothing |
| E02, E03 | E01 |
| E05 | E02, E03, E04 |
| E06, E07, E09 | E05 and the gate |
| E08 | E06, E07 and E09 |
| E10, E11, E12 | E07, one after the other. E08 can run beside E10. |
| E13 | E05 and the gate for the first steps, E12 for the disk steps |
| E14, E15, E16 | E09 |
| E17 | E09 |

E01 and E04 can run in parallel, and so can E02 and E03. E01, E04, E05 and E06 change `flake.nix` by a few lines each, so conflicts with the kernel work stay small.

## Risks

| Risk | Response |
| --- | --- |
| rp2350sim is five weeks old and has one main author | Pin the commit. Update on purpose, with the smoke check as the test. Patches keep working if the project stops. |
| The emulator accepts something the badge rejects | Keep the badge runs for releases. When a badge finds a bug the emulator missed, note it in the emulator's limits or add a model. |
| CI is slow or unstable | The runner speed is not measured yet. E05 measures it. Tests wait for console text or pixels, never for wall time. |
| More register gaps appear | Treat an unknown register access as a test failure once the present ones are listed. |
| The work delays the badge | Phase 0 changes no firmware and runs few local tests. |

## Decisions

1. **When to start.** Decided on 23 December 2026: phase 0 starts now and stops at the gate. Decided on 24 December 2026, after the gate: stay with rp2350sim and start phase 1 with E06, E07 and E09. Decided later that day, when those three were merged: start phase 2, and E08 with it.
2. **Patches here, no fork for now.** A fork is not approved, and the present design should not need one, see [where the code lives](#design). E10 is a patch in this repository. If E10 or E11 turns out to need a fork or a new repository, the work stops there and the maintainer decides.
3. **Upstream.** Decided on 24 December 2026: no contact with the rp2350sim author yet, and no upstream patches for now.
4. **USB disk.** Decided on 24 December 2026: phase 2 goes ahead. No step that needs root on a developer's computer is approved. If one turns out to be necessary, it waits for the maintainer.

## Not planned

- **A QEMU machine.** It stays the fallback at the gate.
- **A desktop build of the shell without the firmware.** The host tests already contain most of it. It would suit app and layout work, but the emulator with its window (E08) covers that too.
- **Exact timing, or a model of the flash cache.** No result from the emulator should be read as a speed measurement.
- **The real boot ROM.** Flashing through BOOTSEL stays a badge test.
