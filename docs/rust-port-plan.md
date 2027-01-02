# Plan for an all-Rust ZenibaOS

Status: plan of 24 December 2026, for commit `f6ed5280`. RS01 and RS02 are built, which means compiled and audited but not [proven](#testing). The [research page](rust-port-research.md) has the evidence for the figures and crates named here.

This is an experiment. It builds a second badge image in which every instruction on the RP2350's Arm cores that comes from our flash was compiled from Rust, including the Python interpreter. It is about the operating system only. Small test apps written for it take the place of today's apps. V1 and the CTF image are not touched.

## What it has to do

| # | Requirement | Where it is planned | Proved by |
| --- | --- | --- | --- |
| R1 | All C, C++ and MicroPython code replaced by Rust | All phases | M4, RS71 |
| R2 | **The system survives failing apps** (main goal) | [Failures](#failures) | M2, RS70 |
| R3 | At least two processes, each with its own memory, that can talk to each other | [Processes](#processes), [communication](#communication) | M1, M2 |
| R4 | A process can own Wi-Fi or Bluetooth | [Hardware leases](#hardware-leases) | M3 |
| R5 | The system owns the screen and can draw over an app | [Screen](#screen) | M1 |
| R6 | Most parts in Rust with Python bindings, and fast libraries such as QR codes | [Bindings and libraries](#bindings-and-libraries) | M4 |
| R7 | The network at each level: radio, Wi-Fi, packets, IP, TCP, HTTP | [Network levels](#network-levels) | M3 |
| R8 | Run code on the badge from a computer over USB | [Developing on the badge](#developing-on-the-badge) | M2 |
| R9 | No restricted third-party content | [Licences](#licences) | RS02 |

## Decisions

Made by the maintainer on 24 December 2026.

| Question | Decision |
| --- | --- |
| Own radio driver, IP stack, executor and interpreter? | Yes, in this image. RS01 records the exception to the [network design](network-design.md) |
| One heap or one per process? | One per process. [Decision P04](architecture.md#decision-stop-the-world-collection-with-deferred-finalisers-p04) stays valid for V1 |
| Run the apps of the original badge OS? | **No.** An earlier version of this plan had it as a main goal. No vendor library, renderer, font or API is used or imitated |
| How are HTTPS certificates checked? | By our own client, always. There is no switch to turn it off |
| USB development on after installation? | Yes, with a switch in Settings |
| What if the Rust interpreter is slow? | It stays in Rust. We measure from the start and optimise at the end. There is no version with C MicroPython inside |
| What is tested now? | Everything compiles and links, tests run on the computer, and the image boots in the emulator. No badge. See [testing](#testing) |
| How much computer time? | Little. See [building](#building) |
| Today's apps and the CTF? | They move later. The experiment uses new test apps only |

## Scope

| In Rust at the end of the experiment | Outside |
| --- | --- |
| Start-up, drivers, flash service, file systems, USB | The radio chip's firmware blobs. They run on the CYW43439 and exist only as binaries |
| Radio driver, Bluetooth LE host, IP, TLS, HTTP, WebSocket, mDNS | The RP2350's boot ROM |
| Python compiler, VM, built-in modules, REPL | Test apps in Python |
| Supervisor, communication, loader, launcher, settings, recovery | Nix files, bench tools and the emulator on the host |
| Drawing, image and QR code libraries | Stock MicroPython and `mpy-cross` on the host, to compare with |

A few lines of inline assembly in Rust are allowed where the chip needs them.

**Not in the experiment:** clock, minutely, Citizen and the CTF, V1's app interface, the same look as V1's screens, Bluetooth Classic, `asyncio`, machine code supplied by apps, sending arbitrary 802.11 frames, a debugger with breakpoints.

### Licences

Every crate and every copied file has one of these licences: MIT, Apache-2.0, BSD, ISC, 0BSD, Zlib, Unlicense or Unicode-3.0. A tool checks this in CI. Text is drawn with the font that ZenibaOS already has. Icons and pictures are our own.

There is one exception that cannot be avoided: the radio firmware. Its [Permissive Binary License](https://github.com/embassy-rs/embassy/tree/main/cyw43-firmware) allows us to pass the files on unchanged with their notice, and forbids reverse engineering. Without them there is no Wi-Fi and no Bluetooth. It also means that we do not use changed radio firmware.

## Design

### Workspace

One Cargo workspace. Crates marked "pure" have no hardware access, build for the host and forbid `unsafe`.

| Crate | Holds | Kind |
| --- | --- | --- |
| `zeniba-core` | Supervisor, processes, leases, timers, communication | Pure |
| `zeniba-net` | The rules of today's `src/net`, without its C interface | Pure |
| `zeniba-py` | Compiler, VM, GC, built-ins, the binding macro | Pure |
| `zeniba-pyapi` | The modules apps import | Pure, over traits |
| `zeniba-draw` | Shapes, text, images, QR codes | Pure |
| `zeniba-store` | Packages, preferences, volumes. Works on a block device trait | Pure |
| `zeniba-lfs` | littlefs behind a safe interface, over the copy in `vendor/` | `unsafe` for the C interface, no hardware |
| `zeniba-ui` | Compositor, launcher, settings, error pages | Pure |
| `zeniba-board` | Tufty pins, drivers, flash service, radio and USB set-up | `unsafe` allowed, each block with its reason |
| `zeniba-image` | `main`, tasks, memory map | Thin |
| `zeniba-host` | Runs the system or a script on a computer | Host only |
| `zb` | Command line tool for app authors | Host only |

V1's digest is pinned, and moving its Rust code to another crate would change symbol names. So the new crates start from copies.

### Tasks and cores

Embassy's executors replace the MicroPython main loop. No RTOS is added. From high to low priority:

| Core 0 | Core 1 |
| --- | --- |
| Interrupt executor: radio, IP, buttons, display transfer, USB | Interrupt executor: one task that runs the background processes in turn |
| Thread executor: supervisor, shell, foreground process, REPL | Thread executor: TLS, long library jobs |

A long Python loop then does not delay the radio.

A process that computes without a pause must not starve the tasks below it. So one process runs for 5 ms at most. If TLS or a library job waits on that core, the task then leaves its whole priority level for 5 ms before the next process gets its turn. The work below gets at least half of the core, however many processes are busy. With two busy ones a background timer is late by about 15 ms.

A collection pauses only the process it belongs to, and works in the same slices of 5 ms.

The kernel plan [rejected TLS on core 1](kernel-stability-plan.md#not-worth-doing-now) for V1, because TLS would block the worker there. Here a public key operation of 100 ms or more is interrupted for the processes, so it delays none of them. RS05 checks this.

Only the radio, IP and Bluetooth tasks touch the radio. The VMs and TLS exchange fixed-size messages and buffers with them through bounded queues in SRAM. No VM and no TLS code calls into the IP stack.

### Memory

Estimates to start with. The linker in RS07 gives the real static figures, a badge the rest later.

| SRAM, 520 KB | KB | PSRAM, 8 MB | KB |
| --- | ---: | --- | ---: |
| App's frame, 320x240, 2 bytes per pixel | 150 | Foreground arena, default | 2,048 |
| 40 rows for notices and system pages | 25 | Background arenas, 2 at 1,024 by default | 2,048 |
| Radio, Bluetooth, IP | 80 | REPL arena | 512 |
| Two TLS sessions, without their records | 50 | Shared pool for communication | 768 |
| Hot code of VM and drawing | 60 | Development uploads | 1,024 |
| VM frames and value stacks | 40 | System: TLS records, icons, saved rows | 1,024 |
| Stacks of both cores | 40 | **Free** | **768** |
| USB, flash staging, supervisor | 40 | | |
| **Free** | **35** | | |

### Processes

A process is one VM with its own arena, a generation number and its handles. Nothing else belongs to it, so ending a process means: stop the VM, close the handles, drop the arena.

- **Number.** One foreground and two background processes, plus the REPL. The table's size is a constant.
- **An app is a program, not a set of callbacks.** It is a folder under `rust-apps/` on the drive with a `main.py` that runs from top to bottom. It may loop, sleep and wait, because the VM can pause it anywhere:

```python
import zeniba, draw

frame = draw.frame()
for event in zeniba.events(every=100):
    frame.clear(draw.BLACK)
    frame.text("Hello", 10, 10)
    frame.present()
```

- **Manifest.** An optional `app.json` gives the name, `memory` in KB, `background` (the file of a second program that runs in a background slot), and `needs` for the low network levels (`"ethernet"`, `"ip"`, `"monitor"`).
- **Memory is checked at the start.** An app that asks for more than is free does not start, and the launcher says why.
- **Rights are checked in Rust** at each call. The REPL has [more rights](#developing-on-the-badge) than an app.

### The Python VM

- **References are arena offsets.** The GC marks from exact roots and does not move objects. No collection stops the other core.
- **Python frames are data.** A Python call does not use the Rust stack. The VM runs a fixed number of instructions and returns to the executor. It can be paused or stopped at that point.
- **A blocking call pauses the process.** `time.sleep`, `present`, `recv` and an HTTP request suspend the VM's frame until a Rust task has the result.
- **Rust can call Python in a paused process.** Bluetooth events and `on_exit` put a new frame on top. The paused call below it goes on afterwards.
- **`on_exit` has 500 ms.** Then the arena is dropped, whatever the app is doing. It does not run at all after "not responding", a full arena or a failure. Bluetooth events count as normal code of the process.
- **Errors are values.** A Python exception is a Rust `Result`. Nothing unwinds.
- **Built-ins that call Python get a frame too.** No nested run loop is allowed, because it could not be paused. This covers `sort`, `sorted`, `min` and `max` with `key`, `map`, `filter`, everything that consumes an iterator (`list`, `tuple`, `dict`, `set`, `sum`, `any`, `all`, `join`, unpacking), `__init__`, `__eq__`, `__str__` and the other special methods, properties, `with` and `import`.
- **Long built-ins work in steps.** `json.loads`, large integers, `[0] * n`, `str` search, `re`, the compiler and drawing return to the loop at the latest after 5 ms.
- **Bytecode is MicroPython's version 6.** This gives two independent checks. The stock `mpy-cross` can feed our VM, and stock MicroPython can run what our compiler makes.
- **Floats** are 32-bit, as on the badge today.

The language is MicroPython's, checked with MicroPython's own test suite:

| Step | Contents |
| --- | --- |
| 1, for the first test apps | The whole syntax and all built-in types, without `async`. The modules `time`, `json`, `sys`, `gc`, `math`, `random`, `struct` |
| 2, for the end of the experiment | `open`, `io`, `os`, `binascii`, `hashlib`, `re`, `collections`, `array`, `errno`, and `.mpy` files without native code on the drive |
| Later | `async` and `await`, `asyncio`, `sys.settrace` |

There are no t-strings. MicroPython has them from a feature level above the badge's (`MICROPY_PY_TSTRINGS`), and our VM does not add them.

### Screen

The system owns the panel. An app never sees the driver.

- The foreground gets one frame buffer, 160x120 doubled or 320x240, and calls `present`. The compositor sends it to the panel.
- **Overlay.** The compositor can put its own rows over the app's while it sends the frame, so an app cannot remove or draw over them. Each `present` also saves the top 40 rows of the app's frame to PSRAM. If the app does not draw, the system can show a notice there and put the old rows back without the app's help.
- **System pages.** An error, a question or the HOME menu uses the whole panel. The process is paused at its next `present`, or after 100 ms wherever it is. The page is drawn and sent in strips of 40 rows, so the app's frame stays untouched. When the process goes on, that frame is sent again. If it was paused in the middle of drawing, the half-drawn frame shows until its next `present`.
- **Buttons follow the picture.** A notice leaves them to the app. A system page takes them all. HOME always belongs to the system.
- **Who may notify.** The system: battery, Wi-Fi, USB, a failed background process. Background processes through `zeniba.notify(title, text)`, with their name shown by the system, at most one every 10 seconds, and the wearer can switch them off for each app. The system accepts one up to 0.1 s early, so that a loop of 10 seconds is not refused.

### Communication

Memory is never shared as Python objects. There are four ways, all in Rust and in the module `ipc`:

| Way | For | Limits to start with |
| --- | --- | --- |
| Request and reply, with the rules of today's [`zeniba_ipc`](ipc.md) | Asking a service | 512 bytes, 4 open requests |
| Topic: publish and subscribe | State such as "last temperature". A new subscriber gets the last value | 512 bytes, 8 topics per process |
| Stream: a one-way queue of bytes | Sensor data, audio, downloads | 4 to 64 KB, 192 KB in total. The writer waits or gets `BUSY` when it is full |
| Shared buffer: written once, then read-only | Images and files. The reader gets a `memoryview` without a copy. It refers to the handle and not to an address | 256 KB per process, 512 KB in total |

Buffers and queues lie in the shared pool and not in an arena. Each handle holds the generation of both sides. If one side dies, the other gets `PEER_GONE` and reads what is left. A shared buffer is freed with its last handle and counts against the process that made it.

### Hardware leases

A device is normally shared through a system service. A process can also own it alone:

```python
with hardware.claim("wifi") as radio:
    ...
```

| Device | Shared use | Owned use |
| --- | --- | --- |
| Wi-Fi | Sockets, HTTP, status, scan | Join, access point, all levels below TCP |
| Bluetooth LE | None | Advertise, scan, connect, GATT |
| I2C and the sensor connector | None | One address, never the clock chip's |
| Rear lights | None | All four |

Rules:

- One owner per device. A second claim gets `BUSY` with the owner's name. A claim that would interrupt others needs `takeover=True`, as in the [network design](network-design.md#radio-control).
- No question to the wearer. A notice names the new owner, and the process list shows it and can take the device back.
- While an app owns Wi-Fi, the system does not join networks, and sockets of other processes end with an error they can handle.
- A lease ends with the `with` block, with the process, or through the process list.
- **The return is the system's work.** It stops the owner's sockets and puts the radio back to a known state. Wi-Fi and Bluetooth are one chip. It is switched off and on only if nobody uses the other half. Otherwise the service sends the commands to close the half that became free, and restarts the chip if that fails, with an error to the other user. The Rust driver cannot stop and start again today, so this needs a change to it (RS06).
- Never leased: panel, flash, power, HOME, USB, the clock, the radio's country and power tables.

### Network levels

All modules are parts of `net`, with our own names. There is no copy of MicroPython's `network`, `socket` or `requests`.

| Level | Module | What an app can do | Needs |
| --- | --- | --- | --- |
| Radio | `net.radio` | Power, signal strength, power saving, channel and transmit power within the limits of the country | Lease |
| 802.11 | `net.monitor` | Receive frames with their signal strength. A trial, see RS47 | Lease and manifest |
| Wi-Fi | `net.wifi` | Scan, join, leave, access point | Lease, except for scan |
| Ethernet | `net.eth` | Send and receive frames on the joined network. With smoltcp this needs a tap of our own below the stack | Lease and manifest |
| IP | `net.ip` | Raw packets by protocol number, ping | Lease and manifest, except for ping |
| TCP, UDP | `net.tcp`, `net.udp` | Connect, listen, datagrams, multicast | Shared |
| TLS | `net.tls` | Client with certificate check | Shared |
| HTTP, WebSocket, mDNS | `net.http`, `net.ws`, `net.mdns` | Client and server, discovery | Shared |
| Bluetooth LE | `ble` | Advertise, scan, connect, GATT in both roles | Lease |

The TLS client trusts the certificates in the folder `ca/` on the drive, up to 8 files, plus one that an app may pass for its own connection. The image contains none. Without one, HTTPS fails with an error that says so.

Each level has limits per process, and all are closed when the process ends. Python never sees a buffer that the radio still writes to.

### Bindings and libraries

One macro turns a Rust function into a Python one:

```rust
#[py_module(name = "qr")]
mod qr {
    /// Encode text as a QR code image.
    #[py_fn]
    fn encode(text: &str, level: Level) -> PyResult<Image> { ... }
}
```

It writes the module's constant table, the argument checks and a `.pyi` file for editors. A binding returns errors as `PyResult`. The lints for these crates forbid `unwrap`, unchecked indexing and `panic!`. Objects that belong to the system are handles with a generation, so a stale one raises an error.

Work longer than 5 ms has to be a job: the function pauses the process, the job runs in steps on core 1, and stopping the process cancels it.

| In the experiment | Later, when an app needs it |
| --- | --- |
| `draw`: lines, rectangles, circles, filled polygons with smooth edges, text, images, clipping | Gradients, transforms |
| `qr`: encode | Reading QR codes, barcodes |
| PNG | JPEG, GIF |
| `zlib`, `hashlib`, `hmac`, `base64` | AES, Ed25519, X25519 |
| `arrays`: element-wise maths on `array` and `bytearray`, minimum, maximum, FFT | Matrices |

### Developing on the badge

Two serial ports over one USB cable. The drive stays in its exclusive [disk mode](usb-disk.md).

- **Port 1, the REPL.** A process of its own with the friendly and the raw mode of MicroPython, so `mpremote` and `tools/hwbench` can connect. It has maintenance rights: it may write to both volumes, change settings, restart the badge and open the boot loader with `machine.reset()` and `machine.bootloader()`. In the private volume it sees only `/rust`. It has no access to memory by address, so the steps of `tools/hwbench` that use `machine.mem32` do not work here.
- **Port 2, the development channel.** Our own protocol: one JSON object per line, followed by raw bytes if the line announces them. It lists, reads, writes and hashes files in `rust-apps/`, `shared/` and `ca/`, saves a Wi-Fi network without showing it again, starts and stops apps, follows their output, gets the last traceback, takes a picture of the screen, presses buttons, and shows memory and time per process.
- **`zb`, a program for the computer.**

| Command | Does |
| --- | --- |
| `zb run DIR` | Sends the folder to memory, up to 1,024 KB, starts it and shows its output until Ctrl-C. Nothing is written to flash |
| `zb watch DIR` | The same again after each saved file |
| `zb install DIR` | Writes the folder to the drive, through the running system. It refuses while an app from that folder runs |
| `zb log`, `zb screen`, `zb ps`, `zb stop` | Output and tracebacks, a PNG, the process list, stop |

An app in development fails like any other app. It cannot disturb the channel, because channel and app are different tasks, and the VM can be paused in any loop.

Wi-Fi passwords that this image saves lie in the private volume. Apps, the channel and the drive cannot show them. The REPL can, until the switch in Settings turns both ports off. V1 keeps its own passwords in `wifi.json` on the drive. This image hides that file from apps and the channel, but in disk mode anyone with a cable can read it, as with V1.

### Failures

R2 is the reason for most of the rules above. This is what has to happen. RS39 causes the rows marked 1 on purpose, RS70 all of them.

| Failure | Noticed by | The system does | The wearer sees | Test |
| --- | --- | --- | --- | --- |
| Uncaught exception | VM | Ends the process | Error page with file and line, Restart and Close. For a background app a notice | 1 |
| Endless loop | Instruction count, 5 seconds without `present`, event or pause | Nothing until the wearer decides. HOME always works | "Not responding", Wait and Stop | 1 |
| Arena full | Allocator | `MemoryError` in the app | Error page if the app does not catch it | 1 |
| Endless recursion | Limit of frames | `RuntimeError` in the app | The same | 1 |
| Broken source or `.mpy` file | Compiler, loader | Does not start it | Error page with the line | 1 |
| Too many messages, notices | Limits per process | `BUSY` to that process only | Nothing | 1 |
| `on_exit` does not return | 500 ms | Drops the process | Nothing | 1 |
| Too many files in `/data` | Quota | An error in the app | Error page if the app does not catch it | 2 |
| Too many sockets | Limits per process | `BUSY` to that process only | Nothing | 2 |
| Peer in a conversation dies | Generation | `PEER_GONE` to the other side | Nothing | 1 |
| Core or task stands still | Watchdog fed by all tasks | Record, restart | "Restarted after a fault" with a code | 1 |
| Rust panic, hard fault, stack overflow | Handler, MPU | Record, restart. The foreground app is not started again by itself | The same | 1 |
| Owner of a radio dies | Lease | Takes the device back, restarts it if needed | "Wi-Fi is available again" | 2 |
| Radio chip silent | Three failed commands | Restarts the chip and joins again | Notice after the second time | 2 |
| App fails 3 times in 10 minutes | Supervisor | Does not start it by itself any more | "Stopped after 3 failures" | 2 |
| 3 restarts within a minute of start | Boot counter | Starts without apps and without Wi-Fi | Recovery screen with the records | 2 |
| Drive or settings damaged | Mount check | Keeps the system running without them | Recovery screen | 2 |
| Power lost while saving | Two-step writes | Old or new content, never half | Nothing | 2 |

Four rules make the panic rows rare:

- Our crates that see app data contain no `unsafe`, and the lints above apply to them. Foreign crates with `unsafe`, such as `littlefs-rust`, get fuzzed behind our own interface.
- Every parser is fuzzed: source, `.mpy`, manifest, images, network packets, USB commands.
- Memory of the system is reserved at start. Crates that need an allocator, such as rustls, get a pool of their own with a fixed size. If it is full, the request fails and nothing else.
- The MPU marks code as read-only, data as not executable, and puts a guard below each stack.

A panic restarts the whole badge. We do not restart one core alone, because the other one could be waiting for a lock or a DMA transfer that will never finish.

### Storage

The flash layout does not change, and the rules of the [flash service](storage.md) carry over: staged writes from SRAM, the other core parked, the refusal of unsafe DMA, protected regions. The FAT drive is shared with V1, and apps of the experiment lie in `rust-apps/` so that neither launcher shows the other's apps. In the private volume the image uses one folder, `/rust`, and changes nothing outside it. An app sees three places and nothing else:

| Path | What it is |
| --- | --- |
| Its own folder, also the current directory | Read-only |
| `/shared` | The folder `shared/` on the drive, read-only, for files that several apps use |
| `/data` | A folder of its own in the private volume. 64 KB per app and 256 KB for all, so apps cannot fill the volume that V1 also needs | A badge can go back to V1 by flashing V1.

## Testing

A task is checked by the compiler and by tests on the computer. The maintainer opened those and the emulator on 29 December 2026. Hardware tests are not wanted yet. So each task has two states:

- **Built.** It compiles, links, passes the audits and the tests that run, and both reviewers have approved it as [Pull request reviews](../AGENTS.md#pull-request-reviews) says. This is enough to merge it and to start the tasks that depend on it.
- **Proven.** The condition in the column "Proven when" has been shown. This comes later, stage by stage, when the maintainer opens a stage.

| Stage | What runs | State |
| --- | --- | --- |
| 1 Compile | The checks below | Open |
| 2 Host tests | The unit tests and MicroPython's suite. Later fuzzing | Open. Fuzzing for hours and mutant suites are closed |
| 3 Emulator | The image in the [emulator](../tools/sim/README.md) | Open for tasks that name it |
| 4 Badge | Milestones M1 to M4 | Closed. Each flash needs a request of its own |

What the compiler can show, if we let it:

| Check | Finds |
| --- | --- |
| `clippy` for the badge, warnings are errors | Type errors, use of `std`, and the forbidden `unwrap`, `panic!` and unchecked indexing |
| `forbid(unsafe_code)` in the pure crates | `unsafe` outside the board crate |
| `clippy` for the computer, tests included | Tests and host tools that no longer fit the code |
| Unit tests and MicroPython's suite | Wrong behaviour of the pure crates and of the VM |
| Link of the image | Missing parts, and too much flash or static SRAM. The linker script holds the limits of the memory table |
| Checks at compile time (`const` assertions) | Sizes of queues, messages, buffers and tables |
| The audits of RS02 | C objects, licences, copied files |

Authors write unit tests for the pure crates with the code, because they say what the code should do. `rust/check test` runs them.

**What this does not show:** whether the image works on a badge. Tests on the computer reach no driver, no pin and no timing of the chip. `rust/boot-check` boots the image in the emulator, which shows no timing either. Nothing has run on a badge.

## Building

The present set-up builds each check as a Nix derivation. That is safe for V1, but each change starts Cargo from nothing. The experiment uses plain Cargo in a fixed shell.

- **A folder of its own.** `rust/` holds the workspace, `Cargo.lock`, the test apps and a small `flake.nix` with a lock file of its own. This flake gives a shell with the toolchain and nothing else. V1's flake, its lock file and its Rust 1.94 stay as they are. The main branch of Embassy does not compile with 1.94, but does with 1.101.
- **Fixed inputs.** `Cargo.lock` holds the checksum of every crate, Embassy is a Git revision, and all commands use `--locked`. A sandboxed Nix build of the image comes only with a release. RS01 records this exception to [AGENTS.md](../AGENTS.md).
- **One script, two levels,** so that nobody runs more than needed:

| Command | Runs | When |
| --- | --- | --- |
| `rust/check quick CRATE` | Format, `clippy` of one crate for the badge | While writing |
| `rust/check test [CRATE] [FILTER]` | Unit tests of one crate or of all, on the computer | While writing |
| `rust/check full` | Format, `clippy` of everything for the badge and for the computer, unit tests, link of the image, audits | Once before a push, and in CI |
| `rust/boot-check` | The image booted in the emulator, its log and screens checked | For a task that names the emulator, and in CI |

- **The script protects the computer.** It uses 4 of the 20 threads with low priority. A lock lets only one build run at a time, also between several checkouts and agents.
- **Little to compile.** One profile for the image and one set of features, no matrix. `clippy` replaces `cargo check`, so the same work is not done twice. No debug information except line numbers. Procedural macros only for the bindings and Embassy's own.
- **No extra cache.** All crates that the plan names compile from nothing in about 20 seconds, so each checkout has its own `target` folder of about 1 GB, which is deleted with the checkout. `sccache` would not pay off.

Measured on the maintainer's computer with 4 threads and low priority, 230 crates, see the [research page](rust-port-research.md#building):

| Step | Time | Processor time |
| --- | ---: | ---: |
| Check everything from nothing | 18 s | 66 s |
| Optimised build from nothing | 22 s | 88 s |
| Again after a change, almost empty image | below 1 s | below 1 s |

Our own code will add to this. If `rust/check quick` takes more than 10 seconds or `rust/check full` more than 2 minutes after a normal change, splitting the slow crate is the next task.

**CI.** A workflow of its own runs `rust/check full` and MicroPython's suite in one job, only when files in `rust/` or the workflow itself change. It uses no Actions cache. A new push cancels the older run. It uploads reports and sizes, never an image. The long jobs of V1 are skipped for changes that touch only `rust/`.

**Agents.** One author works on a task, at most two tasks at a time. Authors use the quick check and leave the full one to CI if they can. Reviewers read the change and the CI result and do not build.

## Milestones

The first four count now:

| Milestone | After | The image that links and passes the audits contains |
| --- | --- | --- |
| **C1** | RS34 | The VM, the screen, two processes and the test apps `hello` and `ticker` |
| **C2** | RS39 | REPL, development channel, `zb`, leases and `breaker` |
| **C3** | RS49 | All network levels and Bluetooth |
| **C4** | RS71 | Everything, without a C object, inside the limits for flash and SRAM |

The next four wait for stage 4. Speed is then measured at each one and written down. No number stops the work. A stop, a leak or a crash does.

| Milestone | After | Shown on a badge |
| --- | --- | --- |
| **M1 it runs** | RS34 | Two test apps run from source, one in front, one in the background, and exchange messages. A process is stopped within 100 ms inside `while True: pass`, `sorted(key=...)`, a generator and `json.loads` of 64 KB, and the other keeps its tick. A notice appears over the front app and goes without a trace. Two busy background processes leave a library job its half of core 1 |
| **M2 it survives** | RS39 | Each failure marked 1, driven over USB with `zb`, 100 times in random order for 8 hours. No restart except in the rows that name one. The test runs again before M3 and M4 |
| **M3 it is connected** | RS49 | The badge joins a network that was saved with `zb`. HTTPS download in the background with a busy loop in front and another one in the background. A process owns Wi-Fi and opens an access point, another owns Bluetooth and talks to a phone. Both are killed, and the next claim works. Each network level has a test app |
| **M4 it is complete** | RS72 | No C in the image. The whole failure table passes. Seven days without an unplanned restart |

## Work

Each row is at least one pull request with its own review. Sizes: S is up to about 100 changed lines, M up to 400, L more. An L row is split before it is assigned. IDs start with `RS` and do not give the order. "Depends on" means that the named task is built, not proven.

### Phase 0: ground work and choices

Without measurements we choose by features and by what the linker shows. A later stage can change a choice, so each one stays behind a trait of our own.

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS01 | M | | Record the decisions, also in the project brief and the network design. The folder `rust/` with workspace, shell, toolchain and `rust/check`. Embassy pinned to a Git revision that has the PSRAM and 4 KiB radio fixes. The CI workflow. | The empty image links in CI and in a new checkout with one command. V1's digest is unchanged. |
| RS02 | S | RS01 | Three audits: every linked object not built by `rustc`, against an allow list with the radio blobs only, the licence of every crate, and a list with origin and licence of every file copied from elsewhere. | Each fails on a planted case. |
| RS03 | M | RS01 | Clock, PSRAM, panel, buttons, serial log, and flash writes while core 1 runs and PSRAM holds a known pattern. | The [emulator](../tools/sim/README.md) starts the image, or a list says what it lacks. On a badge the pattern survives 1,000 writes. |
| RS05 | L | RS03 | TLS on rustls with a small provider on RustCrypto, because it has TLS 1.2 and 1.3. embedded-tls is linked once to compare flash and static SRAM. | P-256, P-384 and RSA chains pass, wrong names and dates fail. Time, stack, heap, and the delay of timers on both cores. |
| RS06 | L | RS03 | Radio set-up on Embassy's main branch with xarxa, because it has the radio fix and raw Ethernet frames. The driver change that lets the chip start a second time. A list of every place where the driver can panic. | Join, leave, scan, download, access point and Bluetooth advertising beside Wi-Fi for one day, with a log of every loss. 100 chip restarts without a restart of the badge. |
| RS07 | S | RS05, RS06 | A trial image with frame, radio, Bluetooth and two TLS sessions, and the linker's limits. | The free memory at run time matches the memory table. |

### Phase 1: the Python VM on a computer

Needs no badge and can start with RS01.

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS10 | L | RS01 | Values, arena, GC in slices, interned names. Limit per arena. | Random object graphs match a simple model. Exhaustion raises `MemoryError` and the VM goes on. |
| RS11 | L | RS10 | Dispatch loop, frames for Python and for built-ins, exceptions, closures, generators, instruction budget, pause for a result from Rust, call of a Python function in a paused process. A small loader for `.mpy` files. | Small programs from `mpy-cross` print what stock MicroPython prints. A stop inside a loop, a `finally`, a generator and a paused call frees everything. |
| RS04 | S | RS11 | Marks for functions that shall run from SRAM, for the hot loop of the VM and of drawing. Six small programs for later measurements. | A table of times against V1's VM, and a choice of where code and frames lie. |
| RS12 | L | RS10 | `str`, `bytes`, `bytearray`, `memoryview` also over a handle, integers of any size, floats, formatting. | Results equal those recorded from stock MicroPython with 32-bit floats. No operation runs longer than 5 ms without a return to the loop. |
| RS13 | L | RS11, RS12, RS18 | `list`, `dict`, `tuple`, `set`, `range`, sorting, classes, inheritance, properties, built-in functions. | The matching groups of the MicroPython suite pass from `mpy-cross` output. A stop inside each built-in that calls Python frees everything. |
| RS14 | L | RS10 | Lexer and parser for the whole syntax, without `async`. Nesting depth has a limit of its own and does not use the Rust stack. | Every `.py` file of the suite parses or fails as in MicroPython. |
| RS15 | L | RS13, RS14 | Compiler to bytecode version 6. | The bytecode runs on stock MicroPython and on our VM with the same output. |
| RS16 | M | RS11 | The binding macro: tables, arguments, errors, handles, `.pyi`, lints. | A sample module with each argument type passes. Wrong types raise `TypeError`, stale handles an error. |
| RS17 | M | RS13, RS16 | The modules of step 1. | Matching `extmod` tests pass. |
| RS83 | L | RS17 | The modules of step 2, except files. | Same. |
| RS18 | M | RS11 | `zeniba-host` takes the arguments of MicroPython's Unix program, so `run-tests.py` can drive it, first with `.mpy` files. The reference is stock MicroPython built with 32-bit floats. A list names every skipped test with its reason. | CI runs the pinned suite. A test that starts failing fails CI. |
| RS19 | M | RS15, RS83 | Fuzz the lexer, compiler, `.mpy` loader and VM. Compare random programs with stock MicroPython. | 24 hours without a panic or a difference. |

RS11, RS12 and RS14 can run side by side.

### Phase 2: the board

Independent of the VM.

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS20 | M | RS03 | Clocks, memory map, MPU regions, stack limits on both cores with a fault on overflow, panic record, boot counter, and a watchdog fed only when shell, radio and all VM tasks advance. | A planted overflow, panic, write to code and stall each reboot and show their record. |
| RS21 | M | RS03 | Display transfer by PIO and DMA, tearing signal, backlight, frame in both resolutions. | Test pictures arrive without tearing. One transfer takes at most 7.5 ms. |
| RS22 | M | RS03 | Buttons, Home, repeat, double tap of RESET. | The cases of `host_tests.c` and `input_tests.c` pass. |
| RS23 | M | RS03 | Clock chip, I2C bus service, local time, battery, USB power, light sensor, rear lights. | The C tests' cases pass. |
| RS24 | L | RS20 | Flash service with the rules of [storage.md](storage.md). | The simulated flash, two-core and DMA cases pass. |
| RS25 | M | RS24 | FAT and littlefs over the flash service. | V1 volumes mount, and V1 mounts them afterwards. Random power cuts never harm littlefs, and leave FAT no worse than V1 does at the same cut point. |
| RS81 | M | RS25 | A small store in `/rust`: preferences and saved networks, atomic saves. | A power cut at any point leaves old or new content. Files of V1 are unchanged. |
| RS26 | M | RS20 | USB with two serial ports and flow control. | 1 MB in each direction on both ports at once matches. |
| RS27 | M | RS21, RS22 | Screen off and software sleep. | A press wakes the badge within 1 second. |
| RS28 | L | RS24, RS26 | Exclusive disk mode with sense data, range checks and eject. | Linux, macOS and Windows mount, copy and eject. Copied files match. |
| RS29 | L | RS21, RS22 | Compositor: overlay rows, saved rows, system pages in strips, buttons that follow the picture, picture of the screen, our own font. First plain pages for an error, "not responding", a restart after a fault, and a notice. | On the host, no order of app and system calls lets an app pixel or button cross into the system's part. A notice appears within 50 ms over an app that never calls `present`. |

### Phase 3: processes and tools

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS30 | L | RS01 | Operations, timers, requests, topics, streams and shared buffers in `zeniba-core`. One PR per way of communication. | The present supervisor and IPC cases pass in Rust. After random deaths of both sides no byte of the shared pool is lost. |
| RS31 | L | RS13, RS30 | Processes: start, events, Home, pause, stop, replacement, memory limit, restart limit, the third process. | Every state change passes on the host with injected failures. |
| RS80 | L | RS20, RS31 | The executors of both cores, the task that runs the background processes, the rule of 5 ms, and jobs: pause the process, work in steps on core 1, cancel. | Two busy background processes and a job run on a badge. The job gets its half, a timer is at most 20 ms late, and a stop cancels the job before its arena is dropped. |
| RS32 | M | RS15, RS25, RS31 | Loader: folder, manifest, imports, `.mpy`. | Relative and circular imports, missing and broken files behave as on MicroPython. A broken app leaves nothing behind. |
| RS82 | M | RS17, RS25, RS32 | `open`, `io` and `os` with the three places an app sees, and the quotas. | Paths with `..`, other apps' folders and `wifi.json` are refused in every spelling. A full quota changes no other app. |
| RS33 | L | RS17, RS23, RS29, RS32 | The modules `zeniba`, `ipc` and `draw` with frame, `clear`, rectangle and text. The first page of an author guide for the experiment. | Its examples run on the host. Python tests use each way of communication, also when the other side dies. |
| RS34 | M | RS33, RS80 | First image, with the test apps `hello` and `ticker`. | M1. |
| RS35 | L | RS26, RS34 | REPL with friendly and raw mode and maintenance rights. | `mpremote run`, `exec` and `cp` work. `tools/hwbench` runs a snippet, `machine.reset()` and `machine.bootloader()`. The emulator check passes in CI. |
| RS36 | L | RS32, RS35, RS81, RS82 | Development channel with all its commands. A saved preference turns both ports off. | The commands pass on the host against random bytes and a cable pulled at any point. No command returns a saved password or `wifi.json`. |
| RS37 | M | RS36 | `zb` with `run`, `watch`, `install`, `log`, `screen`, `ps`, `stop`. | From a saved file to the running app in 2 seconds for a folder of 100 KB. |
| RS38 | M | RS16, RS23, RS31 | The `hardware` module and the leases behind it: owner, takeover, revoke, return of a device. Rear lights and I2C as first real ones. | A process killed at 1,000 random points never leaves a device taken. |
| RS39 | L | RS37, RS38 | The test app `breaker` and a test build that cause the failures marked 1. | M2. The host part runs in CI. |

### Phase 4: network and Bluetooth

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS84 | M | RS01 | `zeniba-net`: copy today's network rules and their tests, without the C interface. | The tests pass with `cargo test`. |
| RS40 | L | RS06, RS20, RS81, RS84 | Radio service: joins a saved network, retry, scan, power saving, restart of a silent chip, with the driver changes found in RS06. | 50 injected radio failures recover without a reboot. |
| RS41 | M | RS31, RS40 | TCP, UDP, DNS, SNTP, ping, limits per process, release of a process's sockets when it stops. | After 100 stops all counters are back at the start. An app that opens too many gets `BUSY`, and others go on. |
| RS42 | L | RS05, RS25, RS41 | TLS and HTTP client with back pressure, cancel and deadlines. Certificates from `ca/` on the drive. | Wrong name, date, chain and signature are refused. The [paced fixture](paced-transfer-fixture.md) passes. |
| RS43 | L | RS38, RS41 | Access point, DHCP server, DNS for a captive portal. | A phone and a laptop join, get an address and come back after a restart of the access point. |
| RS44 | L | RS41, RS84 | HTTP server and WebSocket on the present Rust rules. | Four clients for 10 minutes, 100 connects and closes. |
| RS45 | M | RS41 | mDNS: announce, browse, resolve. | Works with Avahi and macOS. |
| RS46 | L | RS33, RS42 to RS45 | The Python modules from `net.wifi` up to `net.mdns`. One PR per group. Test apps `fetcher` and `hotspot`. | Each call has a test against a real peer. Other processes keep their tick during each blocking call. |
| RS47 | L | RS38, RS46 | `net.radio`, `net.eth`, `net.ip`. Then a trial of the monitor mode with the commands the driver leaves unused, on the unchanged radio firmware. Test app `sniffer`. | Frames and pings match a capture on a computer. Channel and signal strength match what a second device sees, and a value outside the country's limits is refused. A written result for the monitor mode, also if it is "no". |
| RS48 | L | RS38, RS42 | Bluetooth LE service on trouble-host: advertise, scan, connect, GATT in both roles, pairing with stored keys. | 100 connects from a phone, with a Wi-Fi download beside them. A killed owner leaves nothing on the air. |
| RS49 | M | RS33, RS36, RS46, RS47, RS48 | The `ble` module and the test app `beacon`. | M3. |

### Phase 5: drawing and libraries

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS50 | L | RS01 | Drawing core: lines, rectangles, circles, filled polygons with smooth edges, clipping, image copies. Written by us. | Pictures match a slow exact version in the tests. Every call can stop and go on between rows. |
| RS51 | M | RS50 | Text: our 5x7 font at each size, measuring, wrapping, and a second font that we draw ourselves. | Measured and drawn widths agree for all characters. |
| RS52 | M | RS50 | PNG in steps into a buffer of the caller. | The public PNG test set loads. Broken files raise an error. |
| RS53 | M | RS33, RS51, RS52 | All of it in the `draw` module, with a test app `gallery`. | Every function is in the author guide with a picture made by the host build. No step takes longer than 5 ms on a badge. |
| RS54 | M | RS53 | `qr`. | A decoder on the host reads each code back to the same text, for all levels and sizes. Phones read them from the badge. |
| RS55 | M | RS83 | `zlib`, `hmac`, `base64`. | Public test vectors pass. 100 KB unpack in steps without a missed tick. |
| RS56 | M | RS34, RS83 | `arrays`. | Each function matches a plain Python version on random input and is faster on a badge. |

### Phase 6: the system's screens

New screens in Rust. They follow V1's key rules and the colours of the [console design](console-design.md), but need not match its pixels.

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS60 | M | RS25, RS81 | Storage recovery: damaged or full volumes, retry, format after a question. | Each kind of damage from the [volumes page](volumes.md) ends on a page with a way out. Nothing of V1 is formatted without the question. |
| RS61 | M | RS25 | Package discovery and `app.json` checks. | Broken folders are listed with a reason and never stop the list. |
| RS62 | L | RS29, RS31, RS60, RS61 | Launcher, saved boot apps, start-up order, recovery screens. | Each start from [the present boot order](launcher.md) has a test with a picture. |
| RS63 | M | RS38, RS62 | Process list with memory, time and leases, HOME menu, final error pages and notices. | Each page has a test with a picture. |
| RS64 | M | RS23, RS27, RS36, RS62 | Settings: display, time, boot apps, notices, development, restart. | Each setting survives a restart. |
| RS65 | M | RS40, RS62, RS81 | Keyboard, scan, join, saved networks. | Join a new network with the buttons only. |
| RS66 | S | RS28, RS62 | Disk mode from the launcher. | The bench steps of the [USB disk page](usb-disk.md) pass. |

### Phase 7: proof and speed

RS71 can be done now. The others wait for stage 4.

| Task | Size | Depends on | Work | Proven when |
| --- | --- | --- | --- | --- |
| RS70 | L | RS39, RS49, RS63, RS65 | The whole failure table on a badge, also with a silent radio, a killed radio owner, a damaged volume and power cuts. | 100 times in random order without an unplanned restart. |
| RS71 | S | RS39, RS49, RS53 to RS56, RS62 to RS66 | Run the audits on the final image. Record flash and SRAM. | Zero C or C++ objects. At least 256 KB of the 2 MB firmware partition stay free. This is C4. |
| RS72 | M | RS70, RS71 | Seven days of use by script: apps, downloads, both radios, HOME and USB. | M4. No lost memory and no lost handle in the log. |
| RS73 | M | RS71 | Measure against V1: the six programs of RS04, button to picture, frame time, collection, save stall, transfer rate, current draw. | A table, and a list of what is worth the work, by effect. |
| RS74 | L | RS73 | Optimise from the top of that list: combined instructions, hot code in SRAM, caches for names, a lazy sweep. One PR per item with its measurement. | The maintainer says it is enough. |

## Test apps

New and small. They lie in `rust/apps`. Until an image runs they are written but not run.

| App | Shows |
| --- | --- |
| `hello` | Frame, text, buttons, `on_exit` |
| `ticker` | Background timer, topic, request, notice |
| `breaker` | Every app failure of the table, chosen with a button or over USB |
| `fetcher` | HTTPS in the background, a stream and a shared picture to the front |
| `hotspot` | Owns Wi-Fi: access point, web page, WebSocket |
| `sniffer` | The levels below TCP |
| `beacon` | Owns Bluetooth: advertise, connect, GATT |
| `gallery` | Drawing, images, QR code, frame rate |

## Order

1. RS01 to RS03, then RS05 and RS06, then RS07. RS04 follows RS11.
2. Phase 1 from RS10 on, right after RS01. RS30, RS50 to RS52 and RS84 need no VM and no badge and can start then too.
3. Phase 2 after RS03.
4. Phase 3 up to C1 and C2. RS40 can start beside it.
5. Phases 4, 5 and 6 up to C3.
6. RS71, which is C4.
7. The later stage of testing, on a badge, when the maintainer opens it.

At most two tasks run at a time, so the list shows what may start, not what has to run together. Two chains decide how long C1 takes. One is the VM: RS10, RS11, RS18, RS13, then RS15 and RS31. The other is the board: RS03, RS20, RS24, RS25. They meet in RS32, RS33 and RS34. More people do not shorten them much, so neither should wait for anything else.

I expect 35,000 to 45,000 lines of new production Rust, about 15,000 to 20,000 of them for the VM. This is a guess from the line counts in the research page, not a measurement.

## Risks

| Risk | Seen in | Answer |
| --- | --- | --- |
| Code is merged that nobody has ever run on the chip, and faults pile up | Stage 3 | Small tasks, a reviewer who compares with MicroPython's source, tests on the computer, and the emulator early |
| A choice made without measurements is wrong | RS05 to RS07 | Our own traits around TLS, radio and stack |
| Python is slow | RS04, RS73 | Accepted for the experiment. The design keeps the ways open: hot code in SRAM, frames in SRAM, more work in Rust functions |
| A bug in the VM looks like a bug in an app | RS18, RS19 | MicroPython's test suite and random programs, before the first real app |
| SRAM does not hold frame, radio, Bluetooth and TLS together | RS07 | One TLS session at a time, no high resolution while an app owns both radios, frame in PSRAM as the last way |
| TLS costs too much memory or time | RS05 | Fewer cipher suites, one handshake at a time. The chip's SHA-256 unit [does not help](kernel-stability-plan.md#not-worth-doing-now) |
| Nobody has audited the crypto we choose for this chip | RS05 | Only RustCrypto's algorithms, public test vectors (Wycheproof), and an outside review before anyone relies on it |
| The driver panics. That restarts the whole badge | RS06 | Replace what we can reach with errors, and report it upstream |
| The radio stops after days, or with Bluetooth beside Wi-Fi | RS06, RS48, RS72 | Detect it and restart the chip. If both together are not stable, allow only one at a time |
| Raw radio access is misused | RS47 | Only receiving, only with a lease and an entry in the manifest |
| The emulator cannot run Embassy | RS03 | Extend the emulator, or test drivers on a badge only until it can |
| A crate changes or stops | A pin we cannot move | Pin and vendor every crate. Keep them behind our traits in `zeniba-board` |
| `littlefs-rust` is young | RS25 | Test against the C version on random operations and power cuts. A simple store of our own is a way out |
| Builds get slow | The limits in [building](#building) | Split the crate, fewer generics and macros, dependencies out |

## After the experiment

Not planned in detail. When M4 is reached, the maintainer decides if this image replaces V1. That needs a way to bring over today's apps and the CTF, which use callbacks and V1's modules, their saved data and settings, a comparison with every behaviour of V1, and the removal of the C code.

## First assignments

1. RS01 and RS02 in one PR.
2. RS10, then RS11 and RS12.
3. RS30 beside them.
