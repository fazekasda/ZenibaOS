//! What `math` does in a frame of its own: a factorial, which has no bound.

// What it does follows MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modmath.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use super::native::{Native, Step};
use crate::bind::Arg;
use crate::object::{Calls, Stepped};
use crate::ops::Operation;
use crate::{BinaryOp, Error, Fault, Value, names};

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
