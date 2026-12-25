//! The built-in operations that run in native frames: what consumes iterators
//! (`py/modbuiltins.c` and `py/objlist.c`, MIT, give the behaviour). RS13
//! adds more.

// What each function does follows `modbuiltins.c`, `list` follows `objlist.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objlist.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::native::{Native, Step};
use crate::object::Stepped;
use crate::ops::{self, BinaryOp};
use crate::{Fault, Value, list, names};

fn zero() -> Result<Value, Fault> {
    Value::int(0).ok_or(Fault::Corrupt)
}

/// `list()` and `list(iterable)`. Slots: the iterable, the position, the list
/// and an item.
pub(crate) static LIST_NEW: Stepped = Stepped {
    name: names::LIST,
    owner: Value::NULL,
    min: 0,
    max: 1,
    slots: 4,
    step: new_list,
    catch: None,
};

fn new_list(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 if frame.len()? == 0 => Step::Done(list::new_list(frame.context().heap, &[])?),
        0 => {
            let iterable = frame.slot(0)?;
            ops::check_iterable(&mut frame.context(), iterable)?;
            let made = list::new_list(frame.context().heap, &[])?;
            frame.push(zero()?)?;
            frame.push(made)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        _ if frame.exhausted()? => Step::Done(frame.slot(2)?),
        _ => {
            let (made, item) = (frame.slot(2)?, frame.top()?);
            let mut context = frame.context();
            let cost = list::growth_cost(context.heap, made)?;
            context.charge(cost);
            list::append(context.heap, made, item)?;
            frame.pop()?;
            Step::More(1)
        }
    })
}

/// `sum(iterable, start)`. Slots: the iterable, the position, the total and an
/// item.
pub(crate) static SUM: Stepped = Stepped {
    name: names::SUM,
    owner: Value::NULL,
    min: 1,
    max: 2,
    slots: 4,
    step: sum,
    catch: None,
};

fn sum(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let iterable = frame.slot(0)?;
            ops::check_iterable(&mut frame.context(), iterable)?;
            if frame.len()? == 2 {
                let start = frame.slot(1)?;
                frame.set_slot(1, zero()?)?;
                frame.push(start)?;
            } else {
                frame.push(zero()?)?;
                frame.push(zero()?)?;
            }
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        _ if frame.exhausted()? => Step::Done(frame.slot(2)?),
        _ => {
            let (total, item) = (frame.slot(2)?, frame.top()?);
            let total = ops::binary(&mut frame.context(), BinaryOp::Add, total, item)?;
            frame.set_slot(2, total)?;
            frame.pop()?;
            Step::More(1)
        }
    })
}

/// `any(iterable)`. Slots: the iterable, the position and an item.
pub(crate) static ANY: Stepped = Stepped {
    name: names::ANY,
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 3,
    step: any,
    catch: None,
};

pub(crate) static ALL: Stepped = Stepped {
    name: names::ALL,
    step: all,
    ..ANY
};

fn any(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    search(frame, true)
}

fn all(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    search(frame, false)
}

/// Ends with `wanted` at the first item of that truth, else with its opposite.
fn search(frame: &mut Native<'_, '_>, wanted: bool) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let iterable = frame.slot(0)?;
            ops::check_iterable(&mut frame.context(), iterable)?;
            frame.push(zero()?)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        _ if frame.exhausted()? => Step::Done(Value::bool(!wanted)),
        _ => {
            let item = frame.top()?;
            if ops::truth(&mut frame.context(), item)? == wanted {
                return Ok(Step::Done(Value::bool(wanted)));
            }
            frame.pop()?;
            Step::More(1)
        }
    })
}
