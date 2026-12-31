//! What `sys` and `gc` do in frames of their own: leave the program, print an
//! exception in steps and collect.

// What the two functions of `sys` do follows MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modsys.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2017 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/obj.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::native::{Native, Step};
use super::report::{class_name, traceback_len, traceback_part};
use crate::attribute::one_or_none;
use crate::exception::{self, text::Cursor, text::write_part_to};
use crate::object::{self, Calls, Stepped};
use crate::ops::Operation;
use crate::{Context, Error, Fault, Later, Value, class, names};

// The slots of `print_exception`: the exception, the stream, which there is
// none of yet, then how far it is.
const STREAM: usize = 1;
const PART: usize = 2;
const OFFSET: usize = 3;
const QUOTE: usize = 4;

pub(crate) static EXIT: Stepped = Stepped {
    name: names::EXIT,
    owner: Value::NULL,
    min: 0,
    max: 1,
    slots: 1,
    step: exit,
    catch: None,
    calls: Calls::NEVER,
};

fn exit(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let argument = match frame.len()? {
        0 => Value::NULL,
        _ => frame.slot(0)?,
    };
    let mut cx = frame.context();
    let args = one_or_none(&mut cx, argument)?;
    let raised = exception::new(cx.heap, object::SYSTEM_EXIT, args)?;
    Err(frame.throw(raised))
}

pub(crate) static PRINT_EXCEPTION: Stepped = Stepped {
    name: names::PRINT_EXCEPTION,
    owner: Value::NULL,
    min: 1,
    max: 2,
    slots: 6,
    step: print_exception,
    catch: None,
    calls: Calls::NEVER,
};

fn number(value: Value) -> Result<usize, Fault> {
    value
        .as_int()
        .and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn writes_itself(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if !class::is_instance(cx.heap, value)? {
        return Ok(false);
    }
    let class = class::of(cx.heap, value)?;
    Ok(class::lookup(cx, class, names::__REPR__)?.is_some())
}

fn print_exception(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            // Any other stream comes with the module `io`.
            if frame.len()? == 2 {
                return Err(frame.context().raise(Error::NotImplemented(Later::Rs82)));
            }
            while frame.len()? < 5 {
                frame.push(small(0)?)?;
            }
            let value = frame.slot(0)?;
            let exception = exception::is_instance(frame.context().heap, value)?;
            frame.set_slot(STREAM, Value::NONE)?;
            match exception {
                true => Step::More(1),
                // MicroPython prints what is no exception with its `repr`.
                false => Step::Operator {
                    operation: Operation::Show,
                    operands: [value, Value::NULL, Value::NULL],
                    then: 3,
                },
            }
        }
        // The traceback, the name of the class and the colon, a part or a piece
        // of one in each step.
        1 => {
            let value = frame.slot(0)?;
            let (at, mut cursor) = (number(frame.slot(PART)?)?, Cursor::default());
            cursor.offset =
                u32::try_from(number(frame.slot(OFFSET)?)?).map_err(|_| Fault::Corrupt)?;
            cursor.quote = u8::try_from(number(frame.slot(QUOTE)?)?).map_err(|_| Fault::Corrupt)?;
            let mut cx = frame.context();
            let lines = traceback_len(cx.heap, value)?;
            // A `__repr__` of a class of the program writes the whole line,
            // as `instance_print` does for an exception that nothing caught.
            if at == lines && writes_itself(&mut cx, value)? {
                return Ok(Step::Operator {
                    operation: Operation::Show,
                    operands: [value, Value::NULL, Value::NULL],
                    then: 3,
                });
            }
            let part = match at.checked_sub(lines) {
                None => traceback_part(cx.heap, value, at)?,
                Some(0) => class_name(cx.heap, value)?,
                Some(1) => exception::text::Part::Lit(b": "),
                Some(_) => return Ok(Step::More(2)),
            };
            let done = write_part_to(&mut cx, part, &mut cursor, Value::NULL)?;
            if done {
                cursor = Cursor::default();
                frame.set_slot(PART, small(at + 1)?)?;
            }
            frame.set_slot(OFFSET, small(cursor.offset as usize)?)?;
            frame.set_slot(QUOTE, small(cursor.quote.into())?)?;
            Step::More(1)
        }
        // The message is that of the arguments, which no `__str__` of the
        // program changes: an exception of the built-in type with them writes
        // it.
        2 => {
            let mut value = frame.slot(0)?;
            let mut cx = frame.context();
            if class::is_instance(cx.heap, value)? {
                let native = class::native(cx.heap, class::of(cx.heap, value)?)?;
                let args = exception::args(&mut cx, value)?;
                value = exception::new(cx.heap, native, args)?;
            }
            // The slot keeps it, and no stream is left to write to.
            frame.set_slot(STREAM, value)?;
            Step::Operator {
                operation: Operation::ShowStr,
                operands: [value, Value::NULL, Value::NULL],
                then: 3,
            }
        }
        3 => {
            frame.pop()?;
            frame.context().host.write(b"\n");
            Step::Done(Value::NONE)
        }
        _ => return Err(Fault::Corrupt),
    })
}

/// `gc.collect()`: the loop of the VM does the collection, piece by piece,
/// before this frame runs again.
pub(crate) static COLLECT: Stepped = Stepped {
    name: names::COLLECT,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 1,
    step: collect,
    catch: None,
    calls: Calls::NEVER,
};

fn collect(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            frame.collect()?;
            Step::More(1)
        }
        _ => Step::Done(Value::NONE),
    })
}

/// Writes `str` of the argument of a `SystemExit` that the host reports, and a
/// new line, for [`Vm::print_system_exit`](crate::Vm::print_system_exit).
pub(crate) static EXIT_MESSAGE: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 2,
    step: exit_message,
    catch: None,
    calls: Calls::ALWAYS,
};

fn exit_message(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::Operator {
            operation: Operation::ShowStr,
            operands: [frame.slot(0)?, Value::NULL, Value::NULL],
            then: 1,
        },
        _ => {
            frame.context().host.write(b"\n");
            Step::Done(Value::NONE)
        }
    })
}
