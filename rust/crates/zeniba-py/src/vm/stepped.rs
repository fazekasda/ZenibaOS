//! The built-in operations that run in native frames: what consumes iterators,
//! and the methods of generators (`py/modbuiltins.c`, `py/objlist.c` and
//! `py/objgenerator.c`, MIT, give the behaviour). RS13 adds more.

// What each function does follows `modbuiltins.c`, `list` follows `objlist.c`,
// and `send`, `throw` and `close` follow `objgenerator.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objlist.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objgenerator.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2017 Paul Sokolovsky

use super::native::{Native, Sent, Step};
use crate::int::{Budget, Job, SLOTS};
use crate::object::{self, Calls, Stepped};
use crate::ops::number::{self, JOB_BUDGET};
use crate::ops::{self, BinaryOp, Operation};
use crate::seq_builtins::adapter;
use crate::{Error, Fault, Value, class, exception, list, names};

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
    calls: Calls::at(&[1, 2]),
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

/// `sum(iterable, start)`. Slots: the iterable, the position, the total, an
/// item and what its addition gives.
pub(crate) static SUM: Stepped = Stepped {
    name: names::SUM,
    owner: Value::NULL,
    min: 1,
    max: 2,
    slots: 5,
    step: sum,
    catch: None,
    calls: Calls::at(&[1, 2, 3]),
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
        2 if frame.exhausted()? => Step::Done(frame.slot(2)?),
        // The addition of large numbers takes steps of its own.
        2 => Step::Operator {
            operation: Operation::Binary(BinaryOp::Add),
            operands: [frame.slot(2)?, frame.top()?, Value::NULL],
            then: 3,
        },
        _ => {
            let total = frame.top()?;
            frame.set_slot(2, total)?;
            frame.pop()?;
            frame.pop()?;
            Step::More(1)
        }
    })
}

/// Finishes a [`Job`]: an operator on large integers that its instruction, or a
/// native frame, has started. The slots are what [`Job::save`] writes.
pub(crate) static LONG_JOB: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    // As `int::SLOTS`, which `Vm::start_long` uses.
    slots: SLOTS as u16,
    step: long_job,
    catch: None,
    calls: Calls::ALWAYS,
};

fn long_job(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut slots = [Value::NULL; SLOTS];
    for (n, slot) in slots.iter_mut().enumerate() {
        *slot = frame.slot(n)?;
    }
    let mut job = Job::load(&slots)?;
    let mut budget = Budget::new(JOB_BUDGET);
    let done = job.step(frame.context().heap, &mut budget)?;
    frame.context().charge(budget.used());
    // Saved at once: what follows may end in `NoSpace`, and then the finished
    // job gives the same result again.
    for (n, value) in job.save()?.into_iter().enumerate() {
        frame.set_slot(n, value)?;
    }
    Ok(match done {
        Some(output) => Step::Done(number::job_value(&mut frame.context(), output)?),
        None => Step::More(0),
    })
}

/// `any(iterable)`. Slots: the iterable, the position and an item.
pub(crate) static ANY: Stepped = Stepped {
    name: names::ANY,
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 4,
    step: any,
    catch: None,
    calls: Calls::at(&[1, 2]),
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
        then => {
            let top = frame.top()?;
            // A method of its class says whether an instance is true.
            if then == 2 && class::is_instance(frame.context().heap, top)? {
                return Ok(Step::Operator {
                    operation: Operation::Truth,
                    operands: [top, Value::NULL, Value::NULL],
                    then: 3,
                });
            }
            if ops::truth(&mut frame.context(), top)? == wanted {
                return Ok(Step::Done(Value::bool(wanted)));
            }
            // What it said stands above the item.
            if then == 3 {
                frame.pop()?;
            }
            frame.pop()?;
            Step::More(1)
        }
    })
}

/// `next(iterator, default)`. Slots: the iterator, the position, the default,
/// which is `NULL` without one, and an item.
pub(crate) static NEXT: Stepped = Stepped {
    name: names::NEXT,
    owner: Value::NULL,
    min: 1,
    max: 2,
    slots: 4,
    step: next,
    catch: None,
    calls: Calls::NEVER,
};

fn next(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let mut iterator = frame.slot(0)?;
            if ops::has_next(&mut frame.context(), iterator)? {
                let heap = frame.context().heap;
                iterator = adapter::new(heap, adapter::NEXT, iterator, Value::NONE)?;
                frame.set_slot(0, iterator)?;
            }
            if !frame.is_iterator(iterator)? {
                let mut context = frame.context();
                let class = ops::type_name(&context, iterator)?;
                return Err(context.raise(Error::NotIterator(class)));
            }
            if frame.len()? == 2 {
                let default = frame.slot(1)?;
                frame.set_slot(1, zero()?)?;
                frame.push(default)?;
            } else {
                frame.push(zero()?)?;
                frame.push(Value::NULL)?;
            }
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        _ if frame.exhausted()? => match frame.slot(2)? {
            Value::NULL => Step::Exhausted(frame.top()?),
            default => Step::Done(default),
        },
        _ => Step::Done(frame.top()?),
    })
}

/// What `send` and `throw` do with the outcome of the generator.
fn outcome(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.top()?;
    Ok(match frame.exhausted()? {
        true => Step::Exhausted(value),
        false => Step::Done(value),
    })
}

/// `generator.send(value)`. Slots: the generator, the value and the outcome.
pub(crate) static SEND: Stepped = Stepped {
    name: names::SEND,
    owner: object::GENERATOR_TYPE,
    min: 2,
    max: 2,
    slots: 3,
    step: send,
    catch: None,
    calls: Calls::NEVER,
};

fn send(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        0 => Ok(Step::Resume {
            sent: Sent::Value(frame.slot(1)?),
            then: 1,
        }),
        _ => outcome(frame),
    }
}

/// `generator.throw(type, value, traceback)`. Slots: the generator, up to three
/// arguments, of which the first becomes the exception, and the outcome.
pub(crate) static THROW: Stepped = Stepped {
    name: names::THROW,
    owner: object::GENERATOR_TYPE,
    min: 2,
    max: 4,
    slots: 5,
    step: throw,
    catch: None,
    calls: Calls::NEVER,
};

fn throw(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        0 => {
            // As MicroPython: the second argument, if it is given and not
            // `None`, else the first.
            let mut object = frame.slot(1)?;
            if frame.len()? > 2 && frame.slot(2)? != Value::NONE {
                object = frame.slot(2)?;
            }
            let ended = frame.ended(frame.slot(0)?)?;
            let context = frame.context();
            let raised = if exception::is_instance(context.heap, object)? {
                object
            } else if exception::is_exception_type(object) {
                exception::new(context.heap, object, Value::EMPTY_TUPLE)?
            } else if exception::is_raisable_class(context.heap, object)? {
                let mut context = frame.context();
                let new = class::lookup(&mut context, object, names::__NEW__)?;
                let init = class::lookup(&mut context, object, names::__INIT__)?;
                // A class that runs Python to make its instance is called
                // first, and the generator waits in the slot of the argument.
                // One that has ended makes nothing, as in MicroPython.
                if (new.is_some() || init.is_some()) && !ended {
                    let generator = frame.slot(0)?;
                    frame.set_slot(1, generator)?;
                    frame.set_slot(0, object)?;
                    return Ok(Step::More(CONSTRUCT_RAISED));
                }
                let made = class::new_instance(context.heap, object)?;
                if exception::is_instance(context.heap, made)? {
                    exception::give_args(context.heap, made, Value::EMPTY_TUPLE)?;
                }
                made
            } else {
                // It is raised inside the generator, which can catch it.
                exception::new_error(context.heap, Error::NotException)?
            };
            frame.set_slot(1, raised)?;
            Ok(Step::More(1))
        }
        1 => Ok(Step::Resume {
            sent: Sent::Throw(frame.slot(1)?),
            then: 2,
        }),
        CONSTRUCT_RAISED => Ok(Step::Call {
            arguments: 0,
            then: 3,
        }),
        // With what the class made.
        3 => {
            let (made, generator) = (frame.top()?, frame.slot(1)?);
            let context = frame.context();
            let raised = match exception::is_instance(context.heap, made)? {
                true => made,
                false => exception::new_error(context.heap, Error::NotException)?,
            };
            frame.set_slot(0, generator)?;
            frame.set_slot(1, raised)?;
            frame.pop()?;
            Ok(Step::More(1))
        }
        _ => outcome(frame),
    }
}

/// The step of [`THROW`] that calls the class. An exception that comes out of
/// the call, here or at step 3, is thrown into the generator, which MicroPython
/// has resumed by then (`Vm::throw_constructor`).
pub(super) const CONSTRUCT_RAISED: u8 = 4;

/// `generator.close()`. Slots: the generator, the `GeneratorExit` that is
/// thrown into it and the outcome.
pub(crate) static CLOSE: Stepped = Stepped {
    name: names::CLOSE,
    owner: object::GENERATOR_TYPE,
    min: 1,
    max: 1,
    slots: 3,
    step: close,
    catch: Some(closed),
    calls: Calls::NEVER,
};

fn close(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let heap = frame.context().heap;
            let exit = exception::new(heap, object::GENERATOR_EXIT, Value::EMPTY_TUPLE)?;
            frame.push(exit)?;
            Step::More(1)
        }
        1 => Step::Resume {
            sent: Sent::Throw(frame.slot(1)?),
            then: 2,
        },
        _ if frame.exhausted()? => Step::Done(Value::NONE),
        _ => return Err(frame.context().raise(Error::GeneratorIgnoredExit)),
    })
}

/// A `GeneratorExit` that comes out of the generator closes it too.
fn closed(_: &mut Native<'_, '_>, class: Value) -> Result<Option<Value>, Fault> {
    Ok(exception::is_subclass(class, object::GENERATOR_EXIT).then_some(Value::NONE))
}

/// The frame of [`Vm::interrupt`](super::Vm::interrupt). Slots: the function
/// and its arguments, their copies for the call, and its value.
pub(crate) static INTERRUPT: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 10,
    step: interrupt,
    catch: None,
    calls: Calls::NEVER,
};

/// The frame of [`Vm::end_with`](super::Vm::end_with), which is that of an
/// interrupting call that nothing goes on after.
pub(crate) static LAST_CALL: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 10,
    step: interrupt,
    catch: None,
    calls: Calls::NEVER,
};

fn interrupt(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::Call {
            arguments: frame.len()?.checked_sub(1).ok_or(Fault::Corrupt)?,
            then: 1,
        },
        _ => Step::Leave,
    })
}

/// An operation that waits, for the tests: `wait(n)` gives what is delivered
/// for the operation `n`. Slots: the operation and the result.
#[cfg(test)]
pub(crate) static WAIT: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 2,
    step: wait,
    catch: None,
    calls: Calls::ALWAYS,
};

#[cfg(test)]
fn wait(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let operation = frame.slot(0)?.as_int();
            let operation = operation.and_then(|n| u32::try_from(n).ok());
            Step::Wait {
                operation: operation.ok_or(Fault::Corrupt)?,
                then: 1,
            }
        }
        _ => Step::Done(frame.top()?),
    })
}
