//! Reset of the whole chip, and why it was reset.
//!
//! `SCB::sys_reset` is not enough: on the RP2350 it resets only the core that
//! asks. The other core would go on, and SIO spinlock 31, which the critical
//! section uses, would stay held.

use core::sync::atomic::{AtomicBool, Ordering};

use embassy_rp::pac;
use zeniba_core::Time;
pub use zeniba_core::health::reset::ResetKind;
use zeniba_core::health::reset::{Cause, classify};

use crate::watchdog;

/// Every stage of the power-on state machine, as laid out in `PSM.WDSEL`.
const PSM_ALL_STAGES: u32 = 0x01ff_ffff;

/// What a reset by the watchdog, forced or timed out, takes with it: all but
/// the processor cold reset domain, which holds the debug state.
pub(crate) fn select_stages() {
    let mut stages = pac::psm::regs::Wdsel(PSM_ALL_STAGES);
    stages.set_proc_cold(false);
    pac::PSM.wdsel().write_value(stages);
}

/// Resets the chip through the watchdog, as Embassy's
/// `Watchdog::trigger_reset` does. Works on either core, in any handler and
/// inside a critical section.
pub fn chip() -> ! {
    cortex_m::interrupt::disable();
    select_stages();
    // One write: it also leaves the pause-on-debug bits off.
    pac::WATCHDOG.ctrl().write(|w| w.set_trigger(true));
    loop {
        cortex_m::asm::nop();
    }
}

/// How long after a RESET a second one makes a double tap, V1's window.
const DOUBLE_TAP_MS: u64 = 1_000;
/// `POWMAN.CHIP_RESET.DOUBLE_TAP`, the mark of a first tap, with the password
/// of a write (RP2350 data sheet, POWMAN). A reset by the RUN pin keeps the
/// bit, power on and brown-out clear it.
const MARK: u32 = 0x5afe_0001;
/// The atomic aliases that set and clear bits.
const SET_ALIAS: usize = 0x2000;
const CLEAR_ALIAS: usize = 0x3000;

/// The mark is set and its window runs.
static OPEN: AtomicBool = AtomicBool::new(false);

fn write_mark(alias: usize) {
    let register = (pac::POWMAN.chip_reset().as_ptr() as usize + alias) as *mut u32;
    // SAFETY: an atomic alias of `CHIP_RESET`, whose other writable bit the
    // value does not name.
    unsafe { register.write_volatile(MARK) };
}

/// Why this start came about. It sets the mark of a first tap after a RESET and
/// clears it after any other start, so that a mark left by a start that failed
/// makes no double tap later.
///
/// Call once, early in `main`, after [`watchdog::arm`]. The watchdog's feeder
/// clears a set mark when its window has passed, see [`watchdog::watch`].
pub fn take_kind() -> ResetKind {
    let chip = pac::POWMAN.chip_reset().read();
    let reason = pac::WATCHDOG.reason().read();
    let kind = classify(Cause {
        timed_out: watchdog::timed_out(),
        watchdog: reason.timer() || reason.force(),
        power: chip.had_por() || chip.had_bor(),
        run_pin: chip.had_run_low(),
        mark: chip.double_tap(),
    });
    OPEN.store(kind == ResetKind::Button, Ordering::Relaxed);
    write_mark(if kind == ResetKind::Button {
        SET_ALIAS
    } else {
        CLEAR_ALIAS
    });
    kind
}

/// Clears the mark when the window of a second tap has passed. The feeder calls
/// it, an exception, so that blocking work at the start does not make the window
/// longer.
pub(crate) fn close_window(now: Time) {
    if now.0 >= DOUBLE_TAP_MS && OPEN.load(Ordering::Relaxed) {
        OPEN.store(false, Ordering::Relaxed);
        write_mark(CLEAR_ALIAS);
    }
}
