//! The built-in functions of text that need no frame of their own: `len`,
//! `hash`, `ord`, `chr`, `str.encode` and `bytes.decode`. A long one goes on
//! as a job.

// Which arguments they take follows these files.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use crate::object::{self, Builtin, TextFn};
use crate::string::{self, Text};
use crate::{Context, Fault, Reply, Value, names, number_builtins, ops, text};

const fn function(
    name: Value,
    owner: Value,
    (min, max): (u16, u16),
    function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>,
) -> TextFn {
    TextFn {
        name,
        owner,
        min,
        max,
        function,
    }
}

pub(crate) static LEN: TextFn = function(names::LEN, Value::NULL, (1, 1), len);
pub(crate) static HASH: TextFn = function(names::HASH, Value::NULL, (1, 1), hash);
pub(crate) static ORD: TextFn = function(names::ORD, Value::NULL, (1, 1), ord);
pub(crate) static ENCODE: TextFn = function(names::ENCODE, object::STR_TYPE, (1, 3), encode);
pub(crate) static DECODE: TextFn = function(names::DECODE, object::BYTES_TYPE, (1, 3), decode);
pub(crate) static CHR: Builtin = Builtin {
    name: names::CHR,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: chr,
};

fn argument(args: &[Value], n: usize) -> Result<Value, Fault> {
    args.get(n).copied().ok_or(Fault::Corrupt)
}

fn len(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let value = argument(args, 0)?;
    match string::text(cx.heap, value)? {
        Some(Text::Str(_)) => text::count(value).begin(cx),
        _ => ops::length(cx, value).map(Reply::Value),
    }
}

fn hash(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let value = argument(args, 0)?;
    match string::text(cx.heap, value)? {
        Some(_) => text::Job::new(text::Op::Hash, value, Value::NULL).begin(cx),
        None => number_builtins::hash(cx, value).map(Reply::Value),
    }
}

fn ord(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let value = argument(args, 0)?;
    text::ord(cx, value)
}

fn chr(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let value = argument(args, 0)?;
    text::chr(cx, value)
}

fn encode(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let source = argument(args, 0)?;
    let name = args.get(1).copied().unwrap_or(Value::NULL);
    text::encode(cx, source, name)?.begin(cx)
}

fn decode(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let source = argument(args, 0)?;
    let name = args.get(1).copied().unwrap_or(Value::NULL);
    let errors = args.get(2).copied().unwrap_or(Value::NULL);
    text::decode(cx, source, name, errors)?.begin(cx)
}
