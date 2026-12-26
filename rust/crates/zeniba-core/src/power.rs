//! Battery voltage and charge, and the brightness of the rear lights, after
//! `experiment/board-services/include/zb_power.h`.
//!
//! The converter compares the cell, halved by a divider, with a 1.1 V
//! reference. So the supply of the converter drops out of the result.

/// Conversions in one reading of a channel.
pub const SAMPLES: u32 = 8;

/// The mean reading of the 1.1 V reference has to lie in this range, which is a
/// supply of about 4.5 V down to 2.5 V. Outside it the reference or the supply
/// is not what it should be.
const REFERENCE: core::ops::RangeInclusive<u32> = 1000..=1800;

/// An estimate of the charge of a one-cell LiPo under a light load: millivolts
/// and percent, with straight lines between the points. The values are rounded
/// ones of the discharge tables that are commonly published. They know nothing
/// of this cell, its age, its temperature or the load of the moment.
const CURVE: [(u16, u8); 8] = [
    (3400, 0),
    (3600, 5),
    (3700, 12),
    (3800, 40),
    (3900, 62),
    (4000, 78),
    (4100, 90),
    (4200, 100),
];

/// The sum of [`SAMPLES`] conversions of one channel, or `None` if one failed.
///
/// The first conversion after a change of channel is thrown away: the sample
/// capacitor still holds the channel before.
pub fn sum(mut convert: impl FnMut() -> Option<u16>) -> Option<u32> {
    convert()?;
    (0..SAMPLES).try_fold(0, |sum, _| Some(sum + u32::from(convert()?)))
}

/// The mean of a [`sum`].
pub fn mean(sum: u32) -> u16 {
    u16::try_from(sum.saturating_add(SAMPLES / 2) / SAMPLES).unwrap_or(u16::MAX)
}

/// Millivolts at the cell from the sums of the divided cell and of the
/// reference: 2 x 1100 mV x cell / reference. `None` if the reference is not
/// plausible.
pub fn millivolts(cell: u32, reference: u32) -> Option<u16> {
    if !REFERENCE.contains(&u32::from(mean(reference))) {
        return None;
    }
    let millivolts =
        (u64::from(cell) * 2200 + u64::from(reference) / 2).checked_div(u64::from(reference))?;
    Some(u16::try_from(millivolts).unwrap_or(u16::MAX))
}

/// The charge in percent that [`CURVE`] gives for a voltage.
pub fn percent(millivolts: u16) -> u8 {
    for pair in CURVE.windows(2) {
        let &[(low, from), (high, to)] = pair else {
            continue;
        };
        if millivolts <= high {
            let above = u32::from(millivolts.saturating_sub(low));
            let width = u32::from(high - low);
            let rise = (above * u32::from(to - from) + width / 2) / width;
            return from.saturating_add(u8::try_from(rise).unwrap_or(u8::MAX));
        }
    }
    100
}

/// What can be said about the battery.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Battery {
    /// An estimate, see [`percent`].
    Percent(u8),
    /// USB supplies the badge. The voltage at the cell is then the charger's
    /// doing and says nothing of the charge. There may be no cell at all.
    OnUsb,
    /// The converter failed or its reference is not plausible.
    Unknown,
}

/// One reading of the power.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Reading {
    pub usb: bool,
    /// At the cell's terminal, also with USB, or `None` if unknown.
    pub millivolts: Option<u16>,
}

impl Reading {
    pub fn battery(self) -> Battery {
        match self.millivolts {
            _ if self.usb => Battery::OnUsb,
            Some(millivolts) => Battery::Percent(percent(millivolts)),
            None => Battery::Unknown,
        }
    }
}

/// The compare value of a rear light for a brightness, with the counter
/// wrapping after 65535 counts. The square of the level, which is near to how
/// bright it looks. 0 is off and 255 is always on.
pub fn duty(level: u8) -> u16 {
    const FULL: u32 = 255 * 255;
    let square = u32::from(level) * u32::from(level);
    // At most `u16::MAX`, and below `u32::MAX` on the way.
    ((square * u32::from(u16::MAX) + FULL / 2) / FULL) as u16
}

#[cfg(test)]
mod tests;
