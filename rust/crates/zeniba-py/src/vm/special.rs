//! Calls of the special methods of a class for an operation of the VM. The
//! operations that do not ask here refuse such an instance, so that none runs
//! on with the default.

use super::Vm;
use super::call::After;
use super::native::{Native, Step};
use super::step::Flow;
use crate::object::{self, Calls, Stepped};
use crate::ops::{self, BinaryOp, Operation};
use crate::seq_builtins::adapter;
use crate::{Context, Error, Fault, Value, class, int, names};

/// What the value of the method becomes. In the last slot of the frame.
#[derive(Clone, Copy)]
pub(crate) enum Gives {
    /// As it is.
    Itself,
    /// `None`, as a store and a `del` give.
    Nothing,
    /// Whether it is a number that is not zero, as a length.
    Truth,
    /// Whether it is `True`, which is all that `__bool__` can say truly.
    Bool,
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
                n if n == Gives::Bool as i32 => Value::bool(value == Value::TRUE),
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
pub(crate) fn iterator(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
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
    match method(cx, value, names::__BOOL__, &[], Gives::Bool)? {
        Some(slots) => Ok(Some(slots)),
        // The truth of a built-in base is its own, not that of a `__len__`.
        None if class::native_part(cx.heap, value)? != value => Ok(None),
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

/// Where to look for a method that compares: whether on the right operand,
/// which name, and whether its answer is turned round.
pub(crate) type Candidate = (bool, Value, bool);

const EQUAL: &[Candidate] = &[(false, names::__EQ__, false), (true, names::__EQ__, false)];
const NOT_EQUAL: &[Candidate] = &[
    (false, names::__NE__, false),
    (false, names::__EQ__, true),
    (true, names::__NE__, false),
    (true, names::__EQ__, true),
];
// An order is asked of the left operand only, as in `mp_binary_op`.
const LESS: &[Candidate] = &[(false, names::__LT__, false)];
const MORE: &[Candidate] = &[(false, names::__GT__, false)];
const LESS_EQUAL: &[Candidate] = &[(false, names::__LE__, false)];
const MORE_EQUAL: &[Candidate] = &[(false, names::__GE__, false)];

/// The frame of a comparison and what it tries, in order.
pub(crate) fn candidates(op: BinaryOp) -> Option<(Value, &'static [Candidate])> {
    Some(match op {
        BinaryOp::Equal => (object::EQUAL_METHOD, EQUAL),
        BinaryOp::NotEqual => (object::NOT_EQUAL_METHOD, NOT_EQUAL),
        BinaryOp::Less => (object::LESS_METHOD, LESS),
        BinaryOp::More => (object::MORE_METHOD, MORE),
        BinaryOp::LessEqual => (object::LESS_EQUAL_METHOD, LESS_EQUAL),
        BinaryOp::MoreEqual => (object::MORE_EQUAL_METHOD, MORE_EQUAL),
        _ => return None,
    })
}

// The slots of a comparison: what is called and its two arguments first, then
// the operands, the candidate and whether its answer is turned round.
const LEFT: usize = 3;
const RIGHT: usize = 4;
const AT: usize = 5;
const TURNED: usize = 6;

const fn frame(step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>) -> Stepped {
    Stepped {
        name: Value::NULL,
        owner: Value::NULL,
        min: 0,
        max: 0,
        slots: 12,
        step,
        catch: None,
        calls: Calls::NEVER,
    }
}

macro_rules! comparisons {
    ($($name:ident = $step:ident($op:ident),)*) => {
        $(
            pub(crate) static $name: Stepped = frame($step);

            fn $step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
                compare(frame, BinaryOp::$op)
            }
        )*
    };
}

comparisons! {
    EQUAL_METHOD = equal(Equal),
    NOT_EQUAL_METHOD = not_equal(NotEqual),
    LESS_METHOD = less(Less),
    MORE_METHOD = more(More),
    LESS_EQUAL_METHOD = less_equal(LessEqual),
    MORE_EQUAL_METHOD = more_equal(MoreEqual),
}

/// Puts the method, its receiver and `other` in the first slots and says how
/// many arguments there are.
fn prepare(
    frame: &mut Native<'_, '_>,
    function: Value,
    receiver: Value,
    other: Value,
) -> Result<usize, Fault> {
    frame.set_slot(0, function)?;
    if receiver.is_null() {
        frame.set_slot(1, other)?;
        return Ok(1);
    }
    frame.set_slot(1, receiver)?;
    frame.set_slot(2, other)?;
    Ok(2)
}

fn compare(frame: &mut Native<'_, '_>, op: BinaryOp) -> Result<Step, Fault> {
    let number = |value: Value| value.as_int().ok_or(Fault::Corrupt);
    Ok(match frame.step()? {
        0 => {
            let (left, right) = (frame.slot(0)?, frame.slot(1)?);
            while frame.len()? <= TURNED {
                frame.push(Value::NULL)?;
            }
            frame.set_slot(LEFT, left)?;
            frame.set_slot(RIGHT, right)?;
            frame.set_slot(AT, Value::int(0).ok_or(Fault::Corrupt)?)?;
            Step::More(1)
        }
        1 => {
            let (left, right) = (frame.slot(LEFT)?, frame.slot(RIGHT)?);
            let at = usize::try_from(number(frame.slot(AT)?)?).map_err(|_| Fault::Corrupt)?;
            let (_, list) = candidates(op).ok_or(Fault::Corrupt)?;
            let Some(&(swapped, name, turned)) = list.get(at) else {
                // No class has a method that answers. A built-in base does.
                let parts = [
                    class::native_part(frame.context().heap, left)?,
                    class::native_part(frame.context().heap, right)?,
                ];
                if parts != [left, right] {
                    let [left, right] = parts;
                    return Ok(Step::Operator {
                        operation: Operation::Binary(op),
                        operands: [left, right, Value::NULL],
                        then: 3,
                    });
                }
                return Ok(match op {
                    BinaryOp::Equal => Step::Done(Value::bool(left == right)),
                    BinaryOp::NotEqual => Step::Done(Value::bool(left != right)),
                    _ => {
                        let mut cx = frame.context();
                        let left = ops::type_name(&cx, left)?;
                        let right = ops::type_name(&cx, right)?;
                        return Err(cx.raise(Error::UnsupportedBinary { op, left, right }));
                    }
                });
            };
            let next = Value::int(at as i32 + 1).ok_or(Fault::Corrupt)?;
            let (value, other) = if swapped {
                (right, left)
            } else {
                (left, right)
            };
            let found = match turned && class::native_part(frame.context().heap, value)? != value {
                // A built-in base has its own `!=`.
                true => None,
                false => class::special(&mut frame.context(), value, name)?,
            };
            let Some((function, receiver)) = found else {
                frame.set_slot(AT, next)?;
                return Ok(Step::More(1));
            };
            let arguments = prepare(frame, function, receiver, other)?;
            frame.set_slot(AT, next)?;
            frame.set_slot(TURNED, Value::bool(turned))?;
            Step::Call { arguments, then: 2 }
        }
        3 => Step::Done(frame.top()?),
        _ => {
            let answer = frame.top()?;
            if frame.slot(TURNED)? == Value::TRUE {
                let truth = ops::truth(&mut frame.context(), answer)?;
                return Ok(Step::Done(Value::bool(!truth)));
            }
            Step::Done(answer)
        }
    })
}

/// `item in container` with a `__contains__`.
pub(crate) static CONTAINS_METHOD: Stepped = frame(contains);

fn contains(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let (container, item) = (frame.slot(0)?, frame.slot(1)?);
            let found = class::special(&mut frame.context(), container, names::__CONTAINS__)?;
            let (function, receiver) = found.ok_or(Fault::Corrupt)?;
            while frame.len()? <= AT {
                frame.push(Value::NULL)?;
            }
            let arguments = prepare(frame, function, receiver, item)?;
            frame.set_slot(AT, Value::int(arguments as i32).ok_or(Fault::Corrupt)?)?;
            Step::More(1)
        }
        1 => {
            let arguments = frame.slot(AT)?.as_int().ok_or(Fault::Corrupt)?;
            Step::Call {
                arguments: arguments as usize,
                then: 2,
            }
        }
        _ => {
            let answer = frame.top()?;
            Step::Done(Value::bool(ops::truth(&mut frame.context(), answer)?))
        }
    })
}
