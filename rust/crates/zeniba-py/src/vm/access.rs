//! The frames of a load or a store that calls Python: a property, a
//! descriptor, `__getattr__`, `__setattr__` or `__delattr__`, and the
//! built-ins `getattr`, `hasattr`, `setattr` and `delattr`, which can lead to
//! any of them.
//!
//! The slots from 0 hold the function and the arguments of the call, which is
//! all that the look-up leaves behind, see `DESIGN.md`.

use super::native::{Native, Step};
use crate::attribute::{self, ARGUMENTS, Invoke, Loaded, Stored};
use crate::object::{self, Calls, CatchFn, Stepped};
use crate::{Context, Error, Fault, Value, class, exception, names, ops};

/// The function, its arguments, the copies of both for the call and the
/// result.
const SLOTS: u16 = 2 * (ARGUMENTS as u16 + 1) + 1;
/// The slots of the function and its arguments.
const KEPT: usize = ARGUMENTS + 1;
/// The default of `getattr`, `NULL` without one: behind the call, and in use
/// while it runs.
const DEFAULT: usize = KEPT;

/// Calls what a look-up asked for. What it gives is the value.
pub(crate) static ACCESS: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS,
    step: access,
    catch: None,
    calls: Calls::NEVER,
};

fn access(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => call(frame, 1)?,
        _ => Step::Done(frame.top()?),
    })
}

/// The call of the function in slot 0, with the arguments behind it.
fn call(frame: &mut Native<'_, '_>, then: u8) -> Result<Step, Fault> {
    let mut arguments = 0;
    while arguments < ARGUMENTS && !frame.slot(arguments + 1)?.is_null() {
        arguments += 1;
    }
    Ok(Step::Call { arguments, then })
}

fn set_call(frame: &mut Native<'_, '_>, invoke: &Invoke) -> Result<(), Fault> {
    for (at, value) in invoke.slots().into_iter().enumerate() {
        frame.set_slot(at, value)?;
    }
    Ok(())
}

/// Fills the slots up to `count` with `NULL`.
fn pad(frame: &mut Native<'_, '_>, count: usize) -> Result<(), Fault> {
    while frame.len()? < count {
        frame.push(Value::NULL)?;
    }
    Ok(())
}

const fn builtin(
    name: Value,
    min: u16,
    max: u16,
    step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
    catch: Option<CatchFn>,
) -> Stepped {
    Stepped {
        name,
        owner: Value::NULL,
        min,
        max,
        // Room for the default and for the call.
        slots: SLOTS + 1,
        step,
        catch,
        calls: Calls::NEVER,
    }
}

pub(crate) static GETATTR: Stepped = builtin(names::GETATTR, 2, 3, getattr, Some(give_default));
pub(crate) static HASATTR: Stepped = builtin(names::HASATTR, 2, 2, hasattr, Some(give_false));
pub(crate) static SETATTR: Stepped = builtin(names::SETATTR, 3, 3, setattr, None);
pub(crate) static DELATTR: Stepped = builtin(names::DELATTR, 2, 2, delattr, None);

pub(crate) static OBJECT_SETATTR: Stepped = builtin(names::__SETATTR__, 3, 3, object_setattr, None);
pub(crate) static OBJECT_DELATTR: Stepped = builtin(names::__DELATTR__, 2, 2, object_delattr, None);

fn object_setattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(2)?;
    object_store(frame, value)
}

fn object_delattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    object_store(frame, Value::NULL)
}

/// A dictionary that grows does it in parts, one for each step.
fn object_store(frame: &mut Native<'_, '_>, value: Value) -> Result<Step, Fault> {
    let (instance, name) = (frame.slot(0)?, frame.slot(1)?);
    let stored = attribute::object_store(&mut frame.context(), instance, name, value)?;
    Ok(match stored {
        Stored::Done => Step::Done(Value::NONE),
        Stored::More => Step::More(0),
        Stored::Call(_) => return Err(Fault::Corrupt),
    })
}

fn getattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let default = match frame.len()? {
                3 => frame.slot(2)?,
                _ => Value::NULL,
            };
            pad(frame, DEFAULT + 1)?;
            frame.set_slot(DEFAULT, default)?;
            Step::More(1)
        }
        1 => {
            let (object, name) = (frame.slot(0)?, frame.slot(1)?);
            let mut cx = frame.context();
            let name = class::attribute_name(&mut cx, name)?;
            let found = ops::load(&mut cx, object, name);
            match found {
                Ok(Loaded::Found(value, receiver)) if receiver.is_null() => Step::Done(value),
                Ok(Loaded::Found(method, receiver)) => {
                    Step::Done(ops::bind(cx.heap, method, receiver)?)
                }
                Ok(Loaded::Call(invoke)) => {
                    set_call(frame, &invoke)?;
                    Step::More(2)
                }
                Err(fault) => {
                    let default = frame.slot(DEFAULT)?;
                    let mut cx = frame.context();
                    if !default.is_null() && missed(&mut cx, fault).is_ok() {
                        return Ok(Step::Done(default));
                    }
                    let property = unreadable(&mut cx, object, name, fault)?;
                    match frame.slot(DEFAULT)? {
                        // As without a default, and as MicroPython raises.
                        Value::NULL => {
                            let mut cx = frame.context();
                            return Err(cx.raise(Error::Unreadable));
                        }
                        _ => Step::Done(property),
                    }
                }
            }
        }
        2 => call(frame, 3)?,
        _ => Step::Done(frame.top()?),
    })
}

fn give_default(frame: &mut Native<'_, '_>, class: Value) -> Result<Option<Value>, Fault> {
    if !exception::is_subclass(class, object::ATTRIBUTE_ERROR) {
        return Ok(None);
    }
    Ok(Some(frame.slot(DEFAULT)?).filter(|default| !default.is_null()))
}

/// Takes the `AttributeError` of a name that is not there, before anything is
/// made of it, so a full arena does not turn it into a `MemoryError`. Every
/// other failure goes on, a property without a getter too.
fn missed(cx: &mut Context<'_, '_>, fault: Fault) -> Result<(), Fault> {
    let plain = matches!(
        cx.error,
        Some(Error::NoAttribute { .. } | Error::TypeNoAttribute { .. })
    );
    if fault != Fault::Raise || !plain {
        return Err(fault);
    }
    *cx.error = None;
    Ok(())
}

/// For a load that failed as a property without a getter does: the property.
/// MicroPython gives it to `hasattr` and to `getattr` with a default, as the
/// look-up there keeps what it had found. Every other failure goes on.
fn unreadable(
    cx: &mut Context<'_, '_>,
    instance: Value,
    name: Value,
    fault: Fault,
) -> Result<Value, Fault> {
    if fault != Fault::Raise || !matches!(cx.error, Some(Error::Unreadable)) {
        return Err(fault);
    }
    *cx.error = None;
    let class = class::of(cx.heap, instance)?;
    class::lookup(cx, class, name)?.ok_or(Fault::Corrupt)
}

fn hasattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            pad(frame, KEPT)?;
            Step::More(1)
        }
        1 => {
            let (object, name) = (frame.slot(0)?, frame.slot(1)?);
            let mut cx = frame.context();
            let name = class::attribute_name(&mut cx, name)?;
            match ops::load(&mut cx, object, name) {
                Ok(Loaded::Found(..)) => Step::Done(Value::TRUE),
                Ok(Loaded::Call(invoke)) => {
                    set_call(frame, &invoke)?;
                    Step::More(2)
                }
                Err(fault) => match missed(&mut cx, fault) {
                    Ok(()) => Step::Done(Value::FALSE),
                    Err(fault) => {
                        unreadable(&mut cx, object, name, fault)?;
                        Step::Done(Value::TRUE)
                    }
                },
            }
        }
        2 => call(frame, 3)?,
        _ => Step::Done(Value::TRUE),
    })
}

fn give_false(_: &mut Native<'_, '_>, class: Value) -> Result<Option<Value>, Fault> {
    Ok(exception::is_subclass(class, object::ATTRIBUTE_ERROR).then_some(Value::FALSE))
}

fn setattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    store(frame, false)
}

fn delattr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    store(frame, true)
}

fn store(frame: &mut Native<'_, '_>, deleting: bool) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            pad(frame, KEPT)?;
            Step::More(1)
        }
        1 => {
            let (object, name) = (frame.slot(0)?, frame.slot(1)?);
            let value = match deleting {
                true => Value::NULL,
                false => frame.slot(2)?,
            };
            let mut cx = frame.context();
            let name = class::attribute_name(&mut cx, name)?;
            match ops::store(&mut cx, object, name, value)? {
                Stored::Done => Step::Done(Value::NONE),
                // A dictionary that grows does it in parts.
                Stored::More => Step::More(1),
                Stored::Call(invoke) => {
                    set_call(frame, &invoke)?;
                    Step::More(2)
                }
            }
        }
        2 => call(frame, 3)?,
        _ => Step::Done(Value::NONE),
    })
}
