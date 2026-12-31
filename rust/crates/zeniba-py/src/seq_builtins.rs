//! The methods of lists that move items, and the built-ins that make tuples,
//! ranges and iterators.

// What each function does follows `objlist.c`, `objtuple.c` and
// `modbuiltins.c`, and `enumerate`, `zip`, `map`, `filter` and `reversed`
// follow the files of those names.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objlist.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtuple.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objenumerate.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objzip.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objmap.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objfilter.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objreversed.c, MIT.
// Copyright (c) 2014 Damien P. George

use crate::heap::Kind;
use crate::number_builtins::word;
use crate::object::{self, Builtin, TextFn};
use crate::ops::{self, types};
use crate::{Context, Error, Fault, Reply, Value, int, list, names, seq};

/// The blocks of the iterators that built-ins make.
pub(crate) mod adapter {
    use crate::heap::{Heap, Kind};
    use crate::object::Type;
    use crate::ops::types;
    use crate::{Fault, Value, object};

    /// Values: the iterator and the count of the next item.
    pub(crate) const ENUMERATE: u32 = 0;
    /// Values: the tuple of iterators.
    pub(crate) const ZIP: u32 = 1;
    /// Values: the function and the tuple of iterators.
    pub(crate) const MAP: u32 = 2;
    /// Values: the function and the iterator.
    pub(crate) const FILTER: u32 = 3;
    /// Values: the sequence and the number of items that are left.
    pub(crate) const REVERSED: u32 = 4;
    /// Values: an instance with `__next__` and `None`.
    pub(crate) const NEXT: u32 = 5;
    /// Values: an instance with `__iter__` and what it gave, `None` before it
    /// is called.
    pub(crate) const ITER: u32 = 6;
    /// Values: an instance with `__getitem__` and the next index.
    pub(crate) const GETITEM: u32 = 7;
    /// Values: the bound `__getattr__` of an instance and the next index,
    /// before it is asked for `__getitem__`.
    pub(crate) const GETATTR_ITEM: u32 = 8;

    /// Whether a value is the iterator of an instance whose `__iter__` has
    /// not been called.
    pub(crate) fn waits(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
        Ok(value.is_reference()
            && heap.kind(value)? == Kind::Adapter
            && which(heap, value)? == ITER
            && values(heap, value)?[1] == Value::NONE)
    }

    /// Makes an iterator of [`GETATTR_ITEM`] one of [`GETITEM`].
    pub(crate) fn become_getitem(
        heap: &mut Heap<'_>,
        iterator: Value,
        function: Value,
    ) -> Result<(), Fault> {
        set(heap, iterator, 0, function)?;
        *heap.raw_mut(iterator)?.first_mut().ok_or(Fault::Corrupt)? = GETITEM;
        Ok(())
    }

    pub(crate) fn new(
        heap: &mut Heap<'_>,
        which: u32,
        first: Value,
        second: Value,
    ) -> Result<Value, Fault> {
        let made = heap.alloc(Kind::Adapter, 3)?;
        *heap.raw_mut(made)?.first_mut().ok_or(Fault::Corrupt)? = which;
        set(heap, made, 0, first)?;
        set(heap, made, 1, second)?;
        Ok(made)
    }

    pub(crate) fn set(
        heap: &mut Heap<'_>,
        adapter: Value,
        at: usize,
        value: Value,
    ) -> Result<(), Fault> {
        match heap.values_mut(adapter)?.set(at, value) {
            true => Ok(()),
            false => Err(Fault::Corrupt),
        }
    }

    pub(crate) fn which(heap: &Heap<'_>, adapter: Value) -> Result<u32, Fault> {
        if heap.kind(adapter)? != Kind::Adapter {
            return Err(Fault::Corrupt);
        }
        heap.payload(adapter)?
            .first()
            .copied()
            .ok_or(Fault::Corrupt)
    }

    pub(crate) fn values(heap: &Heap<'_>, adapter: Value) -> Result<[Value; 2], Fault> {
        let values = heap.values(adapter)?;
        match (values.get(0), values.get(1)) {
            (Some(first), Some(second)) => Ok([first, second]),
            _ => Err(Fault::Corrupt),
        }
    }

    /// The exceptions with which the method of an instance says that there is
    /// no further item.
    pub(crate) fn ends_with(heap: &Heap<'_>, adapter: Value) -> Result<&'static [Value], Fault> {
        if heap.kind(adapter)? != Kind::Adapter {
            return Ok(&[]);
        }
        Ok(match which(heap, adapter)? {
            NEXT => &[object::STOP_ITERATION],
            GETITEM => &[object::STOP_ITERATION, object::INDEX_ERROR],
            _ => &[],
        })
    }

    pub(crate) fn type_of(heap: &Heap<'_>, adapter: Value) -> Result<&'static Type, Fault> {
        Ok(match which(heap, adapter)? {
            ENUMERATE => &types::ENUMERATE,
            ZIP => &types::ZIP,
            MAP => &types::MAP,
            FILTER => &types::FILTER,
            REVERSED => &types::REVERSED,
            NEXT | ITER | GETITEM | GETATTR_ITEM => &types::ITERATOR,
            _ => return Err(Fault::Corrupt),
        })
    }
}

const fn method(name: Value, min: u16, max: u16, function: TextFunction) -> TextFn {
    TextFn {
        name,
        owner: object::LIST_TYPE,
        min,
        max,
        function,
    }
}

type TextFunction = fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>;

pub(crate) static CLEAR: TextFn = method(names::CLEAR, 1, 1, clear);
pub(crate) static COPY: TextFn = method(names::COPY, 1, 1, copy);
pub(crate) static EXTEND: TextFn = method(names::EXTEND, 2, 2, extend);
pub(crate) static INSERT: TextFn = method(names::INSERT, 3, 3, insert);
pub(crate) static POP: TextFn = method(names::POP, 1, 2, pop);
pub(crate) static REVERSE: TextFn = method(names::REVERSE, 1, 1, reverse);

fn clear(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    let block = list::items(cx.heap, target)?;
    list::set_len(cx.heap, target, 0)?;
    list::set_items(cx.heap, target, Value::NULL)?;
    if !block.is_null() {
        cx.heap.free(block)?;
    }
    Ok(Reply::Value(Value::NONE))
}

fn copy(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    let len = list::len(cx.heap, target)?;
    seq::copy(cx, false, target, 0, len)
}

fn extend(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target, source] = args else {
        return Err(Fault::Corrupt);
    };
    if seq::items(cx.heap, source)?.is_none() {
        return Ok(Reply::Frame(object::LIST_EXTENDING, target, source));
    }
    let len = list::len(cx.heap, target)?;
    seq::splice(cx, target, len, len, seq::New::Items(source), Value::NONE)
}

fn insert(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target, at, item] = args else {
        return Err(Fault::Corrupt);
    };
    let len = list::len(cx.heap, target)?;
    // Any place is one: what is outside is the nearer end.
    let at = i64::from(word(cx, at)?);
    let len_wide = i64::try_from(len).map_err(|_| Fault::Corrupt)?;
    let at = if at < 0 { at + len_wide } else { at };
    let at = usize::try_from(at.clamp(0, len_wide)).map_err(|_| Fault::Corrupt)?;
    seq::splice(cx, target, at, at, seq::New::One(item), Value::NONE)
}

fn pop(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let (target, at) = match *args {
        [target] => (target, None),
        [target, at] => (target, Some(at)),
        _ => return Err(Fault::Corrupt),
    };
    let len = list::len(cx.heap, target)?;
    if len == 0 {
        return Err(cx.raise(Error::PopEmpty));
    }
    let at = match at {
        Some(at) => types::index(cx, &types::LIST, len, at)?,
        None => len - 1,
    };
    let item = list::get(cx.heap, target, at)?.ok_or(Fault::Corrupt)?;
    let nothing = seq::New::Items(Value::EMPTY_TUPLE);
    seq::splice(cx, target, at, at + 1, nothing, item)
}

fn reverse(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    seq::reverse(cx, target)
}

/// `tuple()` and `tuple(iterable)`, which gives a tuple itself.
pub(crate) static TUPLE: TextFn = TextFn {
    name: names::TUPLE,
    owner: Value::NULL,
    min: 0,
    max: 1,
    function: tuple,
};

fn tuple(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let Some(&source) = args.first() else {
        return Ok(Reply::Value(Value::EMPTY_TUPLE));
    };
    if source == Value::EMPTY_TUPLE {
        return Ok(Reply::Value(source));
    }
    match seq::items(cx.heap, source)? {
        Some(_) if cx.heap.kind(source)? == Kind::Tuple => Ok(Reply::Value(source)),
        Some(_) => tuple_of(cx, source),
        None => Ok(Reply::Frame(object::TUPLE_FROM, source, Value::NULL)),
    }
}

/// A tuple with the items of a list.
pub(crate) fn tuple_of(cx: &mut Context<'_, '_>, source: Value) -> Result<Reply, Fault> {
    let len = list::len(cx.heap, source)?;
    seq::copy(cx, true, source, 0, len)
}

const fn function(name: Value, min: u16, max: u16, function: Function) -> Builtin {
    Builtin {
        name,
        owner: Value::NULL,
        min,
        max,
        function,
    }
}

type Function = fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>;

pub(crate) static ITER: Builtin = function(names::ITER, 1, 1, iter);
/// Its arguments may have names, which the call binds: the iterable and the
/// start, `NULL` without one.
pub(crate) static ENUMERATE: Builtin = function(names::ENUMERATE, 1, 2, enumerate);
pub(crate) static ZIP: Builtin = function(names::ZIP, 0, u16::MAX, zip);
pub(crate) static MAP: Builtin = function(names::MAP, 2, u16::MAX, map);
pub(crate) static FILTER: Builtin = function(names::FILTER, 2, 2, filter);
pub(crate) static REVERSED: Builtin = function(names::REVERSED, 1, 1, reversed);

fn iter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[source] = args else {
        return Err(Fault::Corrupt);
    };
    ops::get_iter(cx, source)
}

fn enumerate(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[source, start] = args else {
        return Err(Fault::Corrupt);
    };
    let iterator = ops::get_iter(cx, source)?;
    let start = match start {
        Value::NULL => 0,
        start => word(cx, start)?,
    };
    let start = int::from_i32(cx.heap, start)?;
    adapter::new(cx.heap, adapter::ENUMERATE, iterator, start)
}

/// A tuple with an iterator of each value.
fn iterators(cx: &mut Context<'_, '_>, sources: &[Value]) -> Result<Value, Fault> {
    if sources.is_empty() {
        return Ok(Value::EMPTY_TUPLE);
    }
    cx.charge(sources.len());
    let tuple = cx.heap.alloc_filling(Kind::Tuple, sources.len())?;
    // Only the first is looked at here. The others are kept as given, and a
    // frame takes one in each step: a look through the classes of one can be
    // long.
    for (n, &source) in sources.iter().enumerate() {
        let iterator = match n {
            0 => ops::get_iter(cx, source)?,
            _ => source,
        };
        cx.heap.fill(tuple, &[iterator])?;
    }
    Ok(tuple)
}

fn zip(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let iterators = iterators(cx, args)?;
    adapter::new(cx.heap, adapter::ZIP, iterators, Value::NONE)
}

fn map(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let Some((&called, sources)) = args.split_first() else {
        return Err(Fault::Corrupt);
    };
    let iterators = iterators(cx, sources)?;
    adapter::new(cx.heap, adapter::MAP, called, iterators)
}

fn filter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[called, source] = args else {
        return Err(Fault::Corrupt);
    };
    let iterator = ops::get_iter(cx, source)?;
    adapter::new(cx.heap, adapter::FILTER, called, iterator)
}

fn reversed(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[source] = args else {
        return Err(Fault::Corrupt);
    };
    // The length of a built-in base, whose items the class may give its own way.
    let part = crate::class::native_part(cx.heap, source)?;
    let len = ops::length(cx, part)?;
    adapter::new(cx.heap, adapter::REVERSED, source, len)
}
