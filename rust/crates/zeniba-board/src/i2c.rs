//! The I2C bus of the clock chip and the sensor connector: I2C0 on GPIO4 and
//! GPIO5, behind the rail of the panel. DESIGN.md says how a transfer is
//! bounded and what a stuck line does.

use embassy_rp::i2c::{self, AbortReason, I2c};
use embassy_rp::mode::Async;
use embassy_rp::peripherals::I2C0;
use embassy_rp::time::Hertz;
use embassy_rp::{Peri, bind_interrupts};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::mutex::Mutex;
use embassy_time::Duration;
use static_cell::StaticCell;
pub use zeniba_core::Time;
pub use zeniba_core::calendar::{Local, Offset, SystemClock, Utc};
use zeniba_core::i2c::CLOCK_ADDRESS;
pub use zeniba_core::i2c::{Address, BusError};
use zeniba_core::pcf85063a::ClockBus;
pub use zeniba_core::pcf85063a::{Clock, ClockError};

use crate::config;
use crate::panel::Rail;

bind_interrupts!(struct Irqs {
    I2C0_IRQ => i2c::InterruptHandler<I2C0>;
});

type Driver = Mutex<CriticalSectionRawMutex, I2c<'static, Async>>;

static BUS: StaticCell<Driver> = StaticCell::new();

/// The peripheral and pins of the bus.
pub struct Parts {
    pub i2c: Peri<'static, I2C0>,
    pub sda: Peri<'static, config::SdaPin>,
    pub scl: Peri<'static, config::SclPin>,
}

/// The bus for everything but the clock chip. Copies share one bus, and their
/// transfers happen one after the other.
#[derive(Clone, Copy)]
pub struct Bus(&'static Driver);

/// The way to the clock chip, and to nothing else.
pub struct ClockPort(&'static Driver);

/// Starts the bus. The [`Rail`] shows that the devices have power and have had
/// their time to start. The interrupt is enabled on the core that runs this.
pub fn start(parts: Parts, _rail: Rail) -> (Bus, ClockPort) {
    let mut settings = i2c::Config::default();
    settings.frequency = Hertz(config::I2C_HZ);
    settings.timeout = Duration::from_millis(config::I2C_TIMEOUT_MS);
    // The pull-ups of the pins stay on, as the vendor driver and V1 have them.
    let driver = I2c::new(parts.i2c, parts.scl, parts.sda, Irqs, settings);
    let bus = BUS.init(Mutex::new(driver));
    (Bus(bus), ClockPort(bus))
}

fn error(error: i2c::Error) -> BusError {
    match error {
        i2c::Error::Abort(AbortReason::NoAcknowledge) => BusError::NoDevice,
        i2c::Error::SDAHeldLow | i2c::Error::SCLHeldLow => BusError::Stuck,
        i2c::Error::Timeout => BusError::Timeout,
        _ => BusError::Failed,
    }
}

impl Bus {
    pub async fn write(&self, address: Address, bytes: &[u8]) -> Result<(), BusError> {
        let mut bus = self.0.lock().await;
        bus.write(address.get(), bytes).await.map_err(error)
    }

    pub async fn read(&self, address: Address, buffer: &mut [u8]) -> Result<(), BusError> {
        let mut bus = self.0.lock().await;
        bus.read(address.get(), buffer).await.map_err(error)
    }

    /// Writes, then reads after a repeated start, in one transaction.
    pub async fn write_read(
        &self,
        address: Address,
        bytes: &[u8],
        buffer: &mut [u8],
    ) -> Result<(), BusError> {
        let mut bus = self.0.lock().await;
        bus.write_read(address.get(), bytes, buffer)
            .await
            .map_err(error)
    }
}

impl ClockBus for ClockPort {
    async fn write(&mut self, bytes: &[u8]) -> Result<(), BusError> {
        let mut bus = self.0.lock().await;
        bus.write(CLOCK_ADDRESS, bytes).await.map_err(error)
    }

    async fn write_read(&mut self, bytes: &[u8], buffer: &mut [u8]) -> Result<(), BusError> {
        let mut bus = self.0.lock().await;
        bus.write_read(CLOCK_ADDRESS, bytes, buffer)
            .await
            .map_err(error)
    }
}
