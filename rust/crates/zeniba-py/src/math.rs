//! The module `math`, on `f32` with `libm`. `factorial` is in `vm/library.rs`,
//! because it has no bound.

// The names and what the functions do follow MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modmath.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use core::f32::consts::{E, PI, TAU};

use crate::bind::{Arg, Function, Param, Ret};
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::ops::number::int_fault;
use crate::{Context, Error, Fault, Value, float, int, object};

const fn needed(name: &'static str) -> Param {
    Param {
        name,
        required: true,
    }
}

const fn optional(name: &'static str) -> Param {
    Param {
        name,
        required: false,
    }
}

const X: &[Param] = &[needed("x")];
const XY: &[Param] = &[needed("x"), needed("y")];
const LOG: &[Param] = &[needed("x"), optional("base")];
const ISCLOSE: &[Param] = &[
    needed("a"),
    needed("b"),
    optional("rel_tol"),
    optional("abs_tol"),
];

fn arg(cx: &mut Context<'_, '_>, args: &[Value], at: usize) -> Result<f32, Fault> {
    let value = args.get(at).copied().ok_or(Fault::Corrupt)?;
    <f32 as Arg>::take(cx, value)
}

fn domain<T>(cx: &mut Context<'_, '_>) -> Result<T, Fault> {
    Err(cx.raise(Error::MathDomain))
}

/// The result of a function, which must not turn a number into NaN or a
/// finite one into an infinity.
fn checked(cx: &mut Context<'_, '_>, x: f32, y: f32, result: f32) -> Result<Value, Fault> {
    if (result.is_nan() && !x.is_nan() && !y.is_nan())
        || (result.is_infinite() && !x.is_infinite() && !y.is_infinite())
    {
        return domain(cx);
    }
    result.into_value(cx)
}

fn one(cx: &mut Context<'_, '_>, args: &[Value], f: fn(f32) -> f32) -> Result<Value, Fault> {
    let x = arg(cx, args, 0)?;
    checked(cx, x, 0.0, f(x))
}

fn two(cx: &mut Context<'_, '_>, args: &[Value], f: fn(f32, f32) -> f32) -> Result<Value, Fault> {
    let (x, y) = (arg(cx, args, 0)?, arg(cx, args, 1)?);
    checked(cx, x, y, f(x, y))
}

macro_rules! functions {
    ($($name:ident $params:ident |$cx:ident, $args:ident| $body:expr;)*) => {$(
        static $name: Function = Function::new($params, false, false, |$cx, $args, _| $body);
    )*};
}

/// `libm` gives a number for some arguments below 1, which have none.
fn acosh(x: f32) -> f32 {
    match x < 1.0 {
        true => f32::NAN,
        false => libm::acoshf(x),
    }
}

functions! {
    SQRT X |cx, a| one(cx, a, libm::sqrtf);
    EXP X |cx, a| one(cx, a, libm::expf);
    EXPM1 X |cx, a| one(cx, a, libm::expm1f);
    LOG2 X |cx, a| one(cx, a, libm::log2f);
    LOG10 X |cx, a| one(cx, a, libm::log10f);
    COSH X |cx, a| one(cx, a, libm::coshf);
    SINH X |cx, a| one(cx, a, libm::sinhf);
    TANH X |cx, a| one(cx, a, libm::tanhf);
    ACOSH X |cx, a| one(cx, a, acosh);
    ASINH X |cx, a| one(cx, a, libm::asinhf);
    ATANH X |cx, a| one(cx, a, libm::atanhf);
    COS X |cx, a| one(cx, a, libm::cosf);
    SIN X |cx, a| one(cx, a, libm::sinf);
    TAN X |cx, a| one(cx, a, libm::tanf);
    ACOS X |cx, a| one(cx, a, libm::acosf);
    ASIN X |cx, a| one(cx, a, libm::asinf);
    ATAN X |cx, a| one(cx, a, libm::atanf);
    FABS X |cx, a| one(cx, a, libm::fabsf);
    ERF X |cx, a| one(cx, a, libm::erff);
    ERFC X |cx, a| one(cx, a, libm::erfcf);
    LGAMMA X |cx, a| one(cx, a, libm::lgammaf);
    GAMMA X |cx, a| gamma(cx, a);
    POW XY |cx, a| two(cx, a, libm::powf);
    ATAN2 XY |cx, a| two(cx, a, libm::atan2f);
    COPYSIGN XY |cx, a| two(cx, a, libm::copysignf);
    FMOD XY |cx, a| two(cx, a, libm::fmodf);
    CEIL X |cx, a| whole(cx, a, float::ceil);
    FLOOR X |cx, a| whole(cx, a, float::floor);
    TRUNC X |cx, a| whole(cx, a, int::from_f32);
    ISFINITE X |cx, a| Ok(Value::bool(arg(cx, a, 0)?.is_finite()));
    ISINF X |cx, a| Ok(Value::bool(arg(cx, a, 0)?.is_infinite()));
    ISNAN X |cx, a| Ok(Value::bool(arg(cx, a, 0)?.is_nan()));
    RADIANS X |cx, a| (arg(cx, a, 0)? * (PI / 180.0)).into_value(cx);
    DEGREES X |cx, a| (arg(cx, a, 0)? * (180.0 / PI)).into_value(cx);
    LDEXP XY |cx, a| ldexp(cx, a);
    FREXP X |cx, a| libm::frexpf(arg(cx, a, 0)?).into_value(cx);
    MODF X |cx, a| modf(cx, a);
}

static LOG_: Function = Function::new(LOG, false, false, |cx, a, _| log(cx, a));
static ISCLOSE_: Function = Function::new(ISCLOSE, true, false, |cx, a, _| isclose(cx, a));

fn whole(
    cx: &mut Context<'_, '_>,
    args: &[Value],
    f: fn(&mut crate::heap::Heap<'_>, f32) -> Result<Value, int::Failure>,
) -> Result<Value, Fault> {
    let x = arg(cx, args, 0)?;
    f(cx.heap, x).map_err(|failure| int_fault(cx, failure))
}

fn gamma(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    if arg(cx, args, 0)? == f32::NEG_INFINITY {
        return domain(cx);
    }
    one(cx, args, libm::tgammaf)
}

fn ldexp(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let x = arg(cx, args, 0)?;
    let exponent = args.get(1).copied().ok_or(Fault::Corrupt)?;
    let exponent = <i32 as Arg>::take(cx, exponent)?;
    libm::ldexpf(x, exponent).into_value(cx)
}

fn modf(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let (fraction, whole) = libm::modff(arg(cx, args, 0)?);
    (fraction, whole).into_value(cx)
}

fn log(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let x = arg(cx, args, 0)?;
    if x <= 0.0 {
        return domain(cx);
    }
    let result = libm::logf(x);
    if args.get(1).is_none_or(|base| base.is_null()) {
        return result.into_value(cx);
    }
    let base = arg(cx, args, 1)?;
    if base <= 0.0 {
        return domain(cx);
    }
    if base == 1.0 {
        return Err(cx.raise(Error::ZeroDivision));
    }
    (result / libm::logf(base)).into_value(cx)
}

fn isclose(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let (a, b) = (arg(cx, args, 0)?, arg(cx, args, 1)?);
    let given = |at: usize| args.get(at).is_some_and(|value| !value.is_null());
    let relative = match given(2) {
        true => arg(cx, args, 2)?,
        false => 1e-9,
    };
    let absolute = match given(3) {
        true => arg(cx, args, 3)?,
        false => 0.0,
    };
    if relative < 0.0 || absolute < 0.0 {
        return domain(cx);
    }
    if a == b {
        return Ok(Value::TRUE);
    }
    let difference = libm::fabsf(a - b);
    let close = !difference.is_infinite()
        && (difference <= absolute
            || difference <= libm::fabsf(relative * a)
            || difference <= libm::fabsf(relative * b));
    Ok(Value::bool(close))
}

macro_rules! members {
    ($($name:literal => $member:expr,)*) => {
        &ordered([$((required($name), $member),)*])
    };
}

pub(crate) static MATH: Module = Module::new(required("math"), {
    const MEMBERS: &[(Value, Member)] = members! {
        "acos" => Member::Function(&ACOS),
        "acosh" => Member::Function(&ACOSH),
        "asin" => Member::Function(&ASIN),
        "asinh" => Member::Function(&ASINH),
        "atan" => Member::Function(&ATAN),
        "atan2" => Member::Function(&ATAN2),
        "atanh" => Member::Function(&ATANH),
        "ceil" => Member::Function(&CEIL),
        "copysign" => Member::Function(&COPYSIGN),
        "cos" => Member::Function(&COS),
        "cosh" => Member::Function(&COSH),
        "degrees" => Member::Function(&DEGREES),
        "e" => Member::Float(E),
        "erf" => Member::Function(&ERF),
        "erfc" => Member::Function(&ERFC),
        "exp" => Member::Function(&EXP),
        "expm1" => Member::Function(&EXPM1),
        "fabs" => Member::Function(&FABS),
        "factorial" => Member::Value(object::MATH_FACTORIAL),
        "floor" => Member::Function(&FLOOR),
        "fmod" => Member::Function(&FMOD),
        "frexp" => Member::Function(&FREXP),
        "gamma" => Member::Function(&GAMMA),
        "inf" => Member::Float(f32::INFINITY),
        "isclose" => Member::Function(&ISCLOSE_),
        "isfinite" => Member::Function(&ISFINITE),
        "isinf" => Member::Function(&ISINF),
        "isnan" => Member::Function(&ISNAN),
        "ldexp" => Member::Function(&LDEXP),
        "lgamma" => Member::Function(&LGAMMA),
        "log" => Member::Function(&LOG_),
        "log10" => Member::Function(&LOG10),
        "log2" => Member::Function(&LOG2),
        "modf" => Member::Function(&MODF),
        "nan" => Member::Float(f32::NAN),
        "pi" => Member::Float(PI),
        "pow" => Member::Function(&POW),
        "radians" => Member::Function(&RADIANS),
        "sin" => Member::Function(&SIN),
        "sinh" => Member::Function(&SINH),
        "sqrt" => Member::Function(&SQRT),
        "tan" => Member::Function(&TAN),
        "tanh" => Member::Function(&TANH),
        "tau" => Member::Float(TAU),
        "trunc" => Member::Function(&TRUNC),
    };
    MEMBERS
});
