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

#[cfg(all(not(test), not(feature = "panic_record")))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {
        core::hint::spin_loop();
    }
}

#[cfg(all(not(test), feature = "panic_record"))]
mod panic_record;
