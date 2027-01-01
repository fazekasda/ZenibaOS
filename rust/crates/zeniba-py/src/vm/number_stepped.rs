//! The built-in functions of numbers that take steps, and `print` of a large
//! integer.
//!
//! A conversion between a number and text takes a frame, because its job is as
//! large as the number. `divmod`, `pow` and `round` take one because they ask
//! for operators that can be jobs.

// `round` of an integer follows `mp_builtin_round`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use core::cmp::Ordering;

use super::compare::reserve;
use super::display;
use super::native::{Native, Step};
use super::text_stepped::{push_job, step_job};
use crate::bytearray;
use crate::class;
use crate::exception;
use crate::exception::text::{Cursor, Part, Shown, Spent, write_part, write_part_to};
use crate::float;
use crate::format;
use crate::handle;
use crate::heap::Kind;
use crate::int::{self, Begun, Budget, MAX_DIGITS, PARSE_SLOTS, Parse, Style, TO_STR_SLOTS, ToStr};
use crate::module;
use crate::number_builtins::word;
use crate::object::{Calls, Stepped};
use crate::ops::number::{self, JOB_BUDGET};
use crate::ops::{self, BinaryOp, Operation};
use crate::string::{self, Text, alloc_text, buffer};
use crate::text::{self, Job, Op};
use crate::{Context, Error, Fault, Later, Value, memoryview, names};

const fn stepped(
    name: Value,
    min: u16,
    max: u16,
    slots: u16,
    step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
) -> Stepped {
    Stepped {
        name,
        owner: Value::NULL,
        min,
        max,
        slots,
        step,
        catch: None,
        calls: Calls::NEVER,
    }
}

/// The slots of `int`: the argument, the base and a [`Parse`].
const INT_SLOTS: u16 = 2 + PARSE_SLOTS as u16;
/// The slots of a function that writes a number: the argument and a [`ToStr`].
const TEXT_SLOTS: u16 = {
    // A job on a text starts at slot 3 at the latest.
    let (number, text) = (1 + TO_STR_SLOTS, 3 + text::SLOTS);
    if number > text {
        number as u16
    } else {
        text as u16
    }
};

pub(crate) static INT: Stepped = stepped(names::INT, 0, 2, INT_SLOTS, int_new);
// With more arguments `str` decodes.
pub(crate) static STR: Stepped = stepped(names::STR, 0, 3, TEXT_SLOTS, str_new);
pub(crate) static REPR: Stepped = stepped(names::REPR, 1, 1, TEXT_SLOTS, repr);
pub(crate) static HEX: Stepped = stepped(names::HEX, 1, 1, TEXT_SLOTS, hex);
pub(crate) static OCT: Stepped = stepped(names::OCT, 1, 1, TEXT_SLOTS, oct);
pub(crate) static BIN: Stepped = stepped(names::BIN, 1, 1, TEXT_SLOTS, bin);
pub(crate) static DIVMOD: Stepped = stepped(names::DIVMOD, 2, 2, 3, divmod);
pub(crate) static POW: Stepped = stepped(names::POW, 2, 3, 4, pow);
pub(crate) static ROUND: Stepped = stepped(names::ROUND, 1, 2, 7, round);

/// The longest text of an argument of `int` that can give a number within
/// [`MAX_DIGITS`], with room for a prefix and some zeros in front.
fn longest_text(base: u32) -> usize {
    // Each character stands for at least this many bits.
    let bits = base.checked_ilog2().unwrap_or(1);
    MAX_DIGITS * 32 / bits.max(1) as usize + 64
}

fn int_new(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        0 => {}
        // `__int__` of an instance, which the slots have.
        2 => {
            let arguments = usize::from(!frame.slot(1)?.is_null());
            return Ok(Step::Call { arguments, then: 3 });
        }
        3 => {
            let value = frame.top()?;
            let mut cx = frame.context();
            return match int::is_int(cx.heap, value)? {
                true => Ok(Step::Done(value)),
                false => Err(cx.raise(Error::BadType)),
            };
        }
        _ => return int_parse(frame),
    }
    let given = frame.len()?;
    if given == 0 {
        return Ok(Step::Done(Value::int(0).ok_or(Fault::Corrupt)?));
    }
    let value = frame.slot(0)?;
    if given == 1 {
        let found = class::special(&mut frame.context(), value, names::__INT__)?;
        if let Some((function, receiver)) = found {
            frame.push(receiver)?;
            frame.set_slot(0, function)?;
            return Ok(Step::More(2));
        }
    }
    let base = match given {
        1 => None,
        _ => {
            let base = frame.slot(1)?;
            let base = word(&mut frame.context(), base)?;
            match u32::try_from(base) {
                Ok(base @ (0 | 2..=36)) => Some(base),
                _ => return Err(frame.context().raise(Error::IntBase)),
            }
        }
    };
    let cx = &mut frame.context();
    memoryview::refuse_unreadable(cx, value)?;
    let is_text = buffer(cx.heap, value)?.is_some();
    // With a base MicroPython takes a `str` or `bytes` only.
    if base.is_some() && (bytearray::is(cx.heap, value)? || memoryview::is(cx.heap, value)?) {
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::NotStr(name)));
    }
    if !is_text {
        if base.is_some() {
            let name = ops::type_name(cx, value)?;
            return Err(cx.raise(Error::NotStr(name)));
        }
        let value = ops::as_number(value);
        if int::is_int(cx.heap, value)? {
            return Ok(Step::Done(value));
        }
        if float::is_float(cx.heap, value)? {
            let x = float::get(cx.heap, value)?;
            return match int::from_f32(cx.heap, x) {
                Ok(made) => Ok(Step::Done(made)),
                Err(failure) => Err(number::int_fault(cx, failure)),
            };
        }
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::CannotConvertInt(name)));
    }
    let base = base.unwrap_or(10);
    if buffer(cx.heap, value)?.ok_or(Fault::Corrupt)?.len() > longest_text(base) {
        return Err(cx.raise(Error::IntTooLarge));
    }
    match int::parse(cx.heap, value, base) {
        Ok(Begun::Done(made)) => Ok(Step::Done(number::bounded(cx, made)?)),
        Ok(Begun::Job(job)) => {
            let state = job.save()?;
            if given == 1 {
                frame.push(Value::NULL)?;
            }
            for value in state {
                frame.push(value)?;
            }
            Ok(Step::More(1))
        }
        Err(failure) => Err(number::int_fault(cx, failure)),
    }
}

fn int_parse(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut slots = [Value::NULL; PARSE_SLOTS];
    for (n, slot) in slots.iter_mut().enumerate() {
        *slot = frame.slot(2 + n)?;
    }
    let mut job = Parse::load(&slots)?;
    let mut budget = Budget::new(JOB_BUDGET);
    let done = job.step(frame.context().heap, &mut budget);
    frame.context().charge(budget.used());
    let done = match done {
        Ok(done) => done,
        Err(failure) => return Err(number::int_fault(&mut frame.context(), failure)),
    };
    for (n, value) in job.save()?.into_iter().enumerate() {
        frame.set_slot(2 + n, value)?;
    }
    Ok(match done {
        Some(made) => Step::Done(number::bounded(&mut frame.context(), made)?),
        None => Step::More(1),
    })
}

fn new_str(cx: &mut Context<'_, '_>, text: &[u8]) -> Result<Step, Fault> {
    Ok(Step::Done(alloc_text(cx.heap, Kind::Str, text)?))
}

/// Writes an integer in a `str`, in this step or in the ones of a job.
fn integer_text(frame: &mut Native<'_, '_>, value: Value, style: Style) -> Result<Step, Fault> {
    match int::to_str(frame.context().heap, value, style)? {
        Begun::Done(text) => Ok(Step::Done(text)),
        Begun::Job(job) => {
            for value in job.save()? {
                frame.push(value)?;
            }
            Ok(Step::More(1))
        }
    }
}

/// A step of the job of [`integer_text`].
fn text_job(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match step_to_str(frame, 1)? {
        Some(text) => Step::Done(text),
        None => Step::More(1),
    })
}

/// Does a piece of the [`ToStr`] in the slots from `at` on.
pub(super) fn step_to_str(frame: &mut Native<'_, '_>, at: usize) -> Result<Option<Value>, Fault> {
    let mut slots = [Value::NULL; TO_STR_SLOTS];
    for (n, slot) in slots.iter_mut().enumerate() {
        *slot = frame.slot(at + n)?;
    }
    let mut job = ToStr::load(&slots)?;
    let mut budget = Budget::new(JOB_BUDGET);
    let done = job.step(frame.context().heap, &mut budget)?;
    frame.context().charge(budget.used());
    for (n, value) in job.save()?.into_iter().enumerate() {
        frame.set_slot(at + n, value)?;
    }
    Ok(done)
}

/// `str(value)`, or `repr(value)`, of a value that is a number or `None`.
fn written(frame: &mut Native<'_, '_>, value: Value) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    let value = display::shown_as(cx, value, false)?;
    if module::is_module(value) {
        return Ok(Step::Done(module::repr(cx, value)?));
    }
    if handle::is(cx.heap, value)? {
        return Ok(Step::Done(handle::repr(cx, value)?));
    }
    match value {
        Value::NONE => return new_str(cx, b"None"),
        Value::FALSE => return new_str(cx, b"False"),
        Value::TRUE => return new_str(cx, b"True"),
        Value::ELLIPSIS => return new_str(cx, b"Ellipsis"),
        Value::NOT_IMPLEMENTED => return new_str(cx, b"NotImplemented"),
        _ => {}
    }
    if float::is_float(cx.heap, value)? {
        let text = format::float_repr(float::get(cx.heap, value)?);
        return new_str(cx, text.as_bytes());
    }
    if int::is_int(cx.heap, value)? {
        return integer_text(frame, value, Style::DECIMAL);
    }
    if memoryview::is(cx.heap, value)? {
        return new_str(cx, b"<memoryview>");
    }
    if display::needs(cx, value)? {
        return start_show(frame, 4, value);
    }
    match buffer(cx.heap, value)? {
        Some(_) => push_job(frame, &Job::new(Op::Repr, value, Value::NULL), 1, 2),
        None => ops::not_yet(cx, Later::Rs13),
    }
}

/// Has a frame write `value` into a `bytearray` in slot 1, of which the step
/// 5 makes the text. The step `write` asks for the frame.
fn start_show(frame: &mut Native<'_, '_>, write: u8, value: Value) -> Result<Step, Fault> {
    // Made first: a step that finds no room runs again, and `str` decides by the
    // number of slots.
    let sink = bytearray::empty(frame.context().heap)?;
    reserve(frame, 2)?;
    frame.set_slot(0, value)?;
    frame.set_slot(1, sink)?;
    Ok(Step::More(write))
}

fn show(frame: &mut Native<'_, '_>, operation: Operation) -> Result<Step, Fault> {
    reserve(frame, 2)?;
    Ok(Step::Operator {
        operation,
        operands: [frame.slot(0)?, frame.slot(1)?, Value::NULL],
        then: 5,
    })
}

/// The bytes of a finished text that one step copies.
const COPY: usize = 8 * 1024;

/// Makes the `str` of the text in slot 1. A long one is made in slot 2, of
/// which slot 3 says how much is there.
fn shown(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    // In step 5 what the operator gave stands above the sink.
    if frame.step()? == 5 {
        reserve(frame, 2)?;
        reserve(frame, 4)?;
    }
    let (sink, made) = (frame.slot(1)?, frame.slot(2)?);
    let cx = &mut frame.context();
    let len = bytearray::len(cx.heap, sink)?;
    if made.is_null() {
        if len <= COPY {
            return Ok(Step::Done(sink_text(cx, sink)?));
        }
        let made = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
        frame.set_slot(2, made)?;
        frame.set_slot(3, small(0)?)?;
        return Ok(Step::More(7));
    }
    let done = read(frame.slot(3)?)?;
    let cx = &mut frame.context();
    let count = len.saturating_sub(done).min(COPY);
    // Read and written.
    cx.charge(count / 2);
    let data = bytearray::data(cx.heap, sink)?;
    cx.heap.copy_bytes(data, done, made, done, count)?;
    if done + count == len {
        return Ok(Step::Done(made));
    }
    frame.set_slot(3, small(done + count)?)?;
    Ok(Step::More(7))
}

/// A `str` of what a `bytearray` holds.
fn sink_text(cx: &mut Context<'_, '_>, sink: Value) -> Result<Value, Fault> {
    let len = bytearray::len(cx.heap, sink)?;
    if len == 0 {
        return Ok(names::EMPTY);
    }
    // Read and written.
    cx.charge(len / 2);
    let made = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
    let data = bytearray::data(cx.heap, sink)?;
    cx.heap.copy_bytes(data, 0, made, 0, len)?;
    Ok(made)
}

/// `str` of an exception: its argument, its arguments or its message.
fn str_exception(frame: &mut Native<'_, '_>, value: Value) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    // The two scans of a chain share what one step may read.
    let mut spent = Spent::default();
    let shown = exception::text::shown_within(cx, value, true, &mut spent)?.0;
    // A `str` that is there needs no copy.
    if let Shown::One(only) = shown
        && matches!(string::text(cx.heap, only)?, Some(Text::Str(_)))
    {
        return Ok(Step::Done(only));
    }
    if let Some((operation, target)) = display::str_target_within(cx, value, &mut spent)? {
        let write = match operation {
            Operation::ShowStr => 6,
            _ => 4,
        };
        return start_show(frame, write, target);
    }
    match shown {
        Shown::Nothing => Ok(Step::Done(names::EMPTY)),
        Shown::One(only) => {
            frame.set_slot(0, only)?;
            written(frame, only)
        }
        // A message with short names, or an error number with little behind it.
        message => {
            let sink = bytearray::empty(cx.heap)?;
            let mut n = 0;
            while let Some(part) = exception::text::part(cx, message, n)? {
                if part == Part::Unprintable {
                    return ops::not_yet(cx, Later::Rs13);
                }
                let mut cursor = Cursor::default();
                while !write_part_to(cx, part, &mut cursor, sink)? {}
                n += 1;
            }
            Ok(Step::Done(sink_text(cx, sink)?))
        }
    }
}

/// The step of a job of text in the slots from `at` on, which the step `again`
/// goes on with.
fn text_step(frame: &mut Native<'_, '_>, at: usize, again: u8) -> Result<Step, Fault> {
    Ok(match step_job(frame, at)? {
        Some(value) => Step::Done(value),
        None => Step::More(again),
    })
}

/// Slots: the value and a job from slot 1, or the three arguments of a decode
/// and a job from slot 3.
fn str_new(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        0 => {}
        2 => return text_step(frame, 1, 2),
        3 => return text_step(frame, 3, 3),
        4 => return show(frame, Operation::Show),
        5 | 7 => return shown(frame),
        6 => return show(frame, Operation::ShowStr),
        _ => return text_job(frame),
    }
    match frame.len()? {
        0 => Ok(Step::Done(names::EMPTY)),
        1 => {
            let value = frame.slot(0)?;
            if matches!(
                string::text(frame.context().heap, value)?,
                Some(Text::Str(_))
            ) {
                return Ok(Step::Done(value));
            }
            if class::text_method(&mut frame.context(), value, true)?.is_some() {
                return start_show(frame, 6, value);
            }
            let value = class::native_part(frame.context().heap, value)?;
            if matches!(
                string::text(frame.context().heap, value)?,
                Some(Text::Str(_))
            ) {
                return Ok(Step::Done(value));
            }
            match exception::is_instance(frame.context().heap, value)? {
                true => str_exception(frame, value),
                false => written(frame, value),
            }
        }
        given => {
            let (source, name) = (frame.slot(0)?, frame.slot(1)?);
            let errors = match given {
                2 => Value::NULL,
                _ => frame.slot(2)?,
            };
            let job = text::decode(&mut frame.context(), source, name, errors)?;
            push_job(frame, &job, 3, 3)
        }
    }
}

fn repr(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match frame.step()? {
        0 => {
            let value = frame.slot(0)?;
            written(frame, value)
        }
        2 => text_step(frame, 1, 2),
        4 => show(frame, Operation::Show),
        5 | 7 => shown(frame),
        _ => text_job(frame),
    }
}

/// `hex`, `oct` and `bin`: the integer with its prefix.
fn prefixed(frame: &mut Native<'_, '_>, base: u8) -> Result<Step, Fault> {
    if frame.step()? != 0 {
        return text_job(frame);
    }
    let value = frame.slot(0)?;
    let cx = &mut frame.context();
    let number = ops::as_number(value);
    if !int::is_int(cx.heap, number)? {
        let name = ops::type_name(cx, value)?;
        // `bin` is `'{:#b}'.format`, the others are `%`.
        return Err(cx.raise(match base {
            2 => Error::NotBinary(name),
            _ => Error::CannotConvertInt(name),
        }));
    }
    let style = Style {
        base,
        prefix: true,
        ..Style::DECIMAL
    };
    integer_text(frame, number, style)
}

fn hex(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    prefixed(frame, 16)
}

fn oct(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    prefixed(frame, 8)
}

fn bin(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    prefixed(frame, 2)
}

fn divmod(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::Operator {
            operation: Operation::DivMod,
            operands: [frame.slot(0)?, frame.slot(1)?, Value::NULL],
            then: 1,
        },
        _ => Step::Done(frame.top()?),
    })
}

fn pow(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    if frame.step()? != 0 {
        return Ok(Step::Done(frame.top()?));
    }
    let modulus = match frame.len()? {
        2 => Value::NONE,
        _ => frame.slot(2)?,
    };
    let operation = match modulus {
        Value::NONE => Operation::Binary(BinaryOp::Power),
        _ => Operation::PowMod,
    };
    Ok(Step::Operator {
        operation,
        operands: [frame.slot(0)?, frame.slot(1)?, modulus],
        then: 1,
    })
}

/// `round(value, digits)`. Slots: the value, the digits, and for an integer
/// and digits below 0 then the power of 10, what `divmod` gives, half of the
/// power, the value rounded down and the value rounded up.
fn round(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let operator = |op, a, b, then| Step::Operator {
        operation: op,
        operands: [a, b, Value::NULL],
        then,
    };
    let binary = Operation::Binary;
    Ok(match frame.step()? {
        0 => return round_begin(frame),
        1 => operator(Operation::DivMod, frame.slot(0)?, frame.slot(2)?, 2),
        2 => {
            let two = Value::int(2).ok_or(Fault::Corrupt)?;
            operator(binary(BinaryOp::FloorDivide), frame.slot(2)?, two, 3)
        }
        3 => {
            let rest = item(frame, 1)?;
            operator(binary(BinaryOp::Subtract), frame.slot(0)?, rest, 4)
        }
        4 => {
            let (quotient, rest) = (item(frame, 0)?, item(frame, 1)?);
            let half = frame.slot(4)?;
            let cx = &mut frame.context();
            cx.charge(number::size(cx, half)?.saturating_mul(2));
            let up = match int::compare(cx.heap, rest, half)? {
                Ordering::Greater => true,
                Ordering::Less => false,
                // A half goes to the even multiple.
                Ordering::Equal => {
                    let one = Value::int(1).ok_or(Fault::Corrupt)?;
                    let odd = int::and(cx.heap, quotient, one)?;
                    int::truth(cx.heap, odd)?
                }
            };
            let down = frame.slot(5)?;
            match up {
                true => operator(binary(BinaryOp::Add), down, frame.slot(2)?, 5),
                false => Step::Done(down),
            }
        }
        _ => Step::Done(frame.top()?),
    })
}

/// Item `n` of what `divmod` gave, in slot 3.
fn item(frame: &mut Native<'_, '_>, n: usize) -> Result<Value, Fault> {
    let both = frame.slot(3)?;
    frame
        .context()
        .heap
        .values(both)?
        .get(n)
        .ok_or(Fault::Corrupt)
}

fn round_begin(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.len()?;
    let value = frame.slot(0)?;
    let digits = match given {
        1 => None,
        _ => Some(frame.slot(1)?),
    };
    if int::is_int(frame.context().heap, value)? {
        let Some(digits) = digits else {
            return Ok(Step::Done(value));
        };
        let digits = word(&mut frame.context(), digits)?;
        if digits >= 0 {
            return Ok(Step::Done(value));
        }
        let ten = Value::int(10).ok_or(Fault::Corrupt)?;
        // A count with no positive form is beyond the cap anyway.
        let Some(count) = digits.checked_neg().and_then(Value::int) else {
            return Err(frame.context().raise(Error::IntTooLarge));
        };
        return Ok(Step::Operator {
            operation: Operation::Binary(BinaryOp::Power),
            operands: [ten, count, Value::NULL],
            then: 1,
        });
    }
    let cx = &mut frame.context();
    // As MicroPython, the value first and then the digits.
    let Some(x) = float::operand(cx.heap, value)? else {
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::CannotConvertFloat(name)));
    };
    let digits = match digits {
        Some(digits) => Some(word(cx, digits)?),
        None => None,
    };
    Ok(Step::Done(match digits {
        Some(digits) => float::new(cx.heap, float::round_to(x, digits))?,
        None => match float::round(cx.heap, x) {
            Ok(made) => made,
            Err(failure) => return Err(number::int_fault(cx, failure)),
        },
    }))
}

/// The bytes that one step of [`PRINT`] writes.
const PIECE: usize = 256;
/// The slots of [`PRINT`]: the tuple of the arguments, the position, a
/// [`ToStr`], the text of a large integer, how much of the piece in hand is
/// written, `sep`, `end` and the quote of `bytes`.
pub(crate) const PRINT_SLOTS: u16 = 7 + TO_STR_SLOTS as u16;
const JOB: usize = 2;
const TEXT: usize = JOB + TO_STR_SLOTS;
const WRITTEN: usize = TEXT + 1;
pub(crate) const PRINT_SEP: usize = WRITTEN + 1;
pub(crate) const PRINT_END: usize = PRINT_SEP + 1;
const QUOTE: usize = PRINT_END + 1;

/// `print` with keywords, or when what it writes does not fit one step.
///
/// Position `k` is what is written next: argument `k / 2` for an even `k`, and
/// `sep` behind it for an odd one, `end` behind the last.
// One slot more, for what a frame that writes a value gives.
pub(crate) static PRINT: Stepped = stepped(names::PRINT, 0, 0, PRINT_SLOTS + 1, print);

fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn print(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step == 0 {
        for slot in [1, WRITTEN, QUOTE] {
            frame.set_slot(slot, small(0)?)?;
        }
        return Ok(Step::More(1));
    }
    // A long value takes many steps and no jump.
    frame.interruptible()?;
    if step == 2 {
        return Ok(match step_to_str(frame, JOB)? {
            Some(text) => {
                frame.set_slot(TEXT, text)?;
                Step::More(3)
            }
            None => Step::More(2),
        });
    }
    let args = frame.slot(0)?;
    let at = read(frame.slot(1)?)?;
    // A frame has written the value at this position.
    if step == 4 {
        frame.pop()?;
        return next_piece(frame, at);
    }
    if step == 3 {
        let text = frame.slot(TEXT)?;
        return write_raw(frame, at, text, 3);
    }
    let count = match args {
        Value::EMPTY_TUPLE => 0,
        _ => frame.context().heap.values(args)?.len(),
    };
    if at >= (2 * count).max(1) {
        return Ok(Step::Done(Value::NONE));
    }
    if count == 0 || at % 2 == 1 {
        let slot = if at / 2 + 1 < count {
            PRINT_SEP
        } else {
            PRINT_END
        };
        let text = frame.slot(slot)?;
        return write_raw(frame, at, text, 1);
    }
    let cx = &mut frame.context();
    let value = cx.heap.values(args)?.get(at / 2).ok_or(Fault::Corrupt)?;
    let value = display::shown_as(cx, value, true)?;
    if let Some((operation, target)) = display::str_target(cx, value)? {
        return Ok(Step::Operator {
            operation,
            operands: [target, display::PRINTED, Value::NULL],
            then: 4,
        });
    }
    if int::is_long(cx.heap, value)? {
        return Ok(match int::to_str(cx.heap, value, Style::DECIMAL)? {
            Begun::Done(text) => {
                frame.set_slot(TEXT, text)?;
                Step::More(3)
            }
            Begun::Job(job) => {
                for (n, value) in job.save()?.into_iter().enumerate() {
                    frame.set_slot(JOB + n, value)?;
                }
                Step::More(2)
            }
        });
    }
    match string::text(cx.heap, value)? {
        Some(Text::Str(_)) => return write_raw(frame, at, value, 1),
        Some(Text::Bytes(_)) => return write_quoted(frame, at, value),
        None if bytearray::is(cx.heap, value)? => return write_quoted(frame, at, value),
        None => {}
    }
    match ops::type_of(cx, value)?.print {
        Some(slot) => slot(cx, value)?,
        None => return ops::not_yet(cx, Later::Rs13),
    }
    frame.set_slot(1, small(at + 1)?)?;
    Ok(Step::More(1))
}

fn read(value: Value) -> Result<usize, Fault> {
    let n = value.as_int().and_then(|n| usize::try_from(n).ok());
    n.ok_or(Fault::Corrupt)
}

/// Writes the next piece of the bytes of `text`, which is what stands at
/// position `at`. The step `again` goes on with it.
fn write_raw(frame: &mut Native<'_, '_>, at: usize, text: Value, again: u8) -> Result<Step, Fault> {
    let done = read(frame.slot(WRITTEN)?)?;
    let cx = &mut frame.context();
    cx.charge(PIECE / 4);
    let bytes = buffer(cx.heap, text)?.ok_or(Fault::Corrupt)?;
    let len = bytes.len();
    let end = len.min(done.saturating_add(PIECE));
    cx.host.write(bytes.get(done..end).ok_or(Fault::Corrupt)?);
    if end < len {
        frame.set_slot(WRITTEN, small(end)?)?;
        return Ok(Step::More(again));
    }
    next_piece(frame, at)
}

/// Writes the next piece of `bytes` as `repr` does.
fn write_quoted(frame: &mut Native<'_, '_>, at: usize, value: Value) -> Result<Step, Fault> {
    let mut cursor = Cursor {
        offset: u32::try_from(read(frame.slot(WRITTEN)?)?).map_err(|_| Fault::Corrupt)?,
        quote: u8::try_from(read(frame.slot(QUOTE)?)?).map_err(|_| Fault::Corrupt)?,
    };
    if write_part(&mut frame.context(), Part::Quoted(value), &mut cursor)? {
        return next_piece(frame, at);
    }
    frame.set_slot(WRITTEN, small(cursor.offset as usize)?)?;
    frame.set_slot(QUOTE, small(usize::from(cursor.quote))?)?;
    Ok(Step::More(1))
}

fn next_piece(frame: &mut Native<'_, '_>, at: usize) -> Result<Step, Fault> {
    // The next value starts with no position and no quote.
    frame.set_slot(WRITTEN, small(0)?)?;
    frame.set_slot(QUOTE, small(0)?)?;
    frame.set_slot(TEXT, Value::NULL)?;
    frame.set_slot(1, small(at + 1)?)?;
    Ok(Step::More(1))
}
