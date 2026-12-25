//! Reset of the whole chip.
//!
//! `SCB::sys_reset` is not enough: on the RP2350 it resets only the core that
//! asks. The other core would go on, and SIO spinlock 31, which the critical
//! section uses, would stay held.

use embassy_rp::pac;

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
