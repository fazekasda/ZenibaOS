# Rust panic recovery on Tufty 2350

Panic recovery is part of the native network images only
(`tufty2350-netnative`, `-netnative-full`, `-ctf` and their test images). Their
Rust library has the `panic_record` feature, and `experiment/netnative/panic/`
holds the C side. Every other image, V1 included, keeps the handler that loops
until RESET: V1 is the rollback image and its digest is pinned.

When Rust panics in one of those images, the first core to enter the handler records its core number
and source location and forces an immediate watchdog reboot into flash. The
handler uses a fixed-size record and performs no allocation, console I/O,
or filesystem access. It can run when a supervisor or runtime lock is held.

The record occupies watchdog scratch words 5–7. The pinned RP2 port documents
that these words survive a watchdog reboot with a zero program counter. The
record borrows those words from `machine.mem_backup` on a fatal panic.
The shutdown cover keeps its own scratch words 0–1. Early boot validates the
record and the watchdog reset reason, consumes the retained words, and clears
the double-tap flag on panic recovery so the reboot follows normal startup.

The MicroPython runtime prints one line such as
`Rust panic on core 0 (file 81234567, line 4321)` at VM startup. USB CDC may
still be connecting at that point. The same record is available through
`_zeniba.last_panic()` as `(core, file_id, line)`, or `None` if this hardware
boot did not recover a panic. It remains readable through MicroPython soft
resets and disappears on the next ordinary hardware boot. The C accessor
`zeniba_panic_report()` returns the same fields for firmware consumers.
`file_id` is the 32-bit FNV-1a hash of the Rust compiler's source path
(`PanicInfo::location().file()`). Use the exact build's source paths to map it.
The record carries only the location and core.

## A panic at every boot

The badge then reboots again and again. Each boot prints the record of the one
before. Holding C while the badge starts opens recovery, which starts no saved
app or worker, so a panic that a saved app triggers stops there. A panic in the
runtime itself also hits recovery, because recovery runs the runtime too. Then
use BOOTSEL to flash another image. A RESET press clears the scratch registers,
so the next boot reports nothing.

## Verification

Run the host register simulation and build the dedicated bench image:

```sh
nix build .#checks.x86_64-linux.panic-recovery-tests
nix build .#tufty2350-netnative-test-panic
```

The host check exercises the real C record writer and boot reader against
simulated RP2350 registers. It checks both core IDs, reset mode, record
consumption, repeat reads, a timer reset and a damaged record.

The bench image is `result/zenibaos-netnative-test-panic.uf2`. The
`netnative-service-link` check builds it and checks that the native and stuck-shutdown images have no
injector. `netnative-full-service-link` checks the same on the full and CTF images. On an authorized
retail Tufty test, reach the REPL over USB serial and confirm
`__import__("_zeniba").last_panic() is None` on a normal boot. Run
`__import__("_zeniba_panic_test").inject()`. Expect USB serial to disconnect
and the badge to boot normally. Reconnect and call
`__import__("_zeniba").last_panic()`. Expect a tuple with core 0 and the
source location of `zeniba_panic_test_inject` in
`firmware/src/panic_record.rs`.
Read it after a MicroPython soft reset, then press RESET once and verify
that a normal hardware boot returns `None`. Record the image revision, tuple,
and observed boot behavior. The test injector is compiled only into this
bench image.

The retail Tufty run has not happened.
