# ZenibaOS project brief

Research snapshot, 4 December 2026. This is input to a planning session. Hardware capabilities come from published sources. The proposed design still needs measurements on Tufty.

## Exception for an experiment

**24 December 2026.** The maintainer started the [all-Rust experiment](rust-port-plan.md) under `rust/`. It builds a second image in which all our code on the RP2350 is Rust, with its own radio driver, IP stack, executor and Python interpreter. It runs one heap for each process, does not run the apps of the original badge OS, and is compiled but not tested for now. The plan lists all the decisions. They apply to the experiment only. This brief and V1 do not change.

## What the owner has requested

- Ship on Tufty 2350 first and preserve a route to the other current-generation Badgeware devices.
- Schedule at most one worker update per minute. V1 has no battery capacity, current, runtime or estimation requirement.
- Run at least two user-authored programs in parallel. One handles the screen and input. The other handles Wi-Fi in the background for v1. Bluetooth is a later capability. Each can send information to the other.
- Let authors use a higher-level language and manage executable code and assets from their computer through USB mass storage.
- Implement the firmware in Rust. Python is the preferred language for user apps and background workers.

## Compatibility across badges

Tufty 2350 is the v1 target. Later Badger and Blinky ports will expose the same Python API. Apps declare their display requirements. A single package may supply layouts for multiple displays, and an app may require capabilities available only on Tufty. The launcher checks those requirements before launch and explains any incompatibility. Workers that use only shared services can run unchanged across the family.

For example, the clock can eventually provide a color LCD layout, an e-paper layout and a compact LED matrix layout in one package. The v1 clock needs only its Tufty layout.

## Installing apps over USB

USB disk mode follows stock BadgeOS 3.x. Open Mass Storage from the launcher or double-tap RESET. Both paths boot directly into the same exclusive disk mode. Connecting a cable during normal operation leaves the apps running. Ejecting the disk reboots into the configured ZenibaOS apps. Holding HOME/BOOT while tapping RESET remains the separate RP2350 firmware-update gesture. [Stock Mass Storage app](https://github.com/pimoroni/tufty2350/blob/v3.1.1/firmware/apps/mass_storage/__init__.py) · [Stock installation and firmware-update guide](https://github.com/pimoroni/tufty2350/tree/v3.1.1#installing-apps)

Each app lives in its own folder under `apps/` on the USB drive. For a simple foreground app, the launcher uses `main.py` as its entry point. Copying `apps/clock/main.py` and any assets, then ejecting the drive, is enough to install the test clock.

An optional manifest declares a background entry point, a discoverable service name or display requirements. A worker-only package can declare just its background entry point. A bundled app can ship both programs in one folder. The manifest format and field names are details for planning.

## First app and process lifetimes

The first test app displays a simple digital clock using the onboard RTC. Automatic time synchronization is outside the initial scope. The user can independently select a default foreground app and a default background app for boot and restart-on-wake. The default background app is optional. When selected, the OS starts it first as an independent process, then launches the foreground app. Boot ordering applies to process startup; the foreground app can start while the worker is connecting to Wi-Fi. With no default worker selected, the foreground app starts with the background slot free. If the configured worker is missing or fails during startup, release any slot it claimed and continue launching the selected foreground app. A first end-to-end test is to select the clock, reboot and see the time. This exercises the launcher, persisted settings and display without requiring a network connection. [Tufty RTC](hardware.md#power-and-sleep)

V1 has one background slot. Foreground-only and background-only apps can run independently. A package can also provide both entry points. A foreground process can spawn a worker if the slot is free. If occupied, the caller gets a busy result and can show an error or continue. The current worker keeps running.

The user and OS can stop any worker. A foreground process that successfully spawned the current worker also owns its lifecycle. Other foreground processes cannot stop it. Ownership follows the successful spawn, so opening an app from the same package does not by itself grant control. When the owning process stops, including after an exit or crash, the supervisor also stops its worker and releases the background slot. An independently started worker continues across foreground app changes.

Turning off Tufty’s display leaves the background worker and its schedule running. Explicit device sleep suspends processing until wake. To verify the distinction, blank the display across a scheduled HTTPS fetch, then check that the worker completed it while the backlight was off.

Home requests the launcher. If a Python callback is running, remember the press and open the launcher when the callback returns, before dispatching further app work. A tap during a ten-second callback can therefore take the remainder of those ten seconds to take effect. An independent worker continues during an ordinary Home transition. A callback that hangs may require a whole-badge restart.

The preferred behavior is to pause the current foreground app and resume it when the wearer returns. Pause/resume is optional for v1. A paused process is still alive, so its worker keeps running and retains the background slot. A simpler v1 fallback is to stop the foreground app on Home and apply the existing worker cleanup rule.

Only one foreground app runs at a time. Selecting a different app stops the previous one, even if it is paused in the launcher. The supervisor stops any worker owned by the outgoing app before starting the replacement. An independently launched worker keeps running.

A proposed implementation pauses the guest when a callback returns or the VM yields, retains its state in memory, and routes the screen and buttons to the launcher. Before adopting it, measure peak memory with the launcher open and a worker active. Verify that returning restores the same app state, the worker continues to make progress while its owner is paused, and pending IPC stays bounded.

## System tools

The owner requires a process manager, launcher, file browser and settings manager. Proposed implementation: make each a bundled foreground app backed by a small firmware supervisor. The supervisor owns the process table, enforces worker ownership, and starts the configured boot apps. Each tool can use the foreground slot while an independent background worker keeps running.

| Tool | Proposed first interaction |
| --- | --- |
| Launcher | Home opens the launcher. List installed apps and launch the selected entry. If the saved boot app is missing or fails to start, open the launcher. |
| Process manager | Show the active foreground and background programs, identify the worker's owner, and allow the wearer to stop it. The supervisor checks the caller and worker instance on every stop request. |
| File browser | Browse and delete the same user files exposed over USB, including whole app folders. Before deleting an app folder, prompt the wearer to stop any foreground or background process running from it. Keep the built-in launcher and recovery tools outside the deletable area. |
| Settings manager | Select the default foreground app and optional background worker separately, with a None choice for the worker. Persist both choices across resets. Manual RTC setting could live here so the clock itself stays minimal. |

## App trust and failure recovery

V1 treats installed Python apps as trusted and exposes system APIs without per-app permission grants. The supervisor still enforces the single background slot and the established worker-stop ownership rules.

An ordinary foreground exit or uncaught Python exception must leave an independently started background worker running with its existing Wi-Fi session. If the foreground app owns the worker, stopping the owner also stops the worker. If shared-heap exhaustion or an interpreter hang prevents normal recovery, a whole-badge restart is acceptable. Test the distinction by raising an exception in the foreground during a worker HTTPS exchange, first with an independent worker and then with an owned worker.

## Python compatibility

The first public release will document a small ZenibaOS Python callback API. Each process gets fresh app globals and mutable Python modules, including two entry points from the same package. Share values explicitly through IPC or a settings save and subsequent read. App callbacks must return promptly so the supervisor can dispatch input and lifecycle events. Existing Badgeware apps serve as later source-compatibility fixtures.

Python is the preferred user language. ZenibaOS should eventually run existing Badgeware apps without source edits. This is a source-level API compatibility goal: libraries can be rewritten as long as apps see the module names, calls and behavior they rely on. Running existing apps unchanged is optional for v1. Rust is the selected firmware language.

The first prototype tests whether a Rust supervisor can replace the foreground Python app while an independently launched Python worker completes an HTTPS download on the same Wi-Fi connection. Stock Tufty disables threading and uses core 1 for rendering. Upstream RP2 MicroPython threads can execute in parallel but share one VM and heap, so predictable teardown remains a prototype question. [Runtime study](runtime-storage.md)

For a later compatibility test, copy a representative existing Badgeware app and its assets onto the badge unchanged. Check its imports, drawing, button events, asset paths and exit behavior. Use any discrepancy to identify the public API behavior a replacement library needs to reproduce. [Badgeware API documentation](https://github.com/pimoroni/badgeware-docs)

## Proposed decisions for discussion

| Choice | Starting proposal | What could change it |
| --- | --- | --- |
| Hardware libraries | Evaluate Embassy on Arm Cortex-M33 and reuse Pico SDK drivers through a narrow C interface where useful. | Measure Wi-Fi reliability, display responsiveness and PSRAM behavior on retail Tufty before choosing the driver stack. See the [language study](language.md). |
| User programs | Evaluate MicroPython for editable foreground and background programs. Use existing apps as later source-compatibility tests. | Strict isolation or independent restart may require changes beyond upstream MicroPython’s shared VM. |
| Process management | Let each package declare a foreground entry point, a background entry point, or both. Track each running process independently. | The supervisor should grant the single background slot atomically. Track ownership by process instance so cleanup can only stop that instance’s child. |
| Installation | Entering USB disk mode stops user processes and disconnects Wi-Fi. The host gets exclusive access to the user volume. Eject restarts the badge with its configured boot apps. | If the boot app fails, display the error and keep USB repair accessible. Automatic app rollback is optional. |
| Display API | Expose dimensions and display capabilities. Evaluate a display-ready event for slow refreshes. | Confirm the exact capability fields when prototyping Badger and Blinky layouts. |

Raspberry Pi documents both Bluetooth Classic and BLE via BTstack on the RM2. A BLE GATT peripheral can serve a phone app, while an accessory that expects a Classic profile changes the required host stack. Raspberry Pi's BLE Wi-Fi provisioning example gives the team a reference for configuring Wi-Fi credentials over GATT. Sustained application traffic on both protocols is a separate bench test. [RM2 datasheet, software section](https://pip-assets.raspberrypi.com/categories/1216-raspberry-pi-radio-module-2/documents/RP-008943-DS-7-Radio%20Module%202%20Datasheet.pdf#page=7) · [Pico SDK provisioning example](https://github.com/raspberrypi/pico-examples/tree/master/bluetooth/ble_wifi_provisioner)

## Wireless scope

V1 joins an existing Wi-Fi network in station mode and lets a Python worker make outbound HTTPS requests. The wearer can configure Wi-Fi in a file on the USB drive. Processes also need a Python API to manage the same saved configuration. USB edits take effect on eject and reboot. At runtime, saving through the Python API persists the new settings while the current Wi-Fi session continues. A separate reconnect operation applies the saved settings immediately.

The first network test should load credentials from the file, join the network, resolve a hostname and fetch an HTTPS resource while the foreground clock keeps ticking. During a download, save a different network through the process API and verify the download completes on the original connection. Then request a reconnect and verify a new HTTPS request succeeds on the newly selected network. Test certificate verification with a correctly set RTC, an unset RTC and an invalid server certificate. Hotspot mode, lower-level networking access and Bluetooth are later goals.

## Where the cores spend their time

For a future release that enables Bluetooth alongside Wi-Fi, assess the shared radio transport. An upstream issue reports intermittent stalls on related RP2350 boards under combined Wi-Fi and BLE traffic. A proposed fix splits transfers at a 4 KiB boundary. Test the chosen revision against the Pico SDK using the same traffic and peer before committing to concurrent protocol support. This coexistence test is outside v1. [Embassy issue #7081](https://github.com/embassy-rs/embassy/issues/7081) · [Candidate fix](https://github.com/embassy-rs/embassy/pull/7689)

Core 0 services the foreground callbacks and receives button events independently of screen transfer completion. Core 1 dispatches worker callbacks. The vendor radio dispatcher can run on either core. Measure native service placement and gaps under load. A busy script, garbage collection or a blocking native callback on the radio core can still break connectivity. The first prototype should exercise a busy loop on each core and record the longest gap between radio service calls. Keep native calls interruptible or short. Using Pimoroni's C++ renderer requires disabling its optional use of core 1. Its example assets are compiled into firmware, so the project also needs an asset loader. [Badgeware C++ framework](https://github.com/pimoroni/badgeware-cpp)

Stock Tufty 3.1.1 explicitly builds MicroPython with `MICROPY_PY_THREAD` set to zero. A second Python file on the USB drive therefore cannot solve this requirement by simply calling `_thread`. Supporting Python would require changing the firmware and settling how its two programs share or isolate interpreter state. [Tufty 3.1.1 board configuration](https://github.com/pimoroni/tufty2350/blob/v3.1.1/board/mpconfigboard.h)

## Communication between apps

In v1, an independently installed foreground app can discover a running worker by a stable service name and send it a request. The worker replies to that request. Discovery leaves the existing ownership and stop rules in effect. For example, a weather worker can retain its latest reading while the dashboard is closed. When reopened, the dashboard looks up `weather` and asks for that reading. Unsolicited worker notifications are a later feature.

V1 requests and replies carry small Python values: strings, numbers, booleans, lists and dictionaries. For example, a dashboard can request `"latest"` and receive `{"temperature_c": 22.4}`. Binary payloads are outside v1. Set the maximum encoded message size after measuring memory use on Tufty.

Proposed transport: use bounded queues in SRAM and copy small payloads. Match each reply to its request ID and report unavailable services, busy queues and timeouts to the caller. If a worker stops and another instance registers the same name, end outstanding requests to the old instance so stale replies cannot reach a new session.

## What the hardware budget buys

A single full-resolution 320 × 240 RGB565 framebuffer occupies 150 KiB. Two occupy 300 KiB, leaving 220 KiB of the chip's 520 KiB SRAM before accounting for stacks, drivers, queues, radio buffers or guests. Starting at 160 × 120 reduces one such buffer to 37.5 KiB. A renderer using RGBA8888 doubles each figure. The 8 MB external PSRAM gives room for assets and guest heaps, but its bandwidth and interaction with flash operations need measurement. Record peak internal and external memory separately. [Board framework and pixel formats](https://github.com/pimoroni/badgeware-cpp) · [RP2350 specifications](https://www.raspberrypi.com/products/rp2350/)

Treat the 16 MB flash as a shared budget for firmware, radio blobs, app code, assets, filesystem metadata and any recovery copies. The accepted v1 recovery path lets the wearer fix a broken app over USB. Budget for a built-in error screen and disk-mode entry. A previous-version app slot is optional. Pimoroni's stock 3.x disk-mode workflow and its 4.0 IDE preview use different storage interfaces. The preview explicitly moved to LittleFS and removed MSC. Use the 3.x behavior as the installation reference. [Stock installation instructions](https://github.com/pimoroni/tufty2350/tree/v3.1.1#installing-apps) · [IDE preview release](https://github.com/pimoroni/tufty2350/releases/tag/v4.0.0-ide.2)

## First prototype on retail Tufty

Start the independent worker and begin an HTTPS download. While the response is still arriving, replace the foreground clock with a second Python app. Pass when the replacement responds to input and the original worker completes that same request with the expected content. Record the worker instance, request count and Wi-Fi link events across the switch to detect a silent restart, retry or reconnection.

## Evidence to take into planning

| Question to settle on physical Tufty | Demonstration and measurements |
| --- | --- |
| Can the display and RM2 run together at the rated MCU clock? | Bring up the panel, buttons and PSRAM. Join an existing network and exchange internet traffic over Wi-Fi while drawing. Record pin, PIO, DMA and IRQ allocations, reconnect behavior, frame times and button-to-display latency. |
| Do two user programs actually progress independently? | Run two CPU-bound guests. Timestamp progress on both cores during the same interval. Saturate IPC, force a VM allocation failure and request Home during a long callback. Record radio-service gaps, queue high-water marks and recovery behavior. |
| Can the foreground start after a worker failure? | Select the clock for boot. Test with a missing default worker and again with one that raises a startup exception. In both cases verify the clock appears and a new worker can claim the slot. |
| Can the wearer delete an app with a running worker? | Attempt to delete its folder while the worker runs. Cancel and verify both remain intact. Stop the worker, delete the folder and verify that the launcher and USB recovery still work. |
| Is the USB installation contract recoverable? | Copy, rename and delete files from the intended desktop OS. Eject cleanly, disconnect mid-copy, interrupt flash writes and install a broken script. Verify the configured app starts after a good edit. After a broken edit, check that the error is readable, disk mode remains reachable and a corrected copy boots. |
| Does the porting boundary hold? | Put a small app that uses buttons and text through a redraw-on-demand e-paper model and a sparse LED layout. Verify the app can wait for display readiness while the worker continues. |

## Deferred compatibility decision

After the first prototype, select existing Badgeware apps to run unchanged as API compatibility tests.
