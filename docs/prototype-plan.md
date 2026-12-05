# First Tufty prototype

## Question and acceptance test

Can a Rust supervisor replace the foreground Python app on a retail Tufty 2350 while an independent Python worker finishes an in-flight HTTPS request? The replacement must respond to a button, the downloaded bytes must match a known digest, and the worker instance, Wi-Fi association and original request must survive the switch. [Agreed project brief](project-brief.md#first-prototype-on-retail-tufty)

## Build approach

Start from Pimoroni's Tufty 3.1.1 board configuration. For this experiment, link a Rust supervisor as a static library into the Pico SDK and MicroPython build. The vendor build already brings up the panel, PSRAM, RTC and RM2 together. Keeping those drivers gives the experiment one major unknown: managing two Python programs in a shared VM. This is a proposed integration path. Embassy remains an option for subsequent driver work. [Language comparison](language.md#sdk-interop) · [Tufty board configuration](https://github.com/pimoroni/tufty2350/tree/v3.1.1/board)

Keep the supervisor's process identities, ownership and transition logic in Rust. Let the MicroPython port own its VM, garbage collector and thread launch. A small C adapter invokes Python under a protected call and returns ordinary status values to Rust. Catch MicroPython's non-local exception returns inside the adapter so they cannot skip Rust stack frames. Use one hardware owner for each IRQ, DMA channel and PIO state machine. [Runtime evidence](runtime-storage.md#micropython-on-two-cores)

## Implementation order

1. **Establish a repeatable reference build.** Record the compiler versions and exact MicroPython, SDK and board commits. Build the retail Tufty UF2 and retain the ELF and link map. On a badge with the wearer's files backed up, verify display, buttons, RTC and Wi-Fi with the reference build. This gives later failures a comparison point.
2. **Free core 1 and prove the Rust boundary.** Disable dual-core PicoVector rendering, enable the RP2 threaded port and call a small Rust supervisor through the board adapter. Run one bounded Python callback on each core and log its core and process ID. Exercise allocation and collection on both cores. Check the link map for internal SRAM use and measure remaining heap and stack headroom.
3. **Implement one foreground slot and one background slot.** For the experiment use two small foreground apps with bounded event callbacks. Deliver Home or a test button to the supervisor between callbacks. On replacement, invalidate the old instance, unregister its callbacks and release its resources. Keep worker-owned modules and handles alive. A VM-wide soft reset or clearing the global module table would invalidate the independence test. Repeat replacements during allocations and record heap growth. Test private imports with foreground and worker entry points from the same package. Mutate the same helper module independently on both cores. Replace the foreground during GC and verify that the worker retains its value and the new foreground starts fresh. A pending Home takes effect when the callback returns.
4. **Exercise a real transfer.** Start the independent worker first. Have it stream a known response from a controlled HTTPS endpoint with certificate verification enabled and the RTC set. Pace the response at the endpoint so there is time to switch apps after the first chunk. Use a request identifier visible to both worker and server, count bytes and compute the digest incrementally. Avoid buffering the whole response in SRAM.
5. **Run the acceptance test and controls.** Collect the observations below. Use the existing install path while testing. The full launcher, settings UI, file browser and custom disk mode can follow the lifecycle result.

## Evidence to collect

| Scenario | Passing observation |
| --- | --- |
| Replace foreground during download | First response bytes arrive before replacement. The new app handles input before the final bytes arrive. The same worker completes the correct digest with one server request and no link loss. |
| Foreground raises an ordinary exception | The error reaches the supervisor. The independent worker completes as above and another foreground app can start. |
| Replace the owner of a spawned worker | The child stops, its socket and service registration are released, and a new worker can claim the slot. |
| Worker fails at boot | The configured clock starts and another worker can claim the background slot. |

Capture board revision if identifiable, clock settings, firmware commit, a single monotonic event timeline, request count, digest and memory high-water marks. Keep credentials out of logs. Report which checks were executed on retail hardware.

## Decision after the experiment

If the transfer and lifecycle controls pass, build the v1 shell and storage workflow against the same supervisor interface. If the UI stalls during HTTPS, measure where the threaded port, TLS or radio polling holds execution before changing stacks. If ordinary foreground teardown disrupts the worker, inspect shared modules, pending callbacks and socket ownership first. Reconsider the interpreter integration if the required independent lifetime cannot be demonstrated. App compatibility fixtures, Bluetooth and other boards follow the v1 prototype.
