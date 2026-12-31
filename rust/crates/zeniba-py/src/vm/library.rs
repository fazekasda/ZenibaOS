//! What `math` and `random` do in frames of their own: a factorial, which has
//! no bound, and a choice, which asks the sequence.

// What the two functions do follows MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modmath.c, MIT.
// Copyright (c) 2013-2017 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/extmod/modrandom.c, MIT.
// Copyright (c) 2016 Paul Sokolovsky

use super::native::{Native, Step};
use crate::bind::Arg;
use crate::object::{self, Calls, Stepped};
use crate::ops::Operation;
use crate::{BinaryOp, Error, Fault, Value, int, names, random};

// The slots of `factorial`: what is left to multiply, then the product.
const LEFT: usize = 0;
const PRODUCT: usize = 1;

pub(crate) static FACTORIAL: Stepped = Stepped {
    name: names::required("factorial"),
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 3,
    step: factorial,
    catch: None,
    calls: Calls::NEVER,
};

fn small(n: i32) -> Result<Value, Fault> {
    Value::int(n).ok_or(Fault::Corrupt)
}

fn factorial(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let given = frame.slot(LEFT)?;
            let mut cx = frame.context();
            let n = <i32 as Arg>::take(&mut cx, given)?;
            if n < 0 {
                return Err(cx.raise(Error::NegativeFactorial));
            }
            // A product of so many factors fits no heap.
            if Value::int(n).is_none() {
                return Err(cx.raise(Error::MemoryError));
            }
            frame.set_slot(LEFT, small(n)?)?;
            frame.push(small(1)?)?;
            Step::More(1)
        }
        1 => match frame.slot(LEFT)?.as_int() {
            Some(n) if n > 1 => {
                frame.interruptible()?;
                Step::Operator {
                    operation: Operation::Binary(BinaryOp::Multiply),
                    operands: [frame.slot(PRODUCT)?, small(n)?, Value::NULL],
                    then: 2,
                }
            }
            _ => Step::Done(frame.slot(PRODUCT)?),
        },
        2 => {
            let product = frame.top()?;
            frame.pop()?;
            frame.set_slot(PRODUCT, product)?;
            let n = frame.slot(LEFT)?.as_int().ok_or(Fault::Corrupt)?;
            frame.set_slot(LEFT, small(n - 1)?)?;
            Step::More(1)
        }
        _ => return Err(Fault::Corrupt),
    })
}

// The first slots of `choice`: what is called, then the sequence. A step
// that runs out of heap runs again, so none changes a slot before it
// allocates, or before what it asks of the program.
pub(crate) static CHOICE: Stepped = Stepped {
    name: names::required("choice"),
    owner: Value::NULL,
    min: 1,
    max: 1,
    // The two, their copies for the call and what it gives.
    slots: 5,
    step: choice,
    catch: None,
    calls: Calls::ALWAYS,
};

fn choice(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let sequence = frame.slot(0)?;
            frame.push(sequence)?;
            frame.set_slot(0, object::LEN)?;
            Step::More(1)
        }
        1 => Step::Call {
            arguments: 1,
            then: 2,
        },
        2 => {
            let length = frame.top()?;
            let mut cx = frame.context();
            let length = <i32 as Arg>::take(&mut cx, length)?;
            let Ok(length @ 1..) = u32::try_from(length) else {
                return Err(cx.raise(Error::Raised(object::INDEX_ERROR)));
            };
            let at = random::below(&mut cx, length, |cx, at| int::from_u64(cx.heap, at.into()))?;
            // In the place of the length, which cannot fail.
            frame.pop()?;
            frame.push(at)?;
            Step::More(3)
        }
        3 => Step::Operator {
            operation: Operation::Item,
            operands: [frame.slot(1)?, frame.top()?, Value::NULL],
            then: 4,
        },
        4 => Step::Done(frame.top()?),
        _ => return Err(Fault::Corrupt),
    })
}
