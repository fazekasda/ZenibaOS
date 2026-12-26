//! The tables of the types that exist, and their slots. RS12 and RS13 add the
//! methods and the operations that are not here yet.

use super::{BinaryOp, Item, Reply, UnaryOp, check_key, int, not_yet, type_of};
use crate::float;
use crate::format;
use crate::heap::Kind;
use crate::int::is_int;
use crate::object::{self, Builtin, Object, Type, static_object};
use crate::string::{self, Text};
use crate::{Context, Error, Fault, Later, Value, builtins, code, dict, list, names};

pub(crate) const EMPTY_SLOTS: Type = Type {
    name: names::EMPTY,
    object: Value::NULL,
    members: &[],
    unary: None,
    binary: None,
    item: None,
    iterate: None,
    attribute: None,
    set_attribute: None,
    later: None,
    print: None,
    hash: None,
    construct: None,
    construct_stepped: Value::NULL,
    base: Value::NULL,
};

// The methods of MicroPython that do not exist here yet.
const STR_LATER: &[Value] = &[
    names::CENTER,
    names::COUNT,
    names::ENCODE,
    names::ENDSWITH,
    names::FIND,
    names::FORMAT,
    names::INDEX,
    names::ISALPHA,
    names::ISDIGIT,
    names::ISLOWER,
    names::ISSPACE,
    names::ISUPPER,
    names::JOIN,
    names::LOWER,
    names::LSTRIP,
    names::PARTITION,
    names::REPLACE,
    names::RFIND,
    names::RINDEX,
    names::RPARTITION,
    names::RSPLIT,
    names::RSTRIP,
    names::SPLIT,
    names::SPLITLINES,
    names::STARTSWITH,
    names::STRIP,
    names::UPPER,
];
const BYTES_LATER: &[Value] = &[
    names::CENTER,
    names::COUNT,
    names::DECODE,
    names::ENDSWITH,
    names::FIND,
    names::FORMAT,
    names::FROMHEX,
    names::HEX,
    names::INDEX,
    names::ISALPHA,
    names::ISDIGIT,
    names::ISLOWER,
    names::ISSPACE,
    names::ISUPPER,
    names::JOIN,
    names::LOWER,
    names::LSTRIP,
    names::PARTITION,
    names::REPLACE,
    names::RFIND,
    names::RINDEX,
    names::RPARTITION,
    names::RSPLIT,
    names::RSTRIP,
    names::SPLIT,
    names::SPLITLINES,
    names::STARTSWITH,
    names::STRIP,
    names::UPPER,
];
const LIST_LATER: &[Value] = &[
    names::CLEAR,
    names::COPY,
    names::COUNT,
    names::EXTEND,
    names::INDEX,
    names::INSERT,
    names::POP,
    names::REMOVE,
    names::REVERSE,
    names::SORT,
];
const DICT_LATER: &[Value] = &[
    names::CLEAR,
    names::COPY,
    names::FROMKEYS,
    names::GET,
    names::ITEMS,
    names::KEYS,
    names::POP,
    names::POPITEM,
    names::SETDEFAULT,
    names::UPDATE,
    names::VALUES,
    names::__DELITEM__,
    names::__GETITEM__,
    names::__SETITEM__,
];
const SET_LATER: &[Value] = &[
    names::ADD,
    names::CLEAR,
    names::COPY,
    names::DIFFERENCE,
    names::DIFFERENCE_UPDATE,
    names::DISCARD,
    names::INTERSECTION,
    names::INTERSECTION_UPDATE,
    names::ISDISJOINT,
    names::ISSUBSET,
    names::ISSUPERSET,
    names::POP,
    names::REMOVE,
    names::SYMMETRIC_DIFFERENCE,
    names::SYMMETRIC_DIFFERENCE_UPDATE,
    names::UNION,
    names::UPDATE,
    names::__CONTAINS__,
];

pub static NONE: Type = Type {
    name: names::NONE_TYPE,
    object: object::NONE_TYPE,
    print: Some(builtins::print_constant),
    ..EMPTY_SLOTS
};

/// The type of `...` and `NotImplemented`, which has no name in MicroPython.
pub static ELLIPSIS: Type = Type {
    object: object::ELLIPSIS_TYPE,
    ..EMPTY_SLOTS
};

pub static TYPE: Type = Type {
    name: names::TYPE,
    object: object::TYPE_TYPE,
    ..EMPTY_SLOTS
};

pub static BOOL: Type = Type {
    name: names::BOOL,
    object: object::BOOL_TYPE,
    print: Some(builtins::print_constant),
    ..EMPTY_SLOTS
};

pub static INT: Type = Type {
    name: names::INT,
    object: object::INT_TYPE,
    later: Some((Later::Rs12, &[names::FROM_BYTES, names::TO_BYTES])),
    unary: Some(int_unary),
    binary: Some(int_binary),
    print: Some(builtins::print_int),
    ..EMPTY_SLOTS
};

/// A float. It takes the slots of an integer block, but for its truth and
/// `print`.
pub static FLOAT: Type = Type {
    name: names::FLOAT,
    object: object::FLOAT_TYPE,
    unary: Some(float_unary),
    binary: Some(bigint_binary),
    attribute: Some(bigint_attribute),
    print: Some(float_print),
    ..EMPTY_SLOTS
};

/// An integer that is a block. It is an `int` too. Until RS12d connects the
/// operators to [`crate::int`], all but its truth is not made yet.
pub static BIGINT: Type = Type {
    name: names::INT,
    object: object::INT_TYPE,
    unary: Some(bigint_unary),
    binary: Some(bigint_binary),
    attribute: Some(bigint_attribute),
    print: Some(bigint_print),
    ..EMPTY_SLOTS
};

pub static STR: Type = Type {
    name: names::STR,
    object: object::STR_TYPE,
    later: Some((Later::Rs12, STR_LATER)),
    unary: Some(str_unary),
    binary: Some(text_binary),
    item: Some(text_item),
    iterate: Some(str_next),
    print: Some(builtins::print_str),
    ..EMPTY_SLOTS
};

pub static BYTES: Type = Type {
    name: names::BYTES,
    object: object::BYTES_TYPE,
    later: Some((Later::Rs12, BYTES_LATER)),
    unary: Some(bytes_unary),
    binary: Some(text_binary),
    item: Some(text_item),
    iterate: Some(bytes_next),
    ..EMPTY_SLOTS
};

pub static TUPLE: Type = Type {
    name: names::TUPLE,
    object: object::TUPLE_TYPE,
    later: Some((Later::Rs13, &[names::COUNT, names::INDEX])),
    unary: Some(tuple_unary),
    binary: Some(sequence_binary),
    item: Some(tuple_item),
    iterate: Some(tuple_next),
    ..EMPTY_SLOTS
};

pub static LIST: Type = Type {
    name: names::LIST,
    object: object::LIST_TYPE,
    later: Some((Later::Rs13, LIST_LATER)),
    members: &[(names::APPEND, object::LIST_APPEND)],
    unary: Some(list_unary),
    binary: Some(sequence_binary),
    item: Some(list_item),
    iterate: Some(list_next),
    construct_stepped: object::LIST_NEW,
    ..EMPTY_SLOTS
};

pub static DICT: Type = Type {
    name: names::DICT,
    object: object::DICT_TYPE,
    later: Some((Later::Rs13, DICT_LATER)),
    unary: Some(dict_unary),
    binary: Some(dict_binary),
    item: Some(dict_item),
    iterate: Some(dict_next),
    ..EMPTY_SLOTS
};

pub static SET: Type = Type {
    name: names::SET,
    object: object::SET_TYPE,
    later: Some((Later::Rs13, SET_LATER)),
    unary: Some(set_unary),
    binary: Some(set_binary),
    iterate: Some(set_next),
    ..EMPTY_SLOTS
};

pub static SLICE: Type = Type {
    name: names::SLICE,
    object: object::SLICE_TYPE,
    later: Some((
        Later::Rs13,
        &[names::START, names::STOP, names::STEP, names::INDICES],
    )),
    ..EMPTY_SLOTS
};

pub static FUNCTION: Type = Type {
    name: names::FUNCTION,
    object: object::FUNCTION_TYPE,
    later: Some((Later::Rs13, &[names::__GLOBALS__])),
    attribute: Some(function_attribute),
    ..EMPTY_SLOTS
};

pub static CLOSURE: Type = Type {
    name: names::CLOSURE,
    object: object::CLOSURE_TYPE,
    later: Some((Later::Rs13, &[names::__GLOBALS__])),
    attribute: Some(closure_attribute),
    ..EMPTY_SLOTS
};

pub static BOUND_METHOD: Type = Type {
    name: names::BOUND_METHOD,
    object: object::BOUND_METHOD_TYPE,
    ..EMPTY_SLOTS
};

pub static ITERATOR: Type = Type {
    name: names::ITERATOR,
    object: object::ITERATOR_TYPE,
    members: &[(names::__NEXT__, object::NEXT)],
    iterate: Some(iterator_next),
    ..EMPTY_SLOTS
};

pub static GENERATOR: Type = Type {
    name: names::GENERATOR,
    object: object::GENERATOR_TYPE,
    members: &[
        (names::CLOSE, object::GENERATOR_CLOSE),
        (names::SEND, object::GENERATOR_SEND),
        (names::THROW, object::GENERATOR_THROW),
        (names::__NEXT__, object::NEXT),
    ],
    iterate: Some(generator_next),
    ..EMPTY_SLOTS
};

/// Its items come from running it, which the VM does where it can. This slot
/// only says that a generator can be iterated.
fn generator_next(
    cx: &mut Context<'_, '_>,
    _: Value,
    _: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    not_yet(cx, Later::Rs13)
}

/// A closure has the attributes of its function.
fn closure_attribute(
    cx: &mut Context<'_, '_>,
    closure: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let function = cx.heap.values(closure)?.get(0).ok_or(Fault::Corrupt)?;
    function_attribute(cx, function, name)
}

fn function_attribute(
    cx: &mut Context<'_, '_>,
    function: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    if name != names::__NAME__ {
        return Ok(None);
    }
    // Only a function of Python has a name (`py/objfun.c`).
    if let Some(Object::Function(_) | Object::Stepped(_)) = static_object(function) {
        return Ok(None);
    }
    let code = cx.heap.values(function)?.get(0).ok_or(Fault::Corrupt)?;
    code::read(cx.heap, code)?.name(cx.heap).map(Some)
}

pub static LIST_APPEND: Builtin = Builtin {
    name: names::APPEND,
    owner: object::LIST_TYPE,
    min: 2,
    max: 2,
    function: list_append,
};

fn list_append(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[target, value] = args else {
        return Err(Fault::Corrupt);
    };
    let cost = list::growth_cost(cx.heap, target)?;
    cx.charge(cost);
    list::append(cx.heap, target, value)?;
    Ok(Value::NONE)
}

fn int_value(n: usize) -> Result<Reply, Fault> {
    let n = i32::try_from(n).ok().and_then(Value::int);
    n.map(Reply::Value).ok_or(Fault::Corrupt)
}

fn value(value: Value) -> Result<Reply, Fault> {
    Ok(Reply::Value(value))
}

fn int_unary(cx: &mut Context<'_, '_>, op: UnaryOp, operand: Value) -> Result<Reply, Fault> {
    let n = operand.as_int().ok_or(Fault::Corrupt)?;
    let result = match op {
        UnaryOp::Positive => Some(operand),
        // Only the smallest has no negative among the small integers.
        UnaryOp::Negative => n.checked_neg().and_then(Value::int),
        UnaryOp::Invert => Value::int(!n),
        UnaryOp::Bool => Some(Value::bool(n != 0)),
        UnaryOp::Not | UnaryOp::Len => return Ok(Reply::Unsupported),
    };
    match result {
        Some(result) => value(result),
        None => not_yet(cx, Later::Rs12),
    }
}

/// A block is never 0.
fn bigint_unary(cx: &mut Context<'_, '_>, op: UnaryOp, _: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Bool => value(Value::TRUE),
        UnaryOp::Len => Ok(Reply::Unsupported),
        _ => not_yet(cx, Later::Rs12),
    }
}

/// Until RS12d connects the operators to [`crate::float`], all but its truth
/// and `print` is not made yet.
fn float_unary(cx: &mut Context<'_, '_>, op: UnaryOp, operand: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Bool => value(Value::bool(float::truth(float::get(cx.heap, operand)?))),
        UnaryOp::Len => Ok(Reply::Unsupported),
        _ => not_yet(cx, Later::Rs12),
    }
}

fn float_print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let text = format::float_repr(float::get(cx.heap, value)?);
    cx.host.write(text.as_bytes());
    Ok(())
}

fn bigint_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    _: Value,
    _: Value,
) -> Result<Reply, Fault> {
    match op {
        // An `int` contains nothing, which is a `TypeError`.
        BinaryOp::In => Ok(Reply::Unsupported),
        _ => not_yet(cx, Later::Rs12),
    }
}

fn bigint_attribute(cx: &mut Context<'_, '_>, _: Value, _: Value) -> Result<Option<Value>, Fault> {
    not_yet(cx, Later::Rs12)
}

fn bigint_print(cx: &mut Context<'_, '_>, _: Value) -> Result<(), Fault> {
    not_yet(cx, Later::Rs12)
}

fn int_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let x = left.as_int().ok_or(Fault::Corrupt)?;
    if let Some(y) = right.as_int() {
        return int::binary(cx, op, x, y);
    }
    if op != BinaryOp::In && (is_int(cx.heap, right)? || float::is_float(cx.heap, right)?) {
        return not_yet(cx, Later::Rs12);
    }
    // A count times a sequence is the sequence times the count.
    let sequence = type_of(cx, right)?;
    let repeats = [
        object::STR_TYPE,
        object::BYTES_TYPE,
        object::TUPLE_TYPE,
        object::LIST_TYPE,
    ];
    match sequence.binary {
        Some(slot) if op.plain() == BinaryOp::Multiply && repeats.contains(&sequence.object) => {
            slot(cx, BinaryOp::Multiply, right, left)
        }
        _ => Ok(Reply::Unsupported),
    }
}

/// The bytes of a `str` or `bytes` value.
pub(crate) fn text_of<'a>(cx: &'a Context<'_, '_>, value: Value) -> Result<&'a [u8], Fault> {
    match string::text(cx.heap, value)? {
        Some(Text::Str(bytes) | Text::Bytes(bytes)) => Ok(bytes),
        None => Err(Fault::Corrupt),
    }
}

/// The length of a `str` counts characters.
fn str_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    if op != UnaryOp::Len {
        return Ok(Reply::Unsupported);
    }
    let text = text_of(cx, value)?;
    let bytes = text.len();
    let count = text.iter().filter(|&&byte| byte & 0xc0 != 0x80).count();
    cx.charge(bytes / 4);
    int_value(count)
}

fn bytes_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => int_value(text_of(cx, value)?.len()),
        _ => Ok(Reply::Unsupported),
    }
}

/// Whether a value can say how often a sequence is repeated.
fn is_count(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(super::number(value).as_int().is_some() || is_int(cx.heap, value)?)
}

/// Order between two of a kind. The rest is RS12's.
fn text_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let same = type_of(cx, left)?.object == type_of(cx, right)?.object;
    let count = is_count(cx, right)?;
    // `bytes` takes the bytes of a `str` on its right, `str` takes no `bytes`.
    let mixed = type_of(cx, left)?.object == object::BYTES_TYPE
        && type_of(cx, right)?.object == object::STR_TYPE;
    match op.plain() {
        _ if op.is_ordering() && same => {
            let (a, b) = super::texts(cx, left, right)?;
            let result = match op {
                BinaryOp::Less => a < b,
                BinaryOp::More => a > b,
                BinaryOp::LessEqual => a <= b,
                _ => a >= b,
            };
            value(Value::bool(result))
        }
        _ if mixed && (op.is_ordering() || op.plain() == BinaryOp::Add) => not_yet(cx, Later::Rs12),
        BinaryOp::Add if same => not_yet(cx, Later::Rs12),
        BinaryOp::Multiply if count => not_yet(cx, Later::Rs12),
        BinaryOp::Modulo | BinaryOp::In => not_yet(cx, Later::Rs12),
        _ => Ok(Reply::Unsupported),
    }
}

/// Tuples and lists. All of it is RS13's.
fn sequence_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let kind = type_of(cx, left)?.object;
    let same = kind == type_of(cx, right)?.object;
    let extends = op == BinaryOp::InplaceAdd && kind == object::LIST_TYPE;
    match op.plain() {
        _ if op.is_ordering() && same => not_yet(cx, Later::Rs13),
        _ if extends => not_yet(cx, Later::Rs13),
        BinaryOp::Add if same => not_yet(cx, Later::Rs13),
        BinaryOp::Multiply if is_count(cx, right)? => not_yet(cx, Later::Rs13),
        BinaryOp::In => not_yet(cx, Later::Rs13),
        _ => Ok(Reply::Unsupported),
    }
}

fn tuple_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => int_value(tuple_len(cx, value)?),
        _ => Ok(Reply::Unsupported),
    }
}

fn tuple_len(cx: &Context<'_, '_>, tuple: Value) -> Result<usize, Fault> {
    match tuple {
        Value::EMPTY_TUPLE => Ok(0),
        _ => Ok(cx.heap.values(tuple)?.len()),
    }
}

/// The item of a tuple at an index from 0 on.
fn tuple_get(cx: &Context<'_, '_>, tuple: Value, at: usize) -> Result<Option<Value>, Fault> {
    match tuple {
        Value::EMPTY_TUPLE => Ok(None),
        _ => Ok(cx.heap.values(tuple)?.get(at)),
    }
}

/// An index into a sequence of `len` items, as `mp_get_index`: negative counts
/// from the end.
fn index(cx: &mut Context<'_, '_>, class: &Type, len: usize, index: Value) -> Result<usize, Fault> {
    let n = match index {
        Value::FALSE => 0,
        Value::TRUE => 1,
        _ => match index.as_int() {
            Some(n) => n,
            None => {
                let given = type_of(cx, index)?;
                if is_int(cx.heap, index)? {
                    return not_yet(cx, Later::Rs12);
                }
                if given.object == object::SLICE_TYPE {
                    return not_yet(cx, Later::Rs13);
                }
                let (class, given) = (class.name, given.name);
                return Err(cx.raise(Error::IndexType { class, given }));
            }
        },
    };
    let at = match n < 0 {
        true => len.checked_sub(n.unsigned_abs() as usize),
        false => Some(n as usize).filter(|&at| at < len),
    };
    match at {
        Some(at) => Ok(at),
        None => Err(cx.raise(Error::IndexRange(class.name))),
    }
}

fn tuple_item(
    cx: &mut Context<'_, '_>,
    tuple: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    if action != Item::Load {
        return Ok(Reply::Unsupported);
    }
    let len = tuple_len(cx, tuple)?;
    let at = index(cx, &TUPLE, len, at)?;
    value(tuple_get(cx, tuple, at)?.ok_or(Fault::Corrupt)?)
}

/// Indexing text is RS12's.
fn text_item(cx: &mut Context<'_, '_>, _: Value, _: Value, action: Item) -> Result<Reply, Fault> {
    match action {
        Item::Load => not_yet(cx, Later::Rs12),
        _ => Ok(Reply::Unsupported),
    }
}

fn list_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => int_value(list::len(cx.heap, value)?),
        _ => Ok(Reply::Unsupported),
    }
}

fn list_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    let len = list::len(cx.heap, target)?;
    let at = index(cx, &LIST, len, at)?;
    match action {
        Item::Load => value(list::get(cx.heap, target, at)?.ok_or(Fault::Corrupt)?),
        Item::Store(new) => {
            list::set(cx.heap, target, at, new)?;
            value(Value::NONE)
        }
        Item::Delete => {
            cx.charge(len - at);
            list::remove(cx.heap, target, at)?;
            value(Value::NONE)
        }
    }
}

fn dict_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => int_value(dict::len(cx.heap, value)?),
        _ => Ok(Reply::Unsupported),
    }
}

fn dict_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    dict: Value,
    key: Value,
) -> Result<Reply, Fault> {
    match op.plain() {
        BinaryOp::In => {
            check_key(cx, key)?;
            value(Value::bool(dict::get(cx.heap, dict, key)?.is_some()))
        }
        BinaryOp::Or => not_yet(cx, Later::Rs13),
        _ => Ok(Reply::Unsupported),
    }
}

/// Stores under a checked key. A dictionary that grows answers `More`.
pub(crate) fn store(
    cx: &mut Context<'_, '_>,
    target: Value,
    key: Value,
    new: Value,
) -> Result<Reply, Fault> {
    let cost = dict::store_cost(cx.heap, target, key)?;
    cx.charge(cost);
    Ok(match dict::set_step(cx.heap, target, key, new)? {
        true => Reply::Value(Value::NONE),
        false => Reply::More,
    })
}

fn dict_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    key: Value,
    action: Item,
) -> Result<Reply, Fault> {
    check_key(cx, key)?;
    match action {
        Item::Load => match dict::get(cx.heap, target, key)? {
            Some(found) => value(found),
            None => Err(cx.raise(Error::Key(key))),
        },
        Item::Store(new) => store(cx, target, key, new),
        Item::Delete => {
            let cost = dict::delete_cost(cx.heap, target, key)?;
            cx.charge(cost);
            match dict::delete(cx.heap, target, key)? {
                true => value(Value::NONE),
                false => Err(cx.raise(Error::Key(key))),
            }
        }
    }
}

/// The dictionary that holds the keys of a set.
pub(crate) fn set_keys(cx: &Context<'_, '_>, set: Value) -> Result<Value, Fault> {
    if cx.heap.kind(set)? != Kind::Set {
        return Err(Fault::Corrupt);
    }
    cx.heap.values(set)?.get(0).ok_or(Fault::Corrupt)
}

pub(super) fn set_len(cx: &Context<'_, '_>, set: Value) -> Result<usize, Fault> {
    dict::len(cx.heap, set_keys(cx, set)?)
}

fn set_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => int_value(set_len(cx, value)?),
        _ => Ok(Reply::Unsupported),
    }
}

fn set_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    set: Value,
    other: Value,
) -> Result<Reply, Fault> {
    let same = type_of(cx, other)?.object == object::SET_TYPE;
    match op.plain() {
        BinaryOp::In => {
            check_key(cx, other)?;
            let keys = set_keys(cx, set)?;
            value(Value::bool(dict::get(cx.heap, keys, other)?.is_some()))
        }
        BinaryOp::Or | BinaryOp::And | BinaryOp::Xor | BinaryOp::Subtract if same => {
            not_yet(cx, Later::Rs13)
        }
        _ if op.is_ordering() && same => not_yet(cx, Later::Rs13),
        _ => Ok(Reply::Unsupported),
    }
}

fn tuple_next(
    cx: &mut Context<'_, '_>,
    tuple: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    Ok(tuple_get(cx, tuple, at as usize)?.map(|item| (item, at + 1)))
}

fn list_next(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    Ok(list::get(cx.heap, target, at as usize)?.map(|item| (item, at + 1)))
}

fn dict_next(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let entry = dict::next_entry(cx.heap, target, at as usize)?;
    // The search walks over every deleted entry in front of the next one.
    let end = match entry {
        Some((next, _, _)) => next,
        None => dict::used(cx.heap, target)?,
    };
    cx.charge(end.saturating_sub(at as usize).saturating_mul(3));
    Ok(entry.map(|(next, key, _)| (key, next as u32)))
}

fn set_next(cx: &mut Context<'_, '_>, set: Value, at: u32) -> Result<Option<(Value, u32)>, Fault> {
    let keys = set_keys(cx, set)?;
    dict_next(cx, keys, at)
}

fn bytes_next(
    cx: &mut Context<'_, '_>,
    bytes: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let byte = text_of(cx, bytes)?.get(at as usize).copied();
    let item = byte.and_then(|byte| Value::int(i32::from(byte)));
    Ok(item.map(|item| (item, at + 1)))
}

/// An iterator keeps its own position, so the one that is asked for does not
/// matter.
fn iterator_next(
    cx: &mut Context<'_, '_>,
    iterator: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let values = cx.heap.values(iterator)?;
    let (Some(container), Some(position)) = (values.get(0), values.get(1)) else {
        return Err(Fault::Corrupt);
    };
    let position = position
        .as_int()
        .and_then(|n| u32::try_from(n).ok())
        .ok_or(Fault::Corrupt)?;
    // An iterator goes through a container and never through an iterator.
    let kind = type_of(cx, container)?;
    if kind.object == object::ITERATOR_TYPE {
        return Err(Fault::Corrupt);
    }
    let slot = kind.iterate.ok_or(Fault::Corrupt)?;
    let Some((item, after)) = slot(cx, container, position)? else {
        return Ok(None);
    };
    let after = i32::try_from(after)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)?;
    if !cx.heap.values_mut(iterator)?.set(1, after) {
        return Err(Fault::Corrupt);
    }
    Ok(Some((item, at)))
}

/// A position is a byte offset. Each character is a `str` of its own, shared by
/// its text.
fn str_next(cx: &mut Context<'_, '_>, text: Value, at: u32) -> Result<Option<(Value, u32)>, Fault> {
    let bytes = text_of(cx, text)?;
    let Some(rest) = bytes.get(at as usize..).filter(|rest| !rest.is_empty()) else {
        return Ok(None);
    };
    let len = 1 + rest
        .iter()
        .skip(1)
        .take_while(|&&byte| byte & 0xc0 == 0x80)
        .count();
    // A copy, because interning allocates.
    let mut char = [0; 4];
    let source = rest.get(..len).ok_or(Fault::Corrupt)?;
    let target = char.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(source);
    let item = cx
        .names
        .intern(cx.heap, target)?
        .map_err(|_| Fault::Corrupt)?;
    Ok(Some((item, at + len as u32)))
}
