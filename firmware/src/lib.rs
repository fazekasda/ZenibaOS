// SPDX-License-Identifier: Apache-2.0
// Host unit tests link against std. Firmware builds stay `no_std`.
#![cfg_attr(not(test), no_std)]

pub mod runtime;
pub mod supervisor;

// The native network service. Opt-in: the `net_native` feature gates the
// module registry that N04b fills with the C/Rust ABI records.
#[cfg(feature = "net_native")]
pub mod net;

// The LED bring-up image. The threaded MicroPython experiment builds with the
// `vm` feature instead: MicroPython owns `main` and calls the supervisor
// through the `zeniba_sv_*` functions in `runtime`.
#[cfg(not(any(test, feature = "vm")))]
unsafe extern "C" {
    fn zeniba_set_led(enabled: bool);
    fn zeniba_wait_ms(duration: u32);
}

/// Entry point called by the Pico SDK after the board initializes the rear LED.
#[cfg(not(any(test, feature = "vm")))]
#[unsafe(no_mangle)]
pub extern "C" fn zeniba_main() -> ! {
    loop {
        // SAFETY: the board adapter initializes and exclusively owns this GPIO.
        unsafe {
            zeniba_set_led(true);
            zeniba_wait_ms(250);
            zeniba_set_led(false);
            zeniba_wait_ms(750);
        }
    }
}

#[cfg(all(not(test), target_os = "none"))]
unsafe extern "C" {
    fn zeniba_panic_reboot(file_id: u32, line: u16) -> !;
}

#[cfg(not(test))]
#[panic_handler]
fn panic(info: &core::panic::PanicInfo<'_>) -> ! {
    #[cfg(target_os = "none")]
    {
        use core::sync::atomic::{AtomicBool, Ordering};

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
            // SAFETY: this firmware adapter takes plain diagnostic values
            // and terminates execution through a board reset.
            unsafe { zeniba_panic_reboot(file_id, line) }
        }
    }
    let _ = info;
    loop {
        core::hint::spin_loop();
    }
}

#[cfg(all(not(test), feature = "panic_test", target_os = "none"))]
#[unsafe(no_mangle)]
pub extern "C" fn zeniba_panic_test_inject() -> ! {
    panic!("K11 injected panic");
}
