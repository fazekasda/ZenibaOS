# ZenibaOS v1 architecture

ZenibaOS runs one foreground Python app and one optional Python worker on a Tufty 2350. A Rust supervisor manages their lifetimes. The device owns the Wi-Fi association. Each process owns its Python modules and its outstanding operations. Replacing the clock while an independent worker is halfway through an HTTPS response must leave the worker reading the next byte of that same response.

This is the implementation design. The repository currently builds an LED bring-up image. Product decisions are in the [project brief](project-brief.md), runtime evidence and alternatives in the [architecture research](architecture-research.md), and the first hardware experiment in the [prototype plan](prototype-plan.md).

## Execution and ownership

Start with the Tufty 3.1.1 board integration, threaded RP2 MicroPython, and a Rust static library linked through the Pico SDK. Disable core 1 rendering. Use one persistent dispatch loop per core. Core 0 runs the supervisor, shell and foreground callbacks. Core 1 dispatches worker callbacks and waits for work when the slot is empty. The loops share the VM and garbage collector. Native radio servicing initially follows the vendor port's PendSV path, which can run on either core. Adding an RTOS would still leave import scoping, callback cancellation and ownership to the runtime. Revisit native scheduling if instrumentation identifies a missed service deadline. [Scheduling evidence](architecture-research.md#native-io-memory-and-power)

| Component | Owns | Interface |
| --- | --- | --- |
| Rust supervisor | Slot reservations, instance IDs, parent relationships, pending Home, service registry and request deadlines | Serializes lifecycle commands on core 0. Sends work to each dispatcher and consumes acknowledgements. |
| C runtime adapter | Protected Python calls, thread-local active instance, per-instance import dictionaries and GC roots | Accepts a launch, event or stop. Returns an ordinary status and bounded error details to Rust. Python exceptions must land in C before control returns to Rust. [Message contract](supervisor.md) |
| Native services | Display, buttons, RTC, timers, storage, wireless association, TLS transfers | Each service owns its hardware and issues generation-checked handles. IRQs record work. Guest code runs only in its dispatcher. |
| Board adapter | Tufty pin map, clocks, PSRAM setup, PIO/DMA and IRQ allocation, sleep and reset gestures | Exposes display capabilities, input events and power transitions. Later board ports implement the same service interfaces. |
| Firmware shell | Launcher, process manager, settings, file browser and recovery screen | Uses supervisor commands for launch, stop, deletion and settings changes. Shell and recovery assets ship in firmware. |

The runtime must never invoke guest code while holding a supervisor or service lock. Native completions include the destination slot, generation and operation ID. A late interrupt or socket callback from a stopped instance can then release native resources without delivering data to the replacement.

## Loading a Python process

The user volume holds folders under `apps/`. A lone `main.py` is a foreground package. Use an optional declarative `app.json` for foreground and worker entry paths, a worker service name, and required display capabilities. A worker-only package specifies just the worker entry. Read metadata without executing Python. Reject invalid paths, oversized metadata and unsupported requirements per package so other apps remain launchable.

Create a new execution context for **each process instance**, including a worker launched from the same package as its foreground app. Bind relative file access to the package root and keep each instance's app globals, loaded Python modules and callback registrations in its own context. The same source file can therefore produce two distinct module objects. Assigning to `settings.units` in the dashboard changes only the dashboard. The worker can receive the value over IPC or explicitly read a saved setting.

Implement this in the port's import and file-resolution paths. Resolve an app-local module against the active instance on its executing thread, insert it into that instance's cache before evaluating it to support circular imports, and roll back the cache entry on failure. Route relative imports and nested imports through the same resolver. Expose firmware services through context-aware bindings. Share immutable code and constants where supported. Mutable Python library state visible to apps must follow the same per-instance rule. Avoid switching a global working directory or temporarily replacing the VM-wide import table across concurrent callbacks. Scope supported imports, filesystem functions and callback registration to the documented v1 API. This is a trusted-app programming model with a shared heap. Exhaustion can still require a device restart.

Use the same-package isolation fixture early. Give both processes the same helper with a mutable list, append different values, replace the foreground, and read the worker's list again. In a second fixture, use two packages with identically named helpers and assets. Repeat under GC and during a network transfer. If the port cannot support these semantics safely, evaluate separate interpreter contexts with independently rooted heaps and measure their memory cost before expanding the app API.

## Dispatch and teardown

A proposed minimal Python interface has two entry points, `start(ctx)` and `on_event(ctx, event)`. Module initialization and both callbacks must return promptly. The clock reads the RTC, draws, and arms a timer for the next visible time change. The worker arms a 60-second periodic timer. On its tick it submits a web request, returns, and receives data or a terminal error through subsequent events. Each process handles one callback at a time. Native operations have deadlines and bounded buffers. Cleanup belongs to the supervisor even if Python raises before registering an exit handler.

| Transition | Required behavior |
| --- | --- |
| Boot or restart after sleep | Check recovery gestures first. Reserve and start the configured independent worker, if any, then dispatch the foreground without waiting for association or HTTPS. Release the worker slot on startup failure. Show a foreground startup error in the firmware shell. |
| Foreground spawns worker | Atomically claim the slot and record the caller's instance as owner. An occupied slot returns busy. Discovery of an existing worker grants request access only. |
| Home during callback | Latch the press even if released immediately. At callback return, give Home precedence over the next app event. Route display and input to the shell. Prefer retaining the paused app while memory permits. It still owns its child. If the retained-state prototype exceeds the memory budget, ship stop-on-Home and apply normal cleanup. |
| Replace, exit or ordinary exception | Mark the instance stopping and reject new work. Stop its owned worker if present. Let active callbacks return, cancel timers and transfers, unregister services and settle pending requests. Wait for native cancellation acknowledgement or detach the old generation safely, release roots and then free the slot. An independent worker continues. |
| Worker stop | The wearer, OS or successful spawning instance may stop the worker. Use the same teardown sequence and release only that worker's network handles. A hung callback may require a whole-badge restart. |
| Display blank or explicit sleep | Blanking disables visible output while worker timers continue. Explicit sleep quiesces I/O and suspends processing. Wake starts the saved defaults with new instance IDs. |

Use bounded SRAM queues for cross-core requests and replies. Encode strings, numbers, booleans, lists and dictionaries by value with byte and nesting limits. Reject cycles. Match each reply to both instances and the request ID. Report busy, missing service, timeout and peer termination distinctly. Reserve room to deliver terminal status, or store it directly on the outstanding operation. A paused foreground accumulates at most its configured operation count. Coalesce redraws and timer ticks. Latch Home separately so queue saturation cannot discard it.

## Network and default workload

Use the vendor CYW43, lwIP and TLS integration behind one network service. Maintain association independently of guest lifetime. Save network edits to the USB-visible configuration file through the storage service. Report success after flushing the write. Keep the active credentials until explicit reconnect or reboot. On an invalid configuration, keep the clock and settings UI available. Verify the server hostname and certificate chain using the RTC and configured trust roots. Surface clock and validation failures to the worker.

For the reference worker, schedule an outbound HTTPS update once per minute using a monotonic timer. Keep at most one update in flight. A missed tick is coalesced and the next eligible tick requests current data. This is a proposed default for periodic updates. Apps that send non-idempotent data must define their own retry semantics. The service must not silently replay a submitted update. Stream larger responses through bounded chunks with backpressure. Keep the endpoint, HTTP method and payload in the worker. During explicit reconnect, complete affected requests with a connection error. [Wireless requirements](project-brief.md#wireless-scope)

## Storage, recovery and display

Use three flash regions sized against the linked image and package needs. Firmware includes the radio blobs, shell and recovery assets. A public FAT volume holds apps, assets and the editable Wi-Fi configuration. A private littlefs volume holds boot selections and OS state. Replace private settings atomically. An interrupted update to the public FAT may need repair over USB. If it cannot mount, show a firmware error and offer disk mode. Formatting requires a separate user action.

The launcher command and double-tap RESET both reboot into exclusive mass storage. In that boot, leave guests and Wi-Fi stopped, give the host the public partition only, and check the full byte range of every block request. Flush acknowledged writes according to the device's advertised caching policy. Eject reboots into normal mode. Plugging in a cable during normal use only supplies power unless disk mode is requested. HOME/BOOT plus RESET remains the firmware-update gesture. In normal mode, the file browser obtains confirmation before stopping users of a package and deleting it. Serialize deletion with launch so a new instance cannot claim the folder halfway through removal.

Reserve internal SRAM first for stacks, interrupts, queues, radio buffers and display transfer buffers. Start with one 160 × 120 RGB565 surface (37.5 KiB) and pixel doubling. Present through SRAM-backed transfers and return display readiness asynchronously. This interface also accommodates e-paper refresh and an LED matrix. Place the GC heap and bounded decoded assets in PSRAM. Flash and PSRAM share the QMI controller. Centralize flash writes, stage source data in SRAM, park cores and quiesce affected DMA through the port's flash-safe path, then restore cache and PSRAM access before resuming. Verify this path during a live settings save and download. [Hardware and memory evidence](hardware.md)

## Power estimate

Budget ten screen-on hours at the user-visible 50% brightness setting with **600 scheduled web updates**. A nominal 1,000 mAh battery allows **100 mA average at the battery** over ten hours. With an illustrative 900 mAh usable capacity, the budget becomes 90 mA. These figures are design ceilings. Runtime depends chiefly on whole-board current with the lit display and associated radio, plus the incremental charge for each update.

For a first estimate, take the baseline battery current in mA with the clock displayed and radio associated between requests. Add the extra charge per update in mA·s divided by 60 s. Divide usable mAh by that average current to estimate hours. For example, an update drawing 60 mA above baseline for two seconds adds 2 mA to the average. The example uses hypothetical current and duration. The current design does not assume another fourteen hours of operation. Brightness mapping, signal strength, payload and radio power-save policy remain inputs to the estimate. [Board power reference](hardware.md#power-and-sleep)

## Delivery and decision gates

1. **Repeatable reference image.** Pin the board, MicroPython fork, SDK and dependencies in Nix. Keep Cargo and CMake entry points. Compare the image, link map, pin map and peripheral allocation with the vendor reference before starting the runtime experiment.
2. **Prove process lifetime first.** Demonstrate both cores executing Python, private modules for a same-package pair, and a foreground switch during a paced HTTPS response. The replacement handles input before the final byte. The original worker ID, association and server request survive, and the digest matches. Repeat with a foreground exception, owner termination, full queues, late completions and repeated replacement under GC. Record memory peaks separately for SRAM and PSRAM.
3. **Ship the shell and install path.** Exercise all four tools, boot with either default missing, blank the display across a fetch, and test repair after a malformed package, interrupted copy and host format. Demonstrate that private settings survive formatting the public volume. Choose pause-on-Home if peak memory and queued events remain bounded with the launcher open.
4. **Characterize the board.** Record radio service gaps, callback duration, button-to-pixel latency, display transfer time and flash-write interruptions under load. The power estimate is sufficient for architecture planning. An eventual runtime claim needs whole-board evidence. Existing Badgeware compatibility fixtures, Bluetooth and additional display boards follow the Tufty lifecycle proof.
