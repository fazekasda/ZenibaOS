//! What `repr` writes for a value, to the host or into a `bytearray`.
//!
//! A frame writes one value and asks for another frame for each value in it
//! that is not a scalar, so nothing recurses and the frame table bounds the
//! depth. A step writes one piece, then moves on. So a step that finds no
//! room for its piece runs again and writes nothing twice.

// The brackets and separators are those of `objlist.c`, `objtuple.c`,
// `objdict.c`, `objset.c`, `objrange.c`, `objslice.c` and `objexcept.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/obj.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::compare::{item, read, reserve, small};
use super::native::{Native, Step};
use super::number_stepped::step_to_str;
use crate::dict_methods::view;
use crate::exception::text::{self, Cursor, ERRNO_PARTS, Part, Shown, Spent, write_part_to};
use crate::heap::Kind;
use crate::int::{self, Begun, Style, TO_STR_SLOTS};
use crate::object::{self, Calls, Object, Stepped, static_object};
use crate::ops::{self, Operation};
use crate::string::{self, buffer};
use crate::{
    Context, Error, Fault, Later, Value, class, code, dict, exception, handle, module, names, range,
};

/// The bytes of a long integer that one step writes.
const PIECE: usize = 256;

// The slots of [`WRITE`]. The arguments are the value and the sink: a
// `bytearray`, `NULL` for the host, or [`PRINTED`].
const SINK: usize = 1;
/// What is next: 0 for the opening, then `2n + 1` for what stands before item
/// `n` and `2n + 2` for the item.
const AT: usize = 2;
/// The position in a table after the entry in hand.
const POSITION: usize = 3;
const ITEM: usize = 4;
/// The value that belongs to the key in hand.
const PAIRED: usize = 5;
const OFFSET: usize = 6;
const QUOTE: usize = 7;
const JOB: usize = 8;
const TEXT: usize = JOB + TO_STR_SLOTS;
const SLOTS: usize = TEXT + 1;
/// The block that the `bytearray` moves into and how much of it is filled,
/// while it grows (see [`bytearray::grow`](crate::bytearray::grow)). The job
/// of a long integer is over when anything is written.
const LARGER: usize = JOB;
const MOVED: usize = JOB + 1;
const _: () = assert!(TO_STR_SLOTS >= 2);
/// Added to the number of a step while the `bytearray` grows before it runs
/// again.
const GROWING: u8 = 16;

/// The sink of what `print` writes to the host. Unlike a report, it can be
/// stopped in the middle.
pub(crate) const PRINTED: Value = Value::NONE;

fn to_host(sink: Value) -> bool {
    sink.is_null() || sink == PRINTED
}

/// Runs a step of a writer. It takes a stop first, and it makes room in a
/// long `bytearray` over several steps.
///
/// A step that writes changes nothing before the writing, so it can run again
/// after the growth, as after [`Fault::NoSpace`].
fn writing(
    frame: &mut Native<'_, '_>,
    body: fn(&mut Native<'_, '_>, u8) -> Result<Step, Fault>,
) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step == 0 {
        return body(frame, step);
    }
    let sink = frame.slot(SINK)?;
    // A long text takes many steps and no jump, so a stop is taken here. Not
    // for a report, which has to come out whole.
    if !sink.is_null() {
        frame.interruptible()?;
    }
    if let Some(again) = step.checked_sub(GROWING) {
        let (larger, done) = (frame.slot(LARGER)?, read(frame.slot(MOVED)?)?);
        return Ok(
            match crate::bytearray::grow(&mut frame.context(), sink, larger, done)? {
                Some(done) => {
                    frame.set_slot(MOVED, small(done)?)?;
                    Step::More(step)
                }
                None => {
                    frame.set_slot(LARGER, Value::NULL)?;
                    Step::More(again)
                }
            },
        );
    }
    match body(frame, step) {
        Err(Fault::Grow(end)) => {
            let larger = crate::bytearray::larger(&mut frame.context(), end as usize)?;
            frame.set_slot(LARGER, larger)?;
            frame.set_slot(MOVED, small(0)?)?;
            Ok(Step::More(step + GROWING))
        }
        done => done,
    }
}

pub(crate) static WRITE: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16 + 2,
    step: write,
    catch: None,
    calls: Calls::ALWAYS,
};

/// Calls a `__str__` or `__repr__`. Slots: the function, what it is bound to
/// or `NULL`, and room for the call.
pub(crate) static TEXT_CALL: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 5,
    step: text_call,
    catch: None,
    calls: Calls::NEVER,
};

fn text_call(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::Call {
            arguments: usize::from(!frame.slot(1)?.is_null()),
            then: 1,
        },
        _ => Step::Done(frame.top()?),
    })
}

/// Asks for the call of a `__str__` or `__repr__`, whose result the step
/// `then` finds on top.
fn invoke(function: Value, receiver: Value, then: u8) -> Step {
    Step::Operator {
        operation: Operation::Invoke,
        operands: [function, receiver, Value::NULL],
        then,
    }
}

/// Whether `value` is written by a frame only.
pub(crate) fn needs(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if value == Value::EMPTY_TUPLE {
        return Ok(true);
    }
    if let Some(Object::Type(_) | Object::Function(_) | Object::Stepped(_) | Object::Text(_)) =
        static_object(value)
    {
        return Ok(true);
    }
    Ok(value.is_reference()
        && matches!(
            cx.heap.kind(value)?,
            Kind::List
                | Kind::Module
                | Kind::Property
                | Kind::StaticMethod
                | Kind::ClassMethod
                | Kind::Super
                | Kind::Tuple
                | Kind::Dict
                | Kind::Set
                | Kind::FrozenSet
                | Kind::Range
                | Kind::Slice
                | Kind::Exception
                | Kind::View
                | Kind::Class
                | Kind::Instance
                | Kind::CodeObject
                | Kind::Function
                | Kind::Closure
                | Kind::BoundMethod
                | Kind::Iterator
                | Kind::Adapter
                | Kind::Generator
        ))
}

/// The most pieces of an [`Description`].
const PIECES: usize = 5;

/// What `repr` writes of a value without content of its own, in pieces.
type Description = [Option<Part>; PIECES];

/// The text of a class, an instance, a function or an iterator
/// (`instance_print`, `type_print`, `fun_bc_print` of MicroPython), `None` for
/// other values. The address is the value itself, which no other live object
/// has.
fn description(cx: &mut Context<'_, '_>, value: Value) -> Result<Option<Description>, Fault> {
    let address = Part::Address(value.bits());
    let kind = match value.is_reference() {
        true => Some(cx.heap.kind(value)?),
        false => None,
    };
    let parts = match kind {
        Some(Kind::Class) => {
            let name = Part::Text(class::name(cx.heap, value)?);
            [
                Some(Part::Lit(b"<class '")),
                Some(name),
                Some(Part::Lit(b"'>")),
                None,
                None,
            ]
        }
        // A plain `object()` shows no address.
        Some(Kind::Instance) if class::of(cx.heap, value)? == object::OBJECT_TYPE => {
            named(names::OBJECT)
        }
        Some(Kind::Instance) => {
            let name = Part::Text(ops::type_name(cx, value)?);
            [
                Some(Part::Lit(b"<")),
                Some(name),
                Some(Part::Lit(b" object at ")),
                Some(address),
                Some(Part::Lit(b">")),
            ]
        }
        Some(Kind::Function) => {
            let code = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
            let name = Part::Text(code::read(cx.heap, code)?.name(cx.heap)?);
            [
                Some(Part::Lit(b"<function ")),
                Some(name),
                Some(Part::Lit(b" at 0x")),
                Some(address),
                Some(Part::Lit(b">")),
            ]
        }
        Some(Kind::Generator) => {
            let code = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
            let name = Part::Text(code::read(cx.heap, code)?.name(cx.heap)?);
            [
                Some(Part::Lit(b"<generator object '")),
                Some(name),
                Some(Part::Lit(b"' at ")),
                Some(address),
                Some(Part::Lit(b">")),
            ]
        }
        Some(Kind::Property | Kind::StaticMethod | Kind::ClassMethod) => {
            named(ops::type_name(cx, value)?)
        }
        Some(Kind::Closure | Kind::BoundMethod | Kind::Iterator | Kind::Adapter) => {
            named(ops::type_name(cx, value)?)
        }
        Some(Kind::CodeObject) => named(names::CODE),
        Some(Kind::Module) => module_description(cx, value)?,
        _ => match static_object(value) {
            Some(Object::Type(class)) => [
                Some(Part::Lit(b"<class '")),
                Some(Part::Text(class.name)),
                Some(Part::Lit(b"'>")),
                None,
                None,
            ],
            Some(Object::Function(_) | Object::Stepped(_) | Object::Text(_)) => {
                named(names::FUNCTION)
            }
            _ => return Ok(None),
        },
    };
    Ok(Some(parts))
}

/// `module_print`: the name and, for a module of a file, where it is from.
fn module_description(cx: &mut Context<'_, '_>, value: Value) -> Result<Description, Fault> {
    let globals = module::globals_of(cx.heap, value)?.ok_or(Fault::Corrupt)?;
    let text = |name| match dict::get(cx.heap, globals, name)? {
        Some(value) if string::text(cx.heap, value)?.is_some() => {
            Ok::<_, Fault>(Some(Part::Text(value)))
        }
        _ => Ok(None),
    };
    let name = text(names::__NAME__)?.unwrap_or(Part::Lit(b""));
    let start = Some(Part::Lit(b"<module '"));
    Ok(match text(names::__FILE__)? {
        Some(file) => [
            start,
            Some(name),
            Some(Part::Lit(b"' from '")),
            Some(file),
            Some(Part::Lit(b"'>")),
        ],
        None => [start, Some(name), Some(Part::Lit(b"'>")), None, None],
    })
}

fn named(name: Value) -> Description {
    [
        Some(Part::Lit(b"<")),
        Some(Part::Text(name)),
        Some(Part::Lit(b">")),
        None,
        None,
    ]
}

/// Writes the next piece of a description. `at` counts the pieces.
fn describe(frame: &mut Native<'_, '_>, parts: Description, at: usize) -> Result<Step, Fault> {
    let Some(part) = parts.get(at).copied().flatten() else {
        return Ok(Step::Done(Value::NONE));
    };
    if put(frame, part)? {
        frame.set_slot(AT, small(at + 1)?)?;
    }
    Ok(Step::More(1))
}

/// What `str`, or `repr` without `str_mode`, writes in place of a value: the
/// built-in part of an instance, unless its class has a method that writes it.
pub(crate) fn shown_as(
    cx: &mut Context<'_, '_>,
    value: Value,
    str_mode: bool,
) -> Result<Value, Fault> {
    let part = class::native_part(cx.heap, value)?;
    if part == value || class::text_method(cx, value, str_mode)?.is_some() {
        return Ok(value);
    }
    Ok(part)
}

/// What a frame has to write for `str(value)`, and with which operation,
/// `None` if `str` needs none.
pub(crate) fn str_target(
    cx: &mut Context<'_, '_>,
    value: Value,
) -> Result<Option<(Operation, Value)>, Fault> {
    str_target_within(cx, value, &mut Spent::default())
}

/// [`str_target`] for a scan over several values, which share what a scan may
/// use (see [`text::shown_within`]).
pub(crate) fn str_target_within(
    cx: &mut Context<'_, '_>,
    value: Value,
    spent: &mut Spent,
) -> Result<Option<(Operation, Value)>, Fault> {
    let value = shown_as(cx, value, true)?;
    if !needs(cx, value)? {
        return Ok(None);
    }
    if class::text_method(cx, value, true)?.is_some() {
        return Ok(Some((Operation::ShowStr, value)));
    }
    if !exception::is_instance(cx.heap, value)? {
        return Ok(Some((Operation::Show, value)));
    }
    // A writer of a longer chain starts at `value` again, so that it counts
    // each link once.
    Ok(match text::shown_within(cx, value, true, spent)?.0 {
        Shown::Further(_) => Some((Operation::ShowStr, value)),
        Shown::One(only) if class::text_method(cx, only, true)?.is_some() => {
            Some((Operation::ShowStr, value))
        }
        Shown::One(only) if nested(cx, only)? => Some((Operation::Show, only)),
        Shown::One(only) if long_text(cx, only)? => Some((Operation::ShowStr, value)),
        Shown::Tuple(args) => Some((Operation::Show, args)),
        Shown::Message(error) if text::is_long_message(cx, error)? => {
            Some((Operation::ShowStr, value))
        }
        Shown::Errno(args, _) => match cx.heap.values(args)?.get(1) {
            Some(second) if nested(cx, second)? || long_text(cx, second)? => {
                Some((Operation::ShowStr, value))
            }
            _ => None,
        },
        _ => None,
    })
}

/// A `str`, `bytes` or `bytearray` of more bytes than this is written in
/// pieces.
const SHORT_TEXT: usize = 1024;

fn long_text(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(buffer(cx.heap, value)?.is_some_and(|bytes| bytes.len() > SHORT_TEXT))
}

/// Writes `str` of a value. Its arguments are those of [`WRITE`].
///
/// Slot 0 holds what is in hand. For an exception it is replaced by what that
/// one shows, so a chain of them needs one frame. [`POSITION`] counts the links
/// that have been followed, as a chain can be a ring. A `__str__` or
/// `__repr__` of a class of the program is called.
pub(crate) static WRITE_STR: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16 + 2,
    step: write_str,
    catch: None,
    calls: Calls::ALWAYS,
};

// What [`AT`] says for [`WRITE_STR`]: a value to look at, then `n + 1` for part
// `n` of an `OSError` with an error number, whose arguments are in slot 0, then
// a value to write in pieces, then `IN_MESSAGE + n` for part `n` of the message
// of the exception in slot 0.
const LOOK: usize = 0;
const IN_PIECES: usize = ERRNO_PARTS + 1;
const IN_MESSAGE: usize = IN_PIECES + 1;

fn write_str(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    writing(frame, write_str_step)
}

fn write_str_step(frame: &mut Native<'_, '_>, step: u8) -> Result<Step, Fault> {
    Ok(match step {
        0 => {
            reserve(frame, SLOTS)?;
            for slot in [AT, POSITION, OFFSET, QUOTE] {
                frame.set_slot(slot, small(0)?)?;
            }
            Step::More(1)
        }
        1 => {
            reserve(frame, SLOTS)?;
            str_piece(frame)?
        }
        // What `__str__` or `__repr__` gave. One that is no `str` can ask for
        // itself again, so it gets a frame of its own.
        3 => {
            let made = frame.top()?;
            reserve(frame, SLOTS)?;
            if nested(&frame.context(), made)? {
                // Asked for in a later step: the slot keeps the value.
                frame.set_slot(ITEM, made)?;
                return Ok(Step::More(4));
            }
            frame.set_slot(0, made)?;
            frame.set_slot(AT, small(IN_PIECES)?)?;
            Step::More(1)
        }
        4 => show_str(frame, frame.slot(ITEM)?, 2)?,
        _ => Step::Done(Value::NONE),
    })
}

fn str_piece(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(0)?;
    let value = shown_as(&mut frame.context(), value, true)?;
    match read(frame.slot(AT)?)? {
        LOOK => {
            if let Some((function, receiver)) =
                class::text_method(&mut frame.context(), value, true)?
            {
                return Ok(invoke(function, receiver, 3));
            }
            if exception::is_instance(frame.context().heap, value)? {
                return look(frame, value);
            }
            if nested(&frame.context(), value)? {
                return show(frame, value, 2);
            }
            frame.set_slot(AT, small(IN_PIECES)?)?;
            Ok(Step::More(1))
        }
        IN_PIECES => {
            // A `str` is written as it is.
            let cx = &frame.context();
            let done = match string::text(cx.heap, value)? {
                Some(string::Text::Str(_)) => put(frame, Part::Text(value))?,
                _ => scalar(frame, value)?,
            };
            Ok(match done {
                true => Step::Done(Value::NONE),
                false => Step::More(1),
            })
        }
        at if at < IN_PIECES => errno_part(frame, value, at - 1),
        at => message_part(frame, value, at - IN_MESSAGE),
    }
}

/// Takes the next link of an exception.
fn look(frame: &mut Native<'_, '_>, value: Value) -> Result<Step, Fault> {
    let mut spent = Spent::default();
    let (shown, last) = text::shown_within(&mut frame.context(), value, true, &mut spent)?;
    let links = count_links(frame, spent.links)?;
    // A tuple has a frame of its own, and asking for one can be repeated.
    if !matches!(shown, Shown::Tuple(_)) {
        frame.set_slot(POSITION, links)?;
    }
    Ok(match shown {
        Shown::Nothing => Step::Done(Value::NONE),
        Shown::Further(next) | Shown::One(next) => {
            frame.set_slot(0, next)?;
            Step::More(1)
        }
        Shown::Tuple(args) => return show(frame, args, 2),
        Shown::Errno(args, _) => {
            frame.set_slot(0, args)?;
            frame.set_slot(AT, small(1)?)?;
            Step::More(1)
        }
        // A name in a message can be as long as the program likes.
        Shown::Message(_) => {
            frame.set_slot(0, last)?;
            frame.set_slot(AT, small(IN_MESSAGE)?)?;
            Step::More(1)
        }
    })
}

/// The links that [`WRITE_STR`] has followed with these. Ends a ring as
/// MicroPython does, whose recursion goes too deep.
fn count_links(frame: &mut Native<'_, '_>, links: usize) -> Result<Value, Fault> {
    let total = read(frame.slot(POSITION)?)?.saturating_add(links);
    if total > text::MAX_CHAIN {
        return Err(frame.context().raise(Error::Recursion));
    }
    small(total)
}

/// Writes a piece of part `n` of the message of an exception.
fn message_part(frame: &mut Native<'_, '_>, exception: Value, n: usize) -> Result<Step, Fault> {
    let cx = &mut frame.context();
    let shown = text::shown(cx, exception, false)?;
    let Some(part) = text::part(cx, shown, n)? else {
        return Ok(Step::Done(Value::NONE));
    };
    if put(frame, part)? {
        frame.set_slot(AT, small(IN_MESSAGE + n + 1)?)?;
    }
    Ok(Step::More(1))
}

/// Writes part `n` of `[Errno 2] ENOENT: `, after which comes the second
/// argument.
fn errno_part(frame: &mut Native<'_, '_>, args: Value, n: usize) -> Result<Step, Fault> {
    let sink = frame.slot(SINK)?;
    let cx = &mut frame.context();
    let name = text::errno_name(cx, args)?.ok_or(Fault::Corrupt)?;
    let second = cx.heap.values(args)?.get(1);
    let Some(part) = text::part(cx, Shown::Errno(args, name), n)? else {
        return Ok(Step::Done(Value::NONE));
    };
    // Each of these is short, so one call writes it whole.
    let mut cursor = Cursor::default();
    while !write_part_to(cx, part, &mut cursor, sink)? {}
    if n + 1 < ERRNO_PARTS {
        frame.set_slot(AT, small(n + 2)?)?;
    } else {
        let second = second.ok_or(Fault::Corrupt)?;
        // As the report, only an exception is a link of the chain.
        if exception::is_instance(frame.context().heap, second)? {
            let links = count_links(frame, 1)?;
            frame.set_slot(POSITION, links)?;
        }
        frame.set_slot(0, second)?;
        frame.set_slot(AT, small(LOOK)?)?;
    }
    Ok(Step::More(1))
}

/// Writes bytes to the sink, all of them or nothing.
pub(crate) fn emit(cx: &mut Context<'_, '_>, sink: Value, bytes: &[u8]) -> Result<(), Fault> {
    if to_host(sink) {
        cx.host.write(bytes);
        return Ok(());
    }
    crate::bytearray::extend_in_steps(cx, sink, bytes)
}

/// Writes the next piece of a part, with the cursor in the slots. `true`
/// when it is all written.
fn put(frame: &mut Native<'_, '_>, part: Part) -> Result<bool, Fault> {
    let sink = frame.slot(SINK)?;
    let mut cursor = Cursor {
        offset: u32::try_from(read(frame.slot(OFFSET)?)?).map_err(|_| Fault::Corrupt)?,
        quote: u8::try_from(read(frame.slot(QUOTE)?)?).map_err(|_| Fault::Corrupt)?,
    };
    let done = write_part_to(&mut frame.context(), part, &mut cursor, sink)?;
    let (offset, quote) = match done {
        true => (0, 0),
        false => (cursor.offset as usize, usize::from(cursor.quote)),
    };
    frame.set_slot(OFFSET, small(offset)?)?;
    frame.set_slot(QUOTE, small(quote)?)?;
    Ok(done)
}

/// The bytes of static parts that one step writes.
const STATIC_PIECE: usize = 64;

/// [`put`] for a text of static parts, such as `<module 'sys'>`. It takes no
/// heap space, so a report can write it when the heap is full.
fn put_static(frame: &mut Native<'_, '_>, parts: [&[u8]; 3]) -> Result<bool, Fault> {
    let done = read(frame.slot(OFFSET)?)?;
    let mut piece = [0; STATIC_PIECE];
    let mut len = 0;
    let rest = parts.iter().copied().flatten().skip(done);
    for (target, &byte) in piece.iter_mut().zip(rest) {
        *target = byte;
        len += 1;
    }
    let total: usize = parts.iter().map(|part| part.len()).sum();
    let last = done + len >= total;
    let sink = frame.slot(SINK)?;
    let cx = &mut frame.context();
    cx.charge(STATIC_PIECE / 4);
    emit(cx, sink, piece.get(..len).ok_or(Fault::Corrupt)?)?;
    frame.set_slot(OFFSET, small(if last { 0 } else { done + len })?)?;
    Ok(last)
}

/// Writes a piece of a scalar. `true` when it is all written.
fn scalar(frame: &mut Native<'_, '_>, value: Value) -> Result<bool, Fault> {
    let cx = &mut frame.context();
    if module::is_module(value) {
        let parts = module::shown(cx, value)?;
        return put_static(frame, parts);
    }
    if handle::is(cx.heap, value)? {
        let parts = handle::shown(cx, value)?;
        return put_static(frame, parts);
    }
    let part = text::repr(cx, value)?;
    if part == Part::Unprintable {
        return ops::not_yet(cx, Later::Rs13);
    }
    put(frame, part)
}

/// Whether a value in a container gets a frame of its own.
fn nested(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(needs(cx, value)? || int::is_long(cx.heap, value)?)
}

fn literal(frame: &mut Native<'_, '_>, bytes: &[u8]) -> Result<(), Fault> {
    let sink = frame.slot(SINK)?;
    emit(&mut frame.context(), sink, bytes)
}

fn show(frame: &mut Native<'_, '_>, value: Value, then: u8) -> Result<Step, Fault> {
    Ok(Step::Operator {
        operation: Operation::Show,
        operands: [value, frame.slot(SINK)?, Value::NULL],
        then,
    })
}

fn show_str(frame: &mut Native<'_, '_>, value: Value, then: u8) -> Result<Step, Fault> {
    Ok(Step::Operator {
        operation: Operation::ShowStr,
        operands: [value, frame.slot(SINK)?, Value::NULL],
        then,
    })
}

fn write(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    writing(frame, write_step)
}

fn write_step(frame: &mut Native<'_, '_>, step: u8) -> Result<Step, Fault> {
    Ok(match step {
        0 => {
            reserve(frame, SLOTS)?;
            for slot in [AT, POSITION, OFFSET, QUOTE] {
                frame.set_slot(slot, small(0)?)?;
            }
            Step::More(1)
        }
        1 => {
            reserve(frame, SLOTS)?;
            piece(frame)?
        }
        // A frame has written a value in this one.
        2 => {
            let at = read(frame.slot(AT)?)?;
            frame.set_slot(AT, small(at + 1)?)?;
            Step::More(1)
        }
        3 => match step_to_str(frame, JOB)? {
            Some(made) => {
                frame.set_slot(TEXT, made)?;
                Step::More(4)
            }
            None => Step::More(3),
        },
        4 => long_digits(frame)?,
        // What `__repr__` gave. What is no `str` is written as `str` writes it.
        5 => {
            let made = frame.top()?;
            frame.pop()?;
            frame.set_slot(ITEM, made)?;
            match string::text(frame.context().heap, made)? {
                Some(string::Text::Str(_)) => Step::More(6),
                _ => Step::More(8),
            }
        }
        8 => show_str(frame, frame.slot(ITEM)?, 7)?,
        6 => {
            let made = frame.slot(ITEM)?;
            match put(frame, Part::Text(made))? {
                true => Step::Done(Value::NONE),
                false => Step::More(6),
            }
        }
        _ => Step::Done(Value::NONE),
    })
}

/// The digits of a long integer, in pieces.
fn long_digits(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let done = read(frame.slot(OFFSET)?)?;
    let (made, sink) = (frame.slot(TEXT)?, frame.slot(SINK)?);
    let mut piece = [0; PIECE];
    let cx = &mut frame.context();
    cx.charge(PIECE / 4);
    let digits = buffer(cx.heap, made)?.ok_or(Fault::Corrupt)?;
    let rest = digits.get(done..).ok_or(Fault::Corrupt)?;
    let len = rest.len().min(PIECE);
    let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(rest.get(..len).ok_or(Fault::Corrupt)?);
    let last = len == rest.len();
    emit(cx, sink, target)?;
    if last {
        return Ok(Step::Done(Value::NONE));
    }
    frame.set_slot(OFFSET, small(done + len)?)?;
    Ok(Step::More(4))
}

/// Writes the next piece.
fn piece(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(0)?;
    let at = read(frame.slot(AT)?)?;
    if at == 0
        && let Some((function, receiver)) = class::text_method(&mut frame.context(), value, false)?
    {
        return Ok(invoke(function, receiver, 5));
    }
    // An instance of a class with a built-in base and no `__repr__`.
    let value = class::native_part(frame.context().heap, value)?;
    if value != frame.slot(0)? {
        frame.set_slot(0, value)?;
        return Ok(Step::More(1));
    }
    if let Some(parts) = description(&mut frame.context(), value)? {
        return describe(frame, parts, at);
    }
    let kind = match value {
        Value::EMPTY_TUPLE => Kind::Tuple,
        _ if value.is_reference() => frame.context().heap.kind(value)?,
        _ => Kind::Float,
    };
    let opening: &[u8] = match kind {
        Kind::List => b"[",
        Kind::Tuple => b"(",
        Kind::Dict | Kind::Set => b"{",
        Kind::FrozenSet => b"frozenset({",
        Kind::View => view::opening(frame.context().heap, value)?,
        Kind::Range => b"range(",
        Kind::Slice => b"slice(",
        Kind::Exception => return exception_piece(frame, value, at),
        Kind::Super => return super_piece(frame, value, at),
        Kind::BigInt if int::is_long(frame.context().heap, value)? => {
            return begin_long(frame, value);
        }
        _ => {
            return Ok(match scalar(frame, value)? {
                true => Step::Done(Value::NONE),
                false => Step::More(1),
            });
        }
    };
    if at == 0 {
        if matches!(kind, Kind::Set | Kind::FrozenSet) {
            let cx = &frame.context();
            if ops::types::set_keys(cx, value).and_then(|keys| dict::len(cx.heap, keys))? == 0 {
                let empty: &[u8] = match kind {
                    Kind::Set => b"set()",
                    _ => b"frozenset()",
                };
                literal(frame, empty)?;
                return Ok(Step::Done(Value::NONE));
            }
        }
        literal(frame, opening)?;
        frame.set_slot(AT, small(1)?)?;
        return Ok(Step::More(1));
    }
    let n = (at - 1) / 2;
    if at % 2 == 1 {
        return before_item(frame, value, kind, n);
    }
    let next = frame.slot(ITEM)?;
    if frame.slot(OFFSET)?.as_int() == Some(0) && nested(&frame.context(), next)? {
        return show(frame, next, 2);
    }
    if scalar(frame, next)? {
        frame.set_slot(AT, small(at + 1)?)?;
    }
    Ok(Step::More(1))
}

/// The entries of a dictionary that one step passes over to find the next one.
const PASSED: usize = 1024;

/// Fetches item `n` and writes what stands before it, or writes the closing
/// if there is none.
fn before_item(
    frame: &mut Native<'_, '_>,
    value: Value,
    kind: Kind,
    n: usize,
) -> Result<Step, Fault> {
    let comma: &[u8] = if n == 0 { b"" } else { b", " };
    let mut position = read(frame.slot(POSITION)?)?;
    let mut paired = frame.slot(PAIRED)?;
    let mut separator = comma;
    // A dictionary can have any number of deleted entries, so one step passes
    // over some and then comes again.
    let keys = match kind {
        Kind::Set | Kind::FrozenSet => Some(ops::types::set_keys(&frame.context(), value)?),
        Kind::Dict if n % 2 == 0 => Some(value),
        Kind::View => Some(view::dictionary(frame.context().heap, value)?),
        _ => None,
    };
    if let Some(keys) = keys {
        let mut cx = frame.context();
        let end = position.saturating_add(PASSED);
        let found = dict::next_entry_before(cx.heap, keys, position, end)?;
        let used = dict::used(cx.heap, keys)?;
        let passed = match found {
            Some((after, ..)) => after.saturating_sub(position + 1),
            None => end.min(used).saturating_sub(position),
        };
        // Three words of each entry.
        cx.charge(passed * 3);
        if found.is_none() && end < used {
            frame.set_slot(POSITION, small(end)?)?;
            return Ok(Step::More(1));
        }
    }
    let next = match kind {
        Kind::List | Kind::Tuple => item(frame, value, n)?,
        Kind::View => {
            let cx = &mut frame.context();
            let found = view::next(cx.heap, value, position)?;
            found.map(|(next, after)| {
                position = after;
                next
            })
        }
        Kind::Slice => frame.context().heap.values(value)?.get(n),
        Kind::Range => {
            let cx = &frame.context();
            let [start, stop, step] = range::parts(cx.heap, value)?;
            let shown = [Some(start), Some(stop), (step != 1).then_some(step)];
            match shown.get(n).copied().flatten() {
                Some(part) => Some(Value::int(part).ok_or(Fault::Corrupt)?),
                None => None,
            }
        }
        // The key and the value of an entry are two items.
        Kind::Dict if n % 2 == 1 => {
            separator = b": ";
            Some(paired)
        }
        _ => {
            let cx = &frame.context();
            let keys = match kind {
                Kind::Set | Kind::FrozenSet => ops::types::set_keys(cx, value)?,
                _ => value,
            };
            match dict::next_entry(cx.heap, keys, position)? {
                Some((after, key, found)) => {
                    (position, paired) = (after, found);
                    Some(key)
                }
                None => None,
            }
        }
    };
    let Some(next) = next else {
        let closing: &[u8] = match kind {
            Kind::List => b"]",
            Kind::Tuple if n == 1 => b",)",
            Kind::Dict | Kind::Set => b"}",
            Kind::FrozenSet => b"})",
            Kind::View => b"])",
            _ => b")",
        };
        literal(frame, closing)?;
        return Ok(Step::Done(Value::NONE));
    };
    literal(frame, separator)?;
    frame.set_slot(ITEM, next)?;
    frame.set_slot(PAIRED, paired)?;
    frame.set_slot(POSITION, small(position)?)?;
    frame.set_slot(AT, small(2 * n + 2)?)?;
    Ok(Step::More(1))
}

/// The name of the class of an exception and the tuple of its arguments.
fn exception_piece(frame: &mut Native<'_, '_>, value: Value, at: usize) -> Result<Step, Fault> {
    if at == 0 {
        let name = ops::type_name(&frame.context(), value)?;
        // A class of the program can have a name of any length.
        if put(frame, Part::Text(name))? {
            frame.set_slot(AT, small(1)?)?;
        }
        return Ok(Step::More(1));
    }
    if at > 1 {
        return Ok(Step::Done(Value::NONE));
    }
    let args = exception::args(&mut frame.context(), value)?;
    show(frame, args, 2)
}

/// `<super: <class 'C'>, ...>`, with the object as `str` writes it
/// (`super_print` of MicroPython).
fn super_piece(frame: &mut Native<'_, '_>, value: Value, at: usize) -> Result<Step, Fault> {
    let (of, instance) = crate::attribute::super_parts(frame.context().heap, value)?;
    let lit: &[u8] = match at {
        0 => b"<super: ",
        1 => return show(frame, of, 2),
        2 => b", ",
        3 => return show_str(frame, instance, 2),
        4 => b">",
        _ => return Ok(Step::Done(Value::NONE)),
    };
    literal(frame, lit)?;
    frame.set_slot(AT, small(at + 1)?)?;
    Ok(Step::More(1))
}

fn begin_long(frame: &mut Native<'_, '_>, value: Value) -> Result<Step, Fault> {
    Ok(
        match int::to_str(frame.context().heap, value, Style::DECIMAL)? {
            Begun::Done(made) => {
                frame.set_slot(TEXT, made)?;
                Step::More(4)
            }
            Begun::Job(job) => {
                for (n, value) in job.save()?.into_iter().enumerate() {
                    frame.set_slot(JOB + n, value)?;
                }
                Step::More(3)
            }
        },
    )
}
