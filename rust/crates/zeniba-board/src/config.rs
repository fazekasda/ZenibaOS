//! Pins and fixed values of the Tufty 2350, each with its source.

use embassy_rp::clocks::{CoreVoltage, PllConfig};
use embassy_rp::peripherals;

/// PSRAM chip select, QMI CS1. Pin map in docs/hardware.md.
pub type PsramCsPin = peripherals::PIN_8;

/// Crystal of the RP2350 reference design.
pub const XOSC_HZ: u32 = 12_000_000;

/// System clock of the badge firmware, docs/hardware.md "Clocks and voltage".
pub const SYS_HZ: u32 = 250_000_000;

/// Core voltage for [`SYS_HZ`], same table.
pub const CORE_VOLTAGE: CoreVoltage = CoreVoltage::V1_20;

/// 12 MHz * 125 / 6 = [`SYS_HZ`], as `PLL_SYS_*` in the vendor board header
/// `pimoroni_tufty2350.h`.
pub const SYS_PLL: PllConfig = PllConfig {
    refdiv: 1,
    fbdiv: 125,
    post_div1: 6,
    post_div2: 1,
};

/// Time for the core voltage to settle. Embassy counts it in cycles of the ring
/// oscillator, whose real frequency it does not know, so this is generous.
pub const VOLTAGE_SETTLE_US: u32 = 10_000;

/// Flash clock limit for the quad, dual and fast read commands. The firmware of
/// the badge runs the flash at [`SYS_HZ`] / 2.
pub const FLASH_MAX_HZ: u32 = 133_000_000;

/// Flash clock limit for the plain read command `0x03`, from the W25Q128JV data
/// sheet.
pub const FLASH_SLOW_READ_MAX_HZ: u32 = 50_000_000;

/// PSRAM clock limit, APS6404L data sheet and docs/hardware.md.
pub const PSRAM_MAX_HZ: u32 = 133_000_000;

/// Stack of core 1. RS20 sets the final stack limits.
pub const CORE1_STACK_BYTES: usize = 8 * 1024;

/// Raspberry Pi's vendor ID and its ID for a Pico SDK serial port. The stock
/// firmware's ID would claim that this is MicroPython.
pub const USB_VID: u16 = 0x2e8a;
pub const USB_PID: u16 = 0x000a;
