//! The I2C bus of the clock chip and the sensor connector: I2C0 on GPIO4 and
//! GPIO5, behind the rail of the panel. DESIGN.md says how a transfer is
//! bounded and what a stuck line does.

use embassy_rp::i2c::{self, AbortReason, I2c};
use embassy_rp::mode::Async;
use embassy_rp::peripherals::I2C0;
use embassy_rp::time::Hertz;
use embassy_rp::{Peri, bind_interrupts, pac};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::mutex::Mutex;
use embassy_time::{Duration, Instant, Timer};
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
        transfer(self.0, async |bus| bus.write(address.get(), bytes).await).await
    }

    pub async fn read(&self, address: Address, buffer: &mut [u8]) -> Result<(), BusError> {
        transfer(self.0, async |bus| bus.read(address.get(), buffer).await).await
    }

    /// Writes, then reads after a repeated start, in one transaction.
    pub async fn write_read(
        &self,
        address: Address,
        bytes: &[u8],
        buffer: &mut [u8],
    ) -> Result<(), BusError> {
        transfer(self.0, async |bus| {
            bus.write_read(address.get(), bytes, buffer).await
        })
        .await
    }
}

impl ClockBus for ClockPort {
    async fn write(&mut self, bytes: &[u8]) -> Result<(), BusError> {
        transfer(self.0, async |bus| bus.write(CLOCK_ADDRESS, bytes).await).await
    }

    async fn write_read(&mut self, bytes: &[u8], buffer: &mut [u8]) -> Result<(), BusError> {
        transfer(self.0, async |bus| {
            bus.write_read(CLOCK_ADDRESS, bytes, buffer).await
        })
        .await
    }
}

/// Every transfer goes through here, because Embassy can report success for a
/// write that is not on the wire yet or was not acknowledged. Its
/// `wait_stop_det` waits for a `STOP_DET` that nothing clears before a
/// transfer, so one that an earlier abort left ends the wait at once. And it
/// reads the abort source before `STOP_DET`, so a missing acknowledge between
/// the two reads is lost. See DESIGN.md.
async fn transfer(
    driver: &'static Driver,
    run: impl AsyncFnOnce(&mut I2c<'static, Async>) -> Result<(), i2c::Error>,
) -> Result<(), BusError> {
    let mut bus = driver.lock().await;
    idle().await?;
    pac::I2C0.ic_clr_stop_det().read();
    run(&mut bus).await.map_err(error)?;
    // Whatever ended Embassy's wait, the bytes are sent only now.
    idle().await?;
    let abort = pac::I2C0.ic_tx_abrt_source().read();
    if abort.0 == 0 {
        return Ok(());
    }
    pac::I2C0.ic_clr_tx_abrt().read();
    let unacknowledged = abort.abrt_7b_addr_noack() || abort.abrt_txdata_noack();
    Err(if unacknowledged {
        BusError::NoDevice
    } else {
        BusError::Failed
    })
}

/// Waits until no abort is under way, the transmit FIFO is empty and the
/// master is idle. After the limit it asks for an abort, so that a master that
/// waits for a command cannot keep the bus.
async fn idle() -> Result<(), BusError> {
    let until = Instant::now() + Duration::from_millis(config::I2C_TIMEOUT_MS);
    loop {
        let status = pac::I2C0.ic_status().read();
        if !pac::I2C0.ic_enable().read().abort() && status.tfe() && !status.mst_activity() {
            return Ok(());
        }
        if Instant::now() >= until {
            pac::I2C0.ic_enable().write(|w| {
                w.set_abort(true);
                w.set_enable(true);
            });
            return Err(BusError::Timeout);
        }
        Timer::after_micros(10).await;
    }
}
