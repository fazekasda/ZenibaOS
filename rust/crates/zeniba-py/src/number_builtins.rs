//! The built-in functions of numbers that need no frame: `float`, `bool`,
//! `abs`, `hash`, `int.from_bytes` and `int.to_bytes`, as `py/objint.c`,
//! `py/objfloat.c` and `py/modbuiltins.c` of MicroPython.

// The checks of the arguments and their order follow this file.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objint.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::class;
use crate::dict_methods::view;
use crate::float;
use crate::heap::Kind;
use crate::int::{self, MAX_DIGITS};
use crate::object::{self, Builtin};
use crate::ops::{self, UnaryOp, number};
use crate::string;
use crate::{Class, Context, Error, Fault, Later, Value, dict, memoryview, names, set_methods};

/// The bytes of an integer of [`MAX_DIGITS`].
const MAX_BYTES: usize = MAX_DIGITS * 4;

const fn builtin(
    name: Value,
    min: u16,
    max: u16,
    function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
) -> Builtin {
    Builtin {
        name,
        owner: Value::NULL,
        min,
        max,
        function,
    }
}

pub(crate) static FLOAT: Builtin = builtin(names::FLOAT, 0, 1, new_float);
pub(crate) static BOOL: Builtin = builtin(names::BOOL, 0, 1, new_bool);
pub(crate) static ABS: Builtin = builtin(names::ABS, 1, 1, abs);
/// A class method: the class comes first.
pub(crate) static FROM_BYTES: Builtin = builtin(names::FROM_BYTES, 2, 4, from_bytes);
/// The VM lays out its arguments as `self`, `length`, `byteorder` and
/// `signed`, each `NULL` if it is not given, because it takes keywords.
pub(crate) static TO_BYTES: Builtin = Builtin {
    owner: object::INT_TYPE,
    ..builtin(names::TO_BYTES, 1, u16::MAX, to_bytes)
};

/// The value of an argument that has to be an integer of a machine word, as
/// `mp_obj_get_int`.
pub(crate) fn word(cx: &mut Context<'_, '_>, value: Value) -> Result<i32, Fault> {
    let value = class::native_part(cx.heap, value)?;
    if let Some(n) = ops::as_number(value).as_int() {
        return Ok(n);
    }
    if int::is_int(cx.heap, value)? {
        return match int::to_word(cx.heap, value)? {
            Some(n) => Ok(n),
            None => Err(cx.raise(Error::IntOverflow)),
        };
    }
    let name = ops::type_name(cx, value)?;
    Err(cx.raise(Error::CannotConvertInt(name)))
}

fn new_float(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let Some(&value) = args.first() else {
        return float::new(cx.heap, 0.0);
    };
    if float::is_float(cx.heap, value)? {
        return Ok(value);
    }
    memoryview::refuse_unreadable(cx, value)?;
    if let Some(text) = string::buffer(cx.heap, value)? {
        let len = text.len();
        let parsed = float::parse(text);
        cx.charge(len / 4);
        return match parsed {
            Ok(x) => float::new(cx.heap, x),
            Err(error) => Err(number::float_fault(cx, error)),
        };
    }
    cx.charge(number::size(cx, value)?);
    match float::operand(cx.heap, value)? {
        Some(x) => float::new(cx.heap, x),
        None => {
            let name = ops::type_name(cx, value)?;
            Err(cx.raise(Error::CannotConvertFloat(name)))
        }
    }
}

fn new_bool(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    match args.first() {
        Some(&value) => Ok(Value::bool(ops::truth(cx, value)?)),
        None => Ok(Value::FALSE),
    }
}

fn abs(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[value] = args else {
        return Err(Fault::Corrupt);
    };
    ops::unary(cx, UnaryOp::Abs, value)
}

/// The hash of a number. Texts are hashed by a job (`text_builtins`).
pub(crate) fn hash(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    let value = ops::as_number(value);
    if value.as_int().is_some() {
        return Ok(value);
    }
    let hash = if float::is_float(cx.heap, value)? {
        float::hash(float::get(cx.heap, value)?)
    } else if int::is_int(cx.heap, value)? {
        cx.charge(1);
        int::hash(cx.heap, value)?
    } else if set_methods::is_set(cx.heap, value)? {
        match cx.heap.kind(value)? {
            Kind::FrozenSet => set_methods::hash(cx, value)?,
            _ => {
                let name = ops::type_name(cx, value)?;
                return Err(cx.raise(Error::Unhashable(name)));
            }
        }
    } else if is_key_view(cx, value)? || has_no_hash(cx, value)? {
        // A view of keys or items compares by content and has no hash.
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::Unhashable(name)));
    } else if matches!(value.class(), Class::Constant(_))
        && let Some(hash) = dict::direct_hash(cx.heap, value)?
    {
        hash.cast_signed()
    } else if let Some(hash) = dict::identity_hash(cx.heap, value)? {
        hash.cast_signed()
    } else {
        return ops::not_yet(cx, Later::Rs13);
    };
    match Value::int(hash) {
        Some(small) => Ok(small),
        None => int::from_i64(cx.heap, i64::from(hash)),
    }
}

fn is_key_view(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference()
        && cx.heap.kind(value)? == Kind::View
        && view::which(cx.heap, value)? != view::VALUES)
}

/// Whether MicroPython refuses to hash a value of this kind.
fn has_no_hash(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference()
        && matches!(
            cx.heap.kind(value)?,
            Kind::Range | Kind::Slice | Kind::MemoryView | Kind::ByteArray
        ))
}

/// Whether the argument asks for the lowest byte first. MicroPython takes any
/// other value for `"big"`.
fn little(order: Option<&Value>) -> bool {
    order == Some(&names::LITTLE)
}

fn from_bytes(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[_, source, ..] = args else {
        return Err(Fault::Corrupt);
    };
    let source = class::native_part(cx.heap, source)?;
    memoryview::refuse_unreadable(cx, source)?;
    let Some(len) = string::buffer(cx.heap, source)?.map(<[u8]>::len) else {
        return Err(cx.raise(Error::BufferRequired));
    };
    if len > MAX_BYTES {
        return Err(cx.raise(Error::IntTooLarge));
    }
    cx.charge(len / 2);
    let made = int::from_bytes(cx.heap, source, little(args.get(2)))?;
    number::bounded(cx, made)
}

fn to_bytes(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[value, length, order, signed] = args else {
        return Err(Fault::Corrupt);
    };
    let length = match length.is_null() {
        true => 1,
        false => word(cx, length)?,
    };
    let Ok(length) = usize::try_from(length) else {
        return Err(cx.raise(Error::Raised(object::VALUE_ERROR)));
    };
    if length > MAX_BYTES {
        return Err(cx.raise(Error::IntTooLarge));
    }
    let signed = !signed.is_null() && ops::truth(cx, signed)?;
    cx.charge(length / 2);
    int::to_bytes(cx.heap, value, length, little(Some(&order)), signed)
        .map_err(|failure| number::int_fault(cx, failure))
}
