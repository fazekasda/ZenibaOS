//! `sorted`, `list.sort`, `min` and `max`.
//!
//! The sort is a merge sort of the positions of the items, so it is stable and
//! takes `n log n` comparisons at most. It sorts a copy. The list stays as it
//! was until the last step writes the result, so a `key` function sees the
//! list unsorted, and an exception leaves it so.

// What `min` and `max` compare and keep follows `mp_builtin_min_max`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::compare::{read, reserve, small};
use super::native::{Native, Step};
use crate::class;
use crate::heap::Kind;
use crate::object::{Calls, Stepped};
use crate::ops::{self, BinaryOp, Operation};
use crate::{Error, Fault, Value, list, names, object};

/// The comparisons that one step makes without asking.
const PIECE: usize = 32;

const fn frame(slots: u16, step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>) -> Stepped {
    Stepped {
        name: names::SORT,
        owner: Value::NULL,
        min: 0,
        max: 0,
        slots,
        step,
        catch: None,
        calls: Calls::ALWAYS,
    }
}

// The slots of a sort. The first two are those of a walk and of a call.
/// What is sorted: the list, or for `sorted` any iterable.
const SOURCE: usize = 0;
const KEY: usize = 2;
const REVERSE: usize = 3;
/// The list that the result goes into.
const LIST: usize = 4;
/// The items as they were.
const ITEMS: usize = 5;
/// The key of each, the same block without a key function.
const KEYS: usize = 6;
/// The positions, in runs of `WIDTH` that are sorted, and the next runs.
const FROM: usize = 7;
const TO: usize = 8;
const N: usize = 9;
const WIDTH: usize = 10;
/// The position that is written next, and what is left of the two runs.
const OUT: usize = 11;
const LEFT: usize = 12;
const RIGHT: usize = 13;
const SORT_SLOTS: usize = 14;

/// `list.sort`. The arguments are the list, `NULL`, the key function or `NULL`
/// and whether it is reversed.
pub(crate) static SORT: Stepped = Stepped {
    owner: object::LIST_TYPE,
    ..frame(SORT_SLOTS as u16 + 2, sort_list)
};

/// `sorted`, with the arguments of [`SORT`].
pub(crate) static SORTED: Stepped = Stepped {
    name: names::SORTED,
    ..frame(SORT_SLOTS as u16 + 2, sorted)
};

fn sort_list(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    sort(frame, false)
}

fn sorted(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    sort(frame, true)
}

fn get(frame: &mut Native<'_, '_>, slot: usize) -> Result<usize, Fault> {
    read(frame.slot(slot)?)
}

fn put(frame: &mut Native<'_, '_>, slot: usize, n: usize) -> Result<(), Fault> {
    frame.set_slot(slot, small(n)?)
}

/// Entry `at` of the block in a slot.
fn entry(frame: &mut Native<'_, '_>, slot: usize, at: usize) -> Result<Value, Fault> {
    let block = frame.slot(slot)?;
    let found = frame.context().heap.values(block)?.get(at);
    found.ok_or(Fault::Corrupt)
}

fn set_entry(
    frame: &mut Native<'_, '_>,
    slot: usize,
    at: usize,
    value: Value,
) -> Result<(), Fault> {
    let block = frame.slot(slot)?;
    match frame.context().heap.values_mut(block)?.set(at, value) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

fn sort(frame: &mut Native<'_, '_>, fresh: bool) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step == 0 {
        reserve(frame, SORT_SLOTS)?;
        let source = frame.slot(SOURCE)?;
        if !fresh {
            frame.set_slot(LIST, source)?;
            return Ok(Step::More(3));
        }
        let cx = &mut frame.context();
        ops::check_iterable(cx, source)?;
        let made = list::new_list(cx.heap, &[])?;
        frame.set_slot(LIST, made)?;
        frame.set_slot(1, small(0)?)?;
        return Ok(Step::More(1));
    }
    Ok(match step {
        1 => {
            reserve(frame, SORT_SLOTS)?;
            Step::Item { then: 2 }
        }
        2 if frame.exhausted()? => Step::More(3),
        2 => {
            let (made, next) = (frame.slot(LIST)?, frame.top()?);
            let cx = &mut frame.context();
            let cost = list::growth_cost(cx.heap, made)?;
            cx.charge(cost);
            list::append(cx.heap, made, next)?;
            Step::More(1)
        }
        9 => {
            let said = frame.top()?;
            frame.set_slot(REVERSE, said)?;
            frame.pop()?;
            Step::More(3)
        }
        // A method says whether `reverse` is true, after `sorted` has read its
        // input and before anything is sorted, as in MicroPython.
        3 => {
            let reverse = frame.slot(REVERSE)?;
            match class::is_instance(frame.context().heap, reverse)? {
                true => Step::Operator {
                    operation: Operation::Truth,
                    operands: [reverse, Value::NULL, Value::NULL],
                    then: 9,
                },
                false => prepare(frame)?,
            }
        }
        // The keys, one call each.
        4 => {
            reserve(frame, SORT_SLOTS)?;
            let (at, key) = (get(frame, OUT)?, frame.slot(KEY)?);
            if key.is_null() || at >= get(frame, N)? {
                put(frame, OUT, 0)?;
                put(frame, LEFT, 0)?;
                put(frame, RIGHT, 1)?;
                return Ok(Step::More(6));
            }
            let argument = entry(frame, ITEMS, at)?;
            frame.set_slot(0, key)?;
            frame.set_slot(1, argument)?;
            Step::Call {
                arguments: 1,
                then: 5,
            }
        }
        5 => {
            let (at, key) = (get(frame, OUT)?, frame.top()?);
            set_entry(frame, KEYS, at, key)?;
            put(frame, OUT, at + 1)?;
            Step::More(4)
        }
        6 => {
            reserve(frame, SORT_SLOTS)?;
            merge(frame)?
        }
        // What `<` said about the items in hand.
        7 => {
            // As `min` and `max`, only `True` counts.
            let less = frame.top()? == Value::TRUE;
            take(frame, less)?;
            Step::More(6)
        }
        _ => write_back(frame, fresh)?,
    })
}

/// Makes the blocks that the sort works in.
fn prepare(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    reserve(frame, SORT_SLOTS)?;
    let (made, key) = (frame.slot(LIST)?, frame.slot(KEY)?);
    let cx = &mut frame.context();
    let n = list::len(cx.heap, made)?;
    if n < 2 {
        return Ok(Step::More(8));
    }
    cx.charge(n.saturating_mul(4));
    let block = list::items(cx.heap, made)?;
    let items = cx.heap.alloc(Kind::Values, n)?;
    cx.heap.copy_values(block, 0, items, 0, n)?;
    frame.set_slot(ITEMS, items)?;
    let cx = &mut frame.context();
    let keys = match key.is_null() {
        true => items,
        false => cx.heap.alloc(Kind::Values, n)?,
    };
    frame.set_slot(KEYS, keys)?;
    for slot in [FROM, TO] {
        let positions = frame.context().heap.alloc(Kind::Values, n)?;
        frame.set_slot(slot, positions)?;
    }
    for at in 0..n {
        set_entry(frame, FROM, at, small(at)?)?;
    }
    put(frame, N, n)?;
    put(frame, WIDTH, 1)?;
    put(frame, OUT, 0)?;
    Ok(Step::More(4))
}

/// Goes on with the runs. `LEFT` and `RIGHT` are the next positions of the two
/// runs that are merged into the one that starts at `OUT`.
fn merge(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let n = get(frame, N)?;
    for _ in 0..PIECE {
        frame.context().charge(2);
        let width = get(frame, WIDTH)?;
        let out = get(frame, OUT)?;
        if out >= n {
            let (from, to) = (frame.slot(FROM)?, frame.slot(TO)?);
            frame.set_slot(FROM, to)?;
            frame.set_slot(TO, from)?;
            let width = width.saturating_mul(2);
            if width >= n {
                return Ok(Step::More(8));
            }
            put(frame, WIDTH, width)?;
            put(frame, OUT, 0)?;
            put(frame, LEFT, 0)?;
            put(frame, RIGHT, width.min(n))?;
            continue;
        }
        let start = out - out % (2 * width);
        let middle = n.min(start + width);
        let end = n.min(start + 2 * width);
        // The first position of a pair of runs sets them up.
        if out == start {
            put(frame, LEFT, start)?;
            put(frame, RIGHT, middle)?;
        }
        let (left, right) = (get(frame, LEFT)?, get(frame, RIGHT)?);
        if left >= middle || right >= end {
            take(frame, left >= middle)?;
            continue;
        }
        let (a, b) = (entry(frame, FROM, left)?, entry(frame, FROM, right)?);
        let (a, b) = (read(a)?, read(b)?);
        let (a, b) = (entry(frame, KEYS, a)?, entry(frame, KEYS, b)?);
        // The right one goes first only if it has to, so equal items keep
        // their order, reversed or not.
        let (x, y) = match frame.slot(REVERSE)? == Value::TRUE {
            true => (a, b),
            false => (b, a),
        };
        match (x.as_int(), y.as_int()) {
            (Some(x), Some(y)) => take(frame, x < y)?,
            _ => {
                return Ok(Step::Operator {
                    operation: Operation::Binary(BinaryOp::Less),
                    operands: [x, y, Value::NULL],
                    then: 7,
                });
            }
        }
    }
    Ok(Step::More(6))
}

/// Writes the next position, from the right run or from the left one.
fn take(frame: &mut Native<'_, '_>, right: bool) -> Result<(), Fault> {
    let slot = if right { RIGHT } else { LEFT };
    let (at, out) = (get(frame, slot)?, get(frame, OUT)?);
    let position = entry(frame, FROM, at)?;
    set_entry(frame, TO, out, position)?;
    put(frame, slot, at + 1)?;
    put(frame, OUT, out + 1)
}

/// Writes the items into the list in their order, all in one step. A list that
/// the program has changed meanwhile is left as it is.
fn write_back(frame: &mut Native<'_, '_>, fresh: bool) -> Result<Step, Fault> {
    let made = frame.slot(LIST)?;
    let result = Step::Done(if fresh { made } else { Value::NONE });
    let items = frame.slot(ITEMS)?;
    // A list of less than two items is sorted.
    if items.is_null() {
        return Ok(result);
    }
    let n = get(frame, N)?;
    let cx = &mut frame.context();
    cx.charge(n.saturating_mul(2));
    let mut changed = list::len(cx.heap, made)? != n;
    for at in 0..n {
        if changed {
            break;
        }
        changed = list::get(cx.heap, made, at)? != cx.heap.values(items)?.get(at);
    }
    if changed {
        return Err(cx.raise(Error::SortChanged));
    }
    for at in 0..n {
        let position = read(entry(frame, FROM, at)?)?;
        let next = entry(frame, ITEMS, position)?;
        list::set(frame.context().heap, made, at, next)?;
    }
    Ok(result)
}

// The slots of `min` and `max`. The first two are those of a walk and of a
// call, so the walk is kept at `WALKED`.
const DEFAULT: usize = 3;
const WALKED: usize = 4;
const POSITION: usize = 5;
const BEST: usize = 6;
const BEST_KEY: usize = 7;
const NEXT: usize = 8;
const NEXT_KEY: usize = 9;
const EXTREME_SLOTS: usize = 10;

/// `min`. The arguments are an iterable, the tuple of the arguments if there
/// are several, `NULL`, the key function and the default.
pub(crate) static MIN: Stepped = Stepped {
    name: names::MIN,
    ..frame(EXTREME_SLOTS as u16 + 2, min)
};

pub(crate) static MAX: Stepped = Stepped {
    name: names::MAX,
    ..frame(EXTREME_SLOTS as u16 + 2, max)
};

fn min(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extreme(frame, BinaryOp::Less)
}

fn max(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extreme(frame, BinaryOp::More)
}

/// The step of [`extreme`] that asks for the next item.
const ASK: u8 = 7;

fn extreme(frame: &mut Native<'_, '_>, op: BinaryOp) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            reserve(frame, EXTREME_SLOTS)?;
            let source = frame.slot(SOURCE)?;
            ops::check_iterable(&mut frame.context(), source)?;
            // The value of a built-in base is taken once, as the position in it
            // is kept here.
            let walked = match ops::instance_iterator(&mut frame.context(), source)? {
                Some(walk) => walk,
                None => class::native_part(frame.context().heap, source)?,
            };
            frame.set_slot(WALKED, walked)?;
            frame.set_slot(POSITION, small(0)?)?;
            Step::More(1)
        }
        1 => {
            reserve(frame, EXTREME_SLOTS)?;
            let (walked, position) = (frame.slot(WALKED)?, frame.slot(POSITION)?);
            frame.set_slot(0, walked)?;
            frame.set_slot(1, position)?;
            Step::More(ASK)
        }
        // A step of its own, as it runs again with the position that the walk
        // has reached after deleted entries.
        ASK => Step::Item { then: 2 },
        2 if frame.exhausted()? => {
            let (best, default) = (frame.slot(BEST)?, frame.slot(DEFAULT)?);
            match (best.is_null(), default.is_null()) {
                (false, _) => Step::Done(best),
                (true, false) => Step::Done(default),
                (true, true) => return Err(frame.context().raise(Error::EmptySequence)),
            }
        }
        2 => {
            let (next, position) = (frame.top()?, frame.slot(1)?);
            frame.set_slot(POSITION, position)?;
            frame.set_slot(NEXT, next)?;
            Step::More(3)
        }
        3 => {
            reserve(frame, EXTREME_SLOTS)?;
            let (key, next) = (frame.slot(KEY)?, frame.slot(NEXT)?);
            if key.is_null() {
                frame.set_slot(NEXT_KEY, next)?;
                return Ok(Step::More(5));
            }
            frame.set_slot(0, key)?;
            frame.set_slot(1, next)?;
            Step::Call {
                arguments: 1,
                then: 4,
            }
        }
        4 => {
            let key = frame.top()?;
            frame.set_slot(NEXT_KEY, key)?;
            Step::More(5)
        }
        5 => {
            reserve(frame, EXTREME_SLOTS)?;
            let (best, best_key) = (frame.slot(BEST)?, frame.slot(BEST_KEY)?);
            let key = frame.slot(NEXT_KEY)?;
            if best.is_null() {
                keep(frame)?;
                return Ok(Step::More(1));
            }
            match (key.as_int(), best_key.as_int()) {
                (Some(x), Some(y)) => {
                    if if op == BinaryOp::Less { x < y } else { x > y } {
                        keep(frame)?;
                    }
                    Step::More(1)
                }
                _ => Step::Operator {
                    operation: Operation::Binary(op),
                    operands: [key, best_key, Value::NULL],
                    then: 6,
                },
            }
        }
        _ => {
            if frame.top()? == Value::TRUE {
                keep(frame)?;
            }
            Step::More(1)
        }
    })
}

fn keep(frame: &mut Native<'_, '_>) -> Result<(), Fault> {
    let (next, key) = (frame.slot(NEXT)?, frame.slot(NEXT_KEY)?);
    frame.set_slot(BEST, next)?;
    frame.set_slot(BEST_KEY, key)
}
