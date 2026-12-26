//! USB power, the battery voltage and the light sensor. The rules are in
//! [`zeniba_core::power`], the board's side is in DESIGN.md.

use embassy_rp::Peri;
use embassy_rp::adc::{self, Adc, Channel};
use embassy_rp::gpio::{Input, Pull};
use embassy_rp::mode::{Async, Blocking};
use embassy_rp::peripherals::ADC;
pub use zeniba_core::power::{Battery, Reading};
use zeniba_core::power::{mean, millivolts, sum};

use crate::config;
use crate::irq::Bank0;

/// The converter and the pins of the power and light readings.
pub struct Parts {
    pub adc: Peri<'static, ADC>,
    pub usb: Peri<'static, config::UsbPowerPin>,
    pub battery: Peri<'static, config::BatteryPin>,
    pub reference: Peri<'static, config::ReferencePin>,
    pub light: Peri<'static, config::LightSensorPin>,
}

/// The one owner of the converter.
pub struct Power {
    adc: Adc<'static, Blocking>,
    usb: Input<'static, Async>,
    battery: Channel<'static>,
    reference: Channel<'static>,
    light: Channel<'static>,
}

impl Power {
    /// The interrupt of the USB power pin is enabled on the core that runs
    /// this, which has to be core 0.
    pub fn new(parts: Parts) -> Self {
        Self {
            adc: Adc::new_blocking(parts.adc, adc::Config::default()),
            usb: Input::new_async(parts.usb, Bank0, Pull::None),
            battery: Channel::new_pin(parts.battery, Pull::None),
            reference: Channel::new_pin(parts.reference, Pull::None),
            light: Channel::new_pin(parts.light, Pull::None),
        }
    }

    /// Whether USB supplies power now.
    pub fn usb(&self) -> bool {
        self.usb.is_high()
    }

    /// Waits until USB power differs from `seen`, and returns it. A level that
    /// already differs ends the wait at once. A change that goes and comes back
    /// between two calls is not seen. It may change several times while a plug
    /// goes in.
    pub async fn usb_changed(&mut self, seen: bool) -> bool {
        // A wait for a level, not an edge, sees a change that came before it
        // and still holds.
        if seen {
            self.usb.wait_for_low().await;
        } else {
            self.usb.wait_for_high().await;
        }
        !seen
    }

    /// Reads USB power and the battery voltage. It blocks for 18 conversions,
    /// some 40 us.
    pub fn read(&mut self) -> Reading {
        let before = self.usb();
        let cell = convert(&mut self.adc, &mut self.battery);
        let reference = convert(&mut self.adc, &mut self.reference);
        Reading {
            // USB at either end: the voltage may be the charger's.
            usb: before || self.usb(),
            millivolts: cell
                .zip(reference)
                .and_then(|(cell, reference)| millivolts(cell, reference)),
        }
    }

    /// The light sensor, 0 to 4095, or `None` if a conversion failed. Which way
    /// it counts and what it means in lux is not known. It blocks for 9
    /// conversions.
    pub fn light(&mut self) -> Option<u16> {
        convert(&mut self.adc, &mut self.light).map(mean)
    }
}

fn convert(adc: &mut Adc<'static, Blocking>, channel: &mut Channel<'static>) -> Option<u32> {
    sum(|| adc.blocking_read(channel).ok())
}
