//! System clock and core voltage.

use embassy_rp::clocks::ClockConfig;
use embassy_rp::{Peripherals, pac};

use crate::config;

/// Raises the clock to [`config::SYS_HZ`] and hands out the peripherals.
///
/// The first thing `main` does. Order: flash timing while the clock is still
/// slow, then core voltage, then PLL and clock switch (the last two inside
/// Embassy). Panics if called twice.
pub fn init() -> Peripherals {
    set_flash_timing();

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
/// The command stays.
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
/// fetch of this core is on the flash pins while it changes. Core 1 must not
/// run from flash meanwhile.
#[unsafe(link_section = ".data.ram_func")]
#[inline(never)]
pub(crate) fn write_flash_timing(timing: pac::qmi::regs::Timing) {
    // Wait until the flash is deselected: the QMI has no busy flag.
    while !pac::IO_QSPI.gpio(1).status().read().outtopad() {}
    pac::QMI.mem(0).timing().write_value(timing);
    // SAFETY: the start of the uncached flash window (RP2350 data sheet, address
    // map) is always mapped and readable. One read makes the timing take effect.
    unsafe {
        core::ptr::read_volatile(0x1400_0000 as *const u32);
    }
}
