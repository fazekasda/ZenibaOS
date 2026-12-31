//! The frames that compare containers, and what needs such a comparison: the
//! searches of a sequence, and a table whose key is a tuple or a `frozenset`.
//!
//! No comparison recurses. A frame compares one pair of containers. For a pair
//! of items that it cannot decide itself it asks for the operator `==`, which
//! gives it another frame, so the frame table bounds the depth. A frame keeps
//! no item or length that it has not read again after a request.

// The order of two sequences follows `mp_seq_cmp_objs`, and the hash of a
// tuple is a mix of the hashes of its items as in `tuple_unary_op`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/sequence.c, MIT.
// Copyright (c) 2014 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtuple.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::native::{Native, Step};
use crate::class::{self, KeyRule};
use crate::dict::{self, Probe, Search};
use crate::heap::Kind;
use crate::object::{self, Calls, Stepped};
use crate::ops::{self, Access, BinaryOp, Operation};
use crate::string::HASH_MASK;
use crate::{Error, Fault, Value, int, names, seq, string};

/// The pairs that one step compares without asking.
const PAIRS: usize = 32;

const fn frame(slots: u16, step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>) -> Stepped {
    Stepped {
        name: Value::NULL,
        owner: Value::NULL,
        min: 0,
        max: 0,
        slots,
        step,
        catch: None,
        calls: Calls::NEVER,
    }
}

pub(crate) fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

pub(crate) fn read(value: Value) -> Result<usize, Fault> {
    let n = value.as_int().and_then(|n| usize::try_from(n).ok());
    n.ok_or(Fault::Corrupt)
}

/// Has exactly `count` slots in use, the new ones `NULL`. It drops what the
/// requests of earlier steps have pushed.
pub(crate) fn reserve(frame: &mut Native<'_, '_>, count: usize) -> Result<(), Fault> {
    while frame.len()? < count {
        frame.push(Value::NULL)?;
    }
    while frame.len()? > count {
        frame.pop()?;
    }
    Ok(())
}

/// Item `at` of a tuple or list, `None` from its end on.
pub(crate) fn item(
    frame: &mut Native<'_, '_>,
    sequence: Value,
    at: usize,
) -> Result<Option<Value>, Fault> {
    let cx = frame.context();
    let (block, len) = seq::items(cx.heap, sequence)?.ok_or(Fault::Corrupt)?;
    if at >= len {
        return Ok(None);
    }
    let found = cx.heap.values(block)?.get(at);
    found.map(Some).ok_or(Fault::Corrupt)
}

fn length(frame: &mut Native<'_, '_>, sequence: Value) -> Result<usize, Fault> {
    let cx = frame.context();
    let (_, len) = seq::items(cx.heap, sequence)?.ok_or(Fault::Corrupt)?;
    Ok(len)
}

fn operator(operation: Operation, left: Value, right: Value, then: u8) -> Step {
    Step::Operator {
        operation,
        operands: [left, right, Value::NULL],
        then,
    }
}

/// Asks for the truth of what `==` gave, which is on top. It stays there, as
/// the step runs again if there is no room for the request.
pub(super) fn truth_of_top(frame: &mut Native<'_, '_>, then: u8) -> Result<Step, Fault> {
    let value = frame.top()?;
    Ok(operator(Operation::Truth, value, Value::NULL, then))
}

fn equals(left: Value, right: Value, then: u8) -> Step {
    operator(Operation::Binary(BinaryOp::Equal), left, right, then)
}

/// The arguments of the comparisons are the two containers. Slots: these, the
/// number of pairs that are equal, the position in a table, the position after
/// the pair in hand, and that pair.
const COMPARE: usize = 7;
const PAIR: usize = 2;
const POSITION: usize = 3;
const NEXT: usize = 4;
const LEFT: usize = 5;
const RIGHT: usize = 6;

macro_rules! comparisons {
    ($($name:ident = $step:ident($op:ident),)*) => {
        $(
            pub(crate) static $name: Stepped = Stepped {
                calls: Calls::ALWAYS,
                ..frame(COMPARE as u16 + 3, $step)
            };

            fn $step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
                compare(frame, BinaryOp::$op)
            }
        )*
    };
}

// `==` and `!=` of lists, tuples, dicts and sets, and the order of the first two.
comparisons! {
    EQUAL = equal(Equal),
    NOT_EQUAL = not_equal(NotEqual),
    LESS = less(Less),
    MORE = more(More),
    LESS_EQUAL = less_equal(LessEqual),
    MORE_EQUAL = more_equal(MoreEqual),
}

fn compare(frame: &mut Native<'_, '_>, op: BinaryOp) -> Result<Step, Fault> {
    let done = |same: bool| Step::Done(Value::bool(same));
    Ok(match frame.step()? {
        0 => {
            reserve(frame, COMPARE)?;
            for slot in [PAIR, POSITION, NEXT] {
                frame.set_slot(slot, small(0)?)?;
            }
            Step::More(1)
        }
        1 => {
            reserve(frame, COMPARE)?;
            walk(frame, op)?
        }
        5 => truth_of_top(frame, 2)?,
        // The items in hand have been compared by a frame.
        2 => match frame.top()? == Value::TRUE {
            true => {
                advance(frame)?;
                Step::More(1)
            }
            false => mismatch(frame, op)?,
        },
        // The value for a key of the left dictionary has been looked up.
        3 => {
            let found = frame.top()?;
            let differs = done(op == BinaryOp::NotEqual);
            if found.is_null() {
                return Ok(differs);
            }
            let value = frame.slot(RIGHT)?;
            match ops::equality(&mut frame.context(), value, found)? {
                Some(true) => {
                    advance(frame)?;
                    Step::More(1)
                }
                Some(false) => differs,
                None => equals(value, found, 5),
            }
        }
        // The order of the first pair that differs, which is a `bool` as in
        // `mp_seq_cmp_objs`.
        4 => done(frame.top()? == Value::TRUE),
        _ => Step::Done(frame.top()?),
    })
}

fn advance(frame: &mut Native<'_, '_>) -> Result<(), Fault> {
    let pair = read(frame.slot(PAIR)?)?;
    let next = frame.slot(NEXT)?;
    frame.set_slot(PAIR, small(pair + 1)?)?;
    frame.set_slot(POSITION, next)
}

/// Goes on with the pairs.
fn walk(frame: &mut Native<'_, '_>, op: BinaryOp) -> Result<Step, Fault> {
    let done = |same: bool| Step::Done(Value::bool(same));
    let differs = done(op == BinaryOp::NotEqual);
    let equality = matches!(op, BinaryOp::Equal | BinaryOp::NotEqual);
    let (left, right) = (frame.slot(0)?, frame.slot(1)?);
    for _ in 0..PAIRS {
        frame.context().charge(1);
        let kind = match left {
            Value::EMPTY_TUPLE => Kind::Tuple,
            _ => frame.context().heap.kind(left)?,
        };
        if matches!(kind, Kind::List | Kind::Tuple) {
            let pair = read(frame.slot(PAIR)?)?;
            let (a, b) = (length(frame, left)?, length(frame, right)?);
            if equality && a != b {
                return Ok(differs);
            }
            if pair >= a.min(b) {
                return Ok(done(match op {
                    BinaryOp::Equal => a == b,
                    BinaryOp::NotEqual => a != b,
                    BinaryOp::Less => a < b,
                    BinaryOp::LessEqual => a <= b,
                    BinaryOp::More => a > b,
                    _ => a >= b,
                }));
            }
            let x = item(frame, left, pair)?.ok_or(Fault::Corrupt)?;
            let y = item(frame, right, pair)?.ok_or(Fault::Corrupt)?;
            frame.set_slot(LEFT, x)?;
            frame.set_slot(RIGHT, y)?;
            match ops::equality(&mut frame.context(), x, y)? {
                Some(true) => frame.set_slot(PAIR, small(pair + 1)?)?,
                Some(false) => return mismatch(frame, op),
                None => return Ok(equals(x, y, 5)),
            }
            continue;
        }
        let cx = &mut frame.context();
        let (keys, others) = match kind {
            Kind::Set | Kind::FrozenSet => (
                ops::types::set_keys(cx, left)?,
                ops::types::set_keys(cx, right)?,
            ),
            _ => (left, right),
        };
        if dict::len(cx.heap, keys)? != dict::len(cx.heap, others)? {
            return Ok(differs);
        }
        let position = read(frame.slot(POSITION)?)?;
        let cx = &mut frame.context();
        let Some((next, key, value)) = dict::next_entry(cx.heap, keys, position)? else {
            return Ok(done(op == BinaryOp::Equal));
        };
        frame.set_slot(NEXT, small(next)?)?;
        frame.set_slot(LEFT, key)?;
        frame.set_slot(RIGHT, value)?;
        if ops::takes_frame(&mut frame.context(), others, key)? {
            return Ok(operator(Operation::Table(Access::Find), others, key, 3));
        }
        let cx = &mut frame.context();
        let Some(found) = dict::get(cx.heap, others, key)? else {
            return Ok(differs);
        };
        match ops::equality(cx, value, found)? {
            Some(true) => advance(frame)?,
            Some(false) => return Ok(differs),
            None => return Ok(equals(value, found, 5)),
        }
        // As in the hash of a tuple, one instance is enough for a step.
        if class::is_instance(frame.context().heap, key)? {
            break;
        }
    }
    Ok(Step::More(1))
}

/// The first pair that is not equal decides. For an order MicroPython asks the
/// operator of the two items, with the operands swapped for `<` and `<=`.
fn mismatch(frame: &mut Native<'_, '_>, op: BinaryOp) -> Result<Step, Fault> {
    let (x, y) = (frame.slot(LEFT)?, frame.slot(RIGHT)?);
    let ask = |op, a, b| operator(Operation::Binary(op), a, b, 4);
    Ok(match op {
        BinaryOp::Equal => Step::Done(Value::FALSE),
        BinaryOp::NotEqual => Step::Done(Value::TRUE),
        BinaryOp::Less => ask(BinaryOp::More, y, x),
        BinaryOp::LessEqual => ask(BinaryOp::MoreEqual, y, x),
        op => ask(op, x, y),
    })
}

/// `item in container` and the methods that search, on a tuple or list. The
/// arguments are the sequence, what is looked for and for `index` the two ends.
/// Slots: the sequence, what is looked for, the position, the end, the number
/// found.
const SEARCH: usize = 5;
const WANTED: usize = 1;
const AT: usize = 2;
const END: usize = 3;
const FOUND: usize = 4;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Sought {
    Count,
    Index,
    Remove,
}

macro_rules! searches {
    ($($name:ident = $step:ident($method:ident, $owner:ident, $max:literal, $sought:ident),)*) => {
        $(
            pub(crate) static $name: Stepped = Stepped {
                name: names::$method,
                owner: object::$owner,
                min: 2,
                max: $max,
                calls: Calls::ALWAYS,
                ..frame(SEARCH as u16 + 3, $step)
            };

            fn $step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
                search(frame, Sought::$sought)
            }
        )*
    };
}

searches! {
    LIST_COUNT = list_count(COUNT, LIST_TYPE, 2, Count),
    LIST_INDEX = list_index(INDEX, LIST_TYPE, 4, Index),
    LIST_REMOVE = list_remove(REMOVE, LIST_TYPE, 2, Remove),
    TUPLE_COUNT = tuple_count(COUNT, TUPLE_TYPE, 2, Count),
    TUPLE_INDEX = tuple_index(INDEX, TUPLE_TYPE, 4, Index),
}

fn search(frame: &mut Native<'_, '_>, sought: Sought) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let given = frame.len()?;
            let sequence = frame.slot(0)?;
            let len = length(frame, sequence)?;
            let mut ends = [0, i32::MAX as usize >> 2];
            for (n, end) in ends.iter_mut().enumerate() {
                if given > n + 2 {
                    let value = frame.slot(n + 2)?;
                    let class = ops::type_of(&frame.context(), sequence)?;
                    *end = ops::types::slice_end(&mut frame.context(), class, len, value)?;
                }
            }
            let [start, stop] = ends;
            reserve(frame, SEARCH)?;
            frame.set_slot(AT, small(start)?)?;
            frame.set_slot(END, small(stop)?)?;
            frame.set_slot(FOUND, small(0)?)?;
            Step::More(1)
        }
        1 => {
            reserve(frame, SEARCH)?;
            let (sequence, wanted) = (frame.slot(0)?, frame.slot(WANTED)?);
            let end = read(frame.slot(END)?)?;
            for _ in 0..PAIRS {
                frame.context().charge(1);
                let at = read(frame.slot(AT)?)?;
                let next = match at < end {
                    true => item(frame, sequence, at)?,
                    false => None,
                };
                let Some(next) = next else {
                    return match sought {
                        Sought::Count => Ok(Step::Done(frame.slot(FOUND)?)),
                        _ => Err(frame.context().raise(Error::NotInSequence)),
                    };
                };
                match ops::equality(&mut frame.context(), next, wanted)? {
                    Some(true) => {
                        if let Some(step) = matched(frame, sought)? {
                            return Ok(step);
                        }
                    }
                    Some(false) => frame.set_slot(AT, small(at + 1)?)?,
                    None => return Ok(equals(next, wanted, 4)),
                }
            }
            Step::More(1)
        }
        4 => truth_of_top(frame, 2)?,
        // A removal takes the item at this position, whatever `==` has done
        // to the list, as MicroPython does.
        2 if frame.top()? == Value::TRUE => match matched(frame, sought)? {
            Some(step) => step,
            None => Step::More(1),
        },
        2 => {
            let at = read(frame.slot(AT)?)?;
            frame.set_slot(AT, small(at + 1)?)?;
            Step::More(1)
        }
        // The item has been removed.
        _ => Step::Done(Value::NONE),
    })
}

/// The item at the position is equal to what is looked for. `None` if the
/// search goes on.
fn matched(frame: &mut Native<'_, '_>, sought: Sought) -> Result<Option<Step>, Fault> {
    let at = read(frame.slot(AT)?)?;
    Ok(match sought {
        Sought::Count => {
            let found = read(frame.slot(FOUND)?)?;
            frame.set_slot(FOUND, small(found + 1)?)?;
            frame.set_slot(AT, small(at + 1)?)?;
            None
        }
        Sought::Index => Some(Step::Done(small(at)?)),
        Sought::Remove => Some(operator(Operation::Cut, frame.slot(0)?, small(at)?, 3)),
    })
}

/// The hash of a tuple. The argument is the tuple. Slots: the tuple, the
/// position and the hash so far.
pub(crate) static HASH: Stepped = Stepped {
    calls: Calls::ALWAYS,
    ..frame(4, hash)
};

fn hash(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mix = |frame: &mut Native<'_, '_>, item: u32| -> Result<(), Fault> {
        let (at, sum) = (read(frame.slot(1)?)?, read(frame.slot(2)?)?);
        let sum = (sum as u32).wrapping_mul(31).wrapping_add(item) & HASH_MASK;
        frame.set_slot(2, small(sum as usize)?)?;
        frame.set_slot(1, small(at + 1)?)
    };
    Ok(match frame.step()? {
        0 => {
            reserve(frame, 3)?;
            frame.set_slot(1, small(0)?)?;
            frame.set_slot(2, small(0)?)?;
            Step::More(1)
        }
        1 => {
            reserve(frame, 3)?;
            let tuple = frame.slot(0)?;
            for _ in 0..PAIRS {
                frame.context().charge(1);
                let at = read(frame.slot(1)?)?;
                let Some(next) = item(frame, tuple, at)? else {
                    return Ok(Step::Done(frame.slot(2)?));
                };
                if ops::check_key(&mut frame.context(), next)? {
                    return Ok(operator(Operation::Hash, next, Value::NULL, 2));
                }
                let hash = dict::direct_hash(frame.context().heap, next)?;
                mix(frame, hash.ok_or(Fault::Corrupt)?)?;
                // The look through its classes is as long as they are many.
                if class::is_instance(frame.context().heap, next)? {
                    break;
                }
            }
            Step::More(1)
        }
        _ => {
            let item = read(frame.top()?)? as u32;
            mix(frame, item)?;
            Step::More(1)
        }
    })
}

/// The hash of an instance as a key. The argument is the instance. Slots: the
/// method and what it is called with.
pub(crate) static KEY_HASH: Stepped = Stepped {
    calls: Calls::ALWAYS,
    ..frame(8, key_hash)
};

fn key_hash(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            reserve(frame, 2)?;
            let value = frame.slot(0)?;
            let cx = &mut frame.context();
            let hash = match class::key_rule(cx, value)? {
                KeyRule::Method => {
                    let Some((function, receiver)) = class::special(cx, value, names::__HASH__)?
                    else {
                        return Err(Fault::Corrupt);
                    };
                    frame.set_slot(0, function)?;
                    frame.set_slot(1, receiver)?;
                    // Asked for in a later step: the value is no longer in slot 0.
                    return Ok(Step::More(3));
                }
                KeyRule::Part(part) if ops::needs_frame(cx, part)? => {
                    return Ok(operator(Operation::Hash, part, Value::NULL, 2));
                }
                KeyRule::Part(part) => {
                    // A text is read to its end. The other values that come
                    // here are hashed in a few words.
                    if let Some(string::Text::Str(bytes) | string::Text::Bytes(bytes)) =
                        string::text(cx.heap, part)?
                    {
                        let pass = bytes.len() / 4;
                        cx.charge(pass);
                    }
                    dict::direct_hash(cx.heap, part)?
                }
                KeyRule::Identity => dict::direct_hash(cx.heap, value)?,
                KeyRule::Unhashable => None,
            };
            // The class may have lost its `__hash__` since the key was
            // checked, by a call from outside.
            let Some(hash) = hash else {
                let name = ops::type_name(cx, value)?;
                return Err(cx.raise(Error::Unhashable(name)));
            };
            Step::Done(small(hash as usize)?)
        }
        // What `__hash__` gave.
        1 => {
            let made = frame.top()?;
            let cx = &mut frame.context();
            // An instance of an `int` subclass gives the value it holds.
            let value = ops::as_number(class::native_part(cx.heap, made)?);
            let hash = match value.as_int() {
                Some(n) => n,
                None if int::is_int(cx.heap, value)? => int::hash(cx.heap, value)?,
                None => {
                    let name = ops::type_name(cx, made)?;
                    return Err(cx.raise(Error::CannotConvertInt(name)));
                }
            };
            Step::Done(small(dict::fold_hash(hash) as usize)?)
        }
        3 => Step::Call {
            arguments: usize::from(!frame.slot(1)?.is_null()),
            then: 1,
        },
        _ => Step::Done(frame.top()?),
    })
}

/// A dictionary and a key that [`ops::takes_frame`]. The arguments are the dictionary,
/// the key, a value to store and the [`Access`]. Slots: these, a [`Search`]
/// and the key of the entry that is being compared, or what `==` said.
pub(crate) static KEYED: Stepped = Stepped {
    calls: Calls::ALWAYS,
    ..frame(KEYED_SLOTS as u16 + 2, keyed)
};

const KEYED_SLOTS: usize = 10;
const SEARCH_AT: usize = 4;
const STORED: usize = 9;

fn keyed(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            reserve(frame, KEYED_SLOTS)?;
            operator(Operation::Hash, frame.slot(1)?, Value::NULL, 1)
        }
        1 => {
            let hash = read(frame.top()?)? as u32;
            save(frame, &Search::new(hash))?;
            Step::More(2)
        }
        5 => truth_of_top(frame, 3)?,
        // The answer of `==` goes to a slot, so that the stack is clear when
        // the search asks again.
        3 => {
            let equal = frame.top()?;
            frame.set_slot(STORED, equal)?;
            reserve(frame, KEYED_SLOTS)?;
            Step::More(4)
        }
        // Asked in a step of its own, as the slot then holds the stored key
        // and no answer.
        6 => equals(frame.slot(STORED)?, frame.slot(1)?, 5),
        step => {
            let (dict, key) = (frame.slot(0)?, frame.slot(1)?);
            let mut slots = [Value::NULL; 5];
            for (n, slot) in slots.iter_mut().enumerate() {
                *slot = frame.slot(SEARCH_AT + n)?;
            }
            let mut search = Search::load(&slots)?;
            let equal = frame.slot(STORED)? == Value::TRUE;
            let cx = &mut frame.context();
            cx.charge(64);
            let probe = match step {
                4 => search.answer(cx.heap, dict, key, equal)?,
                _ => {
                    reserve(frame, KEYED_SLOTS)?;
                    search.next(frame.context().heap, dict, key)?
                }
            };
            match probe {
                Probe::Found(entry) => act(frame, &search, Some(entry))?,
                Probe::Absent => act(frame, &search, None)?,
                Probe::Compare(entry) => {
                    let (stored, _) = dict::entry_at(frame.context().heap, dict, entry)?;
                    frame.set_slot(STORED, stored)?;
                    save(frame, &search)?;
                    Step::More(6)
                }
                Probe::More => {
                    save(frame, &search)?;
                    Step::More(2)
                }
                Probe::Changed => return Err(frame.context().raise(Error::DictChanged)),
            }
        }
    })
}

fn save(frame: &mut Native<'_, '_>, search: &Search) -> Result<(), Fault> {
    for (n, value) in search.save().into_iter().enumerate() {
        frame.set_slot(SEARCH_AT + n, value)?;
    }
    Ok(())
}

/// What is done with the entry that was found, or without one.
fn act(frame: &mut Native<'_, '_>, search: &Search, entry: Option<usize>) -> Result<Step, Fault> {
    let (dict, key, new) = (frame.slot(0)?, frame.slot(1)?, frame.slot(2)?);
    let access = Access::from_value(frame.slot(3)?)?;
    let cx = &mut frame.context();
    let value = match (access, entry) {
        (Access::Load | Access::Find | Access::SetDefault, Some(entry)) => {
            dict::entry_at(cx.heap, dict, entry)?.1
        }
        (Access::Contains, found) => Value::bool(found.is_some()),
        (Access::Find, None) => new,
        (Access::Pop, None) if !new.is_null() => new,
        (Access::Load | Access::Delete | Access::Pop, None) => {
            return Err(cx.raise(Error::Key(key)));
        }
        (Access::Delete | Access::Toggle, Some(entry)) => {
            dict::remove(cx.heap, dict, entry)?;
            Value::NONE
        }
        (Access::Pop, Some(entry)) => {
            let found = dict::entry_at(cx.heap, dict, entry)?.1;
            dict::remove(cx.heap, dict, entry)?;
            found
        }
        (Access::Store, Some(entry)) => {
            dict::set_value(cx.heap, dict, entry, new)?;
            Value::NONE
        }
        (Access::Store | Access::SetDefault | Access::Toggle, None) => {
            if !dict::insert_new(cx.heap, dict, key, search.hash(), new)? {
                // A rebuild takes as long as the dictionary is large.
                cx.charge(dict::len(cx.heap, dict)?.saturating_mul(8));
                while !dict::reserve_step(cx.heap, dict)? {}
                if !dict::insert_new(cx.heap, dict, key, search.hash(), new)? {
                    return Err(Fault::Corrupt);
                }
            }
            match access {
                Access::SetDefault => new,
                _ => Value::NONE,
            }
        }
    };
    Ok(Step::Done(value))
}
