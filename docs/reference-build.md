# Tufty 3.1.1 reference build

ZenibaOS keeps a sandboxed rebuild of the stock Pimoroni Tufty 2350 firmware, version 3.1.1, next to its own image. Later tasks compare against it when a display, radio or memory result looks wrong. The rebuild uses the vendor's board files, MicroPython fork, Pico SDK, drivers and build tools at the exact commits the v3.1.1 release used. Use `nix build .#tufty2350-led` for the LED comparison image.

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

The check writes its report to `result/`. It contains picotool output for all four images, `release-compare.txt`, `negative-tests.txt`, `abi.txt`, `memory.txt`, `peripherals.txt` and `pins.txt`. [`audit.py`](../reference/tufty2350/audit.py) fails the check when one of the facts below changes.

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

The derivation differs from the vendor CI in six places:

1. CMake's `Findpicotool` normally clones picotool at configure time. Here picotool 2.3.0 is built from the pinned source with the same options (`PICOTOOL_NO_LIBUSB`, `PICOTOOL_FLAT_INSTALL`) and passed in as `picotool_DIR`.
2. The vendor keeps its ccache directory on the CI runner. Here ccache starts empty for the reference and its results become a Nix store output, see [Shared objects](#shared-objects-between-images).
3. The version string is set to `bw-1.29.0-gc,  `, exactly what the published image reports. The release job ran `micropython_version` without a board or tag, so the trailing fields are empty.
4. `SOURCE_DATE_EPOCH` is the v3.1.1 commit time, 2026-09-23 11:04:25 UTC. `__DATE__` reads `Sep 23 2026` like the release. `__TIME__` reads `11:04:25`. The release was built at `11:09:41`.
5. Host tools such as mpy-cross, ffsmake and the Python scripts run on nixpkgs GCC and Python 3.14 instead of Ubuntu 24.04 packages. They do not change the ROMFS bytes, as the comparison below shows.
6. [`micropython-manifest-sorted-walk.patch`](../reference/tufty2350/micropython-manifest-sorted-walk.patch) makes MicroPython's manifest tool visit frozen-module directories in sorted order. Upstream `manifestfile.py` uses `os.walk` in directory order, which depends on the filesystem the build runs on. Without the patch, this derivation gave different firmware bytes when its build tree sat on the host's ext4 `/build` (`99a6d428…`) and when it sat on the sandbox's tmpfs `/dev/shm` (`ebb13298…`). With the patch, both locations give the same UF2 (`f122e00d…`). The vendor's frozen-module order came from its CI runner's filesystem and cannot be recovered from the sources.

`ffsmake` copies the FAT volume with `nftw`, which also follows directory order. The ext4 and tmpfs builds above produced different `fatfs.bin` files, and so different `tufty2350-reference-with-filesystem.uf2` files, with or without the patch. That image is not compared with anything published, so the audit does not check its bytes.

Like the vendor CI, the Python environment has no `mpy_cross` module. ROMFS therefore keeps `.py` sources and the build prints a warning about it.

### Shared objects between images

The ZenibaOS images override this derivation, so each one starts from the same sources and recompiles mostly the same files. To avoid that, every image has a second output, `objects`, with the ccache results its build used. An image sets `objectSeed` to the `objects` of the image it extends, copies them into its own ccache directory and compiles what differs. The directory is an input like any other. It needs no sandbox exception and no ccache on the host, and Nix rebuilds it when its inputs change. [`object-cache/`](../reference/tufty2350/object-cache/default.nix) holds the settings.

Four images have no seed since 28 December 2026: S02, U01, the V1 candidate and the native image `tufty2350-netnative`. They compile everything, because that takes less time than building the images before them first. So nobody has to build an older image to get one of these four. Their audits still read other images. The audit of the native image reads V1.

Every store file has the same modification time, so ccache identifies the compiler by the toolchain's store path. [`collect.py`](../reference/tufty2350/object-cache/collect.py) keeps only the entries the build used and replaces their creation times with `SOURCE_DATE_EPOCH`, so `--rebuild` accepts `objects` too. The derivation fails if an image's `out` refers to a cache.

[`host-tools.nix`](../reference/tufty2350/host-tools.nix) builds mpy-cross, ffsmake and pioasm once for all images. An image whose patches touch the sources of one of these tools builds that tool itself.

ccache reuses an object when the source and every header it was compiled from are unchanged, or else when the preprocessed source is. Each test leaves something out. The first does not notice a new header that would now be found earlier in the include path than the recorded one, or a new header that a `__has_include` test would now find. PicoVector's `config.hpp` uses one for `picovector.config.hpp`. The second sees no comments and only single spaces. If a file differs from the parent image's file in comments or spacing alone, the ELF's debug information can keep the parent's column numbers. Loaded bytes are unaffected. Every image therefore also has an `uncached` variant that compiles all objects and host tools in its own derivation. CI does not run this comparison, so run it before a release and after adding a header with the name of an existing one:

```sh
nix build .#tufty2350-v1-candidate -o cached
nix build .#tufty2350-v1-candidate.uncached -o cold
diff -r cached cold
```

For an image without a seed, the only difference is that `cold` also builds its own host tools and does not use ccache. P04 to P08 and S03 to S06 still copy their licence texts from the image they extend, so for those Nix builds that image as well. The others take the texts from the sources.

The manifests in `objects` record `/build/root/...` paths, and with `-g` ccache also hashes the working directory. Without the sandbox the build directory differs every time, so `objects` changes between builds and a seed gives no hits. The images are still correct, only slower.

The `objects` outputs contain compiled PicoVector code. The [redistribution terms](#redistribution-terms) apply to them as they do to the images: do not upload them to a binary cache or a CI cache.

## Evidence from the artifacts

Observed on 5 December 2026 with Nix 2.34.9 on x86_64-linux with the sandbox enabled, nixpkgs `dd3cfca`. No badge was flashed.

| Artifact | SHA-256 |
| --- | --- |
| `tufty2350-reference.uf2` | `f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc` |
| `tufty2350-reference-code.uf2` | `bd5349df8e9bdc3f27c0b52ef7b777338179207bfd5e1e9438a136573d054d9b` |
| `tufty2350-reference-with-filesystem.uf2` | `b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b` on this machine's ext4. Depends on the build filesystem, see above. |
| `tufty2350-reference.elf` | `39795e9825fe2d9773ac7f83130b27748dd87829a74088535f9e26d20f80ec83` |
| Published `tufty-v3.1.1-micropython.uf2` | `420237456980c84815e34c1b4643505cd4aaadae7150cc7d5ed412c37bbf4526` |

`nix build .#tufty2350-reference --rebuild` produced the same bytes twice on this machine. A throwaway variant of the derivation that builds from `/dev/shm` produced the same `tufty2350-reference.uf2` and `tufty2350-reference-code.uf2`. Its ELF differs, because the build path ends up in the debug information, and its FAT image differs as described above. Builds on other machines have not been compared yet. The audit compares every byte of `tufty2350-reference.uf2`, so a machine that produces a different image fails `nix flake check`.

### Comparison with the published image

`picotool info -a` reports the same values for both images except the order of frozen module names. Both are MicroPython for an RP2350 ARM Secure image, board `pimoroni_tufty2350`, SDK 2.3.0, boot2 `boot2_w25q080`, `MinSizeRel`, built `Sep 23 2026`. The binary ends at `0x1014e040`. The ROMFS partition spans `0x10200000-0x10300000` and the MicroPython block device `0x10300000-0x11000000`.

Both UF2 files hold the same 6,985 blocks in the same order. Block 0 is the RP2350-E10 block in the absolute family (`0xe48bff57`) at `0x10ffff00`, and it is identical in both files: header, 256-byte payload, padding and final magic. The other 6,984 blocks use the RP2350 ARM Secure family (`0xe48bff59`). Their 32-byte headers, padding and final magic are identical too. All 1,639 ROMFS blocks are identical. In the firmware region, 127 of 5,345 blocks differ in their payload, 25,134 bytes in total.

The audit pins that difference exactly. It records the SHA-256 of the list of differing bytes, each as address, reference value and published value. A byte that changes elsewhere, takes a third value, or matches the published value where the reviewed rebuild does not, fails the check. Matching the addresses against the ELF sections and symbols gives:

| Bytes | Where | Why |
| --- | --- | --- |
| 23,248 | Frozen bytecode objects in `.rodata`: `fun_data_*`, `const_qstr_table_data_*`, `const_obj_*`, `children_*`, `proto_fun_*`, `frozen_module_*` | The frozen modules are emitted in a different order, so each object sits at a different address and the pointers and qstr indices inside it change. |
| 1,492 | `.rodata` bytes without a symbol, holding string data | Frozen module names and qstr text at new offsets |
| 221 + 34 | `mp_frozen_names`, `mp_frozen_mpy_content` | The frozen module list itself |
| 64 | Alignment bytes between frozen objects | Different neighbours |
| 34 | Binary info entries (`__bi_*`) | Pointers to strings that moved |
| 24 | `mp_qstr_frozen_const_pool`, `mp_qstr_const_pool`, `mp_qstr_const_pool_static` | Pointers to qstr strings that moved |
| 8 | `__compound_literal.6` and `.7` | Integer constants of the frozen modules, emitted in a different order. The rebuild has `0xffffffff` and `0xedb88320` at these addresses, the release `0x0a7e08bb` and `0x00010b2c`. |
| 6 | Literal pools of `lfs2_dir_find`, `lfs2_dir_read` and `pimoroni::ST7789::init` | Each holds one 32-bit pointer into the unnamed `.rodata` string data, which moved: `".."` at `0x100d10e7` instead of `0x100d0dfb` in both littlefs functions, and `"5"` at `0x100d1094` instead of `0x100d0da8` in the display driver. The strings themselves are identical, and only the two low bytes of each pointer change. |
| 3 | `pimoroni::RV3028::set_to_compiler_time`, at `0x1009b57d-0x1009b57f` | GCC folds the BCD seconds and minutes from `__TIME__` into the immediate of a `movw`. The rebuild loads `0x0425` (04 minutes, 25 seconds), the release `0x0941` (09 minutes, 41 seconds). The hour, BCD `0x11`, is a separate `movs` and matches. |

No other instruction differs. Image layout, ROMFS content and every other code byte match the published image.

`negative-tests.txt` records the audit's own regression test. The check corrupts copies of the reference UF2 and confirms that the comparison rejects each one: a firmware payload byte at `0x10010000`, the special block's payload, header flags, padding and trailing bytes, a firmware block's header and padding, a ROMFS byte, an RV3028 immediate byte changed to a third value or reverted to the published value, and an `mp_frozen_names` byte. The audit before this change accepted the `0x10010000` corruption, which made 26,327 bytes differ instead of 26,326, and it accepted changes to the special block's padding and trailing bytes.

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

The calling conventions differ. The stock image passes floating-point arguments in core registers. The LED build sets `PICO_HARD_FLOAT_ABI` to match Rust's `thumbv8m.main-none-eabihf` target, which passes them in VFP registers. The linker refuses to mix the two. P04 builds the Rust library for the soft-float `thumbv8m.main-none-eabi` target and keeps the vendor ABI for MicroPython. See [threaded VM](threaded-vm.md#float-abi). The LED build also lacks the crt0 patch. The [hardware reference](hardware.md#clocks-and-voltage) links it to an early boot hang on some boards.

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

The table comes from the pinned sources. The audit confirms that each named driver function is linked into the reference ELF. Exact PIO, state machine and DMA channel numbers are chosen at run time, so P02 must record them on hardware.

| User | Resources | Source |
| --- | --- | --- |
| ST7789 display | PIO1 with GPIO base 16, one claimed state machine, one claimed DMA channel, PWM on GPIO26 for the backlight, TE on GPIO21 | `modules/c/st7789/st7789.hpp` |
| CYW43 radio | The first PIO with a free state machine and program space whose GPIO window covers 23 to 29, two claimed DMA channels | `pico_cyw43_driver/cyw43_bus_pio_spi.c` |
| PicoVector | Core 1, started with a 4 KiB stack from `.bss` because `PV_DUAL_CORE` is on | `picovector/picovector.cpp` |
| MicroPython | Core 0, `MICROPY_PY_THREAD 0`, GC heap in PSRAM | `board/mpconfigboard.h` |
| USB | TinyUSB device, CDC REPL and MSC, VID:PID `2e8a:1101` | `board/mpconfigboard.h` |
| Bluetooth | BTstack over the CYW43 HCI transport, central mode | `board/mpconfigboard.cmake` |

The radio's host-wake interrupt is fixed at compile time, not allocated at run time. GPIO24 carries both gSPI data and the CYW43 host-wake signal (`CYW43_DEFAULT_PIN_WL_HOST_WAKE 24u` in the board header). MicroPython's `ports/rp2/mpnetworkport.c` registers it in `cyw43_irq_init`:

| Interrupt | Configuration | Source |
| --- | --- | --- |
| `IO_IRQ_BANK0` | Raw shared handler for GPIO24 at `PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY`, level-high event on core 0. The handler masks the event and schedules `cyw43_poll` through PendSV. `cyw43_post_poll_hook` unmasks it. GPIO24 cannot use an edge interrupt because it doubles as the SPI data line. | `ports/rp2/mpnetworkport.c` |
| `IO_IRQ_BANK0` | `machine.Pin` interrupts share the same IRQ through `gpio_irq` at default order priority | `ports/rp2/machine_pin.c` |
| Dormant wake | `machine.lightsleep()` without a timeout enables a level-high dormant wake on GPIO24 before stopping the oscillator | `ports/rp2/modmachine.c` |

ZenibaOS code that installs an exclusive `IO_IRQ_BANK0` handler or reconfigures GPIO24 would keep CYW43 events from reaching `cyw43_poll`. The audit checks the host-wake pin in the vendor header and that `cyw43_irq_init`, `cyw43_post_poll_hook` and the SDK's raw GPIO handler registration are linked.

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
5. Rebuild with `--rebuild` to confirm the output is still deterministic, and record new digests here. A new difference from the published image fails the payload check. Explain every changed byte here before updating `EXPECTED_DIFF_BYTES` and `EXPECTED_DIFF_SHA256` in `audit.py`.
