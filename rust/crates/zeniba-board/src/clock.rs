//! System clock and core voltage.

use core::sync::atomic::{AtomicBool, Ordering};

use embassy_rp::clocks::ClockConfig;
use embassy_rp::{Peripherals, pac};

use crate::config;

/// Set by the first call of [`init`].
static STARTED: AtomicBool = AtomicBool::new(false);

/// Raises the clock to [`config::SYS_HZ`] and hands out the peripherals.
///
/// The first thing `main` does, before core 1 starts. Order: flash timing while
/// the clock is still slow, then core voltage, then PLL and clock switch (the
/// last two inside Embassy). Panics if called twice.
pub fn init() -> Peripherals {
    // A second call leaves the flash alone and panics inside Embassy. Core 1
    // cannot be running at the first one: its peripheral comes from here.
    if !STARTED.swap(true, Ordering::AcqRel) {
        cortex_m::interrupt::free(|_| set_flash_timing());
    }

    let mut clocks = ClockConfig::crystal(config::XOSC_HZ);
    if let Some(xosc) = &mut clocks.xosc {
        xosc.sys_pll = Some(config::SYS_PLL);
    }
    clocks.core_voltage = config::CORE_VOLTAGE;
    clocks.voltage_stabilization_delay_us = Some(config::VOLTAGE_SETTLE_US);
    embassy_rp::init(embassy_rp::config::Config::new(clocks))
}

/// Flash read command without a dummy phase, limited to a slow clock.
pub(crate) const PLAIN_READ: u8 = 0x03;

/// Sets the flash clock divider that is safe at [`config::SYS_HZ`].
///
/// The boot ROM chose the read command and a divider for a slower system clock.
/// The command stays. The caller has interrupts off, and core 1 has not been
/// started.
fn set_flash_timing() {
    const FAST: u32 = config::SYS_HZ.div_ceil(config::FLASH_MAX_HZ);
    const SLOW: u32 = config::SYS_HZ.div_ceil(config::FLASH_SLOW_READ_MAX_HZ);
    let divider = if pac::QMI.mem(0).rcmd().read().prefix() == PLAIN_READ {
        SLOW
    } else {
        FAST
    } as u8;
    // As MicroPython's rp2 port.
    let mut timing = pac::qmi::regs::Timing(0);
    timing.set_cooldown(1);
    timing.set_rxdelay(divider);
    timing.set_clkdiv(divider);
    write_flash_timing(timing);
}

/// Writes the flash window's timing. Runs from SRAM, so that no instruction
/// fetch of this core is on the flash pins while it changes. The caller has
/// interrupts off, and core 1 runs nothing from flash.
#[unsafe(link_section = ".data.ram_func")]
#[inline(never)]
pub(crate) fn write_flash_timing(timing: pac::qmi::regs::Timing) {
    /// Far longer than the QMI keeps the flash selected after a transfer.
    const DESELECT_POLLS: u32 = 10_000;
    // As MicroPython's rp2 port: wait until the flash is deselected. `gpio(3)`
    // is GPIO_QSPI_SS_STATUS, offset 0x18: two USB PHY pins and SCLK come first
    // on the RP2350. At the bound the timing is written all the same: it is the
    // one that suits the raised clock.
    let mut polls = DESELECT_POLLS;
    while polls > 0 && !pac::IO_QSPI.gpio(3).status().read().outtopad() {
        polls -= 1;
    }
    pac::QMI.mem(0).timing().write_value(timing);
    // SAFETY: the start of the uncached flash window (RP2350 data sheet, address
    // map) is always mapped and readable. One read makes the timing take effect.
    unsafe {
        core::ptr::read_volatile(0x1400_0000 as *const u32);
    }
}
