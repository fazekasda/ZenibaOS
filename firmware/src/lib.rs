// SPDX-License-Identifier: Apache-2.0
#![no_std]

use core::panic::PanicInfo;

unsafe extern "C" {
    fn zeniba_set_led(enabled: bool);
    fn zeniba_wait_ms(duration: u32);
}

/// Entry point called by the Pico SDK after the board initializes the rear LED.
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

#[panic_handler]
fn panic(_: &PanicInfo<'_>) -> ! {
    loop {
        core::hint::spin_loop();
    }
}
