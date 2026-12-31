//! The module `time`, on the [`Clock`] of the host. A sleep is a wait: the
//! process stops, and the host delivers the operation when the time is over.
//!
//! There are no time zones, so `localtime` is `gmtime`.

// The functions follow MicroPython, with the epoch 1970.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/extmod/modtime.c, MIT.
// Copyright (c) 2013-2023 Damien P. George
// Copyright (c) 2016 Paul Sokolovsky
// The calendar is that of MicroPython's `timeutils`, with the years before
// 1970 and after 2099.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/shared/timeutils/timeutils.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2015 Daniel Campora

use crate::bind::{Arg, Function, Param, Ret, Started};
use crate::heap::Kind;
use crate::host::Clock;
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::{Context, Error, Fault, Value, class, float, int, object, ops, seq};

/// What `ticks_ms` and `ticks_us` count up to, `TICKS_PERIOD` of MicroPython
/// on a 32-bit board.
const PERIOD: u64 = 1 << 30;
const SECONDS_PER_DAY: i64 = 86_400;

// The names of `timeutils.c`. The calendar counts from 1600, a year divisible
// by 400, and its years begin in March, so a leap day is the last of one.
const PREV_LEAP_DAY: i64 = 365 + 366 - (31 + 29);
const QC_BASE_DAY: i64 = 134_409;
const QC_LEAP_YEAR: i64 = 1600;
const QC_LEAP_DAYS: i64 = 89;
const DAYS_PER_400Y: i64 = 365 * 400 + 97;
const DAYS_PER_100Y: i64 = 365 * 100 + 24;
const DAYS_PER_4Y: i64 = 365 * 4 + 1;
const DAYS_SINCE_JAN1: [i64; 12] = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
/// The months from March on.
const DAYS_IN_MONTH: [i64; 12] = [31, 30, 31, 30, 31, 31, 30, 31, 30, 31, 31, 29];

/// Asks the host for its clock once and uses it.
fn with_clock<T>(
    cx: &mut Context<'_, '_>,
    f: impl FnOnce(&mut dyn Clock) -> T,
) -> Result<T, Fault> {
    if let Some(clock) = cx.host.clock() {
        return Ok(f(clock));
    }
    Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)))
}

fn small(n: u64) -> Result<Value, Fault> {
    i32::try_from(n % PERIOD)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn time(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    let seconds = with_clock(cx, |clock| clock.unix_ns())? / 1_000_000_000;
    int::from_u64(cx.heap, seconds)
}

fn time_ns(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    let now = with_clock(cx, |clock| clock.unix_ns())?;
    int::from_u64(cx.heap, now)
}

fn ticks(cx: &mut Context<'_, '_>, unit_us: u64) -> Result<Value, Fault> {
    let now = with_clock(cx, |clock| clock.ticks_us())?;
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
    let operation = with_clock(cx, |clock| clock.sleep(us))?;
    Ok(Started {
        operation,
        kept: [Value::NULL; crate::bind::MAX_KEPT],
        count: 0,
    })
}

/// The first number of microseconds that does not fit in 64 bits.
const BEYOND: f32 = 18_446_744_073_709_551_616.0;

fn sleep(cx: &mut Context<'_, '_>, seconds: Value) -> Result<Started, Fault> {
    let number = class::native_part(cx.heap, seconds)?;
    let us = if float::is_float(cx.heap, seconds)? {
        // Whole microseconds first, as the reference: -1e-8 is 0.
        let us = libm::roundf(float::get(cx.heap, seconds)? * 1e6);
        // Not a number is in no range.
        (0.0..BEYOND).contains(&us).then_some(us as u64)
    } else if int::is_int(cx.heap, ops::as_number(number))? {
        // An `int` is exact.
        int::to_u64(cx.heap, ops::as_number(number))?
            .and_then(|seconds| seconds.checked_mul(1_000_000))
    } else {
        let name = ops::type_name(cx, seconds)?;
        return Err(cx.raise(Error::CannotConvertFloat(name)));
    };
    match us {
        Some(us) => wait(cx, us),
        None => Err(cx.raise(Error::InvalidArgument)),
    }
}

/// `sleep_ms` and `sleep_us`: a time that is over at once is not negative.
fn sleep_units(cx: &mut Context<'_, '_>, given: Value, unit_us: u64) -> Result<Started, Fault> {
    let units = <i32 as Arg>::take(cx, given)?;
    wait(cx, u64::try_from(units).unwrap_or(0) * unit_us)
}

fn is_leap_year(year: i64) -> bool {
    (year % 4 == 0 && year % 100 != 0) || year % 400 == 0
}

/// The day of the year, from 1. `month` is from 1 to 12.
fn year_day(year: i64, month: i64, day: i64) -> Result<i64, Fault> {
    let before = usize::try_from(month - 1)
        .ok()
        .and_then(|at| DAYS_SINCE_JAN1.get(at))
        .ok_or(Fault::Corrupt)?;
    Ok(before + day + i64::from(month >= 3 && is_leap_year(year)))
}

/// The year, month and day of a day since 1 January 1970.
fn date(days: i64) -> (i64, i64, i64) {
    let mut days = days + PREV_LEAP_DAY + QC_BASE_DAY;
    let qc_cycles = days.div_euclid(DAYS_PER_400Y);
    days = days.rem_euclid(DAYS_PER_400Y);
    let c_cycles = (days / DAYS_PER_100Y).min(3);
    days -= c_cycles * DAYS_PER_100Y;
    let q_cycles = (days / DAYS_PER_4Y).min(24);
    days -= q_cycles * DAYS_PER_4Y;
    let years = (days / 365).min(3);
    days -= years * 365;
    let mut year = QC_LEAP_YEAR + years + 4 * q_cycles + 100 * c_cycles + 400 * qc_cycles;
    let mut month = 2;
    for length in DAYS_IN_MONTH {
        if length > days {
            break;
        }
        days -= length;
        month += 1;
    }
    if month >= 12 {
        month -= 12;
        year += 1;
    }
    (year, month + 1, days + 1)
}

/// Seconds since 1970 for a date. `month` is from 1 to 12, and the others may
/// have any value.
fn seconds_since_1970(
    year: i64,
    month: i64,
    day: i64,
    [hour, minute, second]: [i64; 3],
) -> Result<i64, Fault> {
    let past = year - (QC_LEAP_YEAR + 1);
    let days = (year - 1970) * 365 + past.div_euclid(4) - past.div_euclid(100)
        + past.div_euclid(400)
        - QC_LEAP_DAYS
        + year_day(year, month, 1)?
        - 1
        + (day - 1);
    Ok(days * SECONDS_PER_DAY + hour * 3600 + minute * 60 + second)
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
        year_day(i64::from(year), month, day)?,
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
        (with_clock(cx, |clock| clock.unix_ns())? / 1_000_000_000) as i64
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
    let (year, month) = (year + months.div_euclid(12), months.rem_euclid(12) + 1);
    seconds_since_1970(year, month, day, [hour, minute, second])?.into_value(cx)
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
