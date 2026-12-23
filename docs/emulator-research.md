# Running ZenibaOS on Linux in an emulator

Research of 23 December 2026. The question was whether the unmodified Tufty 2350 firmware can run on Linux, probably in QEMU, with storage, memory, the screen, buttons and USB in a first version.

It can, and it already does in part. The best base is not QEMU but [rp2350sim](https://github.com/akhenakh/rp2350sim), an Apache-2.0 RP2350 emulator written in Go. With about 60 added lines it boots our unmodified image to the launcher, draws the screen, takes button presses, starts an app, runs a worker on core 1 and keeps its flash contents between runs.

Nothing here has been compared with a physical badge. Passing in an emulator is a regression check and does not replace the evidence in [V1 hardware validation](v1-hardware-validation.md).

## Recommendation

1. Start from a pinned rp2350sim and build it through Nix. The [implementation plan](emulator-implementation-plan.md) begins with patches in this repository and moves to a fork later.
2. Add a proper Tufty board: the 8-bit display, the buttons and an image builder.
3. Give USB serial a pseudo-terminal, then add a USB/IP server so that Linux sees a real device and can mount the public volume.
4. Keep a QEMU machine as the fallback. Reconsider it if CPU-heavy work is too slow or if rp2350sim stops being maintainable.

## What works today

The test image was an earlier build of the native network image (`tufty2350-netnative`), whose UF2 is 6,876 blocks. All of them were byte-identical in the emulator's flash after the runs. The emulator was rp2350sim `1caf801` with the changes in the next section.

| Need | State | Evidence |
| --- | --- | --- |
| Memory | Works | 520 KB SRAM and 8 MB PSRAM. The MicroPython heap and the core 1 stack are in PSRAM as on the badge. |
| Storage | Works | A 16 MiB file. First boot wrote to flash 70 times and created the private volume. The second boot mounted the same contents and wrote nothing. |
| Screen | Works with a small addition | The launcher and app list are readable in a screenshot. The picture comes out with x and y swapped. |
| Buttons | Work from scripts | Presses opened the clock app, started the Minutely worker and returned Home. Live keyboard input was not tried. |
| USB serial | Works through a small bridge script | `mpremote exec` ran on the V1 candidate, and a 20,000-byte file was copied to the emulated badge and back unchanged. |
| USB disk | Missing | The firmware enters disk mode, but the emulator only probes the drive. Linux cannot mount it. This is the largest gap. |

### Changes to rp2350sim

| Change | Why our firmware needs it | Lines |
| --- | --- | --- |
| `IO_QSPI` SS status reads high | `main()` waits for the flash chip select to go high and has no timeout | 14 |
| `EP_ABORT_DONE` follows `EP_ABORT` | TinyUSB waits for it, without a timeout, when the empty drive stalls a request | 2 |
| `FDEBUG.TXSTALL` is set again while a state machine is stalled | The display driver clears the bit and waits for it | 14 |
| The `LAST` bit is kept when a USB packet arrives | Without it, a full 64-byte packet stops USB input | 1 |
| The POWMAN disk mode flag survives a watchdog reset | Without it, a request for disk mode restarts into the launcher | 2 |
| 8-bit parallel input for the ST7789 model | rp2350sim's own ST7789 model is SPI only | about 25 |
| Backlight and rear light PWM no longer ticks every cycle | Speed, see below | 3 |

These are experiments that let the firmware proceed. Each one needs a proper version with a test.

### Speed

The first runs reached a tenth of real time. The cause was our backlight. Its PWM counter runs without a divider, and rp2350sim stops at every counter step instead of skipping over time in which both cores sleep. Leaving out the PWM slices for the backlight and rear lights gave a run with an identical screenshot, console output and flash file.

| Workload | Virtual time | Wall time | Speed |
| --- | --- | --- | --- |
| Launcher, original PWM | 10.3 s | 110 s | 0.09 |
| Launcher, PWM left out | 10.3 s | 15 s | 0.68 |
| Stock MicroPython, idle prompt | 8.0 s | 1.7 s | 4.7 |
| Stock MicroPython, `while 1: pass` | 8.0 s | 52 s | 0.15 |

Measured on an i7-12700H desktop with a load average between 1 and 2. A waiting launcher is therefore usable by hand. Code that keeps a core busy runs at about a seventh of real time. rp2350sim also fixes the system clock at 150 MHz, while the badge runs at 250 MHz, so busy code does less work per virtual second than on the badge. No timing result from the emulator says anything about the badge.

### Risks of this base

- The project is five weeks old. One person wrote 731 of its 774 commits. Pin a commit and expect to carry patches. It has 1,072 test functions, and the internal tests pass with the three register fixes and the display input. The packages `rp2350` and `devices` also pass with the two later USB and POWMAN fixes.
- It replaces the boot ROM with its own code, so BOOTSEL, the boot ROM's image checks and its reboot paths are not tested.
- `VMAXNM` and `VMINNM` halt the emulator. Our image contains four of them, which these runs did not reach. The vendor image stops on one.
- Wi-Fi, the debugger port and mounting the drive were not tried. Later runs the same day covered the V1 candidate image, recovery and the start of disk mode.

[rp2350js](https://github.com/c1570/rp2350js) (MIT, TypeScript) is the second choice. It runs the real boot ROM and printed our boot messages after one fix, then failed in its USB model.

## Why not QEMU first

QEMU can do it, but almost everything specific to the RP2350 has to be written.

| Area | State in QEMU |
| --- | --- |
| RP2350 machine | None upstream (checked at 11.2.0 and on master). An RP2040 series is under review. |
| Cortex-M33 | Good. Two cores run in parallel on the existing `mps2-an521` machine. |
| Coprocessors | Every GPIO and double-precision coprocessor instruction faults. Our image uses them before `main`. A 70-line trial patch routed them to a C function, but double-precision arithmetic is still to be written. |
| Flash | Needs its own model. The serial flash controllers are too slow to execute from, and `pflash_cfi01` kept running old code after a rewrite. `nrf51_nvm` handled that correctly and is the template. |
| Screen | No ST7789 model. PIO and DMA are needed as well. |
| USB | No ready path from an emulated USB device to the Linux host. |

Three forks add an RP2350: [TaehyunKimLL](https://github.com/TaehyunKimLL/qemu-rpi-pico), [dgoodlad](https://github.com/dgoodlad/qemu-rp235x) and [Copper-And-Code](https://github.com/Copper-And-Code/qemu-rp2040-pico). The first two ran our 13 KB LED program. All three stopped before ZenibaOS started, and none has a USB device. A machine largely written with an LLM is also outside QEMU's current contribution rules, so ours would stay a patch set.

QEMU's strength is CPU speed. Small loops ran at roughly 220 to 2,000 million instructions per second, which is far above what rp2350sim reaches on busy code. That was not measured with our firmware.

If we do build a QEMU machine, start the image at its own vector table and supply the ten boot ROM functions it calls. The studies disagreed on flash writes: replacing the two boot ROM write functions is less work, while a register-level flash controller can also show faults such as code running from flash during an erase. Replace the functions first. The controller's registers have to exist either way, because startup code uses them directly.

## USB to the Linux host

Our firmware's own USB code was run on Linux under the Unicorn CPU emulator with a small model of the USB controller. A Python stand-in answered as the REPL.

| Path | Result | Needs |
| --- | --- | --- |
| Serial as a pseudo-terminal | `mpremote` and `tools/hwbench` connected by path | Nothing |
| USB/IP into a Linux virtual machine | The guest saw `ttyACM0` and the drive, mounted the public volume in disk mode, read files, ejected it and got the serial port back | `vhci_hcd`, root in the guest, and a new attach after each badge reset |

Writing from the PC to the drive was not tested. The module `vhci_hcd` is in the kernel packages of GitHub's Ubuntu runners, but no test ran on a runner. `dummy_hcd` is not in them, which rules out Raw Gadget there. Until the drive works, files can be put into the image with mtools while the emulator is stopped.

The emulator does not need BOOTSEL mode. It can load a UF2 directly.

## What the firmware expects

Any emulator has to satisfy these, whichever base we choose:

- **Public volume.** The firmware does not format a blank public FAT. It reports it as corrupt and opens recovery. The image builder must create it with 4,096-byte sectors at `0x300000`, for example with `mkfs.fat -F 12 -S 4096 -s 1 -f 1 -r 512 -n TUFTY`. A blank private volume is formatted on first boot.
- **RTC bus.** The vendor startup code writes to the RTC with no timeout. I2C0 must finish each transfer even if no RTC answers.
- **Button levels.** Button inputs must read high when idle. If they read low, C counts as held and the shell opens recovery.
- **DMA access bit.** The DMA bit of `ACCESSCTRL.DMA` must read as zero after the firmware clears it. If it reads as one, every flash write returns busy.
- **Resets.** Disk mode is a watchdog reset with a flag in POWMAN, so the flag has to survive that reset.
- **Radio.** A missing radio does not affect boot unless a Wi-Fi profile is saved.
- **RCP.** Our image contains no RCP instruction. Only the real boot ROM needs that coprocessor.

## What an emulator cannot show

- Real flash, PSRAM, display and radio timing, current draw and battery behavior.
- Cache mistakes, such as a missing clean or invalidate, because neither design models the XIP cache.
- Races that depend on exact timing between the cores, DMA and PIO.
- Real tearing, color and backlight.

A native desktop simulator is a separate, cheaper tool. The host tests already run the real shell on MicroPython's unix port, and `ui-preview` renders its drawing. A window, keyboard input and a real clock would make it interactive. It would suit app and layout work, but it runs none of the badge's C drivers.

## Build order

The [implementation plan](emulator-implementation-plan.md) replaces the build order that stood here. It has the tasks, their tests and the point at which to stop or continue.

## Decisions for the maintainer

- Decided on 23 December 2026: phase 0 of the [implementation plan](emulator-implementation-plan.md) starts, and stops at its first decision point.
- Whether to offer the fixes to the rp2350sim author. Nothing has been reported there.
- Which hardware checks may use emulator results as a first pass. Disk mode, file copy and recovery are good candidates. Latency, current and radio tests are not.
