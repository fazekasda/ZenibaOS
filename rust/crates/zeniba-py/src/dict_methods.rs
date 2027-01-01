//! The methods of `dict` and its views. Each one that looks a key up goes
//! through `ops::table`.

// What the methods take, give and raise follows `objdict.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objdict.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

use crate::heap::{Heap, Kind};
use crate::object::TextFn;
use crate::ops::{self, Access, Keyed, Reply};
use crate::vm::fill::{Fill, Filling};
use crate::{Context, Error, Fault, Value, dict, names, object};

/// A view of a dictionary: a raw word that says of what, and the dictionary.
pub(crate) mod view {
    use crate::heap::{Heap, Kind};
    use crate::{Fault, Value, dict};

    pub(crate) const KEYS: u32 = 0;
    pub(crate) const VALUES: u32 = 1;
    pub(crate) const ITEMS: u32 = 2;

    pub(crate) fn new(heap: &mut Heap<'_>, which: u32, dictionary: Value) -> Result<Value, Fault> {
        let made = heap.alloc(Kind::View, 2)?;
        *heap.raw_mut(made)?.first_mut().ok_or(Fault::Corrupt)? = which;
        match heap.values_mut(made)?.set(0, dictionary) {
            true => Ok(made),
            false => Err(Fault::Corrupt),
        }
    }

    pub(crate) fn which(heap: &Heap<'_>, view: Value) -> Result<u32, Fault> {
        heap.payload(view)?.first().copied().ok_or(Fault::Corrupt)
    }

    pub(crate) fn dictionary(heap: &Heap<'_>, view: Value) -> Result<Value, Fault> {
        heap.values(view)?.get(0).ok_or(Fault::Corrupt)
    }

    /// The text that `repr` opens a view with.
    pub(crate) fn opening(heap: &Heap<'_>, view: Value) -> Result<&'static [u8], Fault> {
        Ok(match which(heap, view)? {
            KEYS => b"dict_keys([",
            VALUES => b"dict_values([",
            _ => b"dict_items([",
        })
    }

    /// The item of a view for an entry, which for the items is a new tuple.
    pub(crate) fn item(
        heap: &mut Heap<'_>,
        which: u32,
        key: Value,
        value: Value,
    ) -> Result<Value, Fault> {
        Ok(match which {
            KEYS => key,
            VALUES => value,
            _ => super::pair(heap, key, value)?,
        })
    }

    /// [`next`] that passes over no more than `count` entries, with the words
    /// it has read. Where it finds only deleted ones the item is `NULL`.
    pub(crate) fn next_within(
        heap: &mut Heap<'_>,
        view: Value,
        position: usize,
        count: usize,
    ) -> Result<(Option<(Value, usize)>, usize), Fault> {
        let source = dictionary(heap, view)?;
        let (found, read) = dict::next_entry_within(heap, source, position, count)?;
        Ok(match found {
            dict::Stretch::Entry(after, key, value) => {
                let which = which(heap, view)?;
                (Some((item(heap, which, key, value)?, after)), read)
            }
            dict::Stretch::More(after) => (Some((Value::NULL, after)), read),
            dict::Stretch::End => (None, read),
        })
    }

    /// The item of a view at a position of its dictionary, and the next
    /// position.
    pub(crate) fn next(
        heap: &mut Heap<'_>,
        view: Value,
        position: usize,
    ) -> Result<Option<(Value, usize)>, Fault> {
        let entry = dict::next_entry(heap, dictionary(heap, view)?, position)?;
        let Some((after, key, value)) = entry else {
            return Ok(None);
        };
        let which = which(heap, view)?;
        Ok(Some((item(heap, which, key, value)?, after)))
    }
}

/// A tuple of two.
fn pair(heap: &mut Heap<'_>, first: Value, second: Value) -> Result<Value, Fault> {
    let tuple = heap.alloc_filling(Kind::Tuple, 2)?;
    heap.fill(tuple, &[first, second])?;
    Ok(tuple)
}

type Function = fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>;

const fn method(name: Value, min: u16, max: u16, function: Function) -> TextFn {
    TextFn {
        name,
        owner: object::DICT_TYPE,
        min,
        max,
        function,
    }
}

pub(crate) static CLEAR: TextFn = method(names::CLEAR, 1, 1, clear);
pub(crate) static COPY: TextFn = method(names::COPY, 1, 1, copy);
pub(crate) static GET: TextFn = method(names::GET, 2, 3, get);
pub(crate) static POP: TextFn = method(names::POP, 2, 3, pop);
pub(crate) static SETDEFAULT: TextFn = method(names::SETDEFAULT, 2, 3, setdefault);
pub(crate) static POPITEM: TextFn = method(names::POPITEM, 1, 1, popitem);
pub(crate) static KEYS: TextFn = method(names::KEYS, 1, 1, keys);
pub(crate) static VALUES: TextFn = method(names::VALUES, 1, 1, values);
pub(crate) static ITEMS: TextFn = method(names::ITEMS, 1, 1, items);
pub(crate) static GETITEM: TextFn = method(names::__GETITEM__, 2, 2, getitem);
pub(crate) static SETITEM: TextFn = method(names::__SETITEM__, 3, 3, setitem);
pub(crate) static DELITEM: TextFn = method(names::__DELITEM__, 2, 2, delitem);
/// The call binds its keywords, so the numbers here are not looked at.
pub(crate) static UPDATE: TextFn = method(names::UPDATE, 1, 2, unbound);
/// What a call of `dict` reaches, with keywords as for [`UPDATE`].
pub(crate) static NEW: TextFn = TextFn {
    name: names::DICT,
    owner: Value::NULL,
    min: 0,
    max: 1,
    function: unbound,
};
/// A class method, which the attribute gives the type to.
pub(crate) static FROMKEYS: TextFn = TextFn {
    name: names::FROMKEYS,
    owner: Value::NULL,
    min: 2,
    max: 3,
    function: fromkeys,
};

fn unbound(_: &mut Context<'_, '_>, _: &[Value]) -> Result<Reply, Fault> {
    Err(Fault::Corrupt)
}

fn done(value: Value) -> Result<Reply, Fault> {
    Ok(Reply::Value(value))
}

/// An access for a method: `args` are the dictionary, the key and perhaps a
/// default.
fn access(
    cx: &mut Context<'_, '_>,
    what: Access,
    args: &[Value],
    default: Value,
) -> Result<Reply, Fault> {
    let &[target, key, ..] = args else {
        return Err(Fault::Corrupt);
    };
    let value = args.get(2).copied().unwrap_or(default);
    ops::table(cx, Keyed::new(what, target, key, value))
}

fn get(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Find, args, Value::NONE)
}

fn pop(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Pop, args, Value::NULL)
}

fn setdefault(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::SetDefault, args, Value::NONE)
}

fn getitem(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Load, args, Value::NULL)
}

fn setitem(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Store, args, Value::NULL)
}

fn delitem(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    access(cx, Access::Delete, args, Value::NULL)
}

fn clear(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    dict::clear(cx.heap, target)?;
    done(Value::NONE)
}

fn copy(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[source] = args else {
        return Err(Fault::Corrupt);
    };
    cx.charge(dict::used(cx.heap, source)?.saturating_mul(8));
    done(dict::copy(cx.heap, source)?)
}

/// The key that was stored last. MicroPython takes the first one in the order
/// of its hash table.
fn popitem(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    let cost = dict::rebuild_cost(cx.heap, target)?;
    cx.charge(cost.saturating_add(dict::used(cx.heap, target)?));
    dict::settle(cx.heap, target)?;
    let Some((entry, key, value)) = dict::last_entry(cx.heap, target)? else {
        return Err(cx.raise(Error::DictEmpty));
    };
    // Made first, so that a step that finds no room has removed nothing.
    let both = pair(cx.heap, key, value)?;
    dict::remove(cx.heap, target, entry)?;
    done(both)
}

fn view_of(cx: &mut Context<'_, '_>, which: u32, args: &[Value]) -> Result<Reply, Fault> {
    let &[target] = args else {
        return Err(Fault::Corrupt);
    };
    done(view::new(cx.heap, which, target)?)
}

fn keys(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    view_of(cx, view::KEYS, args)
}

fn values(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    view_of(cx, view::VALUES, args)
}

fn items(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    view_of(cx, view::ITEMS, args)
}

fn fromkeys(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[_, source, ..] = args else {
        return Err(Fault::Corrupt);
    };
    ops::check_iterable(cx, source)?;
    let made = dict::new_dict(cx.heap)?;
    Ok(Reply::Fill(Fill {
        filling: Filling::Keys,
        extra: args.get(2).copied().unwrap_or(Value::NONE),
        ..Fill::pairs(source, made, made)
    }))
}
