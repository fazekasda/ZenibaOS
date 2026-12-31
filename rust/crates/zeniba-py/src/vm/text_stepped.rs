//! The native frames of text: the one that goes on with a job, `bytes()`,
//! `bytearray()`, `extend` and `join`.

// `bytes()` follows `bytes_make_new`, and `join` follows `str_join`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::native::{Native, Step};
use crate::class;
use crate::heap::{Kind, MAX_WORDS};
use crate::number_builtins::word;
use crate::object::{self, Calls, Stepped};
use crate::ops;
use crate::string::{self, Text, alloc_text, buffer};
use crate::text::{self, Job, Op, SLOTS};
use crate::{Context, Error, Fault, Value, bytearray, int, list, memoryview, names};

/// Finishes a [`Job`] that the instruction, or a built-in, has begun. The
/// slots are what [`Job::save`] writes. An exception from outside is taken
/// between two of its steps. A call of [`Vm::interrupt`](crate::Vm::interrupt)
/// starts between two steps only when the operands cannot change, which the VM
/// looks at instead of `calls`.
pub(crate) static TEXT_JOB: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16,
    step: text_job,
    catch: None,
    calls: Calls::NEVER,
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

/// `bytes()` and `bytearray()`. Slots: up to three arguments and then a job,
/// or the iterable, the position, the block that collects the bytes, their
/// number and an item.
const fn constructor(name: Value, step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>) -> Stepped {
    Stepped {
        name,
        owner: Value::NULL,
        min: 0,
        max: 3,
        slots: 3 + SLOTS as u16,
        step,
        catch: None,
        calls: Calls::at(&[2, 3]),
    }
}

pub(crate) static BYTES: Stepped = constructor(names::BYTES, new_bytes);
pub(crate) static BYTEARRAY: Stepped = constructor(names::BYTEARRAY, new_bytearray);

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
    construct(frame, false)
}

fn new_bytearray(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    construct(frame, true)
}

fn construct(frame: &mut Native<'_, '_>, array: bool) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 if array => return bytearray_begin(frame),
        0 => return bytes_begin(frame),
        1 => match step_job(frame, JOB)? {
            Some(value) => Step::Done(value),
            None => Step::More(1),
        },
        2 => Step::Item { then: 3 },
        _ if frame.exhausted()? => {
            let (made, count) = (frame.slot(2)?, read(frame.slot(3)?)?);
            let cx = &mut frame.context();
            cx.heap.shrink_bytes(made, count)?;
            Step::Done(match array {
                true => bytearray::wrap(cx.heap, made)?,
                false => made,
            })
        }
        _ => {
            collect(frame, array)?;
            Step::More(2)
        }
    })
}

/// A job that writes `len` bytes of zeros, or the bytes of `source`, into a
/// new block, which `mutable` makes a `bytearray` of.
fn new_block(
    frame: &mut Native<'_, '_>,
    source: Value,
    len: usize,
    mutable: bool,
) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    let mut job = Job::new(Op::Zero, source, Value::NULL);
    if source.is_null() {
        job.v[2] = cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
    } else {
        job.filling(cx, Kind::Bytes, (source, 0, len), len, Value::NULL)?;
    }
    job.mutable = mutable;
    push_job(frame, &job, JOB, 1)
}

fn bytes_begin(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.len()?;
    if given == 0 {
        let cx = &mut frame.context();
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
        let Ok(len) = usize::try_from(len) else {
            return Err(frame.context().raise(Error::Raised(object::VALUE_ERROR)));
        };
        return new_block(frame, Value::NULL, len, false);
    }
    if let Some(len) = memoryview::source_len(frame.context().heap, value)? {
        return new_block(frame, value, len, false);
    }
    collect_from(frame, value)
}

/// As `bytearray_make_new`: it takes up to three arguments and looks at the
/// first one only, apart from a `str` alone.
fn bytearray_begin(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.len()?;
    if given == 0 {
        return Ok(Step::Done(bytearray::empty(frame.context().heap)?));
    }
    let value = frame.slot(0)?;
    let cx = &mut frame.context();
    if value.as_int().is_some() || int::is_int(cx.heap, value)? {
        // A negative length is a huge one in MicroPython, which no arena holds.
        let len = usize::try_from(word(cx, value)?).map_err(|_| Fault::NoSpace)?;
        return new_block(frame, Value::NULL, len, true);
    }
    if given == 1 && matches!(string::text(cx.heap, value)?, Some(Text::Str(_))) {
        return Err(cx.raise(Error::NoEncoding));
    }
    if let Some(len) = memoryview::source_len(cx.heap, value)? {
        return new_block(frame, value, len, true);
    }
    collect_from(frame, value)
}

/// Starts to collect the items of `iterable`.
fn collect_from(frame: &mut Native<'_, '_>, iterable: Value) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    ops::check_iterable(cx, iterable)?;
    let made = cx.heap.alloc_bytes_uninit(Kind::Bytes, FIRST_ROOM)?;
    // The arguments behind the first one have been looked at.
    while frame.len()? > 1 {
        frame.pop()?;
    }
    frame.push(small(0)?)?;
    frame.push(made)?;
    frame.push(small(0)?)?;
    Ok(Step::More(2))
}

/// Puts the item on top into the block, which grows by doubling in one step,
/// as a list does. A `bytearray` takes the low 8 bits of any `int`.
fn collect(frame: &mut Native<'_, '_>, array: bool) -> Result<(), Fault> {
    let (mut made, count, item) = (frame.slot(2)?, read(frame.slot(3)?)?, frame.top()?);
    let cx = &mut frame.context();
    let byte = match array {
        true => bytearray::low_byte(cx, item)?,
        false => byte_of(cx, item)?,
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

/// The byte of an item of `bytes()`, which has to be one.
fn byte_of(cx: &mut Context<'_, '_>, item: Value) -> Result<u8, Fault> {
    let item = class::native_part(cx.heap, item)?;
    let byte = match ops::as_number(item).as_int() {
        Some(n) => u8::try_from(n).ok(),
        // One that is no machine word is an overflow, as for `mp_obj_get_int`.
        None if int::is_int(cx.heap, item)? => u8::try_from(word(cx, item)?).ok(),
        None => {
            let name = ops::type_name(cx, item)?;
            return Err(cx.raise(Error::CannotConvertInt(name)));
        }
    };
    byte.ok_or_else(|| cx.raise(Error::ByteRange))
}

/// `array.extend(source)`. Slots: the source, its position, the `bytearray`
/// and then an item, or a job.
const fn extend(
    name: Value,
    owner: Value,
    step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
) -> Stepped {
    Stepped {
        name,
        owner,
        min: 2,
        max: 2,
        slots: EXTEND_JOB as u16 + SLOTS as u16,
        step,
        catch: None,
        calls: Calls::at(&[1, 2]),
    }
}

const EXTEND_JOB: usize = 3;

pub(crate) static EXTEND: Stepped = extend(names::EXTEND, object::BYTEARRAY_TYPE, extend_step);
/// `+=`, which gives the `bytearray`.
pub(crate) static INPLACE_EXTEND: Stepped = extend(Value::NULL, Value::NULL, inplace_step);

fn extend_step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extending(frame, bytearray::GIVES_NONE)
}

fn inplace_step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    extending(frame, bytearray::GIVES_TARGET)
}

/// What has a buffer is copied by a job. Other iterables give their items one
/// by one, and those that are in stay if one of them is wrong.
fn extending(frame: &mut Native<'_, '_>, gives: u32) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let (array, source) = (frame.slot(0)?, frame.slot(1)?);
            let cx = &mut frame.context();
            if memoryview::source_len(cx.heap, source)?.is_some() {
                let job = bytearray::extending(cx, array, source, gives)?;
                return push_job(frame, &job, EXTEND_JOB, 3);
            }
            ops::check_iterable(cx, source)?;
            frame.set_slot(0, source)?;
            frame.set_slot(1, small(0)?)?;
            frame.push(array)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        2 if frame.exhausted()? => {
            let array = frame.slot(2)?;
            Step::Done(match gives {
                bytearray::GIVES_TARGET => array,
                _ => Value::NONE,
            })
        }
        2 => {
            let (array, item) = (frame.slot(2)?, frame.top()?);
            let cx = &mut frame.context();
            let byte = bytearray::low_byte(cx, item)?;
            bytearray::append(cx, array, byte)?;
            frame.pop()?;
            Step::More(1)
        }
        _ => match step_job(frame, EXTEND_JOB)? {
            Some(value) => Step::Done(value),
            None => Step::More(3),
        },
    })
}

/// `sep.join(iterable)`. The items go into a list first, so that the iterable
/// may run Python code, and then into a block of the size that they give.
/// Slots: the iterable, its position, the separator, the list, the number of
/// the piece, how far it is, the block, how much of it is written and its
/// size.
const fn join(owner: Value) -> Stepped {
    Stepped {
        name: names::JOIN,
        owner,
        min: 2,
        max: 2,
        slots: 10,
        step: join_step,
        catch: None,
        calls: Calls::at(&[1, 2]),
    }
}

pub(crate) static STR_JOIN: Stepped = join(object::STR_TYPE);
pub(crate) static BYTES_JOIN: Stepped = join(object::BYTES_TYPE);
pub(crate) static BYTEARRAY_JOIN: Stepped = join(object::BYTEARRAY_TYPE);

const ITERABLE: usize = 0;
const SEPARATOR: usize = 2;
const PARTS: usize = 3;
const PIECE: usize = 4;
const WITHIN: usize = 5;
const OUT: usize = 6;
const WRITTEN: usize = 7;
const SIZE: usize = 8;

/// The fuel, in bytes, that looking at one item costs.
const ITEM_COST: usize = 16;

// The largest numbers of `join`: the size, up to the check against the largest
// arena, and the pieces, two for each item of a list that is in it.
const _: () = assert!(MAX_WORDS * 4 <= Value::INT_MAX as usize);

/// The length of an item, which has to be of the kind of the separator.
fn part_len(cx: &mut Context<'_, '_>, separator: Value, part: Value) -> Result<usize, Fault> {
    let str = matches!(string::text(cx.heap, separator)?, Some(Text::Str(_)));
    match string::text(cx.heap, part)? {
        Some(Text::Str(text)) if str => Ok(text.len()),
        Some(Text::Bytes(bytes)) if !str => Ok(bytes.len()),
        None if !str && bytearray::is(cx.heap, part)? => bytearray::len(cx.heap, part),
        _ => Err(cx.raise(Error::JoinItem)),
    }
}

fn join_step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            // The arguments are the separator and the iterable.
            let (separator, iterable) = (frame.slot(0)?, frame.slot(1)?);
            let cx = &mut frame.context();
            ops::check_iterable(cx, iterable)?;
            let parts = list::new_list(cx.heap, &[])?;
            frame.set_slot(ITERABLE, iterable)?;
            frame.set_slot(1, small(0)?)?;
            frame.push(separator)?;
            frame.push(parts)?;
            Step::More(1)
        }
        1 => Step::Item { then: 2 },
        2 if frame.exhausted()? => {
            frame.pop()?;
            for _ in PIECE..=SIZE {
                frame.push(small(0)?)?;
            }
            Step::More(3)
        }
        2 => {
            let (parts, item) = (frame.slot(PARTS)?, frame.top()?);
            let cx = &mut frame.context();
            let cost = list::growth_cost(cx.heap, parts)?;
            list::append(cx.heap, parts, item)?;
            cx.charge(cost);
            frame.pop()?;
            Step::More(1)
        }
        3 => measure(frame)?,
        _ => write(frame)?,
    })
}

/// Adds up the sizes, and allocates the block once they are all seen.
fn measure(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (separator, parts) = (frame.slot(SEPARATOR)?, frame.slot(PARTS)?);
    let (mut index, mut size) = (read(frame.slot(PIECE)?)?, read(frame.slot(SIZE)?)?);
    let cx = &mut frame.context();
    let count = list::len(cx.heap, parts)?;
    let between = buffer(cx.heap, separator)?.ok_or(Fault::Corrupt)?.len();
    let end = count.min(index.saturating_add(text::TEXT_STEP / ITEM_COST));
    cx.charge((end - index) * ITEM_COST / 4);
    while index < end {
        let part = list::get(cx.heap, parts, index)?.ok_or(Fault::Corrupt)?;
        let len = part_len(cx, separator, part)?;
        let len = if index == 0 {
            len
        } else {
            len.checked_add(between).ok_or(Fault::NoSpace)?
        };
        size = size.checked_add(len).ok_or(Fault::NoSpace)?;
        // No arena holds it, and the sum so far has to fit a slot.
        if size > MAX_WORDS * 4 {
            return Err(Fault::NoSpace);
        }
        index += 1;
    }
    if index < count {
        frame.set_slot(PIECE, small(index)?)?;
        frame.set_slot(SIZE, small(size)?)?;
        return Ok(Step::More(3));
    }
    let str = matches!(string::text(cx.heap, separator)?, Some(Text::Str(_)));
    let kind = if str { Kind::Str } else { Kind::Bytes };
    let out = cx.heap.alloc_bytes_uninit(kind, size)?;
    frame.set_slot(PIECE, small(0)?)?;
    frame.set_slot(SIZE, small(size)?)?;
    frame.set_slot(OUT, out)?;
    Ok(Step::More(4))
}

/// Writes the items with the separator between them: piece `2 * n` is item `n`
/// and the odd ones are the separator.
fn write(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (separator, parts) = (frame.slot(SEPARATOR)?, frame.slot(PARTS)?);
    let (mut piece, mut within) = (read(frame.slot(PIECE)?)?, read(frame.slot(WITHIN)?)?);
    let (out, mut written) = (frame.slot(OUT)?, read(frame.slot(WRITTEN)?)?);
    let cx = &mut frame.context();
    let pieces = list::len(cx.heap, parts)?
        .saturating_mul(2)
        .saturating_sub(1);
    let mut budget = text::TEXT_STEP;
    while piece < pieces && budget > 0 {
        let source = match piece % 2 {
            0 => list::get(cx.heap, parts, piece / 2)?.ok_or(Fault::Corrupt)?,
            _ => separator,
        };
        let len = buffer(cx.heap, source)?.ok_or(Fault::Corrupt)?.len();
        let count = len.saturating_sub(within).min(budget);
        text::copy(cx.heap, source, within, out, written, count)?;
        written += count;
        within += count;
        budget = budget.saturating_sub(count.max(ITEM_COST));
        if within >= len {
            piece += 1;
            within = 0;
        }
    }
    cx.charge((text::TEXT_STEP - budget) / 4);
    if piece >= pieces {
        // A `bytearray` joins into one.
        let value = match bytearray::is(cx.heap, separator)? {
            true => bytearray::wrap(cx.heap, out)?,
            false => text::shared(cx, out)?,
        };
        return Ok(Step::Done(value));
    }
    frame.set_slot(PIECE, small(piece)?)?;
    frame.set_slot(WITHIN, small(within)?)?;
    frame.set_slot(WRITTEN, small(written)?)?;
    Ok(Step::More(4))
}
