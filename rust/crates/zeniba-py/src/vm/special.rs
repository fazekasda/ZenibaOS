//! Calls of the special methods of a class for an operation of the VM. The
//! operations that do not ask here refuse such an instance, so that none runs
//! on with the default.

use super::call::After;
use super::native::{Native, Step};
use super::step::Flow;
use super::Vm;
use crate::object::{self, Calls, Stepped};
use crate::ops;
use crate::seq_builtins::adapter;
use crate::{Context, Error, Fault, Value, class, int, names};

/// What the value of the method becomes. In the last slot of the frame.
#[derive(Clone, Copy)]
pub(crate) enum Gives {
    /// As it is.
    Itself,
    /// `None`, as a store and a `del` give.
    Nothing,
    /// The truth of it.
    Truth,
    /// It has to be an integer.
    Length,
    /// The iterator that a loop walks.
    Iterator,
}

/// The function and at most three arguments, then [`Gives`].
pub(crate) const SLOTS: usize = 5;
const GIVES: usize = 4;

pub(crate) static SPECIAL: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    // The five, what the call copies on top and its value.
    slots: 10,
    step: special,
    catch: None,
    calls: Calls::NEVER,
};

fn special(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let mut arguments = 0;
            while arguments < GIVES - 1 && !frame.slot(arguments + 1)?.is_null() {
                arguments += 1;
            }
            Step::Call { arguments, then: 1 }
        }
        _ => {
            let value = frame.top()?;
            let gives = frame.slot(GIVES)?.as_int().ok_or(Fault::Corrupt)?;
            let mut cx = frame.context();
            Step::Done(match gives {
                n if n == Gives::Itself as i32 => value,
                n if n == Gives::Nothing as i32 => Value::NONE,
                n if n == Gives::Truth as i32 => Value::bool(ops::truth(&mut cx, value)?),
                n if n == Gives::Length as i32 => {
                    if !int::is_int(cx.heap, value)? {
                        return Err(cx.raise(Error::BadType));
                    }
                    value
                }
                _ => iterator(&mut cx, value)?,
            })
        }
    })
}

/// What a loop walks for what `__iter__` gave.
fn iterator(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    if class::has(cx, value, names::__NEXT__)? {
        return adapter::new(cx.heap, adapter::NEXT, value, Value::NONE);
    }
    if ops::is_iterator(cx.heap, value)? {
        return Ok(value);
    }
    let name = ops::type_name(cx, value)?;
    Err(cx.raise(Error::NotIterator(name)))
}

/// The slots of a frame that calls the method `name` of the class of `value`
/// with `args`, `None` if it has none.
pub(crate) fn method(
    cx: &mut Context<'_, '_>,
    value: Value,
    name: Value,
    args: &[Value],
    gives: Gives,
) -> Result<Option<[Value; SLOTS]>, Fault> {
    let Some((function, receiver)) = class::special(cx, value, name)? else {
        return Ok(None);
    };
    let mut slots = [Value::NULL; SLOTS];
    let receiver = (!receiver.is_null()).then_some(receiver);
    let given = [function]
        .into_iter()
        .chain(receiver)
        .chain(args.iter().copied());
    for (slot, value) in slots.iter_mut().zip(given) {
        *slot = value;
    }
    let gives = Value::int(gives as i32).ok_or(Fault::Corrupt)?;
    *slots.get_mut(GIVES).ok_or(Fault::Corrupt)? = gives;
    Ok(Some(slots))
}

/// As [`method`] for the truth of a value: `__bool__`, else `__len__`.
pub(crate) fn truth(
    cx: &mut Context<'_, '_>,
    value: Value,
) -> Result<Option<[Value; SLOTS]>, Fault> {
    match method(cx, value, names::__BOOL__, &[], Gives::Truth)? {
        Some(slots) => Ok(Some(slots)),
        None => method(cx, value, names::__LEN__, &[], Gives::Truth),
    }
}

impl Vm<'_> {
    /// The frame of a special method, in place of the `operands` on top.
    pub(super) fn start_special(
        &mut self,
        slots: &[Value],
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        self.push_operation(object::SPECIAL, slots, operands, after)
    }

    /// What `GET_ITER` does with an instance whose class has `__iter__`: the
    /// instruction runs again with the iterator that it gives.
    pub(super) fn iter_special(&mut self) -> Result<Option<Flow>, Fault> {
        let value = self.operand(0)?;
        let found = method(
            &mut self.context(),
            value,
            names::__ITER__,
            &[],
            Gives::Iterator,
        )?;
        match found {
            Some(slots) => self.start_special(&slots, 1, After::Resume(0)).map(Some),
            None => Ok(None),
        }
    }
}
