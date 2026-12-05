// SPDX-License-Identifier: Apache-2.0
// Host unit tests link against std. Firmware builds stay `no_std`.
#![cfg_attr(not(test), no_std)]

pub mod supervisor;

#[cfg(not(test))]
unsafe extern "C" {
    fn zeniba_set_led(enabled: bool);
    fn zeniba_wait_ms(duration: u32);
}

/// Entry point called by the Pico SDK after the board initializes the rear LED.
#[cfg(not(test))]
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

#[cfg(not(test))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {
        core::hint::spin_loop();
    }
}
