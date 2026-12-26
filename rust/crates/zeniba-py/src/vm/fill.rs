//! The frame that goes through iterables and puts each item into a table, or
//! looks each one up there: `dict` and `set` from iterables, `update`,
//! `fromkeys`, and the methods and operators of sets.
//!
//! Every access goes through `ops::table`, the one door to a table, so a key
//! that only a frame can hash or compare gets its frame. The frame keeps a
//! position, never a block of a source.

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
}

impl Filling {
    const ALL: [Self; 2] = [Self::Pairs, Self::Keys];
}

/// A call of the frame.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Fill {
    pub filling: Filling,
    /// The first source, `NULL` without one.
    pub source: Value,
    /// A tuple of the sources after it, or `NULL`.
    pub rest: Value,
    /// The dictionary that is filled.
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
        3 => {
            reserve(frame, SLOTS)?;
            Step::Operator {
                operation: Operation::Table(Access::Store),
                operands: [frame.slot(TABLE)?, frame.slot(KEY)?, frame.slot(VALUE)?],
                then: 4,
            }
        }
        _ => Step::More(0),
    })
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
        let (rest, at) = (frame.slot(REST)?, read(frame.slot(INDEX)?)?);
        let after = match rest.is_null() {
            true => None,
            false => item(frame, rest, at)?,
        };
        let Some(after) = after else {
            return Ok(Step::Done(frame.slot(RESULT)?));
        };
        frame.set_slot(SOURCE, after)?;
        frame.set_slot(POSITION, small(0)?)?;
        frame.set_slot(INDEX, small(at + 1)?)?;
        return Ok(Step::More(0));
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

/// The source in hand has ended.
fn further(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let what = filling(frame)?;
    let result = frame.slot(RESULT)?;
    if what == Filling::Gather {
        // What has been gathered is what the set is checked against.
        let set = frame.slot(EXTRA)?;
        frame.set_slot(SOURCE, set)?;
        frame.set_slot(POSITION, small(0)?)?;
        frame.set_slot(WHAT, small(Filling::Subset as usize)?)?;
        return Ok(Step::More(0));
    }
    let intersects = matches!(what, Filling::Intersect | Filling::IntersectUpdate);
    if intersects {
        let table = frame.slot(TABLE)?;
        let cx = &mut frame.context();
        set_methods::set_keys_to(cx.heap, result, table)?;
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
    if intersects {
        // Made first, so that a step that finds no room has changed nothing.
        let empty = dict::new_dict(frame.context().heap)?;
        let found = frame.slot(TABLE)?;
        frame.set_slot(EXTRA, found)?;
        frame.set_slot(TABLE, empty)?;
    }
    frame.set_slot(SOURCE, after)?;
    frame.set_slot(POSITION, small(0)?)?;
    frame.set_slot(INDEX, small(at + 1)?)?;
    Ok(Step::More(0))
}
