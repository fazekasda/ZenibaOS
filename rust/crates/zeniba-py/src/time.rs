//! The module `time`, on the [`Clock`] of the host. A sleep is a wait: the
//! process stops, and the host delivers the operation when the time is over.
//!
//! There are no time zones, so `localtime` is `gmtime`.

// The functions follow MicroPython, with the epoch 1970.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/extmod/modtime.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2023 Paul Sokolovsky

use crate::bind::{Arg, Function, Param, Ret, Started};
use crate::heap::Kind;
use crate::host::Clock;
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::{Context, Error, Fault, Value, float, int, object, seq};

/// What `ticks_ms` and `ticks_us` count up to, `TICKS_PERIOD` of MicroPython
/// on a 32-bit board.
const PERIOD: u64 = 1 << 30;
const SECONDS_PER_DAY: i64 = 86_400;

fn clock<'a>(cx: &'a mut Context<'_, '_>) -> Result<&'a mut dyn Clock, Fault> {
    if cx.host.clock().is_none() {
        return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
    }
    cx.host.clock().ok_or(Fault::Corrupt)
}

fn small(n: u64) -> Result<Value, Fault> {
    i32::try_from(n % PERIOD)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn time(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    let seconds = clock(cx)?.unix_ns() / 1_000_000_000;
    int::from_u64(cx.heap, seconds)
}

fn time_ns(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    let now = clock(cx)?.unix_ns();
    int::from_u64(cx.heap, now)
}

fn ticks(cx: &mut Context<'_, '_>, unit_us: u64) -> Result<Value, Fault> {
    let now = clock(cx)?.ticks_us();
    small(now / unit_us)
}

/// A number that `ticks_ms` or `ticks_us` gave.
fn tick(cx: &mut Context<'_, '_>, value: Value) -> Result<i64, Fault> {
    <i32 as Arg>::take(cx, value).map(i64::from)
}

fn ticks_diff(cx: &mut Context<'_, '_>, end: Value, start: Value) -> Result<Value, Fault> {
    let (end, start) = (tick(cx, end)?, tick(cx, start)?);
    let half = PERIOD as i64 / 2;
    let difference = (end - start + half).rem_euclid(PERIOD as i64) - half;
    i32::try_from(difference)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn ticks_add(cx: &mut Context<'_, '_>, ticks: Value, delta: Value) -> Result<Value, Fault> {
    let (ticks, delta) = (tick(cx, ticks)?, tick(cx, delta)?);
    if delta.unsigned_abs() >= PERIOD / 2 {
        return Err(cx.raise(Error::TicksOverflow));
    }
    small((ticks + delta).rem_euclid(PERIOD as i64) as u64)
}

/// Starts a wait of `us`, after which the call gives `None`.
fn wait(cx: &mut Context<'_, '_>, us: u64) -> Result<Started, Fault> {
    let operation = clock(cx)?.sleep(us);
    Ok(Started {
        operation,
        kept: [Value::NULL; crate::bind::MAX_KEPT],
        count: 0,
    })
}

fn sleep(cx: &mut Context<'_, '_>, seconds: Value) -> Result<Started, Fault> {
    let us = if float::is_float(cx.heap, seconds)? {
        let us = float::get(cx.heap, seconds)? * 1e6;
        if us.is_nan() || us < 0.0 {
            return Err(cx.raise(Error::Raised(object::VALUE_ERROR)));
        }
        libm::rintf(us) as u64
    } else {
        // An `int` is exact, however long.
        let seconds = <i64 as Arg>::take(cx, seconds)?;
        match u64::try_from(seconds) {
            Ok(seconds) => seconds.saturating_mul(1_000_000),
            Err(_) => return Err(cx.raise(Error::Raised(object::VALUE_ERROR))),
        }
    };
    wait(cx, us)
}

/// `sleep_ms` and `sleep_us`: a time that is over at once is not negative.
fn sleep_units(cx: &mut Context<'_, '_>, given: Value, unit_us: u64) -> Result<Started, Fault> {
    let units = <i32 as Arg>::take(cx, given)?;
    wait(cx, u64::try_from(units).unwrap_or(0) * unit_us)
}

/// The days from 1 January 1970 to the first of `month`, which is from 1 to
/// 12, in the Gregorian calendar.
fn days_to(year: i64, month: i64) -> i64 {
    // With March as the first month, the leap day is the last of a year.
    let year = year - i64::from(month <= 2);
    let era = year.div_euclid(400);
    let of_era = year - era * 400;
    let of_year = (153 * ((month + 9) % 12) + 2) / 5;
    let days = of_era * 365 + of_era / 4 - of_era / 100 + of_year;
    era * 146_097 + days - 719_468
}

/// The year, month and day of a day since 1 January 1970.
fn date(days: i64) -> (i64, i64, i64) {
    let days = days + 719_468;
    let era = days.div_euclid(146_097);
    let of_era = days - era * 146_097;
    let year = (of_era - of_era / 1460 + of_era / 36_524 - of_era / 146_096) / 365;
    let of_year = of_era - (365 * year + year / 4 - year / 100);
    let month = (5 * of_year + 2) / 153;
    let day = of_year - (153 * month + 2) / 5 + 1;
    let month = if month < 10 { month + 3 } else { month - 9 };
    (year + era * 400 + i64::from(month <= 2), month, day)
}

/// The tuple of `localtime` for seconds since the epoch.
fn broken_down(cx: &mut Context<'_, '_>, seconds: i64) -> Result<Value, Fault> {
    let days = seconds.div_euclid(SECONDS_PER_DAY);
    let of_day = seconds.rem_euclid(SECONDS_PER_DAY);
    let (year, month, day) = date(days);
    let Ok(year) = i32::try_from(year) else {
        return Err(cx.raise(Error::IntOverflow));
    };
    let fields = [
        i64::from(year),
        month,
        day,
        of_day / 3600,
        of_day / 60 % 60,
        of_day % 60,
        // 1 January 1970 was a Thursday, and Monday is 0.
        (days + 3).rem_euclid(7),
        days - days_to(i64::from(year), 1) + 1,
    ];
    let mut items = [Value::NULL; 8];
    for (item, field) in items.iter_mut().zip(fields) {
        *item = int::from_i64(cx.heap, field)?;
    }
    let tuple = cx.heap.alloc_filling(Kind::Tuple, items.len())?;
    cx.heap.fill(tuple, &items)?;
    Ok(tuple)
}

fn localtime(cx: &mut Context<'_, '_>, given: Value) -> Result<Value, Fault> {
    let seconds = if given.is_null() || given == Value::NONE {
        (clock(cx)?.unix_ns() / 1_000_000_000) as i64
    } else if float::is_float(cx.heap, given)? {
        let x = float::get(cx.heap, given)?;
        if !x.is_finite() {
            return Err(cx.raise(Error::IntOverflow));
        }
        x as i64
    } else {
        <i64 as Arg>::take(cx, given)?
    };
    broken_down(cx, seconds)
}

fn mktime(cx: &mut Context<'_, '_>, tuple: Value) -> Result<Value, Fault> {
    let Some((block, len)) = seq::items(cx.heap, tuple)? else {
        return Err(cx.raise(Error::NotTupleOrList(crate::ops::type_name(cx, tuple)?)));
    };
    if !(8..=9).contains(&len) {
        return Err(cx.raise(Error::MktimeLength));
    }
    let mut fields = [0; 6];
    for (at, field) in fields.iter_mut().enumerate() {
        let value = cx.heap.values(block)?.get(at).ok_or(Fault::Corrupt)?;
        *field = i64::from(<i32 as Arg>::take(cx, value)?);
    }
    let [year, month, day, hour, minute, second] = fields;
    let months = month - 1;
    let days = days_to(year + months.div_euclid(12), months.rem_euclid(12) + 1) + day - 1;
    (days * SECONDS_PER_DAY + hour * 3600 + minute * 60 + second).into_value(cx)
}

const fn needed(name: &'static str) -> Param {
    Param {
        name,
        required: true,
    }
}

const ONE: &[Param] = &[needed("x")];
const TWO: &[Param] = &[needed("x"), needed("y")];

/// Gives `None`, whatever the host delivered.
fn woken(
    _: &mut Context<'_, '_>,
    _: &[Value; crate::bind::MAX_PARAMS],
    _: &[Value],
) -> Result<Value, Fault> {
    Ok(Value::NONE)
}

static SLEEP: Function = Function::waiting(ONE, false, false, |cx, a, _| sleep(cx, a[0]), woken);
static SLEEP_MS: Function = Function::waiting(
    ONE,
    false,
    false,
    |cx, a, _| sleep_units(cx, a[0], 1000),
    woken,
);
static SLEEP_US: Function = Function::waiting(
    ONE,
    false,
    false,
    |cx, a, _| sleep_units(cx, a[0], 1),
    woken,
);
static TIME: Function = Function::new(&[], false, false, |cx, _, _| time(cx));
static TIME_NS: Function = Function::new(&[], false, false, |cx, _, _| time_ns(cx));
static TICKS_MS: Function = Function::new(&[], false, false, |cx, _, _| ticks(cx, 1000));
static TICKS_US: Function = Function::new(&[], false, false, |cx, _, _| ticks(cx, 1));
static TICKS_ADD: Function = Function::new(TWO, false, false, |cx, a, _| ticks_add(cx, a[0], a[1]));
static TICKS_DIFF: Function =
    Function::new(TWO, false, false, |cx, a, _| ticks_diff(cx, a[0], a[1]));
static LOCALTIME: Function = Function::new(
    &[Param {
        name: "secs",
        required: false,
    }],
    false,
    false,
    |cx, a, _| localtime(cx, a[0]),
);
static MKTIME: Function = Function::new(ONE, false, false, |cx, a, _| mktime(cx, a[0]));

pub(crate) static TIME_MODULE: Module = Module::new(required("time"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("gmtime"), Member::Function(&LOCALTIME)),
        (required("localtime"), Member::Function(&LOCALTIME)),
        (required("mktime"), Member::Function(&MKTIME)),
        (required("sleep"), Member::Function(&SLEEP)),
        (required("sleep_ms"), Member::Function(&SLEEP_MS)),
        (required("sleep_us"), Member::Function(&SLEEP_US)),
        (required("ticks_add"), Member::Function(&TICKS_ADD)),
        // A finer count than microseconds is not read.
        (required("ticks_cpu"), Member::Function(&TICKS_US)),
        (required("ticks_diff"), Member::Function(&TICKS_DIFF)),
        (required("ticks_ms"), Member::Function(&TICKS_MS)),
        (required("ticks_us"), Member::Function(&TICKS_US)),
        (required("time"), Member::Function(&TIME)),
        (required("time_ns"), Member::Function(&TIME_NS)),
    ]);
    MEMBERS
});
