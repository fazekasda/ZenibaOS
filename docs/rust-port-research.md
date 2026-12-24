# Research for an all-Rust ZenibaOS

Research date: 24 December 2026. The code figures are for commit `f4403f73`. This page holds the evidence, also for ways that were dropped. The [port plan](rust-port-plan.md) holds the decisions and tasks.

Evidence labels:

- **Measured.** Taken from our built images or counted in our source.
- **Source.** Read in the project's own repository or on crates.io on the research date.
- **Claim.** A project says so and we did not check it.
- **Inferred.** Our conclusion.

Nothing here was run on a badge.

## Short answers

| Question | Answer |
| --- | --- |
| Is there a complete MicroPython written in Rust? | No. We found none. |
| Is there a partial one? | Yes. [rust-micropython](https://github.com/mattytrentini/rust-micropython) appeared on 18 December 2026. It runs a subset of MicroPython's bytecode without `std` and without `unsafe` in its own code. It has no source compiler. |
| Can RustPython or Pydantic's Monty run on the badge? | Not as they are. Both need `std`. |
| Can Rust crates replace the C drivers and network stack? | Mostly. TLS and long-run radio stability are the open points. |
| How much Python do our own apps need? | Little. No shipped app uses async, generators with `yield`, f-strings or floats. |
| Can the original badge OS be imitated? | At a high price, and its newest renderer has no licence. The maintainer dropped this goal. See [below](#the-original-badge-apps). |
| Can an app get the radio for itself? | Yes for Wi-Fi, Ethernet frames, IP and Bluetooth LE. Raw 802.11 frames need changes to the driver, and probably to the radio firmware, whose licence forbids reverse engineering. |

## What the firmware consists of today

### Source to replace

| Part | Lines | Notes |
| --- | ---: | --- |
| C in `firmware/runtime` | 29,951 | VM adapter, loader, IPC, network bindings. Measured |
| C in `firmware/net` | 12,494 | Adapters to lwIP, Mbed TLS and the radio driver. Measured |
| C in `firmware/storage` and `firmware/usbdisk` | 2,645 | Flash service, disk mode. Measured |
| C and PIO in `experiment/board-services` | 2,966 | Display, input, RTC, power. Measured |
| Other production C in `experiment` | about 4,800 | CTF network, panic, stack guard, stuck apps. Measured |
| Frozen Python of the V1 candidate | 12,633 | Launcher, settings, volumes, packages, V1 network. Measured |
| CTF store and mailbox, Python | 1,268 | CTF image only. Measured |
| MicroPython parts we would need, C | about 45,400 | 9,353 compiler, 8,687 VM and GC, 22,687 objects, 4,650 modules, counted on upstream `1befe939`. Native code emitters and assemblers are left out. Measured |

About 23,000 lines of production Rust exist already, 21,500 of them in `firmware/src/net`. They are `no_std`, have no dependencies and mostly hold pure rules: HTTP, WebSocket, SNTP, profiles, scans, radio mode. They carry over.

### What is linked into the images

Bytes of flash, from the link maps. The vendor's C and C++ dominates.

| Component | V1 candidate | CTF image | In a Rust image |
| --- | ---: | ---: | --- |
| Frozen Python | 356,214 | 173,821 | Rust shell |
| CYW43 firmware blobs | 240,121 | 240,121 | Stays. It runs on the radio chip |
| MicroPython core | 173,742 | 176,623 | Rust VM |
| PicoVector | 150,268 | 150,225 | Dropped. Our own small drawing library |
| Mbed TLS | 123,363 | 123,244 | Rust TLS |
| ulab | 107,682 | 107,664 | Dropped. A small array module of our own |
| Pimoroni sensor drivers and board modules | 89,275 | 89,224 | Clock chip and I2C in Rust, the rest dropped |
| MicroPython extmod and drivers | 88,822 | 89,475 | A small part, in Rust |
| lwIP | 82,008 | 80,164 | smoltcp or xarxa |
| BTstack | 46,209 | 46,166 | trouble-host, Bluetooth LE only |
| ZenibaOS C | 42,340 | 120,869 | Rust |
| PNG and JPEG decoders | 39,958 | 39,950 | PNG only, in Rust |
| Pico SDK, rp2 port, radio driver, TinyUSB, FatFs, littlefs, C libraries | 135,641 | 136,219 | Rust crates and our code |
| Existing Rust | 9,520 | 96,033 | Stays |
| Linker fill | 3,189 | 3,070 | |
| **Total** | **1,688,352** | **1,672,868** | |

Static SRAM is 242,864 bytes in the candidate and 384,168 in the CTF image, counted over all RAM sections of the link map. The [size budget](size-budget.md) counts 232,352 for the same candidate with its own method. PicoVector alone holds 94,845 of that.

**About 430 KB of the candidate is vendor code that no ZenibaOS app or screen uses:** PicoVector, ulab, sensor drivers, image decoders and BTstack. The five rows add up to 433,392 bytes, and a few KB of that are the clock chip and I2C drivers, which are in use. Apps draw through `_zeniba_board`, which offers rectangles, one 5x7 font and `present`. We found no import of `badgeware`, `picovector` or `ulab` in our Python. Our own [`boot.py`](../experiment/lifecycle/boot.py) has already replaced the vendor's. It imports only `cppmem`, which sets the memory mode for the vendor's C++. (Measured for sizes and imports.)

PicoVector also has [no licence](reference-build.md), which is why CI may not store an image. An image without its code removes that obstacle.

### What Python our own apps use

Counted with Python's `ast` module over 22 app files, 27 frozen files and the two CTF files.

| Feature | Apps | Frozen system Python |
| --- | ---: | ---: |
| async, `yield`, f-strings, walrus, `match`, `@micropython.native`, inline assembly | 0 | 0 |
| Float literals or `/` | 0 | 0 |
| Classes | 26 | 64 |
| Class inheritance | 0 | 6 |
| List comprehensions | 99 | 52 |
| Generator expressions | 23 | 19 |
| `try`/`except` | 51 | 180 |
| `with` | 0 | 45 |
| `%` formatting | 98 | 368 |
| Integer literals of 2^30 or more | 15 | 6 |
| `exec` | 0 | 1 |

Apps import `_zeniba`, `_zeniba_board`, `zeniba_ipc`, `time`, `json`, `os.urandom` and modules the system inserts. The CTF also imports `znet`. Citizen's `circuit.py` multiplies past 32 bits before masking, so the VM needs integers larger than one word. Apps on the drive are `.py` source, so the badge needs a compiler.

Two calls that apps use are missing from the [author guide](author-guide.md): `_zeniba.queued()` and `_zeniba_board.ready()`. So are the events `0x4230` and `0x4231`. They matter when today's apps move to the new image.

## Python in Rust

| Project | State on 24 December 2026 | Fit for the badge |
| --- | --- | --- |
| [rust-micropython](https://github.com/mattytrentini/rust-micropython) | MIT, one commit, about 5,300 lines including tests. Runs `.mpy` version 6 made by the stock `mpy-cross`. Has classes, closures, exceptions, generators, imports, a precise mark-sweep GC. `unsafe_code = "forbid"`. (Source) | The best starting point. Missing: compiler, large integers, floats, most built-ins, forced stop. |
| [RustPython](https://github.com/RustPython/RustPython) | MIT, 0.6.0 of 2 October 2026. The VM needs `std`. (Source) | No. Useful to read. |
| [Monty](https://github.com/pydantic/monty) | MIT, 1.7.0 of 24 November 2026. Uses `std` and Ruff's parser. Has memory and time limits. (Source) | No. Its resource limit design is worth reading. |
| [interpreter](https://github.com/dylan-sutton-chavez/interpreter), earlier "Edge Python" | Apache-2.0, 1.0.0. Now a toolkit for building language runtimes, not a Python. (Source) | No. |
| Ruff's parser | Internal crate, needs `std`. (Source) | On a host only. |
| [Trezor's firmware](https://github.com/trezor/trezor-firmware) | A `no_std` Rust layer inside C MicroPython, in production. (Source) | Shows Rust modules with Python bindings in a product. |
| [micropython-rs](https://github.com/fibonacci61/micropython-rs) | MPL-2.0, wraps the C runtime with bindgen. (Source) | Not used. |

### What rust-micropython shows

Its own comparison on an emulated Cortex-M4 gives 47,052 bytes of flash for the Rust VM and 43,416 for C MicroPython with matched features, without a compiler. RAM was higher for one of its three workloads and lower for the other two. No speed was measured. (Claim, with a reproducible script.)

Three design points match our needs:

- A value is one 32-bit word. Heap references are word offsets into an arena, not pointers. The GC can therefore find roots exactly, and dropping the arena frees an app.
- Python calls push VM frames and do not recurse in Rust. A frame stack held as data can be paused between any two instructions.
- It reads MicroPython's own bytecode, so the stock `mpy-cross` can feed it before we have a compiler.

### What to match in MicroPython

- Bytecode: `.mpy` version 6.3, 77 dispatch labels in `py/vm.c`. (Source)
- Tests: 1,693 Python files. The groups that matter first are `basics` (583), `float` (71), `import` (70), `unicode` (25), `io` (16) and `stress` (13). `extmod` (211) and `micropython` (114) apply in part. (Source)
- `tests/run-tests.py` takes the interpreter from the variable `MICROPY_MICROPYTHON`, so a Rust host program can run the suite. (Source)
- Licence: MIT.

### Speed

Stable Rust still has no explicit tail calls: [the `become` issue](https://github.com/rust-lang/rust/issues/112788) is open. A `match` loop is what we can use. We found no measurement of a Rust bytecode interpreter against C MicroPython on a Cortex-M. This is the largest unknown of the whole port, and stays open until the experiment runs on a badge.

## Rust crates for the rest of the system

Versions from crates.io on the research date.

| Area | Candidate | Checked | Gap |
| --- | --- | --- | --- |
| Chip support | [embassy-rp](https://github.com/embassy-rs/embassy) 0.10.0 | RP2350B, PSRAM on the second chip select, core 1 start and pause, PIO, DMA, USB, TRNG. Flash routines save the PSRAM window on the main branch since 1 September ([#6006](https://github.com/embassy-rs/embassy/pull/6006)), not in 0.10.0 of 20 March. (Source) | Deep sleep. The rules of our [flash service](storage.md) for busy DMA and staged writes |
| Radio | [cyw43](https://github.com/embassy-rs/embassy/tree/main/cyw43) 0.7.0 | Station, scan, access point with WPA2 and WPA3, power saving. (Source) | See below |
| IP | [embassy-net](https://crates.io/crates/embassy-net) 0.9.1 on smoltcp 0.13 | The main branch has replaced smoltcp with [xarxa](https://github.com/embassy-rs/xarxa) 0.15, published on 3 December. (Source) | Limits per app, our admission rules. See [below](#which-ip-stack) |
| DHCP server | [edge-dhcp](https://crates.io/crates/edge-dhcp) 0.8.1 | (Source for versions) | Lease rules of our access point |
| mDNS | [edge-mdns](https://crates.io/crates/edge-mdns) 0.9.0 | Described as a responder. (Source) | Browsing and resolving. We may write it |
| SNTP, HTTP, WebSocket | Our own `firmware/src/net` | In use | Connect to new sockets |
| TLS | rustls 0.23.49 or embedded-tls 0.19.0 | See below | See below |
| USB disk | embassy-usb 0.7.0 with its mass storage class | Class and an RP2350 example exist. (Source) | Sense data, range checks, eject and reboot |
| FAT | [rust-fatfs](https://github.com/rafalh/rust-fatfs) from Git | Works without `std` on the main branch. The last release is from 2023. (Source) | Behaviour after power loss, speed |
| littlefs | [littlefs-rust](https://github.com/light-player/littlefs-rust) 0.1 | A pure Rust port with the upstream disk format and power-loss tests. Its core is `unsafe` Rust that follows the C. Its README says hardware validation is still to come. (Source) | Proof on our private volume |
| Bluetooth | [trouble-host](https://crates.io/crates/trouble-host) 0.8.0 | Peripheral, central, scan, GATT, pairing, L2CAP channels. (Source) | No Bluetooth Classic. Running beside Wi-Fi is untested by us |
| Toolchain | Stable Rust is 1.101.0. The repository pins 1.94.0 | (Source) | |

We found no published firmware that combines RP2350, this radio and a display in Rust.

### Radio

[Embassy issue 7081](https://github.com/embassy-rs/embassy/issues/7081) made our [language study](language.md) cautious. It reported that Wi-Fi and Bluetooth stop together after minutes to days. The cause found there is a Bluetooth read that crosses a 4 KiB page. [The fix](https://github.com/embassy-rs/embassy/pull/7689) was merged on 8 December 2026. Before that, one reporter ran it for 168 hours without a failure, against 6 failures in the 168 hours before the change.

The issue was still open on the research date, and the fix is newer than release 0.7.0 of 20 March. The port has to pin a Git revision or wait for a release.

Our firmware uses station or access point, never both, so it does not matter that the crate shows no combined mode. The driver's `run` never returns and it has no way to start the chip a second time. (Source) A restart of the radio without a restart of the badge needs a change to it. The CTF image also reads radio settings back before it transmits, through its own changes to the C driver. That needs the same additions to the Rust driver.

### Which IP stack

The radio fix changes 16 lines in two files, so it can also be applied to cyw43 0.7.0. This leaves two ways: the released crates on smoltcp with our patch, or a pinned main branch on xarxa. xarxa has a TCP listener, more than one interface, and raw Ethernet and IP sockets without a copy. It is also only weeks old as a release. Its authors claim better speed and size. The plan takes the main branch, because it already has the fix and the raw Ethernet sockets. (Source for the features, inferred for the choice.)

### TLS

Today's client accepts TLS 1.2 only, because the pinned Mbed TLS configuration has no 1.3. Our bench chain has P-256 and P-384 certificates.

| Option | For | Against |
| --- | --- | --- |
| rustls 0.23 with its unbuffered interface | `no_std`, TLS 1.2 and 1.3, certificate checks by rustls-webpki. (Source) | Needs an allocator and a crypto provider. The [RustCrypto provider](https://github.com/RustCrypto/rustls-rustcrypto) is a pre-release and says "do not use this in production". Its README asks for `std`, but its source is `no_std` with `std` as a default feature. We use it with fewer suites or write a small one on the same crates. |
| embedded-tls 0.19.0 | Small, async, no allocator except for RSA. (Source) | TLS 1.3 only, so servers with 1.2 stop working. No `HelloRetryRequest`. Its main branch depends on an unreleased Embassy crate. |
| mbedtls-rs | Known behaviour | Wraps C |

We found no figures for handshake time or memory of either on a Cortex-M33.

## The original badge apps

An earlier version of the plan wanted to run the apps of the vendor's firmware [3.1.1](https://github.com/pimoroni/tufty2350/tree/v3.1.1) unchanged. The maintainer dropped this on 24 December 2026. The survey of its 17 apps and 20 [community apps](https://github.com/pimoroni/badgeware-contrib) shows what it would have cost:

- 58 names without an import and about 300 drawing functions. (Measured by the survey)
- A larger language than our own apps use: 36 of the 37 apps use floats, 21 f-strings, 10 decorators. None uses `asyncio`. (Measured)
- Each app loops forever and resets the chip to leave. Some share files at `/`, one has a file of 925,650 bytes, and some switch the certificate check for HTTPS off. (Source)
- We found no licence for the vendor's renderer, PicoVector, in the version its firmware uses. An older state with fewer functions is in an MIT repository. The 37 pixel fonts name no origin. (Source)

What we keep from it: an app that is a program with its own loop is easy to write, and a VM that can pause anywhere can run it.

## Processes, faults and communication

What other small systems do, and what we take from it.

| System | Idea | Use here |
| --- | --- | --- |
| [Hubris](https://hubris.oxide.computer/reference/) | A task has a generation number. A message to a dead generation fails. Messages are small, big data is lent. A supervisor task decides about restarts. (Source) | Same rule for processes, handles and leases. Our supervisor already uses generations |
| [Tock](https://docs.tockos.org/kernel/process/enum.FaultAction.html) | A policy per process: panic, restart or stop, also with a limit. (Source) | Restart limit for boot apps |
| Pebble | One window stack. Only the top window gets input. (Source) | The OS overlay takes the buttons while it asks something |
| Android | An app that does not react for 5 seconds gets a dialog. (Source) | "Not responding" screen |

Memory protection: the RP2350 has 8 MPU regions per core. (Source, SDK header.) With an interpreter in safe Rust, Python code cannot form an address. The MPU then guards against our own mistakes: stack overflow, writes to code, execution of data.

A Rust panic cannot be contained. The firmware is built with `panic = "abort"`, and a stopped core may hold locks or a DMA transfer. So a panic restarts the badge, and the goal has to be that no app input can cause one. (Inferred)

Screen memory: one full frame with 2 bytes per pixel is 153,600 bytes, and a strip of 40 rows is 25,600. Two full frames would take 60% of the SRAM. (Calculated)

## Network levels

What the Rust radio driver and stack can give to an app. Read in Embassy at `8d6bfc1a`.

| Level | Possible today | Missing |
| --- | --- | --- |
| Radio chip | Power, country at start, signal strength, power saving. (Source) | Transmit power, channel of a station and MAC address are not public in the driver. The commands exist |
| 802.11 frames | Constants for the monitor mode exist, nothing uses them. (Source) A user in issue 7081 reports an open access point "with monitor mode on" with local driver patches. (Claim) [Nexmon](https://github.com/seemoo-lab/nexmon) lists monitor mode with radiotap for this chip with changed radio firmware, and does not list injection. (Source) The [licence of the radio firmware](https://github.com/embassy-rs/embassy/tree/main/cyw43-firmware) forbids reverse engineering. (Source) | A trial with the unchanged firmware |
| Wi-Fi | Scan, join, access point. (Source) | |
| Ethernet frames | Raw sockets of xarxa, for the joined network. (Source) | smoltcp 0.13 has raw sockets for IP only. (Source) It needs a tap below the stack |
| IP packets | Raw IP sockets, ping replies. (Source) | |
| TCP, UDP | (Source) | Limits per app |
| TLS, HTTP, WebSocket | Our own HTTP and WebSocket rules | [TLS](#tls) |
| Bluetooth LE | trouble-host over the driver's HCI transport. (Source) | Bluetooth Classic has no Rust host that we found |

Wi-Fi and Bluetooth share one chip and one antenna. A restart of the chip ends both, whoever uses them. The driver has no code for sharing air time and leaves it to the radio firmware. (Source for the driver, inferred for the effect.) The country setting and power tables belong to the module's radio approval, so no app may change them. (Inferred)

## Developing on the badge

- **MicroPython's raw REPL** is what `mpremote`, Thonny and our bench tools speak. `mpremote` needs the raw mode with its window protocol, `open`, `os.ilistdir`, `os.stat`, `os.remove`, `os.mkdir` and `os.rmdir`. (Source) Copying is slow, 256 bytes per command.
- **[badgeware-debug](https://github.com/pimoroni/badgeware-debug)** is Pimoroni's newer protocol. We take only the idea of a second port. It uses a second USB serial port, one JSON object per line, with raw bytes after it. It lists, reads, hashes and writes files, starts and stops apps, and sends screenshots to the debugger. File writes go to a temporary file first. (Source)
- **USB.** embassy-usb has the classes for serial ports and disks, and the chip has 16 endpoints in each direction. (Source) Two serial ports and a disk need far fewer.
- **A disk that is open on both sides is not safe.** The computer caches the FAT. Our [exclusive disk mode](usb-disk.md) stays the only way to mount the drive.

## Rust libraries for apps

Crates that could stand behind a Python module. None was built for the badge yet, so sizes are unknown.

| Function | Crate | Checked |
| --- | --- | --- |
| QR code | [qrcodegen-no-heap](https://crates.io/crates/qrcodegen-no-heap) 1.8.1, MIT | `no_std`, no allocator. (Source) Replaces the 327 lines of Python in Citizen |
| Barcodes | [barcoders](https://crates.io/crates/barcoders) 2.0.0 | `no_std` with an allocator. (Source) |
| Reading QR codes | rqrr 0.11.0 | Not clear if it works without `std` |
| PNG | [minipng](https://crates.io/crates/minipng) 1.0.0, 0BSD | `no_std`, no allocator, no `unsafe`. The caller gives the buffer. (Source) |
| JPEG | zune-jpeg 0.5.19 | `no_std` with an allocator. (Source) |
| Deflate | miniz_oxide 0.9.1 | `no_std`. (Source) |
| Hashes, HMAC, AES, signatures | RustCrypto, ed25519-dalek 3.0.0 | Partly checked |
| Regular expressions | Our own port for `re`, because its rules differ from regex-lite | |
| FFT | microfft 0.6.0 | `no_std`, no allocator, last release in 2024. (Source) |

Trezor's Rust layer is the model for the bindings: one macro writes the constant table of a module, and arguments are converted with a type check that returns an error. (Source) [Rhai](https://rhai.rs) also writes stub files from the same table, which we can do with `.pyi` files for editors.

Machine code supplied by apps would break the isolation between processes, so the libraries have to be part of the image.

## Building

Measured on 24 December 2026 on an i7-12700H with 4 Cargo jobs and low priority. The project was a scratch crate for `thumbv8m.main-none-eabihf` with embassy-rp, embassy-net, embassy-usb, cyw43, trouble-host, rustls, the RustCrypto crates for P-256, P-384, RSA and AES-GCM, and littlefs-rust. It has 230 crates and an almost empty `main`.

| Step | Time | Processor time |
| --- | ---: | ---: |
| `cargo check` from nothing | 18.5 s | 65.9 s |
| `cargo build` from nothing | 17.7 s | 69.2 s |
| `cargo build --release`, size-optimised, thin LTO, from nothing | 22.2 s | 87.6 s |
| Check after a change in `main` | 0.1 s | 0.1 s |
| Release build and link after a change in `main` | 0.3 s | 0.6 s |

- The released crates compile with the repository's Rust 1.94.0.
- Embassy's main branch at `8d6bfc1a` does not: it uses a library function that is unstable there. Its own toolchain file names 1.100. With 1.101.0 it compiles, checking in 14.8 s.
- The `target` folder with both profiles takes 1.2 GB.
- The present shell has no `clippy`.

None of the crates was run. The time for our own code is not in these figures.

## Ways to do the port

| Way | Verdict |
| --- | --- |
| Replace C modules one by one inside today's image | Poor. Most of our C exists to connect to MicroPython's objects, and MicroPython owns `main`. That glue would be written twice. |
| A second image in which Rust owns `main`, built beside V1 | **Chosen.** V1 stays shippable. It shares network rules, disk formats and test programs with the new image. |
| Translate C with [c2rust](https://github.com/immunant/c2rust) | No. The output is `unsafe` Rust with C's structure, including the shared state that caused the [parse arena freeze](threaded-vm.md). We found no such port of MicroPython. |
| Rust system with the C VM as a guest | Rejected by the maintainer. The experiment is all Rust, and speed comes later. |
| Apps as WebAssembly | No. Authors need Python source on the USB drive. The [runtime study](runtime-storage.md) rejected it already. |

## Which known faults a port would remove

"Native" stands for the native and CTF images. V1 is the pinned rollback image.

| Fault | Today | Effect of the port |
| --- | --- | --- |
| Both cores compile into one static parse arena (HF16) | Fixed in all images | Cannot come back. Each VM owns its compiler state. Safe Rust does not compile an unguarded shared buffer. |
| A collection stops both cores for 26 to 27 ms (P4) | Open | Gone across cores. Each VM collects its own heap. The pause within one app remains and needs its own limit. |
| An app that ignores its stop holds its slot (S7, S8) | Native: holding HOME interrupts it (K16). V1: open | Gone for Python code, because the VM stops after a fixed number of instructions. A long native call still needs its own limit. |
| Any app can call `zeniba_netsvc` (S3) | Native: fixed (K05). V1 has no such module | Cannot come back. The module table is per VM. |
| A TLS step blocks the network pass for up to 645 ms (P1) | Open | Only if TLS runs outside the radio's executor. The language does not fix it. |
| Wrong transfer slot (S2) | Native: fixed (K04) | Not prevented. That bug was in Rust. |
| A silent radio is not noticed (S5) | Native: fixed (K08) | Not prevented. The recovery logic has to be ported. |

## Not checked

- Speed, memory and power of any Rust candidate on a Cortex-M33. For now this is not planned, because the experiment only compiles.
- Whether the emulator boots an Embassy image.
- Wi-Fi and Bluetooth LE at the same time, and monitor mode, on our badge.
- The contents of the 1 MiB recovery partition beyond its description.
- Licences of all transitive crates.
