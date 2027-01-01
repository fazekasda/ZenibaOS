//! The frames of sequences and iterators.
//!
//! An iterator that a built-in makes, such as `map`, has no frame while it
//! waits. To take its next item the VM pushes `ADAPTER_NEXT` with the block of
//! the iterator in the place of the generator of the frame, so that the frame
//! below gets the item as it gets one of a generator.

// The steps of the iterators follow `objenumerate.c`, `objzip.c`, `objmap.c`,
// `objfilter.c` and `objreversed.c`.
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

use super::native::{Native, Step};
use super::special;
use crate::heap::Kind;
use crate::loader::MAX_NAME_LEN;
use crate::object::{Calls, Stepped};
use crate::ops::{self, Access, BinaryOp, Operation};
use crate::seq_builtins::adapter;
use crate::string::{self, Text};
use crate::{
    Class, Error, Fault, Value, attribute, class, dict, exception, int, list, names, object, seq,
};

fn zero() -> Result<Value, Fault> {
    Value::int(0).ok_or(Fault::Corrupt)
}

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

/// Finishes a [`seq::Job`]. The slots are what [`seq::Job::save`] writes. It
/// takes no exception from outside, so no program sees a list half moved.
pub(crate) static SEQ_JOB: Stepped = frame(seq::SLOTS as u16, seq_job);

fn seq_job(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut slots = [Value::NULL; seq::SLOTS];
    for (n, slot) in slots.iter_mut().enumerate() {
        *slot = frame.slot(n)?;
    }
    let mut job = seq::Job::load(&slots)?;
    let done = job.advance(&mut frame.context())?;
    for (n, value) in job.save()?.into_iter().enumerate() {
        frame.set_slot(n, value)?;
    }
    Ok(match done {
        Some(result) => Step::Done(result),
        None => Step::More(0),
    })
}

/// Appends an item and pays for a list that has to move.
fn append(frame: &mut Native<'_, '_>, target: Value, item: Value) -> Result<(), Fault> {
    let mut context = frame.context();
    let cost = list::growth_cost(context.heap, target)?;
    context.charge(cost);
    list::append(context.heap, target, item)
}

/// `item in container` for a container that is walked. Slots: the container,
/// the position, what is looked for, an item and what the operator said. The
/// arguments are the
/// container and what is looked for.
pub(crate) static CONTAINS: Stepped = Stepped {
    calls: Calls::at(&[1]),
    ..frame(6, contains)
};

fn contains(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let wanted = frame.slot(1)?;
            frame.set_slot(1, zero()?)?;
            frame.push(wanted)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        4 => super::compare::truth_of_top(frame, 3)?,
        3 => match frame.top()? == Value::TRUE {
            true => Step::Done(Value::TRUE),
            false => {
                super::compare::reserve(frame, 3)?;
                Step::More(1)
            }
        },
        _ if frame.exhausted()? => Step::Done(Value::FALSE),
        _ => {
            let (item, wanted) = (frame.top()?, frame.slot(2)?);
            match ops::equality(&mut frame.context(), item, wanted)? {
                Some(true) => Step::Done(Value::TRUE),
                Some(false) => {
                    frame.pop()?;
                    Step::More(1)
                }
                None => Step::Operator {
                    operation: Operation::Binary(BinaryOp::Equal),
                    operands: [item, wanted, Value::NULL],
                    then: 4,
                },
            }
        }
    })
}

/// Makes a list of an iterable for an instruction that wants a sequence, and
/// puts it where the iterable was. The arguments are the iterable, a position
/// 0, `NULL`, the slot of the value stack and the most items to take. Slots:
/// those five and an item.
pub(crate) static COLLECT: Stepped = Stepped {
    calls: Calls::at(&[1]),
    ..frame(6, collect)
};

fn collect(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let made = list::new_list(frame.context().heap, &[])?;
            frame.set_slot(2, made)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        2 if frame.exhausted()? => Step::More(3),
        2 => {
            let (made, item) = (frame.slot(2)?, frame.top()?);
            append(frame, made, item)?;
            frame.pop()?;
            let limit = frame.slot(4)?.as_int().ok_or(Fault::Corrupt)?;
            let len = list::len(frame.context().heap, made)?;
            match i32::try_from(len).is_ok_and(|len| len >= limit) {
                true => Step::More(3),
                false => Step::More(1),
            }
        }
        _ => {
            let at = frame
                .slot(3)?
                .as_int()
                .and_then(|at| u32::try_from(at).ok());
            Step::Store {
                at: at.ok_or(Fault::Corrupt)? as usize,
                value: frame.slot(2)?,
            }
        }
    })
}

/// Makes a `dict` of a `**` argument with `keys`, as MicroPython does for one
/// that is no `dict`. The arguments are that method, a position 0, the mapping
/// and the slot of the value stack. Slots: what `keys` gave, the position, the
/// mapping, the slot, the dictionary, a key, its value and what the store
/// gives.
pub(crate) static MAPPING: Stepped = Stepped {
    calls: Calls::at(&[1, 2, 4, 5]),
    ..frame(8, mapping)
};

fn mapping(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::Call {
            arguments: 0,
            then: 1,
        },
        1 => {
            let keys = frame.top()?;
            ops::check_iterable(&mut frame.context(), keys)?;
            let made = dict::new_dict(frame.context().heap)?;
            frame.set_slot(0, keys)?;
            frame.pop()?;
            frame.push(made)?;
            Step::More(2)
        }
        2 => Step::Item { then: 3 },
        3 if frame.exhausted()? => {
            let at = frame
                .slot(3)?
                .as_int()
                .and_then(|at| u32::try_from(at).ok());
            Step::Store {
                at: at.ok_or(Fault::Corrupt)? as usize,
                value: frame.slot(4)?,
            }
        }
        3 => {
            let (made, key) = (frame.slot(4)?, frame.top()?);
            let mut context = frame.context();
            // As MicroPython, which takes no subclass of `str`.
            let len = match string::text(context.heap, key)? {
                Some(Text::Str(text)) => text.len(),
                _ => {
                    let name = ops::type_name(&context, key)?;
                    return Err(context.raise(Error::NotStr(name)));
                }
            };
            if len > MAX_NAME_LEN {
                return Err(context.raise(Error::NameTooLong));
            }
            // One key in a step: looking its name up hashes all of it.
            context.charge(1 + len / 4);
            let name = match key.class() {
                Class::Name(_) => key,
                _ => context
                    .names
                    .intern_value(context.heap, key)?
                    .map_err(|_| Fault::Corrupt)?,
            };
            if dict::get(context.heap, made, name)?.is_some() {
                return Err(context.raise(Error::MultipleValues(name)));
            }
            let source = frame.slot(2)?;
            let mut context = frame.context();
            if source.is_reference() && context.heap.kind(source)? == Kind::Dict {
                frame.set_slot(5, name)?;
                Step::Operator {
                    operation: Operation::Item,
                    operands: [source, name, Value::NULL],
                    then: 4,
                }
            } else {
                // As MicroPython, which looks the method up on the mapping.
                let (method, receiver) =
                    ops::attribute(&mut context, source, names::__GETITEM__)?;
                let method = match receiver.is_null() {
                    true => method,
                    false => ops::bind(context.heap, method, receiver)?,
                };
                frame.set_slot(5, name)?;
                Step::Operator {
                    operation: Operation::Invoke,
                    operands: [method, name, Value::NULL],
                    then: 4,
                }
            }
        }
        4 => Step::Operator {
            operation: Operation::Table(Access::Store),
            operands: [frame.slot(4)?, frame.slot(5)?, frame.slot(6)?],
            then: 5,
        },
        _ => {
            // The answer of the store, the value and the key.
            frame.pop()?;
            frame.pop()?;
            frame.pop()?;
            Step::More(2)
        }
    })
}

/// `list.extend(iterable)` and `list += iterable` for an iterable that is no
/// tuple or list. The arguments are the list and the iterable. Slots: the
/// iterable, the position, the list and an item.
pub(crate) static EXTEND: Stepped = Stepped {
    calls: Calls::at(&[1, 2]),
    ..frame(4, extend)
};

/// As [`EXTEND`], which gives the list.
pub(crate) static IADD: Stepped = Stepped {
    step: add_in_place,
    ..EXTEND
};

fn extend(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extending(frame, false)
}

fn add_in_place(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extending(frame, true)
}

fn extending(frame: &mut Native<'_, '_>, gives_list: bool) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let (target, source) = (frame.slot(0)?, frame.slot(1)?);
            ops::check_iterable(&mut frame.context(), source)?;
            frame.set_slot(0, source)?;
            frame.set_slot(1, zero()?)?;
            frame.push(target)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        _ if frame.exhausted()? => Step::Done(match gives_list {
            true => frame.slot(2)?,
            false => Value::NONE,
        }),
        _ => {
            let (target, item) = (frame.slot(2)?, frame.top()?);
            append(frame, target, item)?;
            frame.pop()?;
            Step::More(1)
        }
    })
}

/// `tuple(iterable)`: a list of the items first. Slots: the iterable, the
/// position, the list and an item or the tuple.
pub(crate) static TUPLE_FROM: Stepped = Stepped {
    name: names::TUPLE,
    calls: Calls::at(&[1, 2]),
    ..frame(4, tuple_from)
};

fn tuple_from(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let iterable = frame.slot(0)?;
            ops::check_iterable(&mut frame.context(), iterable)?;
            let made = list::new_list(frame.context().heap, &[])?;
            frame.set_slot(1, zero()?)?;
            frame.push(made)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        2 if frame.exhausted()? => {
            frame.pop()?;
            Step::More(3)
        }
        2 => {
            let (made, item) = (frame.slot(2)?, frame.top()?);
            append(frame, made, item)?;
            frame.pop()?;
            Step::More(1)
        }
        3 => Step::Operator {
            operation: Operation::Tuple,
            operands: [frame.slot(2)?, Value::NULL, Value::NULL],
            then: 4,
        },
        _ => Step::Done(frame.top()?),
    })
}

// The slots of `ADAPTER_NEXT`.
/// What is called or asked for an item.
const CURRENT: usize = 0;
/// The position there, or the arguments of a call.
const SECOND: usize = 1;
const ADAPTER: usize = 2;
/// Which iterator of `zip` and `map` is next.
const WHICH: usize = 3;
/// The items so far, or the item that `filter` judges.
const HELD: usize = 4;

/// The next item of an iterator that a built-in makes. It ends with the item,
/// or says that the iterator is exhausted.
pub(crate) static ADAPTER_NEXT: Stepped = Stepped {
    calls: Calls::at(&[0]),
    // The five above, what a call copies on top and its result.
    ..frame(10, adapter_next)
};

fn adapter_next(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let this = frame.slot(ADAPTER)?;
    let which = adapter::which(frame.context().heap, this)?;
    let [first, second] = adapter::values(frame.context().heap, this)?;
    Ok(match (frame.step()?, which) {
        (0, adapter::NEXT) => match frame.slot(WHICH)?.as_int() {
            Some(0) => ask_next(frame, first)?,
            _ => pass_on(frame, first)?,
        },
        (6, adapter::NEXT) => {
            let second = frame.slot(SECOND)?;
            let then = match frame.slot(WHICH)?.as_int() {
                // What `__getattr__` gives is called in turn.
                Some(0) if second == names::__NEXT__ => 9,
                // What follows `close` is not yielded.
                Some(2) if second.is_null() => 8,
                _ => 7,
            };
            Step::Call {
                arguments: usize::from(!second.is_null()),
                then,
            }
        }
        (7, adapter::NEXT) => Step::Done(frame.top()?),
        (8, adapter::NEXT) => Step::Exhausted(frame.top()?),
        (9, adapter::NEXT) => {
            let function = frame.top()?;
            frame.set_slot(CURRENT, function)?;
            frame.set_slot(SECOND, Value::NULL)?;
            frame.pop()?;
            Step::More(6)
        }
        (0, adapter::ITER) if second == Value::NONE => {
            let found = class::special(&mut frame.context(), first, names::__ITER__)?;
            let Some((function, receiver)) = found else {
                let mut cx = frame.context();
                let name = ops::type_name(&cx, first)?;
                return Err(cx.raise(Error::NotIterable(name)));
            };
            frame.set_slot(CURRENT, function)?;
            frame.set_slot(SECOND, receiver)?;
            Step::More(8)
        }
        (8, adapter::ITER) => Step::Call {
            arguments: usize::from(!frame.slot(SECOND)?.is_null()),
            then: 9,
        },
        (9, adapter::ITER) => {
            let given = frame.top()?;
            let iterator = special::iterator(&mut frame.context(), given)?;
            adapter::set(frame.context().heap, this, 1, iterator)?;
            frame.pop()?;
            Step::More(0)
        }
        (0, adapter::ITER) => ask(frame, second)?,
        (0, adapter::GETATTR_ITEM) => {
            frame.set_slot(CURRENT, first)?;
            frame.set_slot(SECOND, names::__GETITEM__)?;
            Step::More(12)
        }
        // The steps after that take any kind: the call may have walked this
        // very iterator, which makes it one of `GETITEM`.
        (12, _) => Step::Call {
            arguments: 1,
            then: 13,
        },
        (13, _) => {
            // What it gave is the `__getitem__` of the walk from here on.
            if which == adapter::GETATTR_ITEM {
                let function = frame.top()?;
                let heap = frame.context().heap;
                adapter::become_getitem(heap, this, function)?;
            }
            frame.pop()?;
            Step::More(0)
        }
        (0, adapter::GETITEM) => {
            let arguments = frame.context().heap.alloc_filling(Kind::Tuple, 1)?;
            frame.context().heap.fill(arguments, &[second])?;
            frame.set_slot(CURRENT, first)?;
            frame.set_slot(SECOND, arguments)?;
            Step::More(10)
        }
        (10, adapter::GETITEM) => Step::CallStar { then: 11 },
        (11, adapter::GETITEM) => {
            let item = frame.top()?;
            let index = int::to_i64(frame.context().heap, second)?.ok_or(Fault::Corrupt)?;
            let next = index.checked_add(1).ok_or(Fault::Corrupt)?;
            let next = int::from_i64(frame.context().heap, next)?;
            adapter::set(frame.context().heap, this, 1, next)?;
            Step::Done(item)
        }
        (0, adapter::ENUMERATE) => ask(frame, first)?,
        (0, adapter::FILTER) => ask(frame, second)?,
        (0, adapter::REVERSED) => {
            let left = int::to_i64(frame.context().heap, second)?.ok_or(Fault::Corrupt)?;
            if left <= 0 {
                return Ok(Step::Exhausted(Value::NONE));
            }
            // The index moves before the item is asked for, as in
            // MicroPython: a walk inside that call, or the walk after its
            // exception, goes on behind it. A step that runs again finds
            // nothing changed, as nothing is allocated after the move.
            let index = int::from_i64(frame.context().heap, left - 1)?;
            frame.set_slot(SECOND, index)?;
            adapter::set(frame.context().heap, this, 1, index)?;
            Step::More(14)
        }
        (14, adapter::REVERSED) => Step::Operator {
            operation: Operation::Item,
            operands: [first, frame.slot(SECOND)?, Value::NULL],
            then: 2,
        },
        (0, adapter::ZIP | adapter::MAP) => {
            let iterators = match which {
                adapter::ZIP => first,
                _ => second,
            };
            let count = seq::items(frame.context().heap, iterators)?
                .ok_or(Fault::Corrupt)?
                .1;
            if count == 0 {
                return Ok(Step::Exhausted(Value::NONE));
            }
            if frame.slot(HELD)?.is_null() {
                let made = list::new_list(frame.context().heap, &[])?;
                frame.set_slot(HELD, made)?;
                frame.set_slot(WHICH, zero()?)?;
            }
            let at = number(frame.slot(WHICH)?)?;
            let iterator = frame.context().heap.values(iterators)?.get(at);
            ask(frame, iterator.ok_or(Fault::Corrupt)?)?
        }
        // With what the iterator returned.
        (1, _) if frame.exhausted()? => Step::Exhausted(frame.top()?),
        (1, adapter::ITER) => Step::Done(frame.top()?),
        (1, adapter::ENUMERATE) => {
            let item = frame.top()?;
            let count = int::to_i64(frame.context().heap, second)?.ok_or(Fault::Corrupt)?;
            let count = count.checked_add(1).ok_or(Fault::Corrupt)?;
            let context = frame.context();
            let next = int::from_i64(context.heap, count)?;
            let pair = context.heap.alloc_filling(Kind::Tuple, 2)?;
            context.heap.fill(pair, &[second, item])?;
            adapter::set(context.heap, this, 1, next)?;
            Step::Done(pair)
        }
        (1, adapter::FILTER) => {
            let item = frame.top()?;
            if first == Value::NONE {
                if class::is_instance(frame.context().heap, item)? {
                    return Ok(truth_of(item, 6));
                }
                if ops::truth(&mut frame.context(), item)? {
                    return Ok(Step::Done(item));
                }
                frame.pop()?;
                return Ok(Step::More(0));
            }
            frame.set_slot(HELD, item)?;
            frame.set_slot(CURRENT, first)?;
            frame.set_slot(SECOND, item)?;
            frame.pop()?;
            Step::More(3)
        }
        (1, adapter::ZIP | adapter::MAP) => {
            let (held, item) = (frame.slot(HELD)?, frame.top()?);
            append(frame, held, item)?;
            frame.pop()?;
            let iterators = match which {
                adapter::ZIP => first,
                _ => second,
            };
            let count = seq::items(frame.context().heap, iterators)?
                .ok_or(Fault::Corrupt)?
                .1;
            let at = number(frame.slot(WHICH)?)? + 1;
            let slot = i32::try_from(at).ok().and_then(Value::int);
            frame.set_slot(WHICH, slot.ok_or(Fault::Corrupt)?)?;
            Step::More(if at < count { 0 } else { 3 })
        }
        (2, adapter::REVERSED) => Step::Done(frame.top()?),
        (3, adapter::FILTER) => Step::Call {
            arguments: 1,
            then: 4,
        },
        (3, adapter::ZIP) => Step::Done(tuple_of_held(frame)?),
        (3, adapter::MAP) => {
            let arguments = tuple_of_held(frame)?;
            frame.set_slot(CURRENT, first)?;
            frame.set_slot(SECOND, arguments)?;
            Step::More(5)
        }
        // What a method said about the item, which stands below.
        (6, adapter::FILTER) => {
            let verdict = frame.top()?;
            frame.pop()?;
            if ops::truth(&mut frame.context(), verdict)? {
                return Ok(Step::Done(frame.top()?));
            }
            frame.pop()?;
            Step::More(0)
        }
        // What a method said about what the function gave, which stands below.
        (7, adapter::FILTER) => {
            let verdict = frame.top()?;
            frame.pop()?;
            if ops::truth(&mut frame.context(), verdict)? {
                return Ok(Step::Done(frame.slot(HELD)?));
            }
            frame.set_slot(HELD, Value::NULL)?;
            frame.pop()?;
            Step::More(0)
        }
        (4, adapter::FILTER) => {
            let verdict = frame.top()?;
            if class::is_instance(frame.context().heap, verdict)? {
                return Ok(truth_of(verdict, 7));
            }
            if ops::truth(&mut frame.context(), verdict)? {
                return Ok(Step::Done(frame.slot(HELD)?));
            }
            frame.set_slot(HELD, Value::NULL)?;
            frame.pop()?;
            Step::More(0)
        }
        (4, adapter::MAP) => Step::Done(frame.top()?),
        (5, adapter::MAP) => Step::CallStar { then: 4 },
        _ => return Err(Fault::Corrupt),
    })
}

/// Takes `__next__` of an instance into the slots for the call, as
/// `mp_load_method_maybe` finds it: on the instance, on its class, or from
/// `__getattr__`.
fn ask_next(frame: &mut Native<'_, '_>, instance: Value) -> Result<Step, Fault> {
    let mut cx = frame.context();
    let (function, second) = match attribute::method(&mut cx, instance, names::__NEXT__)? {
        Some(found) => found,
        None => match ops::getattr_of(&mut cx, instance)? {
            Some((getattr, receiver)) => {
                // One of the instance itself is called as it is.
                let getattr = match receiver.is_null() {
                    true => getattr,
                    false => ops::bind(cx.heap, getattr, receiver)?,
                };
                (getattr, names::__NEXT__)
            }
            // The program may have taken the method away.
            None => {
                let name = ops::type_name(&cx, instance)?;
                return Err(cx.raise(Error::NotIterator(name)));
            }
        },
    };
    frame.set_slot(CURRENT, function)?;
    frame.set_slot(SECOND, second)?;
    Ok(Step::More(6))
}

/// What `yield from` passes to an iterator of a class, as `mp_resume` does: a
/// value to its `send`, an exception to its `throw`, and `GeneratorExit` to
/// its `close`. Without the last two the exception is raised here.
fn pass_on(frame: &mut Native<'_, '_>, instance: Value) -> Result<Step, Fault> {
    let thrown = frame.slot(WHICH)?.as_int() == Some(2);
    let what = frame.slot(HELD)?;
    let mut cx = frame.context();
    let (name, argument) = match thrown {
        false => (names::SEND, what),
        true => {
            let class = exception::base_class_of(cx.heap, what)?;
            match exception::is_subclass(class, object::GENERATOR_EXIT) {
                true => (names::CLOSE, Value::NULL),
                false => (names::THROW, what),
            }
        }
    };
    let Some((mut function, receiver)) = attribute::method(&mut cx, instance, name)? else {
        if !thrown {
            let class = ops::type_name(&cx, instance)?;
            return Err(cx.raise(Error::NoAttribute { class, name }));
        }
        let class = exception::base_class_of(cx.heap, what)?;
        if exception::is_subclass(class, object::STOP_ITERATION) {
            return Err(cx.raise(Error::GeneratorStopIteration));
        }
        return Err(frame.throw(what));
    };
    if !receiver.is_null() {
        function = ops::bind(cx.heap, function, receiver)?;
    }
    frame.set_slot(CURRENT, function)?;
    frame.set_slot(SECOND, argument)?;
    Ok(Step::More(6))
}

/// Asks a method for the truth of `value`, which the step `then` finds on top.
fn truth_of(value: Value, then: u8) -> Step {
    Step::Operator {
        operation: Operation::Truth,
        operands: [value, Value::NULL, Value::NULL],
        then,
    }
}

fn number(value: Value) -> Result<usize, Fault> {
    let n = value.as_int().and_then(|n| usize::try_from(n).ok());
    n.ok_or(Fault::Corrupt)
}

/// Asks an iterator for its next item, which step 1 takes.
fn ask(frame: &mut Native<'_, '_>, iterator: Value) -> Result<Step, Fault> {
    frame.set_slot(CURRENT, iterator)?;
    frame.set_slot(SECOND, zero()?)?;
    Ok(Step::Item { then: 1 })
}

/// The items that `zip` and `map` have collected, as a tuple.
fn tuple_of_held(frame: &mut Native<'_, '_>) -> Result<Value, Fault> {
    let held = frame.slot(HELD)?;
    let mut context = frame.context();
    let count = list::len(context.heap, held)?;
    context.charge(count);
    let tuple = context.heap.alloc_filling(Kind::Tuple, count)?;
    for n in 0..count {
        let item = list::get(context.heap, held, n)?.ok_or(Fault::Corrupt)?;
        context.heap.fill(tuple, &[item])?;
    }
    Ok(tuple)
}
