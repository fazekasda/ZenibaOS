//! The built-in functions of text that need no frame of their own: `len`,
//! `hash`, `ord`, `chr`, `str.encode` and `bytes.decode`. A long one goes on
//! as a job.

// Which arguments they take follows these files.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use crate::class::{self, KeyRule};
use crate::dict;
use crate::heap::Kind;
use crate::object::{self, Builtin, TextFn};
use crate::string::{self, Text};
use crate::{
    Context, Error, Fault, Reply, Value, bytearray, memoryview, names, number_builtins, ops, text,
};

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
pub(crate) static DECODE_ARRAY: TextFn =
    function(names::DECODE, object::BYTEARRAY_TYPE, (1, 3), decode);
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
    let mut value = argument(args, 0)?;
    if class::is_instance(cx.heap, value)? {
        match class::key_rule(cx, value)? {
            KeyRule::Method => return Ok(Reply::Frame(object::KEY_HASH, value, Value::NULL)),
            KeyRule::Part(part) => value = part,
            KeyRule::Identity => {}
            KeyRule::Unhashable => {
                let name = ops::type_name(cx, value)?;
                return Err(cx.raise(Error::Unhashable(name)));
            }
        }
    }
    // The empty tuple is a constant, which hashes as a dictionary takes it.
    if value == Value::EMPTY_TUPLE {
        let hash = dict::direct_hash(cx.heap, value)?.ok_or(Fault::Corrupt)?;
        let hash = Value::int(hash.cast_signed()).ok_or(Fault::Corrupt)?;
        return Ok(Reply::Value(hash));
    }
    if value.is_reference() && cx.heap.kind(value)? == Kind::Tuple {
        return Ok(Reply::Frame(object::TUPLE_HASH, value, Value::NULL));
    }
    // What MicroPython has no hash for, before the search for one.
    if value.is_reference() && matches!(cx.heap.kind(value)?, Kind::List | Kind::Dict | Kind::Set) {
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::Unhashable(name)));
    }
    match string::text(cx.heap, value)? {
        Some(_) => text::Job::new(text::Op::Hash, value, Value::NULL).begin(cx),
        None if bytearray::is(cx.heap, value)? || memoryview::is(cx.heap, value)? => {
            let name = ops::type_name(cx, value)?;
            Err(cx.raise(Error::Unhashable(name)))
        }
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

/// A method of `str` and of `bytes`: one object for each type, which checks
/// that the first argument is of it.
macro_rules! methods {
    ($($id:ident $name:ident ($min:literal, $max:literal) |$cx:ident, $args:ident| $body:expr;)*) => {
        $(
            pub(crate) static $id: [TextFn; 3] = {
                fn $name($cx: &mut Context<'_, '_>, $args: &[Value]) -> Result<Reply, Fault> {
                    $body
                }
                [
                    function(names::$id, object::STR_TYPE, ($min, $max), $name),
                    function(names::$id, object::BYTES_TYPE, ($min, $max), $name),
                    function(names::$id, object::BYTEARRAY_TYPE, ($min, $max), $name),
                ]
            };
        )*
    };
}

methods! {
    FIND find (2, 4) |cx, args| text::find(cx, args, false, false);
    RFIND rfind (2, 4) |cx, args| text::find(cx, args, true, false);
    INDEX index (2, 4) |cx, args| text::find(cx, args, false, true);
    RINDEX rindex (2, 4) |cx, args| text::find(cx, args, true, true);
    COUNT count (2, 4) |cx, args| text::occurrences(cx, args);
    STARTSWITH startswith (2, 4) |cx, args| text::affix(cx, args, false);
    ENDSWITH endswith (2, 4) |cx, args| text::affix(cx, args, true);
    STRIP strip (1, 2) |cx, args| text::strip(cx, args, text::LEFT | text::RIGHT);
    LSTRIP lstrip (1, 2) |cx, args| text::strip(cx, args, text::LEFT);
    RSTRIP rstrip (1, 2) |cx, args| text::strip(cx, args, text::RIGHT);
    SPLIT split (1, 3) |cx, args| text::split(cx, args, false);
    RSPLIT rsplit (1, 3) |cx, args| text::split(cx, args, true);
    SPLITLINES splitlines (1, 2) |cx, args| text::lines(cx, args);
    REPLACE replace (3, 4) |cx, args| text::replace(cx, args);
    PARTITION partition (2, 2) |cx, args| text::partition(cx, args, false);
    RPARTITION rpartition (2, 2) |cx, args| text::partition(cx, args, true);
    CENTER center (2, 2) |cx, args| text::center(cx, args);
    LOWER lower (1, 1) |cx, args| text::case(cx, args, false);
    UPPER upper (1, 1) |cx, args| text::case(cx, args, true);
    ISSPACE isspace (1, 1) |cx, args| text::is_all(cx, args, text::SPACE);
    ISALPHA isalpha (1, 1) |cx, args| text::is_all(cx, args, text::ALPHA);
    ISDIGIT isdigit (1, 1) |cx, args| text::is_all(cx, args, text::DIGIT);
    ISUPPER isupper (1, 1) |cx, args| text::is_all(cx, args, text::UPPER);
    ISLOWER islower (1, 1) |cx, args| text::is_all(cx, args, text::LOWER);
}

pub(crate) static HEX: TextFn = function(names::HEX, object::BYTES_TYPE, (1, 2), hex);
pub(crate) static HEX_ARRAY: TextFn = function(names::HEX, object::BYTEARRAY_TYPE, (1, 2), hex);
pub(crate) static HEX_VIEW: TextFn = function(names::HEX, object::MEMORYVIEW_TYPE, (1, 2), hex);
/// `memoryview(source)`.
pub(crate) static MEMORYVIEW: Builtin = Builtin {
    name: names::MEMORYVIEW,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: view,
};

fn view(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let source = argument(args, 0)?;
    memoryview::new(cx, source)
}
/// A class method: the first argument is the class.
pub(crate) static FROMHEX: TextFn = function(names::FROMHEX, Value::NULL, (2, 2), from_hex);

fn hex(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    text::hex(cx, args)
}

fn from_hex(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    text::from_hex(cx, args)
}

/// Whether this is `splitlines`, which takes `keepends` by name.
pub(crate) fn takes_keepends(function: &TextFn) -> bool {
    SPLITLINES.iter().any(|f| core::ptr::eq(f, function))
}
