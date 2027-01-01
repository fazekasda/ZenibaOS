//! The built-in names, the functions among them and how values print. RS13 adds
//! the rest.

use crate::exception;
use crate::object::{self, Builtin, TextFn};
use crate::ops::{self, Reply, types};
use crate::string::str_bytes;
use crate::{Context, Error, Fault, Later, Value, int, names};

/// What a name that no namespace of the module has stands for.
const BUILTINS: &[(Value, Value)] = &[
    (names::PRINT, object::PRINT),
    (names::CALLABLE, object::CALLABLE),
    (names::ID, object::ID),
    (names::GLOBALS, object::GLOBALS),
    (names::LOCALS, object::LOCALS),
    (names::DIR, object::DIR),
    (names::ELLIPSIS, Value::ELLIPSIS),
    (names::LEN, object::LEN),
    (names::ALL, object::ALL),
    (names::ANY, object::ANY),
    (names::NEXT, object::NEXT),
    (names::SUM, object::SUM),
    (names::SORTED, object::SORTED),
    (names::MIN, object::MIN),
    (names::MAX, object::MAX),
    (names::ABS, object::ABS),
    (names::BIN, object::BIN),
    (names::DIVMOD, object::DIVMOD),
    (names::FLOAT, object::FLOAT_TYPE),
    (names::HASH, object::HASH),
    (names::HEX, object::HEX),
    (names::CHR, object::CHR),
    (names::ORD, object::ORD),
    (names::OCT, object::OCT),
    (names::POW, object::POW),
    (names::REPR, object::REPR),
    (names::ROUND, object::ROUND),
    (names::BOOL, object::BOOL_TYPE),
    (names::BYTES, object::BYTES_TYPE),
    (names::BYTEARRAY, object::BYTEARRAY_TYPE),
    (names::MEMORYVIEW, object::MEMORYVIEW_TYPE),
    (names::DICT, object::DICT_TYPE),
    (names::INT, object::INT_TYPE),
    (names::LIST, object::LIST_TYPE),
    (names::RANGE, object::RANGE_TYPE),
    (names::ENUMERATE, object::ENUMERATE_TYPE),
    (names::ZIP, object::ZIP_TYPE),
    (names::MAP, object::MAP_TYPE),
    (names::FILTER, object::FILTER_TYPE),
    (names::REVERSED, object::REVERSED_TYPE),
    (names::ITER, object::ITER),
    (names::SET, object::SET_TYPE),
    (names::FROZENSET, object::FROZENSET_TYPE),
    (names::SLICE, object::SLICE_TYPE),
    (names::STR, object::STR_TYPE),
    (names::TUPLE, object::TUPLE_TYPE),
    (names::TYPE, object::TYPE_TYPE),
    (names::OBJECT, object::OBJECT_TYPE),
    (names::NOT_IMPLEMENTED, Value::NOT_IMPLEMENTED),
    (names::PROPERTY, object::PROPERTY_TYPE),
    (names::STATICMETHOD, object::STATICMETHOD_TYPE),
    (names::CLASSMETHOD, object::CLASSMETHOD_TYPE),
    (names::SUPER, object::SUPER_TYPE),
    (names::GETATTR, object::GETATTR),
    (names::HASATTR, object::HASATTR),
    (names::SETATTR, object::SETATTR),
    (names::DELATTR, object::DELATTR),
    (names::ISINSTANCE, object::ISINSTANCE),
    (names::ISSUBCLASS, object::ISSUBCLASS),
    (names::COMPILE, object::COMPILE),
    (names::EVAL, object::EVAL),
    (names::EXEC, object::EXEC),
    (names::EXECFILE, object::EXECFILE),
    (names::__IMPORT__, object::IMPORT),
    (names::__REPL_PRINT__, object::REPL_PRINT),
    // The name of the module of the built-ins, which code finds where its
    // globals have none.
    (names::__NAME__, names::BUILTINS),
];

pub(crate) static CALLABLE: TextFn = TextFn {
    name: names::CALLABLE,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: |cx, args| {
        let &[value] = args else {
            return Err(Fault::Corrupt);
        };
        Ok(Reply::Value(Value::bool(ops::callable(cx, value)?)))
    },
};

/// The address of a value, which no two values that live have in common, as
/// nothing moves.
pub(crate) static ID: TextFn = TextFn {
    name: names::ID,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: |cx, args| {
        let &[value] = args else {
            return Err(Fault::Corrupt);
        };
        let id = int::from_u32(cx.heap, value.bits())?;
        Ok(Reply::Value(id))
    },
};

/// The built-in of this name.
pub(crate) fn lookup(name: Value) -> Option<Value> {
    let mut all = BUILTINS.iter().chain(exception::ALL);
    all.find(|entry| entry.0 == name).map(|e| e.1)
}

pub(crate) static PRINT_FUNCTION: Builtin = Builtin {
    name: names::PRINT,
    owner: Value::NULL,
    min: 0,
    max: u16::MAX,
    function: print,
};

/// The values with a space between them, and a new line. It allocates nothing,
/// so it never runs a second time.
fn print(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    for (at, &value) in args.iter().enumerate() {
        if at != 0 {
            cx.host.write(b" ");
        }
        match ops::type_of(cx, value)?.print {
            Some(slot) => slot(cx, value)?,
            None => return Err(cx.raise(Error::NotImplemented(Later::Rs13))),
        }
    }
    cx.host.write(b"\n");
    Ok(Value::NONE)
}

pub(crate) fn print_constant(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let text: &[u8] = match value {
        Value::NONE => b"None",
        Value::FALSE => b"False",
        Value::TRUE => b"True",
        Value::NOT_IMPLEMENTED => b"NotImplemented",
        Value::ELLIPSIS => b"Ellipsis",
        _ => return Err(Fault::Corrupt),
    };
    cx.host.write(text);
    Ok(())
}

pub(crate) fn print_int(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let n = value.as_int().ok_or(Fault::Corrupt)?;
    write_decimal(cx, n)
}

pub(crate) fn write_decimal(cx: &mut Context<'_, '_>, n: i32) -> Result<(), Fault> {
    // A 32 bit integer has at most 10 digits.
    let mut text = [0; 11];
    let mut rest = n.unsigned_abs();
    let mut start = text.len();
    for (at, byte) in text.iter_mut().enumerate().rev() {
        *byte = b'0' + (rest % 10) as u8;
        rest /= 10;
        start = at;
        if rest == 0 {
            break;
        }
    }
    if n < 0 {
        start = start.checked_sub(1).ok_or(Fault::Corrupt)?;
        *text.get_mut(start).ok_or(Fault::Corrupt)? = b'-';
    }
    cx.host.write(text.get(start..).ok_or(Fault::Corrupt)?);
    Ok(())
}

pub(crate) fn print_str(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let len = types::text_of(cx, value)?.len();
    cx.charge(len / 4);
    let text = str_bytes(cx.heap, value)?;
    cx.host.write(text);
    Ok(())
}
