//! The tables of the types that exist, and their slots. RS12 and RS13 add the
//! methods and the operations that are not here yet.

use super::{
    Access, BinaryOp, Item, Keyed, Reply, UnaryOp, not_yet, number, table, takes_frame, type_of,
};
use crate::attribute;
use crate::dict_methods::view;
use crate::exception::text::{Cursor, Part, write_part};
use crate::float;
use crate::format;
use crate::heap::Kind;
use crate::int::{PRINT_TEXT, is_int, short_decimal, to_word};
use crate::number_builtins;
use crate::object::{self, Builtin, Object, Type, static_object};
use crate::seq_builtins;
use crate::set_methods;
use crate::string::{self, Text};
use crate::vm::fill::Fill;
use crate::{
    Context, Error, Fault, Later, Value, builtins, bytearray, class, code, dict, list, memoryview,
    names, range, seq, text, text_builtins,
};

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

const INT_MEMBERS: &[(Value, Value)] = &[
    (names::FROM_BYTES, object::INT_FROM_BYTES),
    (names::TO_BYTES, object::INT_TO_BYTES),
];

const STR_MEMBERS: &[(Value, Value)] = &[
    (names::ENCODE, object::STR_ENCODE),
    (names::JOIN, object::STR_JOIN),
    (names::FORMAT, object::STR_FORMAT),
    (names::FIND, object::STR_FIND),
    (names::RFIND, object::STR_RFIND),
    (names::INDEX, object::STR_INDEX),
    (names::RINDEX, object::STR_RINDEX),
    (names::COUNT, object::STR_COUNT),
    (names::STARTSWITH, object::STR_STARTSWITH),
    (names::ENDSWITH, object::STR_ENDSWITH),
    (names::STRIP, object::STR_STRIP),
    (names::LSTRIP, object::STR_LSTRIP),
    (names::RSTRIP, object::STR_RSTRIP),
    (names::SPLIT, object::STR_SPLIT),
    (names::RSPLIT, object::STR_RSPLIT),
    (names::SPLITLINES, object::STR_SPLITLINES),
    (names::REPLACE, object::STR_REPLACE),
    (names::PARTITION, object::STR_PARTITION),
    (names::RPARTITION, object::STR_RPARTITION),
    (names::CENTER, object::STR_CENTER),
    (names::LOWER, object::STR_LOWER),
    (names::UPPER, object::STR_UPPER),
    (names::ISSPACE, object::STR_ISSPACE),
    (names::ISALPHA, object::STR_ISALPHA),
    (names::ISDIGIT, object::STR_ISDIGIT),
    (names::ISUPPER, object::STR_ISUPPER),
    (names::ISLOWER, object::STR_ISLOWER),
];

const BYTES_MEMBERS: &[(Value, Value)] = &[
    (names::DECODE, object::BYTES_DECODE),
    (names::HEX, object::BYTES_HEX),
    (names::FROMHEX, object::BYTES_FROMHEX),
    (names::JOIN, object::BYTES_JOIN),
    (names::FORMAT, object::BYTES_FORMAT),
    (names::FIND, object::BYTES_FIND),
    (names::RFIND, object::BYTES_RFIND),
    (names::INDEX, object::BYTES_INDEX),
    (names::RINDEX, object::BYTES_RINDEX),
    (names::COUNT, object::BYTES_COUNT),
    (names::STARTSWITH, object::BYTES_STARTSWITH),
    (names::ENDSWITH, object::BYTES_ENDSWITH),
    (names::STRIP, object::BYTES_STRIP),
    (names::LSTRIP, object::BYTES_LSTRIP),
    (names::RSTRIP, object::BYTES_RSTRIP),
    (names::SPLIT, object::BYTES_SPLIT),
    (names::RSPLIT, object::BYTES_RSPLIT),
    (names::SPLITLINES, object::BYTES_SPLITLINES),
    (names::REPLACE, object::BYTES_REPLACE),
    (names::PARTITION, object::BYTES_PARTITION),
    (names::RPARTITION, object::BYTES_RPARTITION),
    (names::CENTER, object::BYTES_CENTER),
    (names::LOWER, object::BYTES_LOWER),
    (names::UPPER, object::BYTES_UPPER),
    (names::ISSPACE, object::BYTES_ISSPACE),
    (names::ISALPHA, object::BYTES_ISALPHA),
    (names::ISDIGIT, object::BYTES_ISDIGIT),
    (names::ISUPPER, object::BYTES_ISUPPER),
    (names::ISLOWER, object::BYTES_ISLOWER),
];

const MEMORYVIEW_MEMBERS: &[(Value, Value)] = &[(names::HEX, object::MEMORYVIEW_HEX)];

const BYTEARRAY_MEMBERS: &[(Value, Value)] = &[
    (names::APPEND, object::BYTEARRAY_APPEND),
    (names::EXTEND, object::BYTEARRAY_EXTEND),
    (names::DECODE, object::BYTEARRAY_DECODE),
    (names::HEX, object::BYTEARRAY_HEX),
    (names::FROMHEX, object::BYTES_FROMHEX),
    (names::JOIN, object::BYTEARRAY_JOIN),
    (names::FORMAT, object::BYTEARRAY_FORMAT),
    (names::FIND, object::BYTEARRAY_FIND),
    (names::RFIND, object::BYTEARRAY_RFIND),
    (names::INDEX, object::BYTEARRAY_INDEX),
    (names::RINDEX, object::BYTEARRAY_RINDEX),
    (names::COUNT, object::BYTEARRAY_COUNT),
    (names::STARTSWITH, object::BYTEARRAY_STARTSWITH),
    (names::ENDSWITH, object::BYTEARRAY_ENDSWITH),
    (names::STRIP, object::BYTEARRAY_STRIP),
    (names::LSTRIP, object::BYTEARRAY_LSTRIP),
    (names::RSTRIP, object::BYTEARRAY_RSTRIP),
    (names::SPLIT, object::BYTEARRAY_SPLIT),
    (names::RSPLIT, object::BYTEARRAY_RSPLIT),
    (names::SPLITLINES, object::BYTEARRAY_SPLITLINES),
    (names::REPLACE, object::BYTEARRAY_REPLACE),
    (names::PARTITION, object::BYTEARRAY_PARTITION),
    (names::RPARTITION, object::BYTEARRAY_RPARTITION),
    (names::CENTER, object::BYTEARRAY_CENTER),
    (names::LOWER, object::BYTEARRAY_LOWER),
    (names::UPPER, object::BYTEARRAY_UPPER),
    (names::ISSPACE, object::BYTEARRAY_ISSPACE),
    (names::ISALPHA, object::BYTEARRAY_ISALPHA),
    (names::ISDIGIT, object::BYTEARRAY_ISDIGIT),
    (names::ISUPPER, object::BYTEARRAY_ISUPPER),
    (names::ISLOWER, object::BYTEARRAY_ISLOWER),
];

const LIST_MEMBERS: &[(Value, Value)] = &[
    (names::APPEND, object::LIST_APPEND),
    (names::CLEAR, object::LIST_CLEAR),
    (names::COPY, object::LIST_COPY),
    (names::EXTEND, object::LIST_EXTEND),
    (names::INSERT, object::LIST_INSERT),
    (names::POP, object::LIST_POP),
    (names::COUNT, object::LIST_COUNT),
    (names::INDEX, object::LIST_INDEX),
    (names::REMOVE, object::LIST_REMOVE),
    (names::REVERSE, object::LIST_REVERSE),
    (names::SORT, object::SORT),
];

const TUPLE_MEMBERS: &[(Value, Value)] = &[
    (names::COUNT, object::TUPLE_COUNT),
    (names::INDEX, object::TUPLE_INDEX),
];

const DICT_MEMBERS: &[(Value, Value)] = &[
    (names::CLEAR, object::DICT_CLEAR),
    (names::COPY, object::DICT_COPY),
    (names::GET, object::DICT_GET),
    (names::ITEMS, object::DICT_ITEMS),
    (names::KEYS, object::DICT_KEYS),
    (names::POP, object::DICT_POP),
    (names::POPITEM, object::DICT_POPITEM),
    (names::SETDEFAULT, object::DICT_SETDEFAULT),
    (names::UPDATE, object::DICT_UPDATE),
    (names::VALUES, object::DICT_VALUES),
    (names::__DELITEM__, object::DICT_DELITEM),
    (names::__GETITEM__, object::DICT_GETITEM),
    (names::__SETITEM__, object::DICT_SETITEM),
];
const SET_MEMBERS: &[(Value, Value)] = &[
    (names::ADD, object::SET_ADD),
    (names::CLEAR, object::SET_CLEAR),
    (names::COPY, object::SET_COPY),
    (names::DIFFERENCE, object::SET_DIFFERENCE),
    (names::DIFFERENCE_UPDATE, object::SET_DIFFERENCE_UPDATE),
    (names::DISCARD, object::SET_DISCARD),
    (names::INTERSECTION, object::SET_INTERSECTION),
    (names::INTERSECTION_UPDATE, object::SET_INTERSECTION_UPDATE),
    (names::ISDISJOINT, object::SET_ISDISJOINT),
    (names::ISSUBSET, object::SET_ISSUBSET),
    (names::ISSUPERSET, object::SET_ISSUPERSET),
    (names::POP, object::SET_POP),
    (names::REMOVE, object::SET_REMOVE),
    (
        names::SYMMETRIC_DIFFERENCE,
        object::SET_SYMMETRIC_DIFFERENCE,
    ),
    (
        names::SYMMETRIC_DIFFERENCE_UPDATE,
        object::SET_SYMMETRIC_DIFFERENCE_UPDATE,
    ),
    (names::UNION, object::SET_UNION),
    (names::UPDATE, object::SET_UPDATE),
    (names::__CONTAINS__, object::SET_CONTAINS),
];

const FROZENSET_MEMBERS: &[(Value, Value)] = &[
    (names::COPY, object::FROZENSET_COPY),
    (names::DIFFERENCE, object::FROZENSET_DIFFERENCE),
    (names::INTERSECTION, object::FROZENSET_INTERSECTION),
    (names::ISDISJOINT, object::FROZENSET_ISDISJOINT),
    (names::ISSUBSET, object::FROZENSET_ISSUBSET),
    (names::ISSUPERSET, object::FROZENSET_ISSUPERSET),
    (
        names::SYMMETRIC_DIFFERENCE,
        object::FROZENSET_SYMMETRIC_DIFFERENCE,
    ),
    (names::UNION, object::FROZENSET_UNION),
    (names::__CONTAINS__, object::FROZENSET_CONTAINS),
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
    print: Some(builtins::print_constant),
    ..EMPTY_SLOTS
};

pub static TYPE: Type = Type {
    name: names::TYPE,
    object: object::TYPE_TYPE,
    construct_stepped: object::TYPE_CALL,
    ..EMPTY_SLOTS
};

/// `object`. A look-up in a class of the program does not reach its members.
pub static OBJECT: Type = Type {
    name: names::OBJECT,
    object: object::OBJECT_TYPE,
    members: &[
        (names::__INIT__, object::OBJECT_INIT),
        (names::__NEW__, object::OBJECT_NEW),
        (names::__SETATTR__, object::OBJECT_SETATTR),
        (names::__DELATTR__, object::OBJECT_DELATTR),
    ],
    construct: Some(&class::OBJECT),
    ..EMPTY_SLOTS
};

pub static PROPERTY: Type = Type {
    name: names::PROPERTY,
    object: object::PROPERTY_TYPE,
    members: &[
        (names::GETTER, object::PROPERTY_GETTER),
        (names::SETTER, object::PROPERTY_SETTER),
        (names::DELETER, object::PROPERTY_DELETER),
    ],
    construct: Some(&attribute::PROPERTY),
    ..EMPTY_SLOTS
};

pub static STATICMETHOD: Type = Type {
    name: names::STATICMETHOD,
    object: object::STATICMETHOD_TYPE,
    construct: Some(&attribute::STATICMETHOD),
    ..EMPTY_SLOTS
};

pub static CLASSMETHOD: Type = Type {
    name: names::CLASSMETHOD,
    object: object::CLASSMETHOD_TYPE,
    construct: Some(&attribute::CLASSMETHOD),
    ..EMPTY_SLOTS
};

pub static SUPER: Type = Type {
    name: names::SUPER,
    object: object::SUPER_TYPE,
    construct: Some(&attribute::SUPER),
    ..EMPTY_SLOTS
};

/// The instances of classes of the program. `type` of one is its class, which
/// `ops::type_value` reads from it.
pub static INSTANCE: Type = Type {
    name: names::OBJECT,
    // Only an exception is written this way, and every other instance by a
    // frame.
    print: Some(crate::exception::text::print),
    ..EMPTY_SLOTS
};

pub static BOOL: Type = Type {
    name: names::BOOL,
    object: object::BOOL_TYPE,
    print: Some(builtins::print_constant),
    construct: Some(&number_builtins::BOOL),
    ..EMPTY_SLOTS
};

pub static INT: Type = Type {
    name: names::INT,
    object: object::INT_TYPE,
    members: INT_MEMBERS,
    unary: Some(number::int_unary),
    binary: Some(number::binary),
    print: Some(builtins::print_int),
    construct_stepped: object::INT_NEW,
    ..EMPTY_SLOTS
};

/// A float.
pub static FLOAT: Type = Type {
    name: names::FLOAT,
    object: object::FLOAT_TYPE,
    unary: Some(number::float_unary),
    binary: Some(number::binary),
    print: Some(float_print),
    construct: Some(&number_builtins::FLOAT),
    ..EMPTY_SLOTS
};

/// An integer that is a block. It is an `int` too.
pub static BIGINT: Type = Type {
    name: names::INT,
    object: object::INT_TYPE,
    members: INT_MEMBERS,
    unary: Some(number::int_unary),
    binary: Some(number::binary),
    print: Some(bigint_print),
    ..EMPTY_SLOTS
};

pub static STR: Type = Type {
    name: names::STR,
    object: object::STR_TYPE,
    members: STR_MEMBERS,
    unary: Some(str_unary),
    binary: Some(text_binary),
    item: Some(str_item),
    iterate: Some(str_next),
    print: Some(builtins::print_str),
    construct_stepped: object::STR_NEW,
    ..EMPTY_SLOTS
};

pub static BYTES: Type = Type {
    name: names::BYTES,
    object: object::BYTES_TYPE,
    members: BYTES_MEMBERS,
    unary: Some(bytes_unary),
    binary: Some(text_binary),
    item: Some(bytes_item),
    iterate: Some(bytes_next),
    print: Some(bytes_print),
    construct_stepped: object::BYTES_NEW,
    ..EMPTY_SLOTS
};

pub static MEMORYVIEW: Type = Type {
    name: names::MEMORYVIEW,
    object: object::MEMORYVIEW_TYPE,
    members: MEMORYVIEW_MEMBERS,
    unary: Some(memoryview_unary),
    binary: Some(memoryview_binary),
    item: Some(memoryview_item),
    iterate: Some(memoryview_next),
    print: Some(memoryview_print),
    construct: Some(&text_builtins::MEMORYVIEW),
    ..EMPTY_SLOTS
};

pub static BYTEARRAY: Type = Type {
    name: names::BYTEARRAY,
    object: object::BYTEARRAY_TYPE,
    members: BYTEARRAY_MEMBERS,
    unary: Some(bytearray_unary),
    binary: Some(bytearray_binary),
    item: Some(bytearray_item),
    iterate: Some(bytearray_next),
    print: Some(bytearray_print),
    construct_stepped: object::BYTEARRAY_NEW,
    ..EMPTY_SLOTS
};

pub static TUPLE: Type = Type {
    name: names::TUPLE,
    object: object::TUPLE_TYPE,
    members: TUPLE_MEMBERS,
    unary: Some(tuple_unary),
    binary: Some(sequence_binary),
    item: Some(tuple_item),
    iterate: Some(tuple_next),
    construct_stepped: object::TUPLE_NEW,
    ..EMPTY_SLOTS
};

pub static LIST: Type = Type {
    name: names::LIST,
    object: object::LIST_TYPE,
    members: LIST_MEMBERS,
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
    members: DICT_MEMBERS,
    construct_stepped: object::DICT_NEW,
    unary: Some(dict_unary),
    binary: Some(dict_binary),
    item: Some(dict_item),
    iterate: Some(dict_next),
    ..EMPTY_SLOTS
};

pub static DICT_VIEW: Type = Type {
    name: names::DICT_VIEW,
    object: object::DICT_VIEW_TYPE,
    unary: Some(view_unary),
    binary: Some(view_binary),
    iterate: Some(view_next),
    ..EMPTY_SLOTS
};

pub static SET: Type = Type {
    name: names::SET,
    object: object::SET_TYPE,
    members: SET_MEMBERS,
    unary: Some(set_unary),
    binary: Some(set_methods::binary),
    iterate: Some(set_next),
    construct_stepped: object::SET_NEW,
    ..EMPTY_SLOTS
};

pub static FROZENSET: Type = Type {
    name: names::FROZENSET,
    object: object::FROZENSET_TYPE,
    members: FROZENSET_MEMBERS,
    unary: Some(set_unary),
    binary: Some(set_methods::binary),
    iterate: Some(set_next),
    construct_stepped: object::FROZENSET_NEW,
    ..EMPTY_SLOTS
};

pub static SLICE: Type = Type {
    name: names::SLICE,
    object: object::SLICE_TYPE,
    attribute: Some(slice_attribute),
    ..EMPTY_SLOTS
};

/// `start`, `stop`, `step` and `indices`. The type itself has none of them.
fn slice_attribute(
    cx: &mut Context<'_, '_>,
    target: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let n = match name {
        names::START => 0,
        names::STOP => 1,
        names::STEP => 2,
        names::INDICES => {
            return super::bind(cx.heap, object::SLICE_INDICES, target).map(Some);
        }
        _ => return Ok(None),
    };
    cx.heap
        .values(target)?
        .get(n)
        .ok_or(Fault::Corrupt)
        .map(Some)
}

pub static SLICE_INDICES: Builtin = Builtin {
    name: names::INDICES,
    owner: object::SLICE_TYPE,
    min: 2,
    max: 2,
    function: slice_indices,
};

fn slice_indices(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[slice, length] = args else {
        return Err(Fault::Corrupt);
    };
    let length = crate::number_builtins::word(cx, length)?;
    let (start, stop, step) = seq::indices(cx, slice, i64::from(length))?;
    // All are between -1 and the length, or the step of the slice.
    let part = |n: i64| i32::try_from(n).map_err(|_| Fault::Corrupt);
    let (start, stop) = (part(start)?, part(stop)?);
    let mut parts = [Value::NONE; 3];
    for (slot, n) in parts.iter_mut().zip([start, stop, step]) {
        *slot = crate::int::from_i32(cx.heap, n)?;
    }
    let tuple = cx.heap.alloc_filling(Kind::Tuple, parts.len())?;
    cx.heap.fill(tuple, &parts)?;
    Ok(tuple)
}

pub static RANGE: Type = Type {
    name: names::RANGE,
    object: object::RANGE_TYPE,
    unary: Some(range_unary),
    item: Some(range_item),
    iterate: Some(range::next),
    attribute: Some(range_attribute),
    print: Some(range::print),
    construct: Some(&range::RANGE),
    ..EMPTY_SLOTS
};

pub static CODE: Type = Type {
    name: names::CODE,
    object: object::CODE_TYPE,
    print: Some(crate::vm::print_code),
    ..EMPTY_SLOTS
};

/// The types of the iterators that built-ins make. Calling one makes one.
const fn adapter(name: Value, object: Value, construct: &'static Builtin) -> Type {
    Type {
        name,
        object,
        members: &[(names::__NEXT__, object::NEXT)],
        iterate: Some(adapter_next),
        construct: Some(construct),
        ..EMPTY_SLOTS
    }
}

pub static ENUMERATE: Type = adapter(
    names::ENUMERATE,
    object::ENUMERATE_TYPE,
    &seq_builtins::ENUMERATE,
);
pub static ZIP: Type = adapter(names::ZIP, object::ZIP_TYPE, &seq_builtins::ZIP);
pub static MAP: Type = adapter(names::MAP, object::MAP_TYPE, &seq_builtins::MAP);
pub static FILTER: Type = adapter(names::FILTER, object::FILTER_TYPE, &seq_builtins::FILTER);
pub static REVERSED: Type = adapter(
    names::REVERSED,
    object::REVERSED_TYPE,
    &seq_builtins::REVERSED,
);

/// As [`generator_next`]: the items come from running a frame.
fn adapter_next(cx: &mut Context<'_, '_>, _: Value, _: u32) -> Result<Option<(Value, u32)>, Fault> {
    not_yet(cx, Later::Rs13)
}

fn range_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    Ok(match op {
        UnaryOp::Bool => Reply::Value(Value::bool(range::len(cx.heap, value)? != 0)),
        UnaryOp::Len => {
            let len = range::len(cx.heap, value)?;
            Reply::Value(crate::int::from_i64(cx.heap, len)?)
        }
        _ => Reply::Unsupported,
    })
}

fn range_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    if action != Item::Load {
        return Ok(Reply::Unsupported);
    }
    if is_slice(cx, at)? {
        return value(range::slice(cx, target, at)?);
    }
    let at = index_word(cx, &RANGE, at)?;
    match range::get(cx.heap, target, at)? {
        Some(item) => value(item),
        None => Err(cx.raise(Error::IndexRange(RANGE.name))),
    }
}

fn range_attribute(
    cx: &mut Context<'_, '_>,
    target: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let [start, stop, step] = range::parts(cx.heap, target)?;
    let part = match name {
        names::START => start,
        names::STOP => stop,
        names::STEP => step,
        _ => return Ok(None),
    };
    crate::int::from_i32(cx.heap, part).map(Some)
}

pub static FUNCTION: Type = Type {
    name: names::FUNCTION,
    object: object::FUNCTION_TYPE,
    attribute: Some(function_attribute),
    ..EMPTY_SLOTS
};

pub static CLOSURE: Type = Type {
    name: names::CLOSURE,
    object: object::CLOSURE_TYPE,
    attribute: Some(closure_attribute),
    ..EMPTY_SLOTS
};

pub static BOUND_METHOD: Type = Type {
    name: names::BOUND_METHOD,
    object: object::BOUND_METHOD_TYPE,
    attribute: Some(bound_attribute),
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

/// Whether `value` has `__name__` and `__globals__`, as a function of the
/// program, a closure of one and a method bound to one have.
pub(crate) fn has_function_names(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if !value.is_reference() {
        return Ok(false);
    }
    let found = match cx.heap.kind(value)? {
        Kind::Function => function_attribute(cx, value, names::__NAME__)?,
        Kind::Closure => closure_attribute(cx, value, names::__NAME__)?,
        Kind::BoundMethod => bound_attribute(cx, value, names::__NAME__)?,
        _ => None,
    };
    Ok(found.is_some())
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

/// A bound method has the attributes of its function (`objboundmeth.c`).
fn bound_attribute(
    cx: &mut Context<'_, '_>,
    bound: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let method = cx.heap.values(bound)?.get(0).ok_or(Fault::Corrupt)?;
    if method.is_reference() && cx.heap.kind(method)? == Kind::Closure {
        return closure_attribute(cx, method, name);
    }
    if method.is_reference() && cx.heap.kind(method)? == Kind::Function {
        return function_attribute(cx, method, name);
    }
    Ok(None)
}

fn function_attribute(
    cx: &mut Context<'_, '_>,
    function: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    if name != names::__NAME__ && name != names::__GLOBALS__ {
        return Ok(None);
    }
    // Only a function of Python has them (`py/objfun.c`).
    if let Some(Object::Function(_) | Object::Stepped(_) | Object::Text(_)) =
        static_object(function)
    {
        return Ok(None);
    }
    let code = cx.heap.values(function)?.get(0).ok_or(Fault::Corrupt)?;
    let code = code::read(cx.heap, code)?;
    match name {
        names::__NAME__ => code.name(cx.heap).map(Some),
        _ => Ok(Some(code::context(cx.heap, code.context)?.globals)),
    }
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

fn float_print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let text = format::float_repr(float::get(cx.heap, value)?);
    cx.host.write(text.as_bytes());
    Ok(())
}

fn bigint_print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let mut buffer = [0; PRINT_TEXT];
    // A longer one is printed by a frame, which does not come here.
    let text = short_decimal(cx.heap, value, &mut buffer)?.unwrap_or(b"...");
    cx.charge(text.len() / 4);
    cx.host.write(text);
    Ok(())
}

/// The bytes of a `str` or `bytes` value.
pub(crate) fn text_of<'a>(cx: &'a Context<'_, '_>, value: Value) -> Result<&'a [u8], Fault> {
    match string::text(cx.heap, value)? {
        Some(Text::Str(bytes) | Text::Bytes(bytes)) => Ok(bytes),
        None => Err(Fault::Corrupt),
    }
}

/// The length of a `str` counts characters. `len` takes steps for a long one.
fn str_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Bool => self::value(Value::bool(!text_of(cx, value)?.is_empty())),
        UnaryOp::Len => {
            let text = text_of(cx, value)?;
            let bytes = text.len();
            let count = text.iter().filter(|&&b| !text::is_continuation(b)).count();
            cx.charge(bytes / 4);
            int_value(count)
        }
        _ => Ok(Reply::Unsupported),
    }
}

fn bytes_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Bool => self::value(Value::bool(!text_of(cx, value)?.is_empty())),
        UnaryOp::Len => int_value(text_of(cx, value)?.len()),
        _ => Ok(Reply::Unsupported),
    }
}

/// Whether a value can say how often a sequence is repeated.
fn is_count(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(super::as_number(value).as_int().is_some() || is_int(cx.heap, value)?)
}

/// Order, `+`, `*` and `in` of `str` and `bytes`, as `mp_obj_str_binary_op`.
fn text_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let same = type_of(cx, left)?.object == type_of(cx, right)?.object;
    // `bytes` takes the bytes of a `str` on its right, `str` takes no `bytes`.
    let joins = same
        || type_of(cx, left)?.object == object::BYTES_TYPE
            && (type_of(cx, right)?.object == object::STR_TYPE
                || bytearray::is(cx.heap, right)?
                || memoryview::is(cx.heap, right)?);
    if joins && (op.is_ordering() || op.plain() == BinaryOp::Add) {
        memoryview::refuse_unreadable(cx, right)?;
    }
    match op.plain() {
        _ if op.is_ordering() && joins => text::compare(cx, op, left, right),
        BinaryOp::Add if joins => text::concat(cx, left, right),
        BinaryOp::Multiply if is_count(cx, right)? => text::repeat(cx, left, right),
        BinaryOp::In => text::contains(cx, left, right),
        BinaryOp::Modulo => Ok(Reply::Format(left, right)),
        _ => Ok(Reply::Unsupported),
    }
}

fn bytearray_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    let len = bytearray::len(cx.heap, value)?;
    match op {
        UnaryOp::Bool => self::value(Value::bool(len != 0)),
        UnaryOp::Len => int_value(len),
        _ => Ok(Reply::Unsupported),
    }
}

/// Order, `+`, `+=` and `in`, as `array_binary_op` of `py/objarray.c`. There
/// is no `*` and no `%`.
fn bytearray_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    array: Value,
    other: Value,
) -> Result<Reply, Fault> {
    // A shared buffer has bytes that only `+=` can read.
    let has_bytes = memoryview::source_len(cx.heap, other)?.is_some();
    let reads = op.is_ordering()
        || matches!(
            op,
            BinaryOp::Equal | BinaryOp::NotEqual | BinaryOp::Add | BinaryOp::In
        );
    if reads {
        memoryview::refuse_unreadable(cx, other)?;
    }
    match op {
        // What has no bytes is neither equal nor in any order.
        _ if op.is_ordering() || matches!(op, BinaryOp::Equal | BinaryOp::NotEqual) => {
            match has_bytes {
                true => text::compare(cx, op, array, other),
                false => value(Value::bool(op == BinaryOp::NotEqual)),
            }
        }
        BinaryOp::InplaceAdd => Ok(Reply::Extend(array, other)),
        BinaryOp::Add => match has_bytes {
            true => text::concat_array(cx, array, other),
            false => Err(cx.raise(Error::BufferRequired)),
        },
        BinaryOp::In => match has_bytes {
            true => text::contains(cx, array, other),
            false => search_item(cx, other),
        },
        _ => Ok(Reply::Unsupported),
    }
}

/// `in` with what has no bytes: a number cannot be searched for, anything
/// else is not found.
fn search_item(cx: &mut Context<'_, '_>, item: Value) -> Result<Reply, Fault> {
    // A `bool` is no number here, as for `mp_obj_is_int`.
    if is_int(cx.heap, item)? || float::is_float(cx.heap, item)? {
        return Err(cx.raise(Error::Raised(object::NOT_IMPLEMENTED_ERROR)));
    }
    value(Value::FALSE)
}

fn memoryview_unary(cx: &mut Context<'_, '_>, op: UnaryOp, view: Value) -> Result<Reply, Fault> {
    let len = memoryview::len(cx.heap, view)?;
    match op {
        UnaryOp::Bool => value(Value::bool(len != 0)),
        UnaryOp::Len => int_value(len),
        _ => Ok(Reply::Unsupported),
    }
}

/// Order and `in`, as `array_binary_op` of `py/objarray.c`. There is no `+`,
/// and `in` finds no bytes, only a `bytearray` is searched.
fn memoryview_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    view: Value,
    other: Value,
) -> Result<Reply, Fault> {
    let has_bytes = memoryview::source_len(cx.heap, other)?.is_some();
    match op {
        _ if op.is_ordering() || matches!(op, BinaryOp::Equal | BinaryOp::NotEqual) => {
            match has_bytes {
                true => {
                    memoryview::refuse_unreadable(cx, view)?;
                    memoryview::refuse_unreadable(cx, other)?;
                    text::compare(cx, op, view, other)
                }
                false => value(Value::bool(op == BinaryOp::NotEqual)),
            }
        }
        BinaryOp::In => match has_bytes {
            true => value(Value::FALSE),
            false => search_item(cx, other),
        },
        _ => Ok(Reply::Unsupported),
    }
}

/// Loads and stores a byte or a slice. A slice shares the bytes, and what is
/// stored into one has to have its length. Nothing is deleted.
fn memoryview_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    let len = memoryview::len(cx.heap, target)?;
    if action == Item::Delete {
        return Ok(Reply::Unsupported);
    }
    if is_slice(cx, at)? {
        let (lo, hi) = text::byte_bounds(cx, len, at)?;
        let Item::Store(source) = action else {
            return value(memoryview::slice(cx.heap, target, (lo, hi))?);
        };
        let bytes = bytearray::is(cx.heap, source)?
            || memoryview::is(cx.heap, source)?
            || matches!(string::text(cx.heap, source)?, Some(Text::Bytes(_)));
        if !bytes {
            return Err(cx.raise(Error::ArrayRequired));
        }
        let Some(array) = memoryview::writable(cx.heap, target)? else {
            return Ok(Reply::Unsupported);
        };
        if memoryview::source_len(cx.heap, source)? != Some(hi - lo) {
            return Err(cx.raise(Error::Incompatible));
        }
        let start = memoryview::reach(cx, target, hi)?;
        let job = bytearray::splice(array, source, (start + lo, start + hi))?;
        return bytearray::begin(cx, job);
    }
    let at = index(cx, &MEMORYVIEW, len, at)?;
    match action {
        Item::Store(new) => {
            let Some(array) = memoryview::writable(cx.heap, target)? else {
                return Ok(Reply::Unsupported);
            };
            let byte = bytearray::low_byte(cx, new)?;
            let start = memoryview::reach(cx, target, at + 1)?;
            bytearray::set(cx.heap, array, start + at, byte)?;
            value(Value::NONE)
        }
        _ => {
            let byte = memoryview::byte(cx, target, at)?;
            value(Value::int(i32::from(byte)).ok_or(Fault::Corrupt)?)
        }
    }
}

fn memoryview_next(
    cx: &mut Context<'_, '_>,
    view: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    if at as usize >= memoryview::len(cx.heap, view)? {
        return Ok(None);
    }
    let byte = memoryview::byte(cx, view, at as usize)?;
    let item = Value::int(i32::from(byte)).ok_or(Fault::Corrupt)?;
    Ok(Some((item, at + 1)))
}

fn memoryview_print(cx: &mut Context<'_, '_>, _: Value) -> Result<(), Fault> {
    cx.host.write(b"<memoryview>");
    Ok(())
}

/// Loads and stores a byte or a slice. Nothing is deleted.
fn bytearray_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    let len = bytearray::len(cx.heap, target)?;
    if action == Item::Delete {
        return Ok(Reply::Unsupported);
    }
    if is_slice(cx, at)? {
        return match action {
            Item::Load => Ok(match text::bytes_slice(cx, target, at)? {
                Reply::Value(made) => Reply::Value(bytearray::own(cx.heap, made)?),
                long => long,
            }),
            Item::Store(source) => {
                let bounds = text::byte_bounds(cx, len, at)?;
                // A `str` has a buffer and is refused all the same.
                let bytes = bytearray::is(cx.heap, source)?
                    || memoryview::is(cx.heap, source)?
                    || matches!(string::text(cx.heap, source)?, Some(Text::Bytes(_)));
                if !bytes {
                    return Err(cx.raise(Error::ArrayRequired));
                }
                let job = bytearray::splice(target, source, bounds)?;
                bytearray::begin(cx, job)
            }
            Item::Delete => Ok(Reply::Unsupported),
        };
    }
    let at = index(cx, &BYTEARRAY, len, at)?;
    match action {
        Item::Store(new) => {
            let byte = bytearray::low_byte(cx, new)?;
            bytearray::set(cx.heap, target, at, byte)?;
            value(Value::NONE)
        }
        _ => {
            let byte = bytearray::contents(cx.heap, target)?.get(at).copied();
            let byte = byte.and_then(|byte| Value::int(i32::from(byte)));
            value(byte.ok_or(Fault::Corrupt)?)
        }
    }
}

fn bytearray_next(
    cx: &mut Context<'_, '_>,
    array: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let byte = bytearray::contents(cx.heap, array)?
        .get(at as usize)
        .copied();
    let item = byte.and_then(|byte| Value::int(i32::from(byte)));
    Ok(item.map(|item| (item, at + 1)))
}

/// What `print` writes for a short `bytearray`; a frame writes long ones.
fn bytearray_print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let mut cursor = Cursor::default();
    while !write_part(cx, Part::Quoted(value), &mut cursor)? {}
    Ok(())
}

pub static BYTEARRAY_APPEND: Builtin = Builtin {
    name: names::APPEND,
    owner: object::BYTEARRAY_TYPE,
    min: 2,
    max: 2,
    function: bytearray_append,
};

fn bytearray_append(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[target, value] = args else {
        return Err(Fault::Corrupt);
    };
    let byte = bytearray::low_byte(cx, value)?;
    bytearray::append(cx, target, byte)?;
    Ok(Value::NONE)
}

/// Tuples and lists. Order is RS13's next part.
fn sequence_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let kind = type_of(cx, left)?.object;
    let same = kind == type_of(cx, right)?.object;
    let tuple = kind == object::TUPLE_TYPE;
    match op.plain() {
        BinaryOp::Less if same => Ok(Reply::Frame(object::LESS, left, right)),
        BinaryOp::More if same => Ok(Reply::Frame(object::MORE, left, right)),
        BinaryOp::LessEqual if same => Ok(Reply::Frame(object::LESS_EQUAL, left, right)),
        BinaryOp::MoreEqual if same => Ok(Reply::Frame(object::MORE_EQUAL, left, right)),
        // `list += iterable`, which takes more than `list + list` does.
        _ if op == BinaryOp::InplaceAdd && !tuple => match seq::items(cx.heap, right)? {
            Some((_, _)) => {
                let len = list::len(cx.heap, left)?;
                seq::splice(cx, left, len, len, seq::New::Items(right), left)
            }
            None => Ok(Reply::Frame(object::LIST_IADD, left, right)),
        },
        BinaryOp::Add if same => seq::join(cx, tuple, left, right),
        BinaryOp::Multiply if is_count(cx, right)? => {
            super::number::check_count(cx, right)?;
            let times = number_builtins::word(cx, right)?;
            seq::repeat(cx, tuple, left, times)
        }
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

/// An end of the search of `index`, as `mp_get_index` has one of a slice.
pub(crate) fn slice_end(
    cx: &mut Context<'_, '_>,
    class: &Type,
    len: usize,
    index: Value,
) -> Result<usize, Fault> {
    let n = index_word(cx, class, index)?;
    Ok(match n < 0 {
        true => len.saturating_sub(n.unsigned_abs() as usize),
        false => len.min(n as usize),
    })
}

/// An index of a sequence as a machine word.
fn index_word(cx: &mut Context<'_, '_>, class: &Type, index: Value) -> Result<i32, Fault> {
    let index = class::native_part(cx.heap, index)?;
    let n = match index {
        Value::FALSE => 0,
        Value::TRUE => 1,
        _ => match index.as_int() {
            Some(n) => n,
            // An `int` in a block that fits a machine word is an index like
            // any other, and out of the range of every sequence.
            None if is_int(cx.heap, index)? => match to_word(cx.heap, index)? {
                Some(n) => n,
                None => return Err(cx.raise(Error::IntOverflow)),
            },
            None => {
                let given = type_of(cx, index)?;
                if given.object == object::SLICE_TYPE {
                    return not_yet(cx, Later::Rs13);
                }
                let (class, given) = (class.name, super::type_name(cx, index)?);
                return Err(cx.raise(Error::IndexType { class, given }));
            }
        },
    };
    Ok(n)
}

/// An index into a sequence of `len` items, as `mp_get_index`: negative counts
/// from the end.
pub(crate) fn index(
    cx: &mut Context<'_, '_>,
    class: &Type,
    len: usize,
    index: Value,
) -> Result<usize, Fault> {
    let n = index_word(cx, class, index)?;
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
    if is_slice(cx, at)? {
        let bounds = seq::bounds(cx, at, len)?;
        if bounds.step != 1 {
            return Err(cx.raise(Error::SliceStep));
        }
        return seq::copy(cx, true, tuple, bounds.start, bounds.count);
    }
    let at = index(cx, &TUPLE, len, at)?;
    value(tuple_get(cx, tuple, at)?.ok_or(Fault::Corrupt)?)
}

fn is_slice(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && cx.heap.kind(value)? == Kind::Slice)
}

fn str_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    if action != Item::Load {
        return Ok(Reply::Unsupported);
    }
    match is_slice(cx, at)? {
        true => text::str_slice(cx, target, at),
        false => text::str_item(cx, target, at),
    }
}

fn bytes_item(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    if action != Item::Load {
        return Ok(Reply::Unsupported);
    }
    if is_slice(cx, at)? {
        return text::bytes_slice(cx, target, at);
    }
    let len = text_of(cx, target)?.len();
    let at = index(cx, &BYTES, len, at)?;
    let byte = text_of(cx, target)?.get(at).copied();
    let byte = byte.and_then(|byte| Value::int(i32::from(byte)));
    value(byte.ok_or(Fault::Corrupt)?)
}

/// What `print` writes for short `bytes`; a frame writes long ones.
fn bytes_print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let mut cursor = Cursor::default();
    while !write_part(cx, Part::Quoted(value), &mut cursor)? {}
    Ok(())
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
    if is_slice(cx, at)? {
        return list_slice(cx, target, at, action);
    }
    let len = list::len(cx.heap, target)?;
    if action == Item::Delete && len == 0 {
        return Err(cx.raise(Error::PopEmpty));
    }
    let at = index(cx, &LIST, len, at)?;
    match action {
        Item::Load => value(list::get(cx.heap, target, at)?.ok_or(Fault::Corrupt)?),
        Item::Store(new) => {
            list::set(cx.heap, target, at, new)?;
            value(Value::NONE)
        }
        Item::Delete => {
            let nothing = seq::New::Items(Value::EMPTY_TUPLE);
            seq::splice(cx, target, at, at + 1, nothing, Value::NONE)
        }
    }
}

/// `list[slice]`. A slice with another step than 1 can only be read, as in
/// MicroPython. Deleting a slice stores nothing in its place.
fn list_slice(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: Value,
    action: Item,
) -> Result<Reply, Fault> {
    let new = match action {
        Item::Load => return seq::slice(cx, false, target, at),
        Item::Store(new) => new,
        Item::Delete => Value::EMPTY_TUPLE,
    };
    let len = list::len(cx.heap, target)?;
    let bounds = seq::bounds(cx, at, len)?;
    if bounds.step != 1 {
        return Err(cx.raise(Error::SliceStep));
    }
    if seq::items(cx.heap, new)?.is_none() {
        let name = super::type_name(cx, new)?;
        return Err(cx.raise(Error::NotTupleOrList(name)));
    }
    let (lo, hi) = (bounds.start, bounds.start + bounds.count);
    seq::splice(cx, target, lo, hi, seq::New::Items(new), Value::NONE)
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
    target: Value,
    other: Value,
) -> Result<Reply, Fault> {
    match op {
        BinaryOp::In => table(cx, Keyed::new(Access::Contains, target, other, Value::NULL)),
        // As MicroPython, which takes on the right what `update` takes.
        BinaryOp::Or => {
            cx.charge(dict::used(cx.heap, target)?.saturating_mul(8));
            let made = dict::copy(cx.heap, target)?;
            Ok(Reply::Fill(Fill::pairs(other, made, made)))
        }
        BinaryOp::InplaceOr => Ok(Reply::Fill(Fill::pairs(other, target, target))),
        _ => Ok(Reply::Unsupported),
    }
}

fn view_unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    match op {
        UnaryOp::Len => {
            let dictionary = view::dictionary(cx.heap, value)?;
            int_value(dict::len(cx.heap, dictionary)?)
        }
        _ => Ok(Reply::Unsupported),
    }
}

/// A view of the keys looks one up. The other views are walked.
fn view_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    target: Value,
    other: Value,
) -> Result<Reply, Fault> {
    if op != BinaryOp::In || view::which(cx.heap, target)? != view::KEYS {
        return Ok(Reply::Unsupported);
    }
    let dictionary = view::dictionary(cx.heap, target)?;
    table(
        cx,
        Keyed::new(Access::Contains, dictionary, other, Value::NULL),
    )
}

fn view_next(
    cx: &mut Context<'_, '_>,
    target: Value,
    at: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let (found, read) = view::next_within(cx.heap, target, at as usize, PASSED)?;
    cx.charge(read);
    Ok(found.map(|(item, next)| (item, next as u32)))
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
    let (access, new) = match action {
        Item::Load => (Access::Load, Value::NULL),
        Item::Store(new) => (Access::Store, new),
        Item::Delete => (Access::Delete, Value::NULL),
    };
    // A store of an instruction grows a large dictionary in steps.
    match action {
        Item::Store(new) if !takes_frame(cx, target, key)? => store(cx, target, key, new),
        _ => table(cx, Keyed::new(access, target, key, new)),
    }
}

/// The dictionary that holds the keys of a set or frozenset.
pub(crate) fn set_keys(cx: &Context<'_, '_>, set: Value) -> Result<Value, Fault> {
    if !set_methods::is_set(cx.heap, set)? {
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
    let (found, read) = dict::next_entry_within(cx.heap, target, at as usize, PASSED)?;
    cx.charge(read);
    Ok(match found {
        dict::Stretch::Entry(next, key, _) => Some((key, next as u32)),
        dict::Stretch::More(next) => Some((Value::NULL, next as u32)),
        dict::Stretch::End => None,
    })
}

/// The deleted entries of a dictionary that a walk passes over in one step.
const PASSED: usize = 1024;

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
