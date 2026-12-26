//! The native frames of text: the one that goes on with a job, and `bytes()`.

// `bytes()` follows `bytes_make_new`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::native::{Native, Step};
use crate::heap::Kind;
use crate::number_builtins::word;
use crate::object::{self, Stepped};
use crate::ops;
use crate::string::{self, Text, alloc_text, buffer};
use crate::text::{self, Job, Op, SLOTS};
use crate::{Error, Fault, Value, int, names};

/// Finishes a [`Job`] that the instruction, or a built-in, has begun. The
/// slots are what [`Job::save`] writes. An exception from outside is taken
/// between two of its steps.
pub(crate) static TEXT_JOB: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16,
    step: text_job,
    catch: None,
};

fn text_job(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match step_job(frame, 0)? {
        Some(value) => Step::Done(value),
        None => Step::More(0),
    })
}

/// Does a piece of the job in the slots from `at` on. It is saved only when the
/// step went through, so a step that ran out of memory runs again as it was.
pub(super) fn step_job(frame: &mut Native<'_, '_>, at: usize) -> Result<Option<Value>, Fault> {
    let mut slots = [Value::NULL; SLOTS];
    for (n, slot) in slots.iter_mut().enumerate() {
        *slot = frame.slot(at + n)?;
    }
    let mut job = Job::load(&slots)?;
    let done = job.run_step(&mut frame.context())?;
    for (n, value) in job.save()?.into_iter().enumerate() {
        frame.set_slot(at + n, value)?;
    }
    Ok(done)
}

/// Pushes a job onto the slots, behind `NULL`s up to slot `at`, and goes on
/// with the step `then`, which calls [`step_job`].
pub(super) fn push_job(
    frame: &mut Native<'_, '_>,
    job: &Job,
    at: usize,
    then: u8,
) -> Result<Step, Fault> {
    let slots = job.save()?;
    while frame.len()? < at {
        frame.push(Value::NULL)?;
    }
    for value in slots {
        frame.push(value)?;
    }
    Ok(Step::More(then))
}

/// `bytes()`. Slots: up to three arguments and then a job, or the iterable, the
/// position, the block that collects the bytes, their number and an item.
pub(crate) static BYTES: Stepped = Stepped {
    name: names::BYTES,
    owner: Value::NULL,
    min: 0,
    max: 3,
    slots: 3 + SLOTS as u16,
    step: new_bytes,
    catch: None,
};

/// Where the job of [`BYTES`] starts.
const JOB: usize = 3;
/// The room of the block that collects the items at first.
const FIRST_ROOM: usize = 16;

fn small(n: usize) -> Result<Value, Fault> {
    let n = i32::try_from(n).ok().and_then(Value::int);
    n.ok_or(Fault::Corrupt)
}

fn read(value: Value) -> Result<usize, Fault> {
    let n = value.as_int().and_then(|n| usize::try_from(n).ok());
    n.ok_or(Fault::Corrupt)
}

fn new_bytes(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => return bytes_begin(frame),
        1 => match step_job(frame, JOB)? {
            Some(value) => Step::Done(value),
            None => Step::More(1),
        },
        2 => Step::Item { then: 3 },
        _ if frame.exhausted()? => {
            let (made, count) = (frame.slot(2)?, read(frame.slot(3)?)?);
            frame.context().heap.shrink_bytes(made, count)?;
            Step::Done(made)
        }
        _ => {
            collect(frame)?;
            Step::More(2)
        }
    })
}

fn bytes_begin(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.len()?;
    let cx = &mut frame.context();
    if given == 0 {
        return Ok(Step::Done(alloc_text(cx.heap, Kind::Bytes, b"")?));
    }
    let value = frame.slot(0)?;
    let kind = string::text(frame.context().heap, value)?.map(|t| matches!(t, Text::Str(_)));
    match kind {
        Some(false) => return Ok(Step::Done(value)),
        Some(true) => {
            if given < 2 {
                return Err(frame.context().raise(Error::NoEncoding));
            }
            let name = frame.slot(1)?;
            let job = text::encode(&mut frame.context(), value, name)?;
            return push_job(frame, &job, JOB, 1);
        }
        None if given > 1 => return Err(frame.context().raise(Error::WrongArguments)),
        None => {}
    }
    if let Some(len) = value.as_int() {
        let cx = &mut frame.context();
        let Ok(len) = usize::try_from(len) else {
            return Err(cx.raise(Error::Raised(object::VALUE_ERROR)));
        };
        let mut job = Job::new(Op::Zero, Value::NULL, Value::NULL);
        job.v[2] = cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
        return push_job(frame, &job, JOB, 1);
    }
    let cx = &mut frame.context();
    if let Some(len) = buffer(cx.heap, value)?.map(<[u8]>::len) {
        let mut job = Job::new(Op::Fill, value, Value::NULL);
        job.filling(cx, Kind::Bytes, (value, 0, len), len, Value::NULL)?;
        return push_job(frame, &job, JOB, 1);
    }
    ops::check_iterable(cx, value)?;
    let made = cx.heap.alloc_bytes_uninit(Kind::Bytes, FIRST_ROOM)?;
    frame.push(small(0)?)?;
    frame.push(made)?;
    frame.push(small(0)?)?;
    Ok(Step::More(2))
}

/// Puts the item on top into the block, which grows by doubling in one step,
/// as a list does.
fn collect(frame: &mut Native<'_, '_>) -> Result<(), Fault> {
    let (mut made, count, item) = (frame.slot(2)?, read(frame.slot(3)?)?, frame.top()?);
    let cx = &mut frame.context();
    let number = ops::as_number(item).as_int();
    let byte = match number {
        Some(n) => u8::try_from(n).ok(),
        // One that is no machine word is an overflow, as for `mp_obj_get_int`.
        None if int::is_int(cx.heap, item)? => u8::try_from(word(cx, item)?).ok(),
        None => {
            let name = ops::type_name(cx, item)?;
            return Err(cx.raise(Error::CannotConvertInt(name)));
        }
    };
    let Some(byte) = byte else {
        return Err(cx.raise(Error::ByteRange));
    };
    let room = cx.heap.bytes(made)?.len();
    if count >= room {
        let larger = room.checked_mul(2).ok_or(Fault::NoSpace)?;
        let new = cx.heap.alloc_bytes_uninit(Kind::Bytes, larger)?;
        cx.charge(room / 4);
        cx.heap.copy_bytes(made, 0, new, 0, count)?;
        made = new;
    }
    *cx.heap
        .bytes_mut(made)?
        .get_mut(count)
        .ok_or(Fault::Corrupt)? = byte;
    frame.set_slot(2, made)?;
    frame.set_slot(3, small(count + 1)?)?;
    frame.pop()
}
