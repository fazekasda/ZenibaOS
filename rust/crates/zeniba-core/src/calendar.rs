//! Date and time of 2000 to 2099, the offset of local time, and the system's
//! idea of the current time.
//!
//! The rules are those of `experiment/board-services/include/zb_time.h` and
//! `docs/date-time.md`: the badge keeps UTC, and local time is UTC plus a fixed
//! offset without time zones or summer time.

use core::fmt;

use crate::Time;
use crate::pcf85063a::ChipTime;

const DAY: u32 = 86_400;
/// The first second after 2099, in seconds since 2000-01-01.
const END: u32 = 36_525 * DAY;
/// 1970-01-01 to 2000-01-01.
const UNIX_2000: u64 = 946_684_800;
/// The system time is never earlier than this year, as V1's
/// `ZB_CLOCK_MIN_YEAR`. An earlier clock would let certificates pass that have
/// not begun.
pub const MIN_YEAR: u16 = 2025;
/// Read the clock chip again this long after the last reading, see DESIGN.md.
pub const READ_AGAIN_MS: u64 = 60 * 60 * 1000;

/// Days before the first of each month of a common year.
const BEFORE_MONTH: [u16; 12] = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];

/// A date and a time of day from 2000 to 2099. A value that exists is valid.
///
/// It does not say whether it is UTC or local time: [`Utc`] and [`Local`] do.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct DateTime(u32);

/// The parts of a [`DateTime`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Parts {
    pub year: u16,
    /// 1 to 12.
    pub month: u8,
    /// 1 to the length of the month.
    pub day: u8,
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
}

/// Days of the years before `year` since 2000. In this range every year that
/// divides by 4 is a leap year.
fn days_before_year(years: u32) -> u32 {
    years * 365 + years.div_ceil(4)
}

/// Days before the first of `month`, 1 to 12.
fn days_before_month(year: u16, month: u8) -> Option<u32> {
    let common = BEFORE_MONTH.get(usize::from(month).checked_sub(1)?)?;
    let leap = month > 2 && year.is_multiple_of(4);
    Some(u32::from(*common) + u32::from(leap))
}

fn days_in_month(year: u16, month: u8) -> u8 {
    match month {
        2 if year.is_multiple_of(4) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

impl DateTime {
    /// `None` for a date or time that does not exist or is outside 2000 to
    /// 2099.
    pub fn new(parts: Parts) -> Option<Self> {
        let Parts {
            year,
            month,
            day,
            hour,
            minute,
            second,
        } = parts;
        if !(2000..=2099).contains(&year)
            || day == 0
            || day > days_in_month(year, month)
            || hour > 23
            || minute > 59
            || second > 59
        {
            return None;
        }
        let days = days_before_year(u32::from(year - 2000))
            + days_before_month(year, month)?
            + u32::from(day - 1);
        let in_day = (u32::from(hour) * 60 + u32::from(minute)) * 60 + u32::from(second);
        Some(Self(days * DAY + in_day))
    }

    /// Seconds since 2000-01-01 00:00:00.
    pub fn seconds(self) -> u32 {
        self.0
    }

    /// `None` after 2099.
    pub fn from_seconds(seconds: u32) -> Option<Self> {
        (seconds < END).then_some(Self(seconds))
    }

    pub fn parts(self) -> Parts {
        let days = self.0 / DAY;
        let years = days * 4 / 1461;
        let day_of_year = days - days_before_year(years);
        // `years` is below 100.
        let year = 2000 + years as u16;
        let mut month = 12;
        let mut before = 0;
        while month > 0 {
            match days_before_month(year, month) {
                Some(days) if days <= day_of_year => {
                    before = days;
                    break;
                }
                _ => month -= 1,
            }
        }
        let in_day = self.0 % DAY;
        Parts {
            year,
            month,
            day: (day_of_year - before + 1) as u8,
            hour: (in_day / 3600) as u8,
            minute: (in_day / 60 % 60) as u8,
            second: (in_day % 60) as u8,
        }
    }

    /// 0 is Sunday. 2000-01-01 was a Saturday.
    pub fn weekday(self) -> u8 {
        ((self.0 / DAY + 6) % 7) as u8
    }

    /// Reads `YYYY-MM-DD HH:MM:SS` and nothing else.
    pub fn parse(text: &str) -> Option<Self> {
        fn number(digits: &[u8]) -> Option<u16> {
            digits.iter().try_fold(0, |value, digit| {
                digit
                    .is_ascii_digit()
                    .then(|| value * 10 + u16::from(digit - b'0'))
            })
        }
        let &[
            y0,
            y1,
            y2,
            y3,
            b'-',
            m0,
            m1,
            b'-',
            d0,
            d1,
            b' ',
            h0,
            h1,
            b':',
            n0,
            n1,
            b':',
            s0,
            s1,
        ] = text.as_bytes()
        else {
            return None;
        };
        // Two digits are at most 99.
        let two = |a, b| number(&[a, b]).map(|value| value as u8);
        Self::new(Parts {
            year: number(&[y0, y1, y2, y3])?,
            month: two(m0, m1)?,
            day: two(d0, d1)?,
            hour: two(h0, h1)?,
            minute: two(n0, n1)?,
            second: two(s0, s1)?,
        })
    }
}

/// `YYYY-MM-DD HH:MM:SS`.
impl fmt::Display for DateTime {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let p = self.parts();
        write!(
            f,
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            p.year, p.month, p.day, p.hour, p.minute, p.second
        )
    }
}

/// Universal time. The badge keeps only this.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Utc(pub DateTime);

impl Utc {
    /// Seconds since 1970-01-01 00:00:00, as certificates and SNTP count.
    pub fn unix_seconds(self) -> u64 {
        UNIX_2000 + u64::from(self.0.seconds())
    }
}

/// The time on the wearer's wall, for display only.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Local(pub DateTime);

/// What local time is ahead of UTC: -12:00 to +14:00 in steps of 15 minutes.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Offset(i16);

impl Offset {
    pub fn new(minutes: i16) -> Option<Self> {
        ((-12 * 60..=14 * 60).contains(&minutes) && minutes % 15 == 0).then_some(Self(minutes))
    }

    pub fn minutes(self) -> i16 {
        self.0
    }

    /// `None` if local time is outside 2000 to 2099.
    pub fn local(self, utc: Utc) -> Option<Local> {
        let seconds = utc.0.seconds().checked_add_signed(i32::from(self.0) * 60)?;
        DateTime::from_seconds(seconds).map(Local)
    }

    /// `None` if UTC is outside 2000 to 2099.
    pub fn utc(self, local: Local) -> Option<Utc> {
        let seconds = local
            .0
            .seconds()
            .checked_add_signed(-i32::from(self.0) * 60)?;
        DateTime::from_seconds(seconds).map(Utc)
    }
}

/// What the system knows of the current time: what the clock chip said, carried
/// on by the time since start. It starts as not set.
///
/// It learns only from a [`ChipTime`], which the chip code makes from a reading
/// or from a set that was read back. So a failed set changes nothing here.
#[derive(Clone, Copy, Debug, Default)]
pub struct SystemClock {
    learned: Option<(Time, Utc)>,
}

impl SystemClock {
    pub const fn new() -> Self {
        Self { learned: None }
    }

    /// Takes what the chip said at `now`. A time before [`MIN_YEAR`] leaves the
    /// clock not set.
    pub fn learn(&mut self, now: Time, chip: ChipTime) {
        let utc = chip.utc();
        self.learned = (utc.0.parts().year >= MIN_YEAR).then_some((now, utc));
    }

    /// The time at `now`, or `None` if it is not set. Whoever checks a
    /// certificate has to refuse then.
    pub fn utc(&self, now: Time) -> Option<Utc> {
        let (at, utc) = self.learned?;
        let elapsed = u32::try_from(now.0.saturating_sub(at.0) / 1000).ok()?;
        DateTime::from_seconds(utc.0.seconds().checked_add(elapsed)?).map(Utc)
    }
}

#[cfg(test)]
mod tests;
