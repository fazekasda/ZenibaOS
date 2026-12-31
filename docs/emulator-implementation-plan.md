# Emulator implementation plan

This plan adds an emulated Tufty 2350 to the project. It runs the unmodified firmware image on Linux with its memory, flash, screen, buttons and USB port. The base is [rp2350sim](https://github.com/akhenakh/rp2350sim), as [the research](emulator-research.md) recommended. The plan was written on 23 December 2026 against commit `7efbbe95` and checked again the same day against `3a835962`, see [what moved](#what-moved-since-the-first-version).

Phase 0 ran from 23 to 24 December 2026. E01 to E05 are merged, and the [gate](#phase-0-the-real-image-in-ci) was passed. E06, E07 and E09 of phase 1 were merged on 24 December 2026. Phase 2 started on the same day, together with E08 from phase 1, and was complete on 25 December 2026. [Phase 3](#phase-3-more-regression-tests) ran on that day with E13 and E14 only, and both are merged. The patches now have 2,686 lines of added source and 4,823 lines of tests. E15, E16 and E17 are not started. [Phase 4](#phase-4-a-stable-test-environment), planned on 25 December 2026, says what is left to make the checks reliable. Nothing has been reported to the rp2350sim author.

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

**E08 tried by hand, 25 December 2026.** The maintainer ran the V1 candidate on a KDE Wayland desktop with two monitors, at scales 1 and 1.5. The badge started, the clock opened and the buttons worked. The try found two faults that the check under Xvfb could not see. PR 304 fixed both:

- **Too small.** The window opened at 640 x 495 in place of 960 x 742, because SDL used the scale of the other monitor. It now asks once more, for as much more as was missing.
- **A boot looked like a crash.** The window was black for about half a minute. It now says that the badge is starting, and later that its screen is off.

The maintainer tried the fixed window on the same desktop. It opened and started, looked much better and sharp, and the buttons worked. They did not report on holding C over a reset, which `tufty2350-sim-window-v1-candidate` tests. No automatic check has monitors with different scales, see the limits of [the window](../tools/sim/README.md#the-window).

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

Phase 3 started on 25 December 2026 with E13 and E14. E13 is split: the disk steps (E13a) come first, because the virtual machine test of E12 already has most of what they need. E14 is next. The power cut during a flash write is the largest risk of data loss that no emulator test covers. The other steps (E13b) are last. E15 and E16 wait until someone needs them.

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E13a | M | Add the disk steps H8.3, H8.4 and H8.6 to the virtual machine test of E12. | See [E13a](#e13a-disk-steps). |
| E14 | M | Cut power at a chosen flash write and check that both volumes recover. Report code that runs from flash during an erase. | See [E14](#e14-power-cuts). |
| E13b | M | Turn the other suitable steps of the [hardware plan](v1-hardware-validation.md) into emulator tests. | See [E13b](#e13b-recovery-and-the-wearers-workflow). |
| E15 | M | Write down how to debug with GDB, after testing the port with our two cores. | Not decided. |
| E16 | L | Try the virtual Wi-Fi chip with the native network service. Give it a fixed time limit, because nothing here has been tested. | Not decided. |

For E13a, E14 and E13b:

- A test runs in CI and waits for console text or pixels, never for wall time.
- The author and the reviewer break each claim on purpose, and the test fails.
- The digests of the firmware images do not change.
- The result names the added CI time, and what the test does not show.
- A firmware fault is recorded with the steps that show it. The firmware is not fixed in this phase. The test marks the claim as an expected failure that names the fault, and it fails once the fault is gone.

#### E13a: disk steps

Done when `tufty2350-sim-usbip-v1-candidate` shows each of these with a badge in disk mode and Linux as the computer:

1. **Host format (H8.3).** The boot selection `clock` is saved first. Linux runs `mkfs.fat -S 4096` on the drive and ejects it. The badge shows the launcher without packages, makes `apps` and `assets`, and still reads `clock` back as the saved selection. The private partition is byte for byte as before the format. An app that Linux copies afterwards has the same hashes on the badge and starts.
2. **File names (H8.4).** Linux writes the packages `CLOCK` and `Café` to a drive that has no `clock` folder, because FAT would otherwise keep the old name. The badge's own listing shows the name `CLOCK`, and the saved selection `clock` starts it. The launcher lists `Café`, drawn as `Caf?`, as a package that it cannot start, and says why. Files lists both. Another copied app still starts. Linux then finds every file unchanged under the name that it wrote.
3. **Malformed `wifi.json` (H8.6).** Linux writes at least two kinds of broken file, one of them not JSON. For each, the badge prints the reason. Linux finds the file unchanged after the screens named here were open and after one more restart. "Offline tools still work" was not defined. Here it means that the launcher, the clock, Files and the Wi-Fi page of Settings open, and that the page says the file is malformed.

The check must stay below 10 minutes on GitHub's runner. It took 223 to 305 s before.

**E13a result, 25 December 2026.** `tufty2350-sim-usbip-v1-candidate` now does [the three steps](../tools/sim/README.md#host-format-file-names-and-broken-wi-fi-files) after the disk mode test, and all three hold. `mkfs.fat -S 4096` kept the saved selection `clock` and the private partition, and the boot after the eject made `apps` and `assets`. `CLOCK` started from that selection, the launcher and Files showed `Café` as `Caf?` and would not open it, and another copied app started. Two malformed `wifi.json` files were reported on the Wi-Fi page and on the console and stayed byte for byte, also after one more restart. No firmware fault was found. On an i7-12700H, the test script took 173 s before this task and 277 s with the steps as they are after its review, one run each. That is 104 s more. On GitHub's runner it took 399 s at commit `ac06b340`, the first version of these steps, with about 236 s of that in the older part. The shorter steps that followed `ac06b340` were not measured there when this was written.

What it does not show: a desktop's or another system's format tool and file manager, flash and cable timing, or a cut during a format. The console line with the reason comes from a soft restart at the badge's prompt, because the lines of a boot after a reset are lost while nothing has the serial port open.

#### E14: power cuts

**What a cut is.** The firmware changes flash in units: an erase of a 4 KiB sector or a program of a 256-byte page. A cut is a number N, counted over these operations, and a state of operation N. All operations before N are complete, and none after N happened.

| State of operation N | Content |
| --- | --- |
| not begun | The sector or page is as before. This is also "after operation N - 1". |
| half done | The first half of the sector is erased, or the first half of the page is programmed. The host tests use the same model. |
| torn | Each bit that the operation changes has its old or its new value, chosen by a random generator with a fixed seed. |

After a cut the badge starts cold: memory and all registers are lost. Not modelled, because the emulator can't show it: a bit that reads differently from one read to the next, a sector that is damaged outside the unit, the time that an operation takes, and a supply voltage that falls slowly.

Done when:

1. Every operation of a sweep is cut in all three states, unless this text says otherwise. This is about the full sweep: the CI part of point 5 cuts only the operations and states named there. The report has the number of operations and the result of each cut. One command makes the flash file for a chosen N and state and boots the unmodified image from it.
2. **Private volume.** The full sweep cuts every operation of a selection save, of one save that erases a sector, and of the first format of the volume. After each cut the badge reaches the launcher. It has the old or the new selection after a cut save, and it can save again. Each sweep of a save ends with the old selection at least once and with the new one at least once. If a cut of the first format leaves a volume that the badge does not mount, the result says so and says how the wearer gets out of it.
3. **Public volume.** The full sweep cuts every operation while the badge saves `wifi.json`. After each cut the badge shows the launcher or recovery and takes buttons, the private partition is as without the cut, and recovery can make the public volume usable again. The report counts the cuts that left the old file, the new file or neither, and the cuts that lost another file. At least one cut must not leave the new file.
4. **Code in flash during an erase.** With a switch on, an erase or program takes time in the emulator, so that the other core, interrupts and DMA go on. The emulator then reports each instruction fetch, read, write or DMA transfer that touches flash or PSRAM during that time, with the core and the address, and ends the run with an error. Tests of the emulator show that it finds a planted fetch, read, write and DMA transfer. The saves of the test run with the switch on.
5. The new check takes less than 5 minutes on GitHub's runner. A full sweep takes longer, so CI runs a named part and the full sweep runs by hand, after a change of the flash service, the volumes, the boot selection or the Wi-Fi save, and before a release. The part is, besides the image after the last operation of each sweep: of the first format, the first program torn (does not mount); of a selection save, the state before the second program (old) and the last program half done (new); of the save that erases, the erase of the old block half done (old) and the last program half done (new); of the `wifi.json` save, the root directory sector 0x303000 erased with nothing programmed in its first rewrite, and the first erase of the FAT sector 0x301000 torn. For the first format, the recording run that boots the formatted badge stands for the boot after the last operation.

**E14 result, 25 December 2026.** Points 1, 2 and 3 are done by the full sweep, `nix run .#sim-powercut` ([README](../tools/sim/README.md#power-cuts)), which passed on this day with the numbers below. CI runs the named part of point 5 as `tufty2350-sim-powercut-v1-candidate`. Point 4, the report of flash access during an erase, is below.

| Sweep | Units | Cut boots gave |
| --- | --- | --- |
| First format | 2 erases, 2 programs | A mounted volume in 11 of 12 cuts. A torn first program leaves the private volume unmounted. |
| Selection save | 3 programs | 8 old, 1 new. New only with the third program half done. |
| Save that erases | 2 erases, 3 programs | 14 old, 1 new. New only with the fifth unit half done. |
| `wifi.json` save, all units | 7 erases, 112 programs | 191 old, 138 new, 28 neither. 36 of 357 cuts lost other files. |

**E14 point 4, 25 December 2026.** Patch 0019 adds `-flash-busy` ([README](../tools/sim/README.md#flash-access-during-an-erase)): 329 added source lines and 661 test lines. Its Go tests plant a fetch, a read, a write, a DMA read and a DMA write in flash and PSRAM, during an erase and a program, on the other core and from an interrupt. They also cover both ends of the window. The switch is on in the recording runs of the power-cut check, in the save runs of the smoke check and in the runs `busy` and `wear` of the workflow check. No access was reported. That claim is small. The review counted what ran during each erase and program: in the recorded saves and the smoke runs, core 1 was never started or was asleep, no DMA channel was active and no interrupt was taken, so nothing could have made an access. In `busy` and `wear`, core 1 has a worker and is parked in SRAM during 173 and 272 calls. The display's DMA was never active in any window. A planted fault in a real run, a DMA channel that reads flash during an erase, is reported. The V1 candidate's smoke check took about 2 s longer on the laptop. The workflow check took 102 s of wall time there, against 90 s without the switch. The full sweep passed with patch 0019 and gave the numbers below.

- **First format.** The badge reaches the launcher with the private volume unmounted. The wearer gets out with `zeniba_recovery.format_private()`, which the test runs, or with "Format settings volume" under "Storage and recovery", which it does not press.
- **Public volume.** 28 cuts leave it corrupt, all in the four rewrites of the sector at flash 0x303000: after the erase, or during its first two programs. All six other files then lose their places in the volume, and formatting in recovery erases them. 8 more cuts, in the two rewrites of the sector at 0x301000, leave the volume mounted with all six files lost. Other cuts there lose no file and still leave space marked as used, down to 393 of 3065 clusters free, against 3040 without a cut.
- **The badge does not notice.** After a cut that leaves the volume mounted, the launcher comes up and the badge offers no recovery by itself. `zeniba_recovery.format_public()`, run from the console, gives a usable volume again. The full sweep does that for all 128 cuts that leave the volume unmounted, lose a file or take more than one cluster, and checks that the volume then has the free space of a new one.
- **The files are not erased.** The FAT has one copy, at flash 0x301000 to 0x302fff, and the root directory starts at 0x303000. The review of this task ran `fsck.vfat -a` on a copy of a cut volume and got the contents of all six files back, without their names. So a computer in USB disk mode can probably rescue them before a format. The disk mode part is not tried.
- **Difference from the host tests.** [`wifi_storage.py`](../experiment/netconfig/test/wifi_storage.py) finds the old or the new file after every cut of a whole operation. Its fake flash writes a FAT sector in one step. The badge writes it as one erase and 16 programs, and a cut between them leaves the sector empty or half written. The guarantee for whole operations in [network-config.md](network-config.md#saving), and "leaves the old record or the new one" in [wifi-settings.md](wifi-settings.md#power-loss), do not hold on the badge's flash. Both documents are corrected. [volumes.md](volumes.md#limitations) already says that an interrupted save can corrupt the public volume.
- **Selection save.** As [`selection_commit.py`](../experiment/volumes/test/selection_commit.py) predicts, every cut gave the old or the new selection.
- **Time.** The full sweep takes 670 s with 4 jobs on a 14-core laptop. The check ran all of the first three scenarios and more of the `wifi` save before. On GitHub's runner that took 620 s, and in a later version 752 s with 802 s of CPU (317 s on the laptop), which slowed the checks beside it. The named part took 105 s of CPU on the laptop, recording runs included, at commit `35b24d18`. On GitHub's runners, which differ by a factor of two, it took 300 s and 273 s of CPU on a slow one (`main` at `b9c7f5c6`), and 135 s and 130 s of CPU on a fast one (`35b24d18`). With point 4 and the same cuts it took 340 s and 290 s of CPU, over the limit of point 5. So the part was cut down: it takes 79 s of CPU and 61 s with its 2 jobs on the laptop, the switch included. On a slow runner it then took 203 s and 181 s of CPU, at commit `69c6f524`. That is within the limit of 5 minutes.
- **Patch.** [0018](../tools/sim/patches/0018-flash-log.patch) adds 104 lines of source and 94 lines of tests.
- **Not shown.** The limits are in the README. The check cuts four saves and nothing else.

#### E13b: recovery and the wearer's workflow

| Steps | Subject | Plan |
| --- | --- | --- |
| H4.02 | Format the settings volume from recovery, with three presses of B | New test. The flash file starts with a private partition that does not mount, because recovery offers the row only then. |
| H4.03, H5.11 | C held at reset, nothing started | The smoke check compares the recovery screen. Its saved apps are not installed, so "nothing started" needs a test with two that are. The same flash file without C starts both. With C, no line says that something was launched, spawned or attached. |
| H4.06 | Punctuation on the recovery screens | No emulator test. The expected screens are drawn with the badge's own font, so a missing character would be wrong on both sides. The image audit already checks that each character of the shell's fixed text has a glyph. How it looks on the panel needs a badge. |
| H5.02 | Choose the boot apps in Settings | New test |
| H5.05, H5.06, H5.07 | HOME, stop the worker, delete a package | New test, without a network |
| H5.10, H5.13 | A broken app returns to the launcher, the repaired app starts | New test |

H4.04 (double-tap RESET), H5.03 (the saved apps start after a reset) and H5.14 (set the clock by hand) were not among the first candidates and stay out of this phase.

Done when the unmodified image does each step marked as a new test, and H5.11 with two installed and saved apps, with the badge's buttons as the hardware plan says. Where the hardware plan or `hwbench` names a console line, it must appear, and the result is read back from the badge, not only from its screen. A step that turns out not to fit is left out only with the reason in this table and the reviewer's agreement.

An emulator pass finds regressions early. It does not replace the recorded badge run for a release. The [phase 4 rules](#rules) say when a later image may skip a step.

**E13b result, 25 December 2026.** `tufty2350-sim-workflow-v1-candidate` does [the steps](../tools/sim/README.md#recovery-and-the-wearers-workflow) with the unmodified V1 candidate, and all of them hold. Fewer than three presses of B wrote nothing to the flash file, and three formatted the settings volume and left the public partition as it was. Boot apps saved clock and Minutely, and the next boots started both. Processes stopped the worker and left the clock held, and Files deleted its package, once with the worker stopped and once with it running. C held at reset started nothing. A clock cut in half failed with `AttributeError` and returned to the launcher, and the repaired one showed a moving time. No firmware fault was found. No step was left out. H4.06 has no emulator test, as planned. The hardware plan named console lines for H5.02, H5.06 and H5.07 that these steps do not print, and those three cells now name the lines that the firmware prints. The main limits: there is no network, so the silence after a stop is not shown; there is no real panel, stock LittleFS volume or copy over USB; and no stop or delete time is measured. On an i7-12700H the check took 98 s, one run, with two emulators at a time. On GitHub's runner it took 179 s at commit `e1c34042`, in an images job of 20 min 19 s, where the V1 candidate's smoke check beside it took 244 s.

### Phase 4: a stable test environment

Decided on 25 December 2026. The emulator covers enough to be useful. This phase makes its verdict one that a merge and a release can rely on.

**What stable means.** All four are true:

1. **No false alarms.** 300 repeats of every emulator check that can block a merge pass on one commit, without a chance failure. By the rule of three, that puts the rate below 1 in 100 runs with 95% confidence.
2. **The release image is covered.** `tufty2350-netnative`, the image of the [station RC](network-implementation-plan.md), has the full set of checks.
3. **Compared with a badge.** The same steps ran once on a badge and in the emulator, on the same image, and every difference is listed.
4. **Fast.** A pull request waits at most 20 minutes for the firmware and emulator checks on a slow GitHub runner, and about 30 minutes for each of the host test jobs.

Networking is not part of it and stays a badge test.

**Where it stands.** From the logs of the CI jobs of 23 to 25 December 2026:

- The eight emulator checks ran 165 times. 164 passed and one, the USB/IP check, hung before its fix in E11. It has passed 13 times since. This is no failure rate: the code changed between the runs, the newest form of each check ran once or twice, and CI reuses a passed result and so rarely repeats one.
- The native image has only the smoke check. The workflow, power cut, USB serial, USB/IP and window checks run on the V1 candidate.
- No badge run is recorded for the V1 candidate or the native image as `main` builds them.
- The USB/IP check took 603 to 840 s in 5 of its last 10 runs, over the 10 minutes that [E13a](#e13a-disk-steps) allows. The check ends as a failure at 1,200 s.
- The `images` job builds eight older images one after the other before the V1 candidate, because each passes its compiled objects to the next. That took 7.5 to 16 minutes in 51 jobs, with a median of 12, before the first emulator check. `host-tests` builds the same chain again after some changes: 31 of 61 minutes in one run. That job took under 5 minutes in 116 of 157 passing runs, over 30 in 32, and 89 at most.
- `main` has no branch protection. The Actions cache holds 9.05 GB, and GitHub's usual limit is 10 GB.

#### Rules

- **Images.** The native image gets the full set. On pull requests, the run that loads an app on each core uses one PSRAM delay. The V1 candidate keeps only the smoke check, without that run. The CTF image's check ran on pull requests until 40C3 was over. Since 31 December 2026 it runs at night. The [all-Rust image](rust-port-plan.md) stays out of these: it has checks of its own, see its plan.
- **When a check runs.** Pull requests run all checks except USB/IP and the CTF check. USB/IP also runs there if USB, disk, volume or emulator files changed. The nightly job runs USB/IP and the CTF check, and the full power cut sweep if the firmware or the sweep changed since its last pass. Pushes to `main` run USB/IP too.
- **Merging.** GitHub blocks a merge while a check is red or missing. The maintainer can bypass this. An agent never does.
- **A red run that looks like chance.** Save the log in an issue first. Then one rerun may unblock the merge. After its second false alarm a check stops blocking until it is fixed. Nothing repeats a failed check by itself.
- **Emulator version.** The pin does not move before the RC.
- **Badge steps.** The first run of a step is always on a badge. For a later image, a step whose results agreed in E21 may be skipped if its emulator check passes and no driver changed. The record names the step as skipped and not as passed. Radio, panel, power, timing and BOOTSEL always need a badge. Until E21 is done, every step needs one.

#### Before the station RC

The RC is frozen since 28 December 2026: commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`, native image `0162b3ff…` ([network plan](network-implementation-plan.md#rc1--verify-and-freeze-the-image)). The maintainer decided on 23 December 2026 to [freeze the RC again](kernel-stability-plan.md#decisions) with K03 to K07, because the image frozen at `a7f2639` was not the one to release. On 26 December they decided that the commit on which E20's 300 repeats pass becomes the RC. "The RC image" below means the new one. No badge has run it.

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E18 | S | Correct the rescue command that the recovery console prints (`experiment/volumes/zeniba_recovery.py`). `picotool save` refuses a name that ends in `.img`. | The text names `public.bin`, before the RC is frozen again. `docs/volumes.md` no longer says that the printed command fails. The digests of the images that contain the text change, and the documents and tools that pin the current ones are updated. |
| E19 | L | Run the workflow, power cut, USB serial, USB/IP and window checks and the run with two apps on the native image. | They pass in CI on that image. Each fails on a planted fault, or the report says how the author and the reviewer broke it on purpose. Differences from the V1 candidate are listed. The V1 candidate keeps only its smoke check, and the documents that name its other checks are updated. No image digest changes. |
| E20 | M | Add a job, started by hand, that repeats the emulator checks on one commit without reusing results. Measure. | 300 repeats of every emulator check that can block a merge pass: the native set with its smoke check, USB/IP included, and the smoke checks of the V1 candidate and the CTF image. A failure is explained and fixed, and the count starts again. The report has the number of runs and the slowest time of each check. |
| E21 | M | Compare every step that the native checks do and that a person can do on a badge, with the RC image. List these steps before the session, and name the checks that have no badge equivalent, such as the cuts at a chosen flash write. Run them in the same bench session as H01. A script compares console lines and saved data. The maintainer judges the screens. | A document under `docs/evidence/` lists each of those steps as agreed, different or not comparable. Each difference is in the emulator's limits or fixed in its model. |

**E19a result, 26 December 2026.** The smoke check with the two-app run, the workflow check and the power cuts run on `tufty2350-netnative`, and all pass. The V1 candidate keeps its smoke check with four runs. The expected screens of the native image are drawn by its own patched shell, and none of the 110 pictures differs from V1's. The full power cut sweep ran once on the native image and gave V1's counts. [The README](../tools/sim/README.md#native-image-and-v1-candidate) lists the differences between the images. No report of a flash access during an erase came up. The native image prints no line when a worker has loaded, so the two-app run waits for the shell's Processes page to show the worker as running, then checks at the prompt that the worker has its network object. The workflow check now has `--fault`. On an i7-12700H, one run each: smoke 167 s, of which the two-app runs took 113 s, workflow 101 s, the CI power cuts 64 s with 2 jobs. These are from 26 December and the image after E18. The full sweep took 657 s with 4 jobs on 25 December, on the image before E18, which differs in one text of the recovery console. No image changed. E19b covers the USB serial, USB/IP and window checks.

**E19b result, 26 December 2026.** The USB serial, USB/IP and window checks run on `tufty2350-netnative`, and the V1 candidate no longer has them. Each check has [planted faults](../tools/sim/README.md#planted-faults) that anyone can run again. The USB serial and window checks found a firmware fault: a [soft reset before the network has started](../tools/sim/README.md#soft-reset-before-the-network-has-started) stops core 0. So does an app that starts a Wi-Fi scan before then, on the native and on the CTF image. V1 does not have the soft reset fault. The native images have a [fix](network-native-reference.md#a-scan-while-the-service-does-not-run) since the same day, and the CTF image since 31 December. On the fixed image all three checks pass. The USB/IP check also passed without the fix. It does not reach the fault as long as the badge shows the launcher after the cut copy. In recovery the next soft reset would have stopped core 0. The broken `wifi.json` lines and the 33 expected screens of the disk and host tests are the same as V1's. On an i7-12700H, one run each on the fixed image `40950324…`: USB serial 66 s, window 36 s, and the USB/IP test script 281 s. It took 277 s on V1. E19b itself changes no image digest.

**E20 result, 28 December 2026.** 300 repeats of each of the eight checks passed on commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`, which is now the RC. No firmware fault was found. The [job](../tools/sim/README.md#repeat-the-checks) ran as 20 jobs with 15 sets each.

| Run | Commit | Result |
| --- | --- | --- |
| [52029707084](https://github.com/fazekasda/ZenibaOS/actions/runs/52029707084), 27 December | `b9b3b7c8` | Did not count: 3 failures in 2,400 repeats. The window check passed 298 of 300, USB/IP 299, the other six 300. |
| [52106850652](https://github.com/fazekasda/ZenibaOS/actions/runs/52106850652), 27 to 28 December | `2976126d` | **Counts:** 300 passes of each check, no failure, none unfinished and none missing |

Both causes were faults of the test tools. After the fixes the count started again:

- **Window check, twice** ([#375](https://github.com/fazekasda/ZenibaOS/issues/375)). Xvfb resets itself when its last client leaves. A window that connected at that moment was refused. [#376](https://github.com/fazekasda/ZenibaOS/pull/376) turns the reset off.
- **USB/IP check, once** ([#377](https://github.com/fazekasda/ZenibaOS/issues/377)). Linux can send the cancel of a request before the request itself. Our server took it for a late one. The log of the failed run fits this, but it did not record the order. In a test in a virtual machine the old server lost the connection in all 21 cases of an early cancel. [#378](https://github.com/fazekasda/ZenibaOS/pull/378) keeps an early cancel until its request comes.

Times of the run that counts, with up to 4 checks at once on a GitHub runner with 4 CPUs:

| Check, `tufty2350-sim-…` | Passes | Median | Slowest |
| --- | --- | --- | --- |
| `powercut-netnative` | 300 | 118 s | 167 s |
| `smoke-ctf` | 300 | 276 s | 404 s |
| `smoke-netnative` | 300 | 298 s | 435 s |
| `smoke-v1-candidate` | 300 | 102 s | 146 s |
| `usb-netnative` | 300 | 108 s | 153 s |
| `usbip-netnative` | 300 | 408 s | 561 s |
| `window-netnative` | 300 | 59 s | 88 s |
| `workflow-netnative` | 300 | 217 s | 314 s |

By the rule of three, 300 passes put the rate of chance failures of each check below 1 in 100 with 95% confidence. That holds if the repeats are independent and all have the same rate. Fifteen sets shared each of the 20 runners, so this is an assumption and was not measured. The slowest USB/IP pass, 9 min 21 s, is within the 10 minutes that [E13a](#e13a-disk-steps) allows. The power cut check is within the 5 minutes of [E14](#e14-power-cuts). The smoke check of the native image is not always within the 5 minutes that E05 set for the first smoke check. It has more runs now.

What it does not show:

- **Nothing about a badge.** It is a statement about the emulator checks on this commit, and passes no hardware step.
- **Not that a pull request waits at most 20 minutes.** Preparing the images took 743 to 1,450 s in each job, over 20 minutes in 5 of 20, before the first check. E22 measures that limit.
- **Not the load of the `images` job.** No image build, audit or report ran beside the checks.
- **Not a later commit or other checks.** E28 repeats the measurement on the final set.

**E21 now has its RC image.** It is open and planned for early January 2027, together with H01. It needs the maintainer at the bench and a separate request to flash.

**E18 result, 25 December 2026.** Recovery now prints `picotool save -r 0x10300000 0x10F00000 public.bin`. `picotool` takes the file type from the name, and `picotool info public.img` stops with "does not have a recognized file type". `volumes-boot-tests` now checks the name and the range of the printed command, and fails on the old text. The digest of every image with this text changed: S03 to S06, U01 to U04, the V1 candidate, the native images and the CTF image. In each UF2 four bytes differ, three of them in the file name, and the size is the same. The documents and tools that pin the current images are updated: V1 `1c0fd4b2…`, native `6dfdeed9…`, full `9bb6ce48…` and CTF `42460fca…`. No badge has run these images, and `picotool save` was not run against a badge.

**E21 preparation, 25 December 2026.** The steps, the bench instructions and what cannot be compared are in [Compare the badge with the emulator](emulator-badge-comparison.md). One program records both sides and compares them. Two recordings of the native image `6dfdeed9…` in the emulator agree in 22 of 23 steps. The other, a soft reset after a recovery boot, fails in the same way in both: a core halts at address 0. The comparer also finds two planted differences, and a restart that was planted on both sides. The soft reset, SOFT, is an extra step and no step of the hardware plan. Two emulator recordings of the RC commit `2976126d` agree in 23 of 23 steps, SOFT included. No badge was used, so E21 is open and no result cell is filled. On 26 December 2026 the maintainer put the session in early January 2027 and added three [parts for the badge only](emulator-badge-comparison.md#extra-parts-for-the-badge-only): a real Wi-Fi scan, HOME while a worker loads, and the settings format with a running worker. They count in none of the comparison's results.

#### After the station RC

The maintainer decided on 26 December 2026 that E22, E24 and E26 may start now, before the RC is released, and E23 as soon as E22 is done. E25, E27 and E28 wait for the release of the RC. This replaces the older rule that all of these come after the RC. What they merge into `main` is not part of the RC.

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| E22 | M | Run the emulator checks in jobs of their own, and let the V1 candidate build without the older images. No image may pass between jobs, because of PicoVector, so each job builds what it needs. | The limit of 20 minutes holds in 10 runs in a row that reuse no results, slow runners included. All image digests are unchanged. |
| E23 | M | Add the nightly job, and the path rule for USB/IP. | USB/IP, the sweep and, after 40C3, the CTF check run at night. A planted failure opens an issue with the log, and a second one adds to the same issue. |
| E24 | M | Remove the firmware chain from `host-tests` and split the job. | It takes about 30 minutes or less after a change to the shell. If that is out of reach, the report shows where the time goes. |
| E25 | S | Turn on the merge block, after the maintainer approves the setting, and write the rules above into `AGENTS.md`. A job that is skipped, as for a change to `rust/` only, must count as passed. | GitHub refuses a red test pull request and accepts one that changes only `rust/`. |
| E26 | S | Find out what fills the Actions cache and remove what no run needs. | It stays below 8 GB for a week. |
| E27 | M | Try a newer rp2350sim. On 25 December 2026 its `main` was 15 commits ahead of our pin, about ten of them for speed. Work to a fixed time limit. | It is kept only if all checks pass and the screens and saved data stay the same. The report says what the patches cost to move. The maintainer then decides about contact with the author. |
| E28 | S | Repeat E20's measurement on the final set, because E22 and E27 change what was measured. | 300 repeats pass, and the four points above are true. The environment is then stable. |

**E22 result, 28 December 2026.** The limit of 20 minutes held in 10 runs in a row that reused no results of our own checks. They took from 12 min 13 s to 15 min 44 s. The runs are in the table below. No image digest changed, except that of the reference image with a filesystem, whose bytes depend on the machine.

- **No chain of older images.** S02, U01, the V1 candidate and the native image compile everything instead of starting from the objects of an older image. S02 and U01 take the licence texts from their sources and not from the image before them. The jobs `sim-native` and `sim-usbip` build only the native image. `sim-ctf` builds the CTF image too, and `native` also builds V1 and the test images.
- **Eight jobs.** [They](../CONTRIBUTING.md#continuous-integration) replace `images`. The emulator checks are in `sim-native`, `sim-usbip`, `sim-ctf` and, for the V1 candidate, `v1`. The audits of the current images are in `v1`, `native` and `full-ctf`. The older images are in `early-images` and `storage-images`, cut at S02, so that only S02 and U01 are built in a second job.
- **Room for slow runners.** GitHub's runners differ a lot. In [run 52106850652](https://github.com/fazekasda/ZenibaOS/actions/runs/52106850652) of E20, 20 jobs did the same work in 7,070 to 12,076 s, with a median of 9,055 s. Five of them took about 12,050 s, which is 1.33 times the median and 1.7 times the fastest. In 10 runs every job will probably meet such a runner. To stay under 20 minutes there, a job may take about 15 minutes on a middle runner and 11 on a fast one. That is why the older images are in two jobs. It is also why the port lock's link check is in `native`: it reads two images that start from V1's objects, and `native` builds V1 anyway.
- **What counts under the 20 minutes.** The time from the start of the run to the end of the last of the eight jobs. The two jobs with the older images hold nothing that anybody ships, but a merge that requires `all-checks` waits for them too. The time that a job waits for a runner is reported apart. The host test jobs have their own limit in E24.
- **One job for the verdict.** `all-checks` needs all others and passes when a change to `rust/` alone skipped them. E25 can require this one name. It also compares the digests of images that more than one job built. Each job hashes the images on its runner, because a digest in its report can be a stored one.
- **For E23.** USB/IP and the CTF check have jobs of their own. The `scope` job hands the list of groups to the others, so a rule about paths belongs there. The nightly job can start the same groups.
- **For E25.** `all-checks` does not cover `rust.yml`. A change to only `rust/` passes it even if the Rust check is red. A full run by hand is also called `all-checks`, but it checks the head of the branch and not its merge with `main`. E25 must decide both.

**The 10 runs.** All runs tested commit `2298755d` with `fresh=true` and the eight firmware groups, two runs at a time. None was repeated. The time goes from the start of the run to the end of the last of the eight jobs, and includes the queue. The queue is the wait for the first job, plus the longest wait of a firmware job after `scope`.

| Run | Link | Result | Time | Queue | Slowest job | Runner minutes |
| --- | --- | --- | --- | --- | --- | --- |
| first, 1 | [52237182022](https://github.com/fazekasda/ZenibaOS/actions/runs/52237182022) | `sim-usbip` failed | 12:08 | 25 s | `early-images` 11:49 | 78 |
| first, 2 | [52237190048](https://github.com/fazekasda/ZenibaOS/actions/runs/52237190048) | passed | 15:15 | 30 s | `early-images` 14:54 | 81 |
| 1 | [52239673911](https://github.com/fazekasda/ZenibaOS/actions/runs/52239673911) | passed | 12:19 | 24 s | `storage-images` 11:57 | 80 |
| 2 | [52239681463](https://github.com/fazekasda/ZenibaOS/actions/runs/52239681463) | passed | 13:15 | 15 s | `full-ctf` 12:53 | 78 |
| 3 | [52241464323](https://github.com/fazekasda/ZenibaOS/actions/runs/52241464323) | passed | 15:22 | 18 s | `early-images` 15:01 | 81 |
| 4 | [52241614874](https://github.com/fazekasda/ZenibaOS/actions/runs/52241614874) | passed | 13:29 | 24 s | `full-ctf` 12:54 | 75 |
| 5 | [52243656705](https://github.com/fazekasda/ZenibaOS/actions/runs/52243656705) | passed | 12:13 | 13 s | `native` 11:54 | 78 |
| 6 | [52243664133](https://github.com/fazekasda/ZenibaOS/actions/runs/52243664133) | passed | 15:44 | 22 s | `early-images` 15:22 | 84 |
| 7 | [52245454691](https://github.com/fazekasda/ZenibaOS/actions/runs/52245454691) | passed | 15:22 | 17 s | `early-images` 14:50 | 82 |
| 8 | [52246060647](https://github.com/fazekasda/ZenibaOS/actions/runs/52246060647) | passed | 13:06 | 30 s | `full-ctf` 12:46 | 76 |
| 9 | [52247727171](https://github.com/fazekasda/ZenibaOS/actions/runs/52247727171) | passed | 14:44 | 25 s | `native` 14:24 | 81 |
| 10 | [52248032451](https://github.com/fazekasda/ZenibaOS/actions/runs/52248032451) | passed | 12:21 | 22 s | `native` 12:02 | 73 |

The first series stopped after its two runs, because the USB/IP check failed in one of them. Its runs do not count. Linux in the virtual machine logged that the badge was attached, and then never enumerated it. The cause was most likely the [hang after a quick detach and attach](../tools/sim/README.md#usb-over-ip): our server did not answer a cancel from the connection before. The log has no stacks, so this is not proven. The steps of the check and the bytes of its image did not change in this task, and [#391](https://github.com/fazekasda/ZenibaOS/pull/391) fixed the server for [#387](https://github.com/fazekasda/ZenibaOS/issues/387). The failure did not come again in the 10 runs.

| Job in the 10 runs | Fastest | Median | Slowest |
| --- | --- | --- | --- |
| `early-images` | 8:02 | 10:44 | 15:22 |
| `native` | 7:47 | 11:29 | 14:24 |
| `full-ctf` | 7:07 | 9:59 | 12:54 |
| `storage-images` | 6:13 | 9:49 | 12:04 |
| `sim-usbip` | 7:25 | 8:14 | 11:37 |
| `v1` | 6:20 | 8:47 | 11:28 |
| `sim-native` | 6:15 | 8:29 | 11:08 |
| `sim-ctf` | 6:30 | 8:59 | 10:56 |

- **Without the host jobs.** They build no firmware, E22 did not change them, and E24 has their limit and times. A full run starts 14 build jobs at once, so its queue can be longer than here.
- **Digests.** In each of the 10 runs, every image was equal to `main` before this task, except `tufty2350-reference-with-filesystem.uf2`. Its bytes [depend on the machine](reference-build.md#how-the-build-works), and two versions of it came up. Each job also found its images equal to its report.
- **What 10 runs do not show.** That a run never takes longer. A runner about 1.27 times slower than the slowest here would pass 20 minutes. `early-images` is then the first job to split.

**E23 result, 28 December 2026.** The [nightly job](../CONTRIBUTING.md#at-night) and the [path rule for USB/IP](../CONTRIBUTING.md#which-groups-a-run-has) are ready. The trial runs below used a temporary branch, because a schedule works only from `main`. The first planned runs came later and passed, see below.

- **The first planned runs.** The one of 29 December was planned for 01:23 UTC and [started at 08:27 UTC](https://github.com/fazekasda/ZenibaOS/actions/runs/52481743826). It passed. It skipped the sweep, because the sweep had passed in a [run by hand](https://github.com/fazekasda/ZenibaOS/actions/runs/52464892619) two hours before. The one of 30 December [started at 08:02 UTC](https://github.com/fazekasda/ZenibaOS/actions/runs/52708002883), and all of it passed. Its full sweep took 43.9 minutes, against 22 minutes in the run by hand. [#409](https://github.com/fazekasda/ZenibaOS/issues/409) is about that growth. GitHub's documentation says that [planned runs can be late or dropped](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
- **At night.** `sim-usbip` runs every night without stored results. The full power cut sweep runs unless its latest run with the same image, script and emulator passed. The memory is a small text in the Actions cache. Only a report of the whole sweep counts as a pass, and a failure, a time limit or a lost runner after a pass makes it run again. The CTF check joins them since 31 December 2026, when the switch in `ci/scope.py` was set.
- **The sweep on a runner.** It took 11 min 52 s and 19 min 49 s in two runs, and the whole job 15 min 33 s and 24 min 16 s. Runners differ that much. The laptop with 14 cores needs about 12 minutes. The first run gave the same counts as [before](../tools/sim/README.md#power-cuts).
- **The path rule.** A pull request leaves out `sim-usbip` only if no changed file can reach the check. The contents of all source files in the check's derivation were compared with the files of the repository. That gave 391 files. All files of the image among them run the check. The first version left out networking and settings pages. Two reviews showed that this was too wide: the check also reads the reason for a broken `wifi.json`, stops the network service and opens pages. What is left are an app that the check does not install and ten files of host tests. A test changes all files that are listed as not read and shows that the check's derivation stays the same.
- **Pushes to `main`** run USB/IP, except for a change to only `rust/`. This finds a mistake in the lists right after the merge.
- **Storage.** The sweep stores two entries for each of its runs, together about 3 KB. The other nightly jobs store nothing there.

| Trial run | What was planted | What happened |
| --- | --- | --- |
| [1](https://github.com/fazekasda/ZenibaOS/actions/runs/52253698878) | A fault in USB/IP, a time limit of 4 minutes for the sweep | It opened [#389](https://github.com/fazekasda/ZenibaOS/issues/389) and [#390](https://github.com/fazekasda/ZenibaOS/issues/390), both without the log. `gh` refuses a log with colours. That is fixed. |
| [2](https://github.com/fazekasda/ZenibaOS/actions/runs/52255202231) | The same fault in USB/IP, `ignore-state` in the sweep | A comment with the log in #389. The sweep passed, so #390 got none: this fault does not show in the scenario `select` alone. |
| [3](https://github.com/fazekasda/ZenibaOS/actions/runs/52272987752) | Nothing. The CTF check at night | All passed: USB/IP, the CTF check and the full sweep. No issue and no comment. |
| [4](https://github.com/fazekasda/ZenibaOS/actions/runs/52275695244) | A failure before the USB/IP check, `drop-op` in the sweep, the CTF job cancelled | #389 was closed, so [#393](https://github.com/fazekasda/ZenibaOS/issues/393) was opened. #390 got a comment with the log. [#394](https://github.com/fazekasda/ZenibaOS/issues/394) reports the cancelled job. The job also found the pass of run 3. |
| [5](https://github.com/fazekasda/ZenibaOS/actions/runs/52276907804), `check.yml` | A change to one text, handled like a pull request, with the CTF switch set | `sim-usbip` and `sim-ctf` were left out, and `all-checks` passed. |
| [6](https://github.com/fazekasda/ZenibaOS/actions/runs/52278982236) | Nothing, only the sweep | The full sweep passed, and its pass was noted. |
| [7](https://github.com/fazekasda/ZenibaOS/actions/runs/52282921435) | A forced sweep with a limit of 2 minutes | It noted that it did not pass, and opened [#396](https://github.com/fazekasda/ZenibaOS/issues/396) with the log. |
| [8](https://github.com/fazekasda/ZenibaOS/actions/runs/52283995964) | Only the scenario `select`, which ends with `result: ok` | It found the entry of run 7 and not the older pass, so it did not skip. The partial sweep was refused as a pass and added to #396. |

Runs 6 to 8 came after the review and had no USB/IP check.

What it does not show:

- **A planned start.** GitHub can start it late or not at all, and then nobody is told.
- **The rule on a real pull request** that leaves out USB/IP. Run 5 was a push that took the same path.
- **A sweep that is skipped with the final form of the memory.** Run 4 skipped with the first form. The test for a pass accepts the real report of run 3.

**E24 result, 28 December 2026.** After a change to the shell, the slowest host job took 20.8, 21.3 and 20.9 minutes in three runs. The limit was about 30. `images` took 39.4, 39.2 and 48.2 minutes in the same runs, so a pull request waited for that job until E22.

- **The chain.** One host check needed firmware: `netnative-abi` compares the finished ELF files of the native image and the V1 candidate. That made `host-tests` build ten images for a check of about one second. It got the name `tufty2350-netnative-abi` and moved to `images`, which built both anyway. Since E22 it runs in `native`.
- **The split.** `host-tests` is now six jobs. The [contributor guide](../CONTRIBUTING.md#continuous-integration) has the rule and the time of each job. A test fails if a check is in no job or in two, or if a host job would build firmware.
- **The Display page.** Its fixture took about half of `setup-host-tests`, so it is a check of its own. All mutants still run.
- **Cost.** The six jobs used 78, 91 and 87 runner minutes after a change to the shell. The old job took 78 in the one passing run of that kind that was looked at. With nothing to rebuild, they use about 3 minutes where the old job used 1. Each stores less than 0.3 MB in the Actions cache.

**How it was measured.** Each run changed a comment in `zeniba_shell.py` in its own way, so none could reuse a rebuilt check of another. A run before them, on the unchanged commit, filled the cache with the checks that such a change leaves alone. No run was repeated.

**What stays open.** With nothing reused, `host-network` took 33.9 minutes. That happens after a change that all network checks depend on. In that first run `hwbench` failed: `test_reordered_echo_fails_order_check` found no `healthy_bytes_ordered` in its report. The same code passed in the next two runs, so this is a chance failure, and it is not fixed. [Issue #386](https://github.com/fazekasda/ZenibaOS/issues/386) names a likely cause in the test's stand-in for the badge, which is not proven for that run. The test in `sim-tests` that failed once during this task is fixed.

**E26 result, 28 December 2026. The week is still open.** The Actions cache was full of Rust builds. It held 10.73 GB in 155 entries, over GitHub's usual limit of 10 GB:

| Entries | Number | Size |
| --- | --- | --- |
| Rust, of 16 merged pull requests | 17 | 6.47 GB |
| Rust, on `main` | 11 | 4.22 GB |
| Results of `check.yml` | 127 | 0.04 GB |

`rust.yml` saved the crates and `rust/target`, about 400 MB, for each new `rust/Cargo.lock` or `rust/flake.lock`: once for the pull request and once more on `main`. Only a run of the same pull request could read its entry, so after the merge nothing did. No run with a newer lock file could read the one on `main`.

**The change:** `rust.yml` uses no cache any more. All 209 finished runs from 24 to 26 December show what that costs:

| Runs | Number | Check step, median | Whole job, median | Whole job, slowest |
| --- | --- | --- | --- | --- |
| With a cache hit | 162 | 39 s | 55 s | 72 s |
| Without, saving included | 47 | 85 s | 102 s | 137 s |

The medians are about 45 s apart, so expect a Rust run to take about that much longer. The first run after a new lock file saves the upload. The first run without a cache, on the pull request of this change, took 133 s. Each run now downloads its crates, so it needs crates.io and GitHub. Saving on `main` only was the other choice. But `main` saved 17 entries of about 400 MB from the evening of 24 December to the afternoon of 26 December, so that would pass 8 GB in a week too.

Without a cache there is no old target directory, so none can make a wrong result pass. There is also less to keep out of a public cache. The workflow removed our own image and crates by name before saving, but not the Git checkouts of the dependencies. Embassy's holds the firmware of the CYW43 radio chips, with its license, and hadris's holds disk images for tests. Both are public files of other projects. This follows from the saved folders and from checkouts of the same versions. Nobody opened an old entry. The compiled form of our changed copy of littlefs was probably in them too, because its name is not among those that were removed.

The 17 entries of merged pull requests were deleted, which left 4.26 GB. After the merge the 11 on `main` go too, which leaves about 0.05 GB.

**Estimate for the week:** below 1 GB. GitHub removes an entry that was not read for 7 days. The logs of `check.yml` since 22 December show the most saves on 23 December: 224 entries from 132 runs. The largest entry in the cache is 0.58 MB, so a week of such days adds at most about 0.9 GB. New jobs count too. At 132 runs a day, 8 GB leaves room for about 8 MB per run in all jobs together. So each job that E22, E23 or E24 adds should save less than 1 MB. The `images` job, with the emulator reports, saved 0.14 MB before E22 replaced it.

**How to measure:** once a day for 7 days after the entries on `main` are gone. Every total must be below 8,000 MB, and there must be no `rust-Linux` line. If the query fails, the command prints no total, and that day does not count. A daily sample does not show a peak between two samples:

```sh
list=$(gh api --paginate 'repos/fazekasda/ZenibaOS/actions/caches?per_page=100' \
  --jq '.actions_caches[] | [(.key | split("-")[0:2] | join("-")), .size_in_bytes] | @tsv') &&
  awk '{ n[$1]++; s[$1] += $2; N++; T += $2 }
    END { for (k in n) printf "%-15s %4d %8.1f MB\n", k, n[k], s[k] / 1e6
          printf "%-15s %4d %8.1f MB\n", "all", N, T / 1e6 }' <<<"$list"
```

An old run that is run again, or a run by hand on an old branch, still uses the old workflow and can save a Rust entry of about 400 MB.

#### Later

- **Wi-Fi save.** The [damage that a power cut can do](#e14-power-cuts) is accepted for the RC and is in its [known limits](network-implementation-plan.md#known-limits-of-the-rc). After the RC, a short design proposal with its costs goes to the maintainer.
- **E16.** After E28, a short try with a fixed limit: join a network and do one fetch. Continue only if that works.
- **E17.** Only if E22 and E27 miss the 20 minutes. It cannot shorten the firmware builds.
- **E15.** When someone needs to debug that way.

## Order

| Task | Starts after |
| --- | --- |
| E01, E04 | Nothing |
| E02, E03 | E01 |
| E05 | E02, E03, E04 |
| E06, E07, E09 | E05 and the gate |
| E08 | E06, E07 and E09 |
| E10, E11, E12 | E07, one after the other. E08 can run beside E10. |
| E13a | E12 |
| E14 | E09. It may run beside E13a. |
| E13b | E13a and E14 |
| E18, E19 | Nothing. Both before the RC image is frozen |
| E20 | E19 |
| E21 | E18, E19 and the new freeze of the RC. The preparation can start with E19 |
| E22, E24, E26 | E20. They need not wait for the release of the RC |
| E23 | E22 |
| E25 | The release of the station RC, and E22 |
| E27 | The release of the station RC, and E22 |
| E28 | The release of the station RC, E21, E22, E23, E24 and E27, and E17 if it runs |
| E16 | E28 |
| E17 | E22 and E27, if they miss the 20 minutes |
| E15 | When someone needs it |

E01 and E04 can run in parallel, and so can E02 and E03. E01, E04, E05 and E06 change `flake.nix` by a few lines each, so conflicts with the kernel work stay small.

## Risks

| Risk | Response |
| --- | --- |
| rp2350sim is five weeks old and has one main author | Pin the commit. Update on purpose, with the smoke check as the test. Patches keep working if the project stops. |
| The emulator accepts something the badge rejects | Keep the badge runs for releases, except the steps that the [phase 4 rules](#rules) allow to skip. When a badge finds a bug the emulator missed, note it in the emulator's limits or add a model. |
| CI is slow or unstable | [Phase 4](#phase-4-a-stable-test-environment) sets the limits, measures false alarms and says what to do with a red run. Tests wait for console text or pixels, never for wall time. |
| More register gaps appear | Treat an unknown register access as a test failure once the present ones are listed. |
| The work delays the badge | Phase 0 changes no firmware and runs few local tests. |

## Decisions

1. **When to start.** Decided on 23 December 2026: phase 0 starts now and stops at the gate. Decided on 24 December 2026, after the gate: stay with rp2350sim and start phase 1 with E06, E07 and E09. Decided later that day, when those three were merged: start phase 2, and E08 with it.
2. **Patches here, no fork for now.** A fork is not approved, and the present design should not need one, see [where the code lives](#design). E10 is a patch in this repository. If E10 or E11 turns out to need a fork or a new repository, the work stops there and the maintainer decides.
3. **Upstream.** Decided on 24 December 2026: no contact with the rp2350sim author yet, and no upstream patches for now.
4. **USB disk.** Decided on 24 December 2026: phase 2 goes ahead. No step that needs root on a developer's computer is approved. If one turns out to be necessary, it waits for the maintainer.
5. **Phase 3.** Decided on 25 December 2026: E13 and E14 only, with the disk steps first. E15 and E16 wait until someone needs them. E17 does not start now, and no fork is needed yet.
6. **Phase 4.** Decided on 25 December 2026: what [stable](#phase-4-a-stable-test-environment) means, the rules and the tasks E18 to E28. E18 to E21 come before the station RC and the rest after it. Changed on 26 December 2026: E22, E23, E24 and E26 [may start before](#after-the-station-rc). The size of the patches is accepted. There is still no fork, and contact with the author is decided after E27. The tasks start when the maintainer says so.

## Not planned

- **A QEMU machine.** It stays the fallback at the gate.
- **A desktop build of the shell without the firmware.** The host tests already contain most of it. It would suit app and layout work, but the emulator with its window (E08) covers that too.
- **Exact timing, or a model of the flash cache.** No result from the emulator should be read as a speed measurement.
- **The real boot ROM.** Flashing through BOOTSEL stays a badge test.
