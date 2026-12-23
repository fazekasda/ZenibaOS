// SPDX-License-Identifier: Apache-2.0
//! K11: the panic handler of the native network images. It stores the place of
//! the panic in watchdog scratch registers and reboots the badge
//! (docs/panic-recovery.md). Every other build keeps the handler in `lib.rs`.

use core::sync::atomic::{AtomicBool, Ordering};

unsafe extern "C" {
    fn zeniba_panic_reboot(file_id: u32, line: u16) -> !;
}

#[panic_handler]
fn panic(info: &core::panic::PanicInfo<'_>) -> ! {
    // An interrupt that panics on this core before the reboot would find
    // PANICKING set and wait below for ever.
    #[cfg(target_arch = "arm")]
    // SAFETY: masks interrupts on a core that never returns from here.
    unsafe {
        core::arch::asm!("cpsid i", options(nostack, preserves_flags));
    }
    // The first core owns the record even if both cores panic.
    static PANICKING: AtomicBool = AtomicBool::new(false);
    if !PANICKING.swap(true, Ordering::Relaxed) {
        let (file_id, line) = info.location().map_or((0, 0), |location| {
            // A fixed-size diagnostic with no message or runtime data.
            let file_id = location.file().bytes().fold(0x811c9dc5u32, |hash, byte| {
                (hash ^ u32::from(byte)).wrapping_mul(0x01000193)
            });
            (file_id, location.line().min(u32::from(u16::MAX)) as u16)
        });
        // SAFETY: the C adapter takes plain diagnostic values and ends
        // execution through a board reset.
        unsafe { zeniba_panic_reboot(file_id, line) }
    }
    loop {
        core::hint::spin_loop();
    }
}

/// The fault of the K11 bench image. No shipped build enables `panic_test`.
#[cfg(feature = "panic_test")]
#[unsafe(no_mangle)]
pub extern "C" fn zeniba_panic_test_inject() -> ! {
    panic!("K11 injected panic");
}
