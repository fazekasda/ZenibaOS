//! Calls of the special methods of a class for an operation of the VM. The
//! operations that do not ask here refuse such an instance, so that none runs
//! on with the default.

use super::Vm;
use super::call::After;
use super::compare::{read, reserve, small};
use super::native::{Native, Step};
use super::step::Flow;
use crate::heap::{Heap, Kind};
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
    /// The integer of a `__hash__`, cut to a word.
    Hash,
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
/// For `and` and `or` two more follow, the value that is judged and the truth
/// that jumps.
pub(crate) const SLOTS: usize = 7;
const GIVES: usize = 4;
const KEPT: usize = 5;
const WHEN: usize = 6;

/// Has the frame give `value`, which is an instance, if the truth of it is
/// `when`, else `None`.
pub(crate) fn keep_if(slots: &mut [Value; SLOTS], value: Value, when: bool) -> Result<(), Fault> {
    *slots.get_mut(KEPT).ok_or(Fault::Corrupt)? = value;
    *slots.get_mut(WHEN).ok_or(Fault::Corrupt)? = Value::bool(when);
    Ok(())
}

pub(crate) static SPECIAL: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    // The seven, what the call copies on top and its value.
    slots: 12,
    step: special,
    catch: None,
    calls: Calls::NEVER,
};

fn special(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => call(frame)?,
        _ => {
            let value = frame.top()?;
            let gives = frame.slot(GIVES)?.as_int().ok_or(Fault::Corrupt)?;
            let (kept, when) = (frame.slot(KEPT)?, frame.slot(WHEN)?);
            let mut cx = frame.context();
            let result = match gives {
                n if n == Gives::Itself as i32 => value,
                n if n == Gives::Nothing as i32 => Value::NONE,
                n if n == Gives::Truth as i32 => {
                    if !int::is_int(cx.heap, value)? {
                        return Err(cx.raise(Error::BadType));
                    }
                    Value::bool(ops::truth(&mut cx, value)?)
                }
                n if n == Gives::Hash as i32 => {
                    let made = value;
                    let value = ops::as_number(class::native_part(cx.heap, made)?);
                    if !int::is_int(cx.heap, value)? {
                        let name = ops::type_name(&cx, made)?;
                        return Err(cx.raise(Error::CannotConvertInt(name)));
                    }
                    match value.as_int() {
                        Some(_) => value,
                        None => int::from_i64(cx.heap, i64::from(int::hash(cx.heap, value)?))?,
                    }
                }
                n if n == Gives::Bool as i32 => Value::bool(value == Value::TRUE),
                n if n == Gives::Length as i32 => {
                    if !int::is_int(cx.heap, value)? {
                        return Err(cx.raise(Error::BadType));
                    }
                    value
                }
                _ => iterator(&mut cx, value)?,
            };
            Step::Done(match when.is_null() {
                true => result,
                false if result == when => kept,
                false => Value::NONE,
            })
        }
    })
}

/// Calls what the slots say.
fn call(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut arguments = 0;
    while arguments < GIVES - 1 && !frame.slot(arguments + 1)?.is_null() {
        arguments += 1;
    }
    Ok(Step::Call { arguments, then: 1 })
}

/// The truth of a value that a method says, as a frame of its own. The argument
/// is the value.
pub(crate) static TRUTH_OF: Stepped = Stepped {
    step: truth_of,
    ..SPECIAL
};

fn truth_of(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        // The call is asked for in a later step: the value is in the slot that
        // the method takes.
        0 => {
            reserve(frame, SLOTS)?;
            let value = frame.slot(0)?;
            // A call from outside may have taken the method away.
            let Some(found) = truth(&mut frame.context(), value)? else {
                let truth = ops::truth(&mut frame.context(), value)?;
                return Ok(Step::Done(Value::bool(truth)));
            };
            for (at, value) in found.into_iter().enumerate() {
                frame.set_slot(at, value)?;
            }
            Ok(Step::More(2))
        }
        2 => call(frame),
        _ => special(frame),
    }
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
/// How many arguments the method that is called takes.
const COUNT: usize = 7;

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
            while frame.len()? <= COUNT {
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
            let arguments = Value::int(arguments as i32).ok_or(Fault::Corrupt)?;
            frame.set_slot(COUNT, arguments)?;
            // The call is asked for in a later step, as this one does not run
            // again the same once the candidate is counted.
            Step::More(6)
        }
        6 => Step::Call {
            arguments: usize::try_from(number(frame.slot(COUNT)?)?).map_err(|_| Fault::Corrupt)?,
            then: 2,
        },
        3 => Step::Done(frame.top()?),
        4 => Step::Done(Value::bool(frame.top()? != Value::TRUE)),
        _ => {
            let answer = frame.top()?;
            if frame.slot(TURNED)? == Value::TRUE {
                return Ok(Step::Operator {
                    operation: Operation::Truth,
                    operands: [answer, Value::NULL, Value::NULL],
                    then: 4,
                });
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
            // A call from outside may have taken the method away, so `in` is
            // asked again.
            let Some((function, receiver)) = found else {
                return Ok(Step::Operator {
                    operation: Operation::Binary(BinaryOp::In),
                    operands: [item, container, Value::NULL],
                    then: 3,
                });
            };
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
        2 => {
            let answer = frame.top()?;
            Step::Operator {
                operation: Operation::Truth,
                operands: [answer, Value::NULL, Value::NULL],
                then: 3,
            }
        }
        _ => Step::Done(frame.top()?),
    })
}

/// The iterator of `zip`, `map`, `filter` or `enumerate` once every source of
/// it has been asked for its own, as these call `__iter__` at once. The
/// argument is that iterator. Slots: the method and what it is called with,
/// then the iterator.
pub(crate) static START_ITERS: Stepped = Stepped {
    step: start_iters,
    slots: 8,
    ..SPECIAL
};

/// Where the iterator is in [`START_ITERS`], and the place of the source that
/// is next.
const MADE: usize = 2;
const NEXT_SOURCE: usize = 3;

/// The source of `made` at `at`, `None` past the last.
fn source(heap: &Heap<'_>, made: Value, at: usize) -> Result<Option<Value>, Fault> {
    let [first, second] = adapter::values(heap, made)?;
    let (tuple, single) = match adapter::which(heap, made)? {
        adapter::ZIP => (first, Value::NULL),
        adapter::MAP => (second, Value::NULL),
        adapter::FILTER => (Value::NULL, second),
        adapter::ENUMERATE => (Value::NULL, first),
        _ => return Ok(None),
    };
    if !single.is_null() {
        return Ok((at == 0).then_some(single));
    }
    // `zip()` has none.
    if tuple == Value::EMPTY_TUPLE {
        return Ok(None);
    }
    Ok(heap.values(tuple)?.get(at))
}

/// Whether `made` is an iterator with a source that is not ready: one whose
/// `__iter__` has not been called, or a value that waits for its turn.
pub(crate) fn unstarted(heap: &Heap<'_>, made: Value) -> Result<bool, Fault> {
    if !(made.is_reference() && heap.kind(made)? == Kind::Adapter) {
        return Ok(false);
    }
    let mut at = 0;
    while let Some(source) = source(heap, made, at)? {
        if adapter::waits(heap, source)? || !ops::is_iterator(heap, source)? {
            return Ok(true);
        }
        at += 1;
    }
    Ok(false)
}

fn start_iters(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step == 0 {
        reserve(frame, NEXT_SOURCE + 1)?;
    }
    // The arguments lie in the first slot when the frame begins.
    if step == 0 && frame.slot(MADE)?.is_null() {
        let made = frame.slot(0)?;
        frame.set_slot(NEXT_SOURCE, small(0)?)?;
        frame.set_slot(MADE, made)?;
    }
    let made = frame.slot(MADE)?;
    let at = read(frame.slot(NEXT_SOURCE)?)?;
    let Some(source) = source(frame.context().heap, made, at)? else {
        return Ok(Step::Done(made));
    };
    Ok(match step {
        0 if adapter::waits(frame.context().heap, source)? => {
            let [instance, _] = adapter::values(frame.context().heap, source)?;
            let found = class::special(&mut frame.context(), instance, names::__ITER__)?;
            let Some((function, receiver)) = found else {
                let mut cx = frame.context();
                let name = ops::type_name(&cx, instance)?;
                return Err(cx.raise(Error::NotIterable(name)));
            };
            frame.set_slot(0, function)?;
            frame.set_slot(1, receiver)?;
            Step::Call {
                arguments: usize::from(!receiver.is_null()),
                then: 1,
            }
        }
        0 if !ops::is_iterator(frame.context().heap, source)? => {
            // Only `zip` and `map` keep a value like this.
            let iterator = ops::get_iter(&mut frame.context(), source)?;
            let [first, second] = adapter::values(frame.context().heap, made)?;
            let tuple = match adapter::which(frame.context().heap, made)? {
                adapter::ZIP => first,
                _ => second,
            };
            let mut values = frame.context().heap.values_mut(tuple)?;
            if !values.set(at, iterator) {
                return Err(Fault::Corrupt);
            }
            // One that waits for its `__iter__` is called in the next step.
            Step::More(0)
        }
        0 => {
            frame.set_slot(NEXT_SOURCE, small(at + 1)?)?;
            Step::More(0)
        }
        _ => {
            let given = frame.top()?;
            let iterator = iterator(&mut frame.context(), given)?;
            adapter::set(frame.context().heap, source, 1, iterator)?;
            frame.pop()?;
            Step::More(0)
        }
    })
}
