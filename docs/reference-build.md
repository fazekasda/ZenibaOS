# Tufty 3.1.1 reference build

ZenibaOS keeps a sandboxed rebuild of the stock Pimoroni Tufty 2350 firmware, version 3.1.1, next to its own image. Later tasks compare against it when a display, radio or memory result looks wrong. The rebuild uses the vendor's board files, MicroPython fork, Pico SDK, drivers and build tools at the exact commits the v3.1.1 release used. The LED bring-up image stays the default package.

This page records how the reference is built, how it was checked, and what the comparison with the LED build found. Hardware behavior of the reference image is still unverified. Task P02 owns that test on a backed-up retail badge.

## Commands

```sh
nix build .#tufty2350-reference
nix build .#checks.x86_64-linux.tufty2350-reference
nix flake check
```

The package output contains:

| File | Contents |
| --- | --- |
| `tufty2350-reference.uf2` | Firmware plus ROMFS. Equivalent to the published `tufty-v3.1.1-micropython.uf2`. |
| `tufty2350-reference-with-filesystem.uf2` | Also writes the 12 MiB `TUFTY` FAT volume with the stock apps. Flashing it erases the wearer's files. |
| `tufty2350-reference-code.uf2` | Firmware only, as the rp2 port emits it before ROMFS is appended. |
| `tufty2350-reference.elf`, `.elf.map`, `.dis` | Symbols, link map and disassembly for comparison. |
| `share/tufty2350-reference/` | The ROMFS and FAT images on their own. |
| `share/licenses/` | License texts of the sources that end up in the image. |

The check writes its report to `result/`. It contains picotool output for all four images, `release-compare.txt`, `abi.txt`, `memory.txt`, `peripherals.txt` and `pins.txt`. [`audit.py`](../reference/tufty2350/audit.py) fails the check when one of the facts below changes.

## How the build works

[`sources.nix`](../reference/tufty2350/sources.nix) pins 26 GitHub repositories by commit and content hash, plus the littlefs-python 0.12.0 sdist and the published release UF2. [`default.nix`](../reference/tufty2350/default.nix) follows `ci/micropython.sh` from the tufty2350 repository at v3.1.1. It places every source where the vendor CI clones it and applies the two vendor patches: the crt0 ring-oscillator speed-up in the Pico SDK and the bounded Wi-Fi auth retry in cyw43-driver. Then it builds ffsmake and mpy-cross and configures the rp2 port with the vendor's CMake options. CMake runs with `FETCHCONTENT_FULLY_DISCONNECTED=ON` inside the Nix sandbox, which has no network. A step that tries to download a dependency fails the build.

| Input | Repository | Commit | Role |
| --- | --- | --- | --- |
| Board | pimoroni/tufty2350 | `ee84772` (tag v3.1.1) | Board header, pins, CMake, C and Python modules, ROMFS and FAT contents, CI patches |
| MicroPython | pimoroni/micropython | `41d1e00` (tag bw-1.29.0-gc) | rp2 port |
| Pico SDK | raspberrypi/pico-sdk | `98a542c` (2.3.0) | MicroPython submodule, crt0 patched |
| CYW43 driver | georgerobotics/cyw43-driver | `055d642` | Wi-Fi and Bluetooth chip driver and firmware blobs, auth retry patched |
| lwIP | lwip-tcpip/lwip | `77dcd25` | TCP/IP |
| Mbed TLS | Mbed-TLS/mbedtls | `0bebf8b` | TLS |
| BTstack | bluekitchen/btstack | `77e752a` | Bluetooth host |
| TinyUSB | micropython/tinyusb | `b549ac1` | USB device, CDC and MSC |
| micropython-lib | micropython/micropython-lib | `ee4bb8f` | Frozen networking, aioble, umqtt, datetime |
| Pimoroni Pico | pimoroni/pimoroni-pico | `f5ad524` | I2C, RTC, breakout drivers and their nine submodules |
| PicoVector bindings | pimoroni/picovector-micropython | `1338077` (v3.1.0) | MicroPython module for PicoVector |
| PicoVector | pimoroni/picovector | `5aad22c` | Vector graphics, PNG, JPEG and GIF decoding |
| py_decl | gadgetoid/py_decl | `a245d5f` (v0.0.5) | UF2 verification |
| dir2uf2 | gadgetoid/dir2uf2 | `761d95a` (v0.1.0) | Appends ROMFS and FAT images to the UF2 |
| ffsmake | gadgetoid/ffsmake, micropython/oofatfs | `53d7dc4` (v0.0.3), `83b7516` | Packs the FAT volume |
| picotool | raspberrypi/picotool | `6f6458d` (2.3.0) | ELF to UF2 conversion |
| littlefs-python | PyPI sdist | 0.12.0 | Imported by dir2uf2 |
| Arm compiler | nixpkgs `gcc-arm-embedded-13` | 13.3.rel1 | Same release as the vendor workflow |

The pimoroni-pico submodules are the Bosch BME280, BME68x, BME690 and BMP280 drivers, Melexis MLX90640, Sensirion SCD4x, ST VL53L5CX (the `no-fw/lite/en` branch), Nayuki's QR code generator and ulab. `sources.nix` lists their commits.

The derivation differs from the vendor CI in five places:

1. CMake's `Findpicotool` normally clones picotool at configure time. Here picotool 2.3.0 is built from the pinned source with the same options (`PICOTOOL_NO_LIBUSB`, `PICOTOOL_FLAT_INSTALL`) and passed in as `picotool_DIR`.
2. ccache is not used.
3. The version string is set to `bw-1.29.0-gc,  `, exactly what the published image reports. The release job ran `micropython_version` without a board or tag, so the trailing fields are empty.
4. `SOURCE_DATE_EPOCH` is the v3.1.1 commit time, so `__DATE__` reads `Sep 23 2026` like the release.
5. Host tools such as mpy-cross, ffsmake and the Python scripts run on nixpkgs GCC and Python 3.14 instead of Ubuntu 24.04 packages. They do not change the ROMFS bytes, as the comparison below shows.

Like the vendor CI, the Python environment has no `mpy_cross` module. ROMFS therefore keeps `.py` sources and the build prints a warning about it.

## Evidence from the artifacts

Observed on 5 December 2026 with Nix 2.34.9 on x86_64-linux with the sandbox enabled, nixpkgs `dd3cfca`. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `tufty2350-reference.uf2` | `99a6d428d36d77c5e95227ac99a853464237a2950472f9676147bbc59085111e` |
| `tufty2350-reference-with-filesystem.uf2` | `4114846505d02ba8aacae120db4570cc1c719c85295c6cb26f746b6aae5c6e79` |
| `tufty2350-reference.elf` | `ab979d2bdd92d6cc794246e02c0fe1549c4ce1e95df74350c24d821f5e6b55c8` |
| Published `tufty-v3.1.1-micropython.uf2` | `420237456980c84815e34c1b4643505cd4aaadae7150cc7d5ed412c37bbf4526` |

`nix build .#tufty2350-reference --rebuild` produced the same bytes twice on this machine.

### Comparison with the published image

`picotool info -a` reports the same values for both images except the order of frozen module names. Both are MicroPython for an RP2350 ARM Secure image, board `pimoroni_tufty2350`, SDK 2.3.0, boot2 `boot2_w25q080`, `MinSizeRel`, built `Sep 23 2026`. The binary ends at `0x1014e040`. The ROMFS partition spans `0x10200000-0x10300000` and the MicroPython block device `0x10300000-0x11000000`.

Both UF2 files hold the same 6,985 blocks at the same addresses. All 1,639 ROMFS blocks are identical. In the firmware region, 129 of 5,345 blocks differ, 26,326 bytes in total. Matching the differing addresses against the ELF symbols puts almost all of them in the frozen module tables (`frozen_module_*`, `mp_frozen_names`, qstr pools and the binary info module list). MicroPython's manifest tool lists module directories in filesystem order, which differs between the vendor runner and the Nix sandbox. The remaining 3 bytes are the `__TIME__` string in the RV3028 driver. Code, ROMFS content and image layout match. This is as close to the shipped firmware as a rebuild gets without the vendor's build directory.

### Board identity and pins

| Fact | Reference | LED build |
| --- | --- | --- |
| `pico_board` | `pimoroni_tufty2350` | `zeniba_tufty2350` |
| Package | RP2350B, `PICO_NUM_GPIOS 48` | RP2350B, `PICO_RP2350A 0` |
| Flash | 16 MiB, boot2 W25Q080, `PICO_FLASH_SPI_CLKDIV 2` | 16 MiB, boot2 W25Q080 |
| Rear LED | `BW_LED_0` = GPIO0 | `ZENIBA_REAR_LED_PIN` = GPIO0 |
| System clock | 250 MHz at 1.20 V selected in the board header | SDK default |
| PSRAM | 8 MiB, chip select GPIO8 | not configured |
| Radio | WL_ON 23, data/IRQ 24, CS 25, clock 29, PIO clock divider 3 | not configured |
| I2C0 | SDA 4, SCL 5, RTC at 0x51 | not configured |

The full define list from the vendor header is in `pins.txt`. The [hardware reference](hardware.md#tufty-2350-pin-map) has the per-pin notes. The only pin the LED build drives matches the vendor's CL0.

### Compiler and ABI

| | Reference | LED build |
| --- | --- | --- |
| Compiler | GCC 13.3.rel1 | GCC 15.3.rel2 |
| Pico SDK | 2.3.0 with Pimoroni's crt0 patch | 2.3.1 from nixpkgs, unpatched |
| CPU attributes | v8-M.mainline, FPv5/FP-D16, small enums, 4-byte `wchar_t` | same |
| Float calling convention | soft-float ABI (`softfp`), ELF flags `0x5000200` | hard-float ABI, ELF flags `0x5000400`, `Tag_ABI_VFP_args: VFP registers` |

The calling conventions differ. The stock image passes floating-point arguments in core registers. The LED build sets `PICO_HARD_FLOAT_ABI` to match Rust's `thumbv8m.main-none-eabihf` target, which passes them in VFP registers. The linker refuses to mix the two. P04 has to choose before linking Rust into MicroPython: either build the whole MicroPython image with the hard-float ABI and retest PicoVector and ulab, or build the Rust library for a soft-float ABI target with the FPU enabled. The LED build also lacks the crt0 patch. The [hardware reference](hardware.md#clocks-and-voltage) links it to an early boot hang on some boards.

### Memory

RP2350 SRAM is 520 KiB, `0x20000000-0x20082000`.

| Region | Reference | LED build |
| --- | --- | --- |
| Flash image | 1,368,128 bytes, 65% of the 2 MiB firmware partition | 6,400 bytes |
| Static SRAM (vectors, data, bss) | 486,720 bytes, ends `0x20076d40` | 1,156 bytes |
| C heap | 8 KiB, to `0x20078d40` | to `0x20080000` |
| SRAM fallback GC heap | 25,280 bytes, `0x20078d40-0x2007f000`. Unused when PSRAM is present. | none |
| Core 0 stack | 12 KiB, `0x2007f000-0x20082000` | 2 KiB |

Most of the reference's static SRAM goes to the 320 × 240 RGBA8888 framebuffer (307,200 bytes). The next largest objects are the PicoVector working buffer (80 KiB), its span buffer (8 KiB), the lwIP pbuf pool (14,275 bytes) and heap (8,019 bytes), `mp_state_ctx`, the core 1 rasteriser stack and glyph buffer (4 KiB each), the USB MSC endpoint buffer (4 KiB) and `cyw43_state`. The MicroPython GC heap lives in PSRAM. Only about 25 KiB of SRAM is left besides the stack. V1 needs SRAM for two threads, IPC queues and transfer buffers, so it has to shrink or move the framebuffer. The [hardware reference](hardware.md#consequences-for-firmware) estimates the RGB565 alternative. `memory.txt` lists every SRAM object of 4 KiB or more.

### Peripheral allocation

The table comes from the pinned sources. The audit confirms that each named driver function is linked into the reference ELF. Exact PIO, state machine, DMA and IRQ numbers are chosen at run time, so P02 must record them on hardware.

| User | Resources | Source |
| --- | --- | --- |
| ST7789 display | PIO1 with GPIO base 16, one claimed state machine, one claimed DMA channel, PWM on GPIO26 for the backlight, TE on GPIO21 | `modules/c/st7789/st7789.hpp` |
| CYW43 radio | The first PIO with a free state machine and program space whose GPIO window covers 23 to 29, two claimed DMA channels | `pico_cyw43_driver/cyw43_bus_pio_spi.c` |
| PicoVector | Core 1, started with a 4 KiB stack from `.bss` because `PV_DUAL_CORE` is on | `picovector/picovector.cpp` |
| MicroPython | Core 0, `MICROPY_PY_THREAD 0`, GC heap in PSRAM | `board/mpconfigboard.h` |
| USB | TinyUSB device, CDC REPL and MSC, VID:PID `2e8a:1101` | `board/mpconfigboard.h` |
| Bluetooth | BTstack over the CYW43 HCI transport, central mode | `board/mpconfigboard.cmake` |

The LED build uses one GPIO and the SDK timer. It claims no PIO, DMA or second core.

## Redistribution terms

ZenibaOS commits only the pins, hashes and build recipe. The vendor sources stay in the Nix store, and CI uploads no reference images. Keep it that way. Building the image locally is fine. Publishing it, or a derived image, needs the terms below checked first.

| Component | Terms |
| --- | --- |
| tufty2350, pimoroni-pico, MicroPython, micropython-lib, TinyUSB, ulab, QR code generator, py_decl, dir2uf2 | MIT. Each micropython-lib module carries its own license note. |
| Pico SDK, picotool, lwIP, Bosch and Sensirion drivers | BSD-3-Clause. The SDK's `pico_printf` is MIT. |
| Mbed TLS | Apache-2.0 or GPL-2.0-or-later |
| MLX90640 driver, PicoVector's bundled PNGdec and JPEGDEC | Apache-2.0 |
| VL53L5CX driver | ST proprietary or BSD-3-Clause, per file headers. No license file. |
| oofatfs | FatFs license (BSD-style, one clause) |
| littlefs-python | BSD-3-Clause, build tool only |
| CYW43 driver and Wi-Fi/Bluetooth firmware blobs | Non-commercial license, or `LICENSE.RP`. `LICENSE.RP` allows use and redistribution only together with a Raspberry Pi semiconductor device. Tufty's RP2350 and RM2 qualify. |
| BTstack | BlueKitchen non-commercial license, or the Pico SDK's `pico_btstack/LICENSE.RP`, which covers Raspberry Pi products including RM2 and products built on them |
| PicoVector and its MicroPython bindings | No license file, no license headers, and GitHub detects none. Treat it as all rights reserved. Ask Pimoroni before distributing an image that contains it. |

The package installs the license files it can find under `share/licenses/`. PicoVector has none to install.

## Updating the reference

1. Read the new tag's `ci/micropython.sh` and `board/` files. Collect the commit of every clone and of every submodule that the script initializes.
2. Update `sources.nix`. `nix flake prefetch --json github:<owner>/<repo>/<rev>` prints the hash.
3. Update the patch list, CMake options and Python packages in `default.nix` to match the script.
4. Change the release URL and hash, then run the check. Every assertion in `audit.py` that fails marks a fact this page states. Update both together.
5. Rebuild with `--rebuild` to confirm the output is still deterministic, and record new digests here.
