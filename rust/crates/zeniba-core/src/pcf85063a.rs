//! The clock chip, an NXP PCF85063A (data sheet rev. 7.3): its registers and
//! the rules for reading and setting it, after
//! `experiment/board-services/include/zb_rtc_io.h`.
//!
//! The chip keeps UTC. The bits that are used:
//!
//! - `Control_1` (00h) is read. A byte with bit 6, 4 or 3 set is not believed:
//!   those always read as 0. `EXT_TEST` (bit 7), `STOP` (bit 5) and `12_24`
//!   (bit 1) must be 0: the crystal drives a running clock in 24-hour mode.
//!   Otherwise the software reset command 58h is written there, and then
//!   `CAP_SEL` (bit 0) as it was, because it belongs to the board's crystal.
//! - `Seconds` (04h) bit 7 is `OS`, the oscillator-stop flag. A time read with
//!   it is not set. A set writes it as 0. A software reset sets it.
//!
//! The time registers 04h to 0Ah are read and written in one access, as the
//! data sheet asks.

use crate::calendar::{DateTime, Parts, Utc};
use crate::i2c::BusError;

const CONTROL_1: u8 = 0x00;
const SECONDS: u8 = 0x04;
const EXT_TEST: u8 = 1 << 7;
const STOP: u8 = 1 << 5;
const TWELVE_HOUR: u8 = 1 << 1;
const CAP_SEL: u8 = 1 << 0;
const SOFTWARE_RESET: u8 = 0x58;
/// The bits of `Control_1` that always read as 0: unused, `SR` and unused.
const ALWAYS_ZERO: u8 = 1 << 6 | 1 << 4 | 1 << 3;
const OSCILLATOR_STOPPED: u8 = 1 << 7;

/// The registers 00h to 0Ah, read in one access.
const ALL: usize = 11;
/// The registers 04h to 0Ah.
const TIME: usize = 7;

/// A set is confirmed when the time read back is no earlier than the written
/// one and at most this much later, V1's `ZB_RTC_VERIFY_SLACK_S`.
pub const VERIFY_SLACK_S: u32 = 2;

/// The way to the chip. It has no address, so whoever holds one can talk to the
/// clock and to nothing else.
#[allow(async_fn_in_trait, reason = "both users know the type of their bus")]
pub trait ClockBus {
    /// Writes all of `bytes` in one transaction.
    async fn write(&mut self, bytes: &[u8]) -> Result<(), BusError>;
    /// Writes `bytes`, then fills `buffer` after a repeated start.
    async fn write_read(&mut self, bytes: &[u8], buffer: &mut [u8]) -> Result<(), BusError>;
}

/// A time that the chip holds: it was read, or set and read back.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ChipTime(Utc);

impl ChipTime {
    pub fn utc(self) -> Utc {
        self.0
    }

    #[cfg(test)]
    pub(crate) fn for_test(utc: Utc) -> Self {
        Self(utc)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ClockError {
    Bus(BusError),
    /// A register holds no BCD number or the date does not exist.
    Invalid,
    /// After a set the chip still says that its time is not set.
    StillNotSet,
    /// The time read back is not the one written.
    Mismatch,
    /// `Control_1` is not what a chip can say, or the chip stays stopped, in
    /// test mode or in 12-hour mode after a reset.
    Control,
}

impl From<BusError> for ClockError {
    fn from(error: BusError) -> Self {
        Self::Bus(error)
    }
}

/// What [`Clock::start`] found.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Start {
    /// The chip was reset because it was stopped or not in 24-hour mode. Its
    /// time is lost.
    pub reset: bool,
    /// `None` if the time is not set.
    pub time: Option<ChipTime>,
}

fn bcd(byte: u8) -> Result<u8, ClockError> {
    let (tens, ones) = (byte >> 4, byte & 0x0f);
    if tens > 9 || ones > 9 {
        return Err(ClockError::Invalid);
    }
    Ok(tens * 10 + ones)
}

fn to_bcd(value: u8) -> u8 {
    (value / 10) << 4 | (value % 10)
}

/// The time registers, or `None` with the oscillator-stop flag. The weekday is
/// not read: it follows from the date. Unused bits are masked, not judged.
fn decode(registers: [u8; TIME]) -> Result<Option<Utc>, ClockError> {
    let [second, minute, hour, day, _weekday, month, year] = registers;
    let time = DateTime::new(Parts {
        year: 2000 + u16::from(bcd(year)?),
        month: bcd(month & 0x1f)?,
        day: bcd(day & 0x3f)?,
        hour: bcd(hour & 0x3f)?,
        minute: bcd(minute & 0x7f)?,
        second: bcd(second & 0x7f)?,
    })
    .ok_or(ClockError::Invalid)?;
    Ok((second & OSCILLATOR_STOPPED == 0).then_some(Utc(time)))
}

/// The time registers for `time`, with the oscillator-stop flag clear.
fn encode(time: Utc) -> [u8; TIME] {
    let p = time.0.parts();
    [
        to_bcd(p.second),
        to_bcd(p.minute),
        to_bcd(p.hour),
        to_bcd(p.day),
        time.0.weekday(),
        to_bcd(p.month),
        // The year is 2000 to 2099.
        to_bcd((p.year % 100) as u8),
    ]
}

fn runs_in_24_hours(control: u8) -> bool {
    control & (EXT_TEST | STOP | TWELVE_HOUR) == 0
}

/// The clock chip. Its one owner reads and sets it, one call at a time.
pub struct Clock<B> {
    bus: B,
}

impl<B: ClockBus> Clock<B> {
    pub fn new(bus: B) -> Self {
        Self { bus }
    }

    async fn registers(&mut self) -> Result<(u8, [u8; TIME]), ClockError> {
        let mut all = [0; ALL];
        self.bus.write_read(&[CONTROL_1], &mut all).await?;
        let [control, _, _, _, time @ ..] = all;
        // One bad byte, such as FFh, must not reset a chip that holds a good
        // time.
        if control & ALWAYS_ZERO != 0 {
            return Err(ClockError::Control);
        }
        Ok((control, time))
    }

    /// Resets a chip that is not a running 24-hour clock. Returns whether it
    /// did. The reset also marks the time as not set, so a time that was
    /// counted wrongly cannot be read as good after the next start.
    async fn prepare(&mut self) -> Result<bool, ClockError> {
        let (control, _) = self.registers().await?;
        if runs_in_24_hours(control) {
            return Ok(false);
        }
        self.bus.write(&[CONTROL_1, SOFTWARE_RESET]).await?;
        self.bus.write(&[CONTROL_1, control & CAP_SEL]).await?;
        let (control, _) = self.registers().await?;
        if !runs_in_24_hours(control) {
            return Err(ClockError::Control);
        }
        Ok(true)
    }

    /// For the start of the badge: makes the chip a running 24-hour clock and
    /// reads it.
    pub async fn start(&mut self) -> Result<Start, ClockError> {
        let reset = self.prepare().await?;
        let time = self.read().await?;
        Ok(Start { reset, time })
    }

    /// The time, or `None` if it is not set.
    pub async fn read(&mut self) -> Result<Option<ChipTime>, ClockError> {
        let (control, time) = self.registers().await?;
        if !runs_in_24_hours(control) {
            return Ok(None);
        }
        Ok(decode(time)?.map(ChipTime))
    }

    /// Sets the time and reads it back. A failed or short write is an error and
    /// is not followed by a read, because an old time that is still good would
    /// hide it.
    pub async fn set(&mut self, time: Utc) -> Result<ChipTime, ClockError> {
        self.prepare().await?;
        let [second, minute, hour, day, weekday, month, year] = encode(time);
        self.bus
            .write(&[SECONDS, second, minute, hour, day, weekday, month, year])
            .await?;
        let read = self.read().await?.ok_or(ClockError::StillNotSet)?;
        let late = read.utc().0.seconds().checked_sub(time.0.seconds());
        match late {
            Some(late) if late <= VERIFY_SLACK_S => Ok(read),
            _ => Err(ClockError::Mismatch),
        }
    }
}

#[cfg(test)]
mod tests;
