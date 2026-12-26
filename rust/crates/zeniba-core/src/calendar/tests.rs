//! The cases of `test_time` of the C host tests that are about dates and text,
//! and the rules of the offset and the system time.
//!
//! Left out: `zb_time_format` into a short buffer, which `Display` has not, the
//! `T` separator and a trailing line end, which were for the bench console, and
//! the status names, which no caller prints.

extern crate std;

use super::*;
use crate::pcf85063a::ChipTime;

fn at(text: &str) -> DateTime {
    DateTime::parse(text).unwrap()
}

#[test]
fn text_both_ways() {
    for text in [
        "2000-01-01 00:00:00",
        "2000-02-29 23:59:59",
        "2000-03-01 00:00:01",
        "2024-02-29 12:00:00",
        "2024-12-31 23:59:59",
        "2026-12-05 13:45:09",
        "2099-12-31 23:59:59",
    ] {
        assert_eq!(std::format!("{}", at(text)), text);
    }
}

#[test]
fn text_refused() {
    for text in [
        "2026-02-29 00:00:00",
        "2100-01-01 00:00:00",
        "1999-12-31 23:59:59",
        "2026-13-01 00:00:00",
        "2026-00-01 00:00:00",
        "2026-04-31 00:00:00",
        "2026-12-00 00:00:00",
        "2026-12-05 24:00:00",
        "2026-12-05 13:60:00",
        "2026-12-05 13:45:60",
        "2026-12-05 13:45:0",
        "2026-12-05 13:45:09x",
        "2026-12-05T13:45:09",
        "2026-12-05 13:45:+9",
        "",
    ] {
        assert_eq!(DateTime::parse(text), None, "{text}");
    }
}

#[test]
fn weekdays() {
    for (text, weekday) in [
        ("2026-12-05 00:00:00", 6),
        ("2000-01-01 00:00:00", 6),
        ("2024-02-29 00:00:00", 4),
    ] {
        assert_eq!(at(text).weekday(), weekday, "{text}");
    }
}

#[test]
fn seconds() {
    for (text, seconds) in [
        ("2000-01-01 00:00:00", 0),
        ("2000-03-01 00:00:01", 60 * 86_400 + 1),
        ("2099-12-31 23:59:59", 36_525 * 86_400 - 1),
    ] {
        assert_eq!(at(text).seconds(), seconds);
        assert_eq!(DateTime::from_seconds(seconds), Some(at(text)));
    }
    assert_eq!(DateTime::from_seconds(36_525 * 86_400), None);
    assert_eq!(Utc(at("2026-03-04 05:06:07")).unix_seconds(), 1_772_600_767);
}

/// Every day of the range goes to parts and back.
#[test]
fn every_day() {
    let mut last = None;
    for day in 0..36_525 {
        let time = DateTime::from_seconds(day * 86_400 + 7).unwrap();
        assert_eq!(DateTime::new(time.parts()), Some(time));
        assert!(last < Some(time.parts().day) || time.parts().day == 1);
        last = Some(time.parts().day);
    }
}

#[test]
fn offsets() {
    for minutes in [-720, -15, 0, 15, 345, 840] {
        assert!(Offset::new(minutes).is_some(), "{minutes}");
    }
    for minutes in [-735, -1, 7, 855, i16::MIN, i16::MAX] {
        assert_eq!(Offset::new(minutes), None, "{minutes}");
    }
    let east = Offset::new(60).unwrap();
    let utc = Utc(at("2026-12-31 23:30:00"));
    let local = Local(at("2027-01-01 00:30:00"));
    assert_eq!(east.local(utc), Some(local));
    assert_eq!(east.utc(local), Some(utc));
    // Outside the range in either direction.
    assert_eq!(east.utc(Local(at("2000-01-01 00:59:59"))), None);
    assert_eq!(east.local(Utc(at("2099-12-31 23:00:00"))), None);
    let west = Offset::new(-60).unwrap();
    assert_eq!(west.local(Utc(at("2000-01-01 00:00:00"))), None);
    assert_eq!(west.utc(Local(at("2099-12-31 23:00:00"))), None);
}

#[test]
fn system_time() {
    let mut clock = SystemClock::new();
    assert_eq!(clock.utc(Time(5)), None);
    let chip = ChipTime::for_test(Utc(at("2026-12-05 13:45:09")));
    clock.learn(Time(1_000), chip);
    for (now, text) in [
        (1_000, "2026-12-05 13:45:09"),
        (1_999, "2026-12-05 13:45:09"),
        (61_000, "2026-12-05 13:46:09"),
        // A clock that went backwards shows the learned time.
        (0, "2026-12-05 13:45:09"),
    ] {
        assert_eq!(clock.utc(Time(now)), Some(Utc(at(text))), "{now}");
    }
    assert_eq!(clock.utc(Time(u64::MAX)), None);
    clock.learn(Time(0), ChipTime::for_test(Utc(at("2025-01-01 00:00:00"))));
    assert!(clock.utc(Time(0)).is_some());
    clock.learn(Time(0), ChipTime::for_test(Utc(at("2024-12-31 23:59:59"))));
    assert_eq!(clock.utc(Time(0)), None);
}
