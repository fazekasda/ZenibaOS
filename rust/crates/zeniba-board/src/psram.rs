//! The 8 MB of PSRAM on QMI chip select 1.

use embassy_rp::Peri;
use embassy_rp::clocks::clk_sys_freq;
use embassy_rp::peripherals::{CORE1, QMI_CS1};
use embassy_rp::psram::{Config, Psram};
use embassy_rp::qmi_cs1::QmiCs1;

use crate::config;

/// No PSRAM of the expected size answered.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NotFound;

/// Finds the chip, sets its timing for the present system clock and hands out
/// all of it. It can be called once, because it takes the peripherals.
///
/// Call after [`crate::clock::init`]. `_core1` shows that core 1 has not been
/// started: Embassy's PSRAM set-up does not resume a paused core when the chip
/// is missing.
pub fn init(
    qmi: Peri<'static, QMI_CS1>,
    cs: Peri<'static, config::PsramCsPin>,
    _core1: &Peri<'static, CORE1>,
) -> Result<&'static mut [u8], NotFound> {
    let timing = Config {
        clock_hz: clk_sys_freq(),
        max_mem_freq: config::PSRAM_MAX_HZ,
        ..Config::aps6404l()
    };
    let psram = Psram::new(QmiCs1::new(qmi, cs), timing).map_err(|_| NotFound)?;
    // SAFETY: the driver set up window 1 as writable memory of this size and
    // left the pin configured. Nothing else refers to the window: only this
    // function hands it out, and it consumed `QMI_CS1`, so it runs once.
    Ok(unsafe { core::slice::from_raw_parts_mut(psram.base_address(), psram.size()) })
}
