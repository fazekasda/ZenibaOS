//! The cases of `zeniba-board`'s C power tests that are about arithmetic and
//! sampling.
//!
//! Left out:
//! - The vendor's percentage curve and voltage formula, which are not used here.
//! - The `read_u16` scale, which only MicroPython needed.
//! - The mock hardware cases (pins, PWM slices, a soft reset, a pin taken by
//!   something else, another user of the converter): the board code owns its
//!   peripherals, so no other user exists, and there is no mock of Embassy.
//! - The raw readings in a failed result: a failure carries no values.

use super::*;

/// Sums of [`SAMPLES`] equal readings.
fn of(raw: u16) -> u32 {
    u32::from(raw) * SAMPLES
}

#[test]
fn sampling() {
    let mut conversions = 0;
    let summed = sum(|| {
        conversions += 1;
        // A stale first conversion does not count.
        Some(if conversions == 1 { 4000 } else { 700 })
    });
    assert_eq!(conversions, 1 + SAMPLES);
    assert_eq!(summed, Some(of(700)));
    assert_eq!(summed.map(mean), Some(700));
    for failing in [1, 3, 1 + SAMPLES] {
        let mut conversions = 0;
        let summed = sum(|| {
            conversions += 1;
            (conversions != failing).then_some(700)
        });
        assert_eq!(summed, None, "{failing}");
        assert_eq!(conversions, failing);
    }
    assert_eq!(mean(of(700) + 3), 700);
    assert_eq!(mean(of(700) + 4), 701);
    assert_eq!(mean(u32::from(u16::MAX) * SAMPLES), u16::MAX);
    assert_eq!(mean(u32::MAX), u16::MAX);
}

#[test]
fn voltage() {
    for (cell, reference, expected) in [
        (1365, 1365, Some(2200)),
        (2730, 1365, Some(4400)),
        (2420, 1365, Some(3900)),
        (1985, 1365, Some(3199)),
        (0, 1365, Some(0)),
        // A lower supply raises both and keeps the ratio.
        (2662, 1502, Some(3899)),
        // The reference's window.
        (100, 1000, Some(220)),
        (100, 1800, Some(122)),
        (100, 999, None),
        (100, 1801, None),
        (100, 0, None),
        (100, 4095, None),
    ] {
        assert_eq!(
            millivolts(of(cell), of(reference)),
            expected,
            "{cell} {reference}"
        );
    }
    assert_eq!(millivolts(u32::MAX, of(1365)), Some(u16::MAX));
}

#[test]
fn curve() {
    for (millivolts, expected) in [
        (0, 0),
        (3400, 0),
        (3500, 3),
        (3600, 5),
        (3650, 9),
        (3700, 12),
        (3750, 26),
        (3800, 40),
        (3850, 51),
        (4150, 95),
        (4200, 100),
        (u16::MAX, 100),
    ] {
        assert_eq!(percent(millivolts), expected, "{millivolts}");
    }
    for millivolts in 3000..4500 {
        assert!(percent(millivolts) <= percent(millivolts + 1));
    }
}

#[test]
fn battery() {
    let reading = |usb, millivolts| Reading { usb, millivolts }.battery();
    assert_eq!(reading(false, Some(3800)), Battery::Percent(40));
    assert_eq!(reading(false, None), Battery::Unknown);
    assert_eq!(reading(true, Some(4200)), Battery::OnUsb);
    assert_eq!(reading(true, None), Battery::OnUsb);
}

#[test]
fn brightness() {
    for (level, expected) in [(0, 0), (1, 1), (128, 16513), (255, u16::MAX)] {
        assert_eq!(duty(level), expected, "{level}");
    }
    for level in 1..=u8::MAX {
        assert!(duty(level) > duty(level - 1), "{level}");
    }
}
