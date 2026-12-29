//! The frame that goes through iterables and puts each item into a table, or
//! looks each one up there: `dict` and `set` from iterables, `update`,
//! `fromkeys`, and the methods and operators of sets.
//!
//! Every access goes through `ops::table`, the one door to a table, so a key
//! that only a frame can hash or compare gets its frame. The frame keeps a
//! position, never a block of a source, and the dictionary of a set is looked
//! up again at each access.

// What the set operations walk and look up follows `objset.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objset.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
//
// What `dict` takes and refuses follows `dict_update`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objdict.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

use super::compare::{item, read, reserve, small};
use super::native::{Native, Step};
use crate::heap::Kind;
use crate::object::{Calls, Stepped};
use crate::ops::{self, Access, Operation};
use crate::{Error, Fault, Value, dict, seq, set_methods};

/// What is done with the items of the sources.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Filling {
    /// A source is a dictionary, or its items are pairs of a key and a value.
    Pairs,
    /// The items are keys, which all get the value of `extra`.
    Keys,
    /// The items are added to a set.
    Add,
    /// The items are added to a set if they are not there, else removed.
    Toggle,
    /// The items are removed from a set.
    Discard,
    /// The items that are in the set `extra` are gathered, and then become the
    /// keys of the set `result`, which the operation gives.
    Intersect,
    /// As [`Self::Intersect`] for `intersection_update`, which gives `None`.
    IntersectUpdate,
    /// Gives whether every item is in `table`.
    Subset,
    /// Gives whether no item is in `table`.
    Disjoint,
    /// Gathers the items, then asks whether the set `extra` is a subset of them.
    GatherSmall,
    /// Gathers the items, then asks whether they are a subset of the set
    /// `extra`.
    GatherLarge,
}

impl Filling {
    const ALL: [Self; 11] = [
        Self::Pairs,
        Self::Keys,
        Self::Add,
        Self::Toggle,
        Self::Discard,
        Self::Intersect,
        Self::IntersectUpdate,
        Self::Subset,
        Self::Disjoint,
        Self::GatherSmall,
        Self::GatherLarge,
    ];
}

/// A call of the frame.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Fill {
    pub filling: Filling,
    /// The first source, `NULL` without one.
    pub source: Value,
    /// A tuple of the sources after it, or `NULL`.
    pub rest: Value,
    /// The dictionary or set that is filled or looked in.
    pub table: Value,
    /// What the operation gives.
    pub result: Value,
    pub extra: Value,
}

const SOURCE: usize = 0;
const POSITION: usize = 1;
const REST: usize = 2;
/// The number of sources of `REST` that have been taken.
const INDEX: usize = 3;
const TABLE: usize = 4;
const WHAT: usize = 5;
const RESULT: usize = 6;
const KEY: usize = 7;
const VALUE: usize = 8;
const EXTRA: usize = 9;
const SLOTS: usize = 10;

impl Fill {
    pub(crate) fn pairs(source: Value, table: Value, result: Value) -> Self {
        Self {
            filling: Filling::Pairs,
            source,
            rest: Value::NULL,
            table,
            result,
            extra: Value::NULL,
        }
    }

    /// The first slots of the frame.
    pub(crate) fn slots(self) -> Result<[Value; SLOTS], Fault> {
        let what = small(self.filling as usize)?;
        let zero = small(0)?;
        Ok([
            self.source,
            zero,
            self.rest,
            zero,
            self.table,
            what,
            self.result,
            Value::NULL,
            Value::NULL,
            self.extra,
        ])
    }
}

pub(crate) static FILL: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16 + 2,
    step: fill,
    catch: None,
    calls: Calls::ALWAYS,
};

fn filling(frame: &mut Native<'_, '_>) -> Result<Filling, Fault> {
    let n = read(frame.slot(WHAT)?)?;
    Filling::ALL.get(n).copied().ok_or(Fault::Corrupt)
}

fn fill(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            reserve(frame, SLOTS)?;
            next(frame)?
        }
        // An item of the source.
        1 if frame.exhausted()? => {
            frame.set_slot(SOURCE, Value::NULL)?;
            Step::More(0)
        }
        1 => {
            let next = frame.top()?;
            match filling(frame)? {
                Filling::Intersect | Filling::IntersectUpdate => {
                    frame.set_slot(KEY, next)?;
                    Step::More(5)
                }
                Filling::Add
                | Filling::Toggle
                | Filling::Discard
                | Filling::Subset
                | Filling::Disjoint
                | Filling::GatherSmall
                | Filling::GatherLarge => {
                    frame.set_slot(KEY, next)?;
                    Step::More(3)
                }
                Filling::Keys => {
                    frame.set_slot(KEY, next)?;
                    let value = frame.slot(EXTRA)?;
                    frame.set_slot(VALUE, value)?;
                    Step::More(3)
                }
                Filling::Pairs => {
                    let cx = &mut frame.context();
                    if seq::items(cx.heap, next)?.is_some() {
                        pair(frame, next)?
                    } else {
                        // Any other iterable is made a tuple first.
                        ops::check_iterable(cx, next)?;
                        Step::Operator {
                            operation: Operation::Collect,
                            operands: [next, Value::NULL, Value::NULL],
                            then: 2,
                        }
                    }
                }
            }
        }
        2 => {
            let made = frame.top()?;
            pair(frame, made)?
        }
        // The access for a key that the items give.
        3 => {
            reserve(frame, SLOTS)?;
            let (what, value, then) = match filling(frame)? {
                Filling::Pairs | Filling::Keys => (Access::Store, frame.slot(VALUE)?, 4),
                Filling::Toggle => (Access::Toggle, Value::NONE, 4),
                // With a value to give, a key that is not there is no error.
                Filling::Discard => (Access::Pop, Value::NONE, 4),
                Filling::Subset | Filling::Disjoint => (Access::Contains, Value::NULL, 6),
                _ => (Access::Store, Value::NONE, 4),
            };
            let table = frame.slot(TABLE)?;
            access(frame, what, table, value, then)?
        }
        // Whether the item is in the set of `extra`.
        5 => {
            reserve(frame, SLOTS)?;
            let set = frame.slot(EXTRA)?;
            access(frame, Access::Contains, set, Value::NULL, 7)?
        }
        6 => {
            let found = frame.top()? == Value::TRUE;
            match filling(frame)? {
                Filling::Subset if !found => Step::Done(Value::FALSE),
                Filling::Disjoint if found => Step::Done(Value::FALSE),
                _ => Step::More(0),
            }
        }
        // What is in both is gathered.
        7 => match frame.top()? == Value::TRUE {
            true => Step::More(3),
            false => Step::More(0),
        },
        _ => Step::More(0),
    })
}

/// Asks for an access to `target`, a dictionary or a set, with the key in hand.
fn access(
    frame: &mut Native<'_, '_>,
    what: Access,
    target: Value,
    value: Value,
    then: u8,
) -> Result<Step, Fault> {
    let key = frame.slot(KEY)?;
    let keys = keys(frame, target)?;
    Ok(Step::Operator {
        operation: Operation::Table(what),
        operands: [keys, key, value],
        then,
    })
}

/// The dictionary that a set keeps its keys in now, or the dictionary itself.
fn keys(frame: &mut Native<'_, '_>, target: Value) -> Result<Value, Fault> {
    let cx = &mut frame.context();
    match set_methods::is_set(cx.heap, target)? {
        true => ops::types::set_keys(cx, target),
        false => Ok(target),
    }
}

/// Takes the key and the value out of a tuple or list of two.
fn pair(frame: &mut Native<'_, '_>, sequence: Value) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    let (_, len) = seq::items(cx.heap, sequence)?.ok_or(Fault::Corrupt)?;
    if len != 2 {
        return Err(cx.raise(Error::PairLength));
    }
    let key = item(frame, sequence, 0)?.ok_or(Fault::Corrupt)?;
    let value = item(frame, sequence, 1)?.ok_or(Fault::Corrupt)?;
    frame.set_slot(KEY, key)?;
    frame.set_slot(VALUE, value)?;
    Ok(Step::More(3))
}

/// Goes on to the next item of the source in hand, or to the next source.
fn next(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    if source.is_null() {
        return further(frame);
    }
    let what = filling(frame)?;
    let table = frame.slot(TABLE)?;
    let cx = &mut frame.context();
    let is_dict = source.is_reference() && cx.heap.kind(source)? == Kind::Dict;
    if what == Filling::Pairs && is_dict {
        let position = read(frame.slot(POSITION)?)?;
        let cx = &mut frame.context();
        cx.charge(4);
        // A dictionary that updates itself changes nothing.
        let entry = match source == table {
            true => None,
            false => dict::next_entry(cx.heap, source, position)?,
        };
        let Some((after, key, value)) = entry else {
            frame.set_slot(SOURCE, Value::NULL)?;
            return Ok(Step::More(0));
        };
        frame.set_slot(KEY, key)?;
        frame.set_slot(VALUE, value)?;
        frame.set_slot(POSITION, small(after)?)?;
        return Ok(Step::More(3));
    }
    ops::check_iterable(cx, source)?;
    Ok(Step::Item { then: 1 })
}

/// The source in hand has ended. Nothing here allocates, so it does not run a
/// second time.
fn further(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let what = filling(frame)?;
    let result = frame.slot(RESULT)?;
    if matches!(what, Filling::GatherSmall | Filling::GatherLarge) {
        // What has been gathered is one side, the set the other.
        let (set, gathered) = (frame.slot(EXTRA)?, frame.slot(TABLE)?);
        let (source, table) = match what {
            Filling::GatherSmall => (set, gathered),
            _ => (gathered, set),
        };
        frame.set_slot(SOURCE, source)?;
        frame.set_slot(TABLE, table)?;
        frame.set_slot(POSITION, small(0)?)?;
        frame.set_slot(WHAT, small(Filling::Subset as usize)?)?;
        return Ok(Step::More(0));
    }
    if matches!(what, Filling::Intersect | Filling::IntersectUpdate) {
        // The set keeps its dictionary, and the one that gathered is empty for
        // the next source.
        let (into, gathered) = (keys(frame, result)?, frame.slot(TABLE)?);
        dict::take(frame.context().heap, into, gathered)?;
        frame.set_slot(EXTRA, result)?;
    }
    let (rest, at) = (frame.slot(REST)?, read(frame.slot(INDEX)?)?);
    let after = match rest.is_null() {
        true => None,
        false => item(frame, rest, at)?,
    };
    let Some(after) = after else {
        return Ok(Step::Done(match what {
            Filling::IntersectUpdate => Value::NONE,
            _ => result,
        }));
    };
    frame.set_slot(SOURCE, after)?;
    frame.set_slot(POSITION, small(0)?)?;
    frame.set_slot(INDEX, small(at + 1)?)?;
    Ok(Step::More(0))
}
