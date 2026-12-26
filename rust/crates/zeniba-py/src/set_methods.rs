//! `set` and `frozenset`: a block that keeps the keys in a dictionary, the
//! methods and the operators. What goes through an iterable is the frame
//! `vm::fill`, and each key is looked up through `ops::table`.

// What the methods and operators take, give and raise follows `objset.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objset.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::heap::{Heap, Kind};
use crate::object::TextFn;
use crate::ops::types::set_keys;
use crate::ops::{self, Access, BinaryOp, Keyed, Reply};
use crate::vm::fill::{Fill, Filling};
use crate::{Context, Error, Fault, Value, dict, names, object};

/// Gives a set another dictionary of keys.
pub(crate) fn set_keys_to(heap: &mut Heap<'_>, set: Value, keys: Value) -> Result<(), Fault> {
    match heap.values_mut(set)?.set(0, keys) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

/// A set or frozenset with these keys.
pub(crate) fn new(heap: &mut Heap<'_>, kind: Kind, keys: Value) -> Result<Value, Fault> {
    let set = heap.alloc(kind, 1)?;
    match heap.values_mut(set)?.set(0, keys) {
        true => Ok(set),
        false => Err(Fault::Corrupt),
    }
}

fn empty(heap: &mut Heap<'_>, kind: Kind) -> Result<Value, Fault> {
    let keys = dict::new_dict(heap)?;
    new(heap, kind, keys)
}

/// A new set of the same type with the same keys.
fn copy_of(cx: &mut Context<'_, '_>, set: Value) -> Result<Value, Fault> {
    let kind = cx.heap.kind(set)?;
    let keys = set_keys(cx, set)?;
    cx.charge(dict::len(cx.heap, keys)?.saturating_mul(8));
    let made = dict::copy(cx.heap, keys)?;
    new(cx.heap, kind, made)
}

/// Whether a value is a set or a frozenset.
pub(crate) fn is_set(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && matches!(heap.kind(value)?, Kind::Set | Kind::FrozenSet))
}

fn len(cx: &Context<'_, '_>, set: Value) -> Result<usize, Fault> {
    let keys = set_keys(cx, set)?;
    dict::len(cx.heap, keys)
}

/// A fill that walks `source` and gives `result`.
fn walk(filling: Filling, source: Value, table: Value, result: Value) -> Fill {
    Fill {
        filling,
        ..Fill::pairs(source, table, result)
    }
}

/// `left & right` into `result`, whose keys are replaced after each source.
fn keep(
    cx: &mut Context<'_, '_>,
    filling: Filling,
    left: Value,
    source: Value,
    result: Value,
) -> Result<Fill, Fault> {
    let table = dict::new_dict(cx.heap)?;
    Ok(Fill {
        extra: left,
        ..walk(filling, source, table, result)
    })
}

/// Whether every item of `small` is in `large`, two sets.
fn within(
    cx: &mut Context<'_, '_>,
    small: Value,
    large: Value,
    proper: bool,
) -> Result<Reply, Fault> {
    let (n, m) = (len(cx, small)?, len(cx, large)?);
    if n > m || (proper && n == m) {
        return Ok(Reply::Value(Value::FALSE));
    }
    Ok(Reply::Fill(walk(
        Filling::Subset,
        small,
        large,
        Value::TRUE,
    )))
}

/// The operators. `set` and `other` are as the program has them, and `op` is
/// the operator as it stands, in place or not.
pub(crate) fn binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    set: Value,
    other: Value,
) -> Result<Reply, Fault> {
    if op == BinaryOp::In {
        let keys = set_keys(cx, set)?;
        return ops::table(cx, Keyed::new(Access::Contains, keys, other, Value::NULL));
    }
    // All other operators take a set on the right.
    if !is_set(cx.heap, other)? {
        return Ok(Reply::Unsupported);
    }
    let in_place = op.is_inplace();
    // A `frozenset` makes a new one, by the plain operator.
    if in_place && cx.heap.kind(set)? != Kind::Set {
        return Ok(Reply::Unsupported);
    }
    let filling = match op.plain() {
        BinaryOp::Less => return within(cx, set, other, true),
        BinaryOp::LessEqual => return within(cx, set, other, false),
        BinaryOp::More => return within(cx, other, set, true),
        BinaryOp::MoreEqual => return within(cx, other, set, false),
        BinaryOp::And => {
            let (filling, result) = match in_place {
                true => (Filling::IntersectUpdate, set),
                false => {
                    let kind = cx.heap.kind(set)?;
                    (Filling::Intersect, empty(cx.heap, kind)?)
                }
            };
            return Ok(Reply::Fill(keep(cx, filling, set, other, result)?));
        }
        BinaryOp::Or => Filling::Add,
        BinaryOp::Xor => Filling::Toggle,
        BinaryOp::Subtract => Filling::Discard,
        _ => return Ok(Reply::Unsupported),
    };
    let target = match in_place {
        true => set,
        false => copy_of(cx, set)?,
    };
    Ok(Reply::Fill(walk(filling, other, target, target)))
}

type Function = fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>;

const fn method(owner: Value, name: Value, min: u16, max: u16, function: Function) -> TextFn {
    TextFn {
        name,
        owner,
        min,
        max,
        function,
    }
}

macro_rules! methods {
    ($owner:ident: $($name:ident = $method:ident($min:literal, $max:expr, $function:ident),)*) => {
        $(
            pub(crate) static $name: TextFn =
                method(object::$owner, names::$method, $min, $max, $function);
        )*
    };
}

methods! { SET_TYPE:
    ADD = ADD(2, 2, add),
    CLEAR = CLEAR(1, 1, clear),
    COPY = COPY(1, 1, copy),
    DISCARD = DISCARD(2, 2, discard),
    DIFFERENCE = DIFFERENCE(1, u16::MAX, difference),
    DIFFERENCE_UPDATE = DIFFERENCE_UPDATE(1, u16::MAX, difference_update),
    INTERSECTION = INTERSECTION(1, u16::MAX, intersection),
    INTERSECTION_UPDATE = INTERSECTION_UPDATE(1, u16::MAX, intersection_update),
    ISDISJOINT = ISDISJOINT(2, 2, isdisjoint),
    ISSUBSET = ISSUBSET(2, 2, issubset),
    ISSUPERSET = ISSUPERSET(2, 2, issuperset),
    POP = POP(1, 1, pop),
    REMOVE = REMOVE(2, 2, remove),
    SYMMETRIC_DIFFERENCE = SYMMETRIC_DIFFERENCE(2, 2, symmetric_difference),
    SYMMETRIC_DIFFERENCE_UPDATE = SYMMETRIC_DIFFERENCE_UPDATE(2, 2, symmetric_difference_update),
    UNION = UNION(2, 2, union),
    UPDATE = UPDATE(1, u16::MAX, update),
    CONTAINS = __CONTAINS__(2, 2, contains),
}

methods! { FROZENSET_TYPE:
    FROZEN_COPY = COPY(1, 1, copy),
    FROZEN_DIFFERENCE = DIFFERENCE(1, u16::MAX, difference),
    FROZEN_INTERSECTION = INTERSECTION(1, u16::MAX, intersection),
    FROZEN_ISDISJOINT = ISDISJOINT(2, 2, isdisjoint),
    FROZEN_ISSUBSET = ISSUBSET(2, 2, issubset),
    FROZEN_ISSUPERSET = ISSUPERSET(2, 2, issuperset),
    FROZEN_SYMMETRIC_DIFFERENCE = SYMMETRIC_DIFFERENCE(2, 2, symmetric_difference),
    FROZEN_UNION = UNION(2, 2, union),
    FROZEN_CONTAINS = __CONTAINS__(2, 2, contains),
}

/// `set(iterable)`.
pub(crate) static SET_NEW: TextFn = TextFn {
    name: names::SET,
    owner: Value::NULL,
    min: 0,
    max: 1,
    function: new_set,
};

/// `frozenset(iterable)`.
pub(crate) static FROZENSET_NEW: TextFn = TextFn {
    name: names::FROZENSET,
    owner: Value::NULL,
    min: 0,
    max: 1,
    function: new_frozenset,
};

fn made(cx: &mut Context<'_, '_>, kind: Kind, args: &[Value]) -> Result<Reply, Fault> {
    let set = empty(cx.heap, kind)?;
    Ok(match args.first() {
        Some(&source) => Reply::Fill(walk(Filling::Add, source, set, set)),
        None => Reply::Value(set),
    })
}

fn new_set(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    made(cx, Kind::Set, args)
}

fn new_frozenset(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    made(cx, Kind::FrozenSet, args)
}

/// An access to the table of the set in `args` for the key in `args`.
fn access(
    cx: &mut Context<'_, '_>,
    what: Access,
    args: &[Value],
    value: Value,
) -> Result<Reply, Fault> {
    let &[set, key] = args else {
        return Err(Fault::Corrupt);
    };
    let keys = set_keys(cx, set)?;
    ops::table(cx, Keyed::new(what, keys, key, value))
}

fn add(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Store, args, Value::NONE)
}

fn remove(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Delete, args, Value::NONE)
}

/// A pop with a default: the value of a key of a set is `None` too.
fn discard(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Pop, args, Value::NONE)
}

fn contains(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Contains, args, Value::NULL)
}

fn clear(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set] = args else {
        return Err(Fault::Corrupt);
    };
    let keys = set_keys(cx, set)?;
    dict::clear(cx.heap, keys)?;
    Ok(Reply::Value(Value::NONE))
}

fn copy(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set] = args else {
        return Err(Fault::Corrupt);
    };
    Ok(Reply::Value(copy_of(cx, set)?))
}

/// The first key.
fn pop(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set] = args else {
        return Err(Fault::Corrupt);
    };
    let keys = set_keys(cx, set)?;
    let cost = dict::rebuild_cost(cx.heap, keys)?;
    cx.charge(cost);
    dict::settle(cx.heap, keys)?;
    let Some((after, key, _)) = dict::next_entry(cx.heap, keys, 0)? else {
        return Err(cx.raise(Error::SetEmpty));
    };
    // The walk went over the holes of the keys taken before.
    cx.charge(after);
    dict::remove(cx.heap, keys, after - 1)?;
    Ok(Reply::Value(key))
}

/// The iterables after the set and the first of them, as the sources of a
/// fill.
fn sources(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<(Value, Value), Fault> {
    let first = args.get(1).copied().unwrap_or(Value::NULL);
    let rest = match args.get(2..) {
        Some(rest) if !rest.is_empty() => {
            cx.charge(rest.len());
            let tuple = cx.heap.alloc_filling(Kind::Tuple, rest.len())?;
            cx.heap.fill(tuple, rest)?;
            tuple
        }
        _ => Value::NULL,
    };
    Ok((first, rest))
}

/// Walks all the iterables in `args` into `target`.
fn each(
    cx: &mut Context<'_, '_>,
    filling: Filling,
    args: &[Value],
    target: Value,
    result: Value,
) -> Result<Reply, Fault> {
    let (source, rest) = sources(cx, args)?;
    Ok(Reply::Fill(Fill {
        rest,
        ..walk(filling, source, target, result)
    }))
}

fn update(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, ..] = args else {
        return Err(Fault::Corrupt);
    };
    each(cx, Filling::Add, args, set, Value::NONE)
}

fn difference_update(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, ..] = args else {
        return Err(Fault::Corrupt);
    };
    each(cx, Filling::Discard, args, set, Value::NONE)
}

fn difference(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, ..] = args else {
        return Err(Fault::Corrupt);
    };
    let made = copy_of(cx, set)?;
    each(cx, Filling::Discard, args, made, made)
}

fn union(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    let made = copy_of(cx, set)?;
    Ok(Reply::Fill(walk(Filling::Add, other, made, made)))
}

fn symmetric_difference(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    let made = copy_of(cx, set)?;
    Ok(Reply::Fill(walk(Filling::Toggle, other, made, made)))
}

fn symmetric_difference_update(
    cx: &mut Context<'_, '_>,
    args: &[Value],
) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    ops::check_iterable(cx, other)?;
    Ok(Reply::Fill(walk(Filling::Toggle, other, set, Value::NONE)))
}

fn intersection(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, ref others @ ..] = args else {
        return Err(Fault::Corrupt);
    };
    if others.is_empty() {
        return Ok(Reply::Value(copy_of(cx, set)?));
    }
    let kind = cx.heap.kind(set)?;
    let result = empty(cx.heap, kind)?;
    let (source, rest) = sources(cx, args)?;
    let fill = keep(cx, Filling::Intersect, set, source, result)?;
    Ok(Reply::Fill(Fill { rest, ..fill }))
}

fn intersection_update(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, ref others @ ..] = args else {
        return Err(Fault::Corrupt);
    };
    if others.is_empty() {
        return Ok(Reply::Value(Value::NONE));
    }
    let (source, rest) = sources(cx, args)?;
    let fill = keep(cx, Filling::IntersectUpdate, set, source, set)?;
    Ok(Reply::Fill(Fill { rest, ..fill }))
}

fn isdisjoint(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    Ok(Reply::Fill(walk(Filling::Disjoint, other, set, Value::TRUE)))
}

fn issuperset(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    Ok(Reply::Fill(walk(Filling::Subset, other, set, Value::TRUE)))
}

/// Another iterable than a set is made one first, as in MicroPython.
fn issubset(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[set, other] = args else {
        return Err(Fault::Corrupt);
    };
    if is_set(cx.heap, other)? {
        return within(cx, set, other, false);
    }
    let table = dict::new_dict(cx.heap)?;
    Ok(Reply::Fill(Fill {
        extra: set,
        ..walk(Filling::Gather, other, table, Value::TRUE)
    }))
}
