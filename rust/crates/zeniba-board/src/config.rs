//! Pins and fixed values of the Tufty 2350, each with its source.

use embassy_rp::clocks::{CoreVoltage, PllConfig};
use embassy_rp::peripherals;

// Pins: the pin map in docs/hardware.md, which is verified from the vendor's
// board files.

/// PSRAM chip select, QMI CS1.
pub type PsramCsPin = peripherals::PIN_8;

// Buttons, active low with the internal pull-up.
pub type ButtonDownPin = peripherals::PIN_6;
pub type ButtonAPin = peripherals::PIN_7;
pub type ButtonBPin = peripherals::PIN_9;
pub type ButtonCPin = peripherals::PIN_10;
pub type ButtonUpPin = peripherals::PIN_11;
pub type ButtonHomePin = peripherals::PIN_22;
/// The same pins as numbers, in the order of the buttons: down, up, C, B, A,
/// Home.
pub const BUTTON_PINS: [usize; 6] = [6, 11, 10, 9, 7, 22];

// ST7789 on an 8-bit parallel bus.
pub type BacklightPin = peripherals::PIN_26;
pub type BacklightSlice = peripherals::PWM_SLICE5;
pub type LcdCsPin = peripherals::PIN_27;
pub type LcdDcPin = peripherals::PIN_28;
/// Tearing signal of the panel.
pub type LcdTePin = peripherals::PIN_21;
/// Write strobe.
pub type LcdWrPin = peripherals::PIN_30;
/// Read strobe, held high.
pub type LcdRdPin = peripherals::PIN_31;
pub type LcdD0Pin = peripherals::PIN_32;
pub type LcdD1Pin = peripherals::PIN_33;
pub type LcdD2Pin = peripherals::PIN_34;
pub type LcdD3Pin = peripherals::PIN_35;
pub type LcdD4Pin = peripherals::PIN_36;
pub type LcdD5Pin = peripherals::PIN_37;
pub type LcdD6Pin = peripherals::PIN_38;
pub type LcdD7Pin = peripherals::PIN_39;
/// Its PIO block. The data pins need the window from GPIO16, so the radio gets
/// another block.
pub type LcdPio = peripherals::PIO1;
pub type LcdDma = peripherals::DMA_CH0;

/// Switched rail of the panel and the I2C devices, high is on.
pub type PowerEnPin = peripherals::PIN_41;

// I2C0: the clock chip and the sensor connector.
pub type SdaPin = peripherals::PIN_4;
pub type SclPin = peripherals::PIN_5;

// Rear white LEDs CL0 to CL3, on PWM slices 0 and 1.
pub type Light0Pin = peripherals::PIN_0;
pub type Light1Pin = peripherals::PIN_1;
pub type Light2Pin = peripherals::PIN_2;
pub type Light3Pin = peripherals::PIN_3;

/// VBUS detect, high while USB supplies power. It has no pull.
pub type UsbPowerPin = peripherals::PIN_12;
/// The cell through a divider by two, ADC channel 0.
pub type BatteryPin = peripherals::PIN_40;
/// A 1.1 V reference, ADC channel 2.
pub type ReferencePin = peripherals::PIN_42;
/// Phototransistor, ADC channel 3.
pub type LightSensorPin = peripherals::PIN_43;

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

/// Stack of core 1, which TLS and library jobs will use. `memory.x` places it
/// and checks the size.
pub const CORE1_STACK_BYTES: usize = 16 * 1024;

/// Raspberry Pi's vendor ID and its ID for a Pico SDK serial port. The stock
/// firmware's ID would claim that this is MicroPython.
pub const USB_VID: u16 = 0x2e8a;
pub const USB_PID: u16 = 0x000a;

/// Time from the rail coming on to the first command, docs/hardware.md
/// "Bring-up checklist".
pub const POWER_SETTLE_MS: u64 = 50;

/// PIO clock limit of the panel writes, the cap of the vendor driver. Two PIO
/// cycles send one byte. At 250 MHz that is 48 ns a byte, under the 66 ns that the
/// data sheet gives as the shortest write cycle, see DESIGN.md.
pub const LCD_PIO_MAX_HZ: u32 = 44_000_000;

/// The lowest backlight level of the vendor driver. Below about 11% duty some
/// boards stay dark, docs/hardware.md "Display".
pub const BACKLIGHT_MIN_DUTY: u16 = 8192;

/// The I2C clock, the most that the clock chip takes.
pub const I2C_HZ: u32 = 400_000;

/// Time limit for one part of an I2C transfer, V1's. Nine bytes take about
/// 230 us.
pub const I2C_TIMEOUT_MS: u64 = 5;
