//! Exception types and exception objects (`py/objexcept.c`).
//!
//! An exception is a block with its class, its arguments and, for one that the
//! VM raises itself, the error as numbers. Its arguments are made from those
//! numbers only when a program asks for them, so raising allocates one block.
//! Its traceback is in a second block, which it can do without.

// The list of types and their bases, and the arguments that `OSError` shows
// with an error number, are those of MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objexcept.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

// The match of `except` follows `mp_binary_op`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/runtime.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

pub(crate) mod text;
pub(crate) mod trace;

use crate::error::Encoded;
use crate::heap::{Heap, Kind};
use crate::object::{self, Object, Type, static_object};
use crate::ops::types::EMPTY_SLOTS;
use crate::{Context, Error, Fault, Reply, Value, names};

// Values of an exception block.
const CLASS: usize = 0;
/// The tuple of arguments, `NULL` while it has not been made.
const ARGS: usize = 1;
const P1: usize = 2;
const P2: usize = 3;
/// The entries of the traceback: see `trace`.
const TRACE: usize = 4;
const VALUES: usize = 5;
// Raw words.
/// The number of the error, 0 for an exception that got its arguments.
const CODE: usize = 0;
const A: usize = 1;
const B: usize = 2;
const TRACE_LEN: usize = 3;
pub(crate) const RAW_WORDS: usize = 4;

/// The most bases between a class and `BaseException`.
const MAX_BASES: usize = 16;

macro_rules! exception_types {
    ($($name:ident: $base:expr,)*) => {
        /// The built-in exception types, named like the values that stand for
        /// them.
        pub mod types {
            use super::*;

            $(pub static $name: Type = Type {
                name: names::$name,
                object: object::$name,
                base: $base,
                attribute: Some(attribute),
                set_attribute: Some(set_attribute),
                print: Some(text::print),
                ..EMPTY_SLOTS
            };)*
        }

        /// Each type by its name, for the built-in names.
        pub(crate) const ALL: &[(Value, Value)] = &[$((names::$name, object::$name),)*];
    };
}

exception_types! {
    BASE_EXCEPTION: Value::NULL,
    SYSTEM_EXIT: object::BASE_EXCEPTION,
    KEYBOARD_INTERRUPT: object::BASE_EXCEPTION,
    GENERATOR_EXIT: object::BASE_EXCEPTION,
    EXCEPTION: object::BASE_EXCEPTION,
    STOP_ASYNC_ITERATION: object::EXCEPTION,
    STOP_ITERATION: object::EXCEPTION,
    ARITHMETIC_ERROR: object::EXCEPTION,
    OVERFLOW_ERROR: object::ARITHMETIC_ERROR,
    ZERO_DIVISION_ERROR: object::ARITHMETIC_ERROR,
    ASSERTION_ERROR: object::EXCEPTION,
    ATTRIBUTE_ERROR: object::EXCEPTION,
    EOF_ERROR: object::EXCEPTION,
    IMPORT_ERROR: object::EXCEPTION,
    LOOKUP_ERROR: object::EXCEPTION,
    INDEX_ERROR: object::LOOKUP_ERROR,
    KEY_ERROR: object::LOOKUP_ERROR,
    MEMORY_ERROR: object::EXCEPTION,
    NAME_ERROR: object::EXCEPTION,
    OS_ERROR: object::EXCEPTION,
    RUNTIME_ERROR: object::EXCEPTION,
    NOT_IMPLEMENTED_ERROR: object::RUNTIME_ERROR,
    SYNTAX_ERROR: object::EXCEPTION,
    INDENTATION_ERROR: object::SYNTAX_ERROR,
    TYPE_ERROR: object::EXCEPTION,
    VALUE_ERROR: object::EXCEPTION,
    UNICODE_ERROR: object::VALUE_ERROR,
}

/// Whether `class` is `of` or inherits from it. A class of Python (RS13) goes
/// here too.
pub fn is_subclass(class: Value, of: Value) -> bool {
    let mut class = class;
    for _ in 0..MAX_BASES {
        if class == of {
            return true;
        }
        match static_object(class) {
            Some(Object::Type(kind)) if !kind.base.is_null() => class = kind.base,
            _ => return false,
        }
    }
    false
}

/// Whether a value is a class of exceptions.
pub fn is_exception_type(value: Value) -> bool {
    is_subclass(value, object::BASE_EXCEPTION)
}

/// Whether a value is an exception.
pub fn is_instance(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Exception)
}

fn alloc(heap: &mut Heap<'_>, class: Value) -> Result<Value, Fault> {
    let exception = heap.alloc(Kind::Exception, RAW_WORDS + VALUES)?;
    set(heap, exception, CLASS, class)?;
    Ok(exception)
}

fn set(heap: &mut Heap<'_>, exception: Value, at: usize, value: Value) -> Result<(), Fault> {
    if heap.values_mut(exception)?.set(at, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

fn get(heap: &Heap<'_>, exception: Value, at: usize) -> Result<Value, Fault> {
    if heap.kind(exception)? != Kind::Exception {
        return Err(Fault::Corrupt);
    }
    heap.values(exception)?.get(at).ok_or(Fault::Corrupt)
}

fn raw(heap: &Heap<'_>, exception: Value, at: usize) -> Result<u32, Fault> {
    if heap.kind(exception)? != Kind::Exception {
        return Err(Fault::Corrupt);
    }
    heap.payload(exception)?
        .get(at)
        .copied()
        .ok_or(Fault::Corrupt)
}

fn set_raw(heap: &mut Heap<'_>, exception: Value, at: usize, word: u32) -> Result<(), Fault> {
    *heap.raw_mut(exception)?.get_mut(at).ok_or(Fault::Corrupt)? = word;
    Ok(())
}

/// An exception of `class` with these arguments, which are a tuple.
pub(crate) fn new(heap: &mut Heap<'_>, class: Value, args: Value) -> Result<Value, Fault> {
    let exception = alloc(heap, class)?;
    set(heap, exception, ARGS, args)?;
    Ok(exception)
}

/// The exception of an error of the VM.
pub(crate) fn new_error(heap: &mut Heap<'_>, error: Error) -> Result<Value, Fault> {
    let exception = alloc(heap, error.class())?;
    let Encoded {
        code,
        a,
        b,
        values: [first, second],
    } = error.encode();
    set_raw(heap, exception, CODE, code)?;
    set_raw(heap, exception, A, a)?;
    set_raw(heap, exception, B, b)?;
    set(heap, exception, P1, first)?;
    set(heap, exception, P2, second)?;
    Ok(exception)
}

pub fn class_of(heap: &Heap<'_>, exception: Value) -> Result<Value, Fault> {
    get(heap, exception, CLASS)
}

/// The value of a `StopIteration`, its first argument. It allocates nothing.
pub(crate) fn stop_value(heap: &Heap<'_>, exception: Value) -> Result<Value, Fault> {
    let args = get(heap, exception, ARGS)?;
    if args.is_null() {
        return Ok(match error_of(heap, exception)? {
            Some(Error::StopIteration(value)) => value,
            _ => Value::NONE,
        });
    }
    Ok(match args == Value::EMPTY_TUPLE {
        true => Value::NONE,
        false => heap.values(args)?.get(0).ok_or(Fault::Corrupt)?,
    })
}

/// The error that the VM raised this exception for, `None` for one that a
/// program made.
pub(crate) fn error_of(heap: &Heap<'_>, exception: Value) -> Result<Option<Error>, Fault> {
    let code = raw(heap, exception, CODE)?;
    if code == 0 {
        return Ok(None);
    }
    Ok(Error::decode(Encoded {
        code,
        a: raw(heap, exception, A)?,
        b: raw(heap, exception, B)?,
        values: [get(heap, exception, P1)?, get(heap, exception, P2)?],
    }))
}

/// The arguments, which are made now if nobody has asked for them before.
pub(crate) fn args(cx: &mut Context<'_, '_>, exception: Value) -> Result<Value, Fault> {
    let args = get(cx.heap, exception, ARGS)?;
    if !args.is_null() {
        return Ok(args);
    }
    let argument = match error_of(cx.heap, exception)? {
        Some(Error::Key(key)) => Some(key),
        Some(Error::StopIteration(value)) => Some(value).filter(|&value| value != Value::NONE),
        Some(error) => text::message_str(cx, error)?,
        None => return Err(Fault::Corrupt),
    };
    let args = match argument {
        Some(argument) => {
            let tuple = cx.heap.alloc_filling(Kind::Tuple, 1)?;
            cx.heap.fill(tuple, &[argument])?;
            tuple
        }
        None => Value::EMPTY_TUPLE,
    };
    set(cx.heap, exception, ARGS, args)?;
    Ok(args)
}

/// `args`, and `value` and `errno`, which are the first of them.
fn attribute(
    cx: &mut Context<'_, '_>,
    exception: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    if name != names::ARGS && name != names::VALUE && name != names::ERRNO {
        return Ok(None);
    }
    let args = args(cx, exception)?;
    if name == names::ARGS {
        return Ok(Some(args));
    }
    Ok(Some(match args {
        Value::EMPTY_TUPLE => Value::NONE,
        _ => cx.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?,
    }))
}

/// Only `__traceback__ = None` is stored, which drops the traceback.
fn set_attribute(
    cx: &mut Context<'_, '_>,
    exception: Value,
    name: Value,
    value: Value,
) -> Result<Reply, Fault> {
    if name != names::__TRACEBACK__ || value != Value::NONE {
        return Ok(Reply::Unsupported);
    }
    trace::clear(cx.heap, exception)?;
    Ok(Reply::Value(Value::NONE))
}

/// `except classes:` for this value, as `mp_binary_op` of `py/runtime.c`. The
/// inner error is what is no class of exceptions: `classes` itself, or the item
/// of the tuple.
pub(crate) fn matches(
    cx: &mut Context<'_, '_>,
    value: Value,
    classes: Value,
) -> Result<Result<bool, Value>, Fault> {
    let class = match is_instance(cx.heap, value)? {
        true => class_of(cx.heap, value)?,
        false => value,
    };
    if is_exception_type(classes) {
        return Ok(Ok(is_subclass(class, classes)));
    }
    let count = match classes {
        Value::EMPTY_TUPLE => 0,
        _ if classes.is_reference() && cx.heap.kind(classes)? == Kind::Tuple => {
            cx.heap.values(classes)?.len()
        }
        _ => return Ok(Err(classes)),
    };
    for at in 0..count {
        let of = cx.heap.values(classes)?.get(at).ok_or(Fault::Corrupt)?;
        if !is_exception_type(of) {
            return Ok(Err(of));
        }
        cx.charge(1);
        if is_subclass(class, of) {
            return Ok(Ok(true));
        }
    }
    Ok(Ok(false))
}
