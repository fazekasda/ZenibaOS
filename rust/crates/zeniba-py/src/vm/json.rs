//! `json.dumps` and `json.loads` in frames of their own. Both keep their
//! containers in a list in the arena, so nesting takes no frames and no Rust
//! stack, and both take a long text a piece a step.
//!
//! A step makes at most one allocation that changes what a repeat would see,
//! so a step that finds no room runs again and writes nothing twice.

// What the two functions accept and write follows `modjson.c`, the escapes
// `mp_str_print_json`, and the keys of a dictionary `dict_print`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/extmod/modjson.c, MIT.
// Copyright (c) 2014-2019 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objdict.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2017 Paul Sokolovsky

use super::compare::{read, reserve, small};
use super::display::emit;
use super::native::{Native, Step};
use crate::exception::text::{self, Cursor, Part, write_part_to};
use crate::heap::Kind;
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::object::{self, Calls, Stepped};
use crate::ops::Operation;
use crate::string::{self, Text, alloc_text};
use crate::{
    Error, Fault, Value, bytearray, class, dict, exception, int, list, memoryview, names, seq,
};

/// The containers that can be in one another, which also ends a ring.
pub(crate) const MAX_DEPTH: usize = 1024;

/// The bytes of a text that one step reads or copies.
const PIECE: usize = 1024;

/// The bytes of a `str` that one step escapes. Each takes at most six.
const ESCAPED: usize = 256;

pub(crate) static MODULE: Module = Module::new(required("json"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("dump"), Member::Value(object::JSON_DUMP)),
        (required("dumps"), Member::Value(object::JSON_DUMPS)),
        (required("load"), Member::Value(object::JSON_LOAD)),
        (required("loads"), Member::Value(object::JSON_LOADS)),
    ]);
    MEMBERS
});

/// `dumps`. The VM binds its arguments: the value and the two separators,
/// `NULL` for those of MicroPython.
pub(crate) static DUMPS: Stepped = Stepped {
    name: required("dumps"),
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 12,
    step: dumps,
    catch: None,
    calls: Calls::ALWAYS,
};

/// `dump`, which needs streams.
pub(crate) static DUMP: Stepped = Stepped {
    name: required("dump"),
    owner: Value::NULL,
    min: 2,
    max: 2,
    slots: 2,
    step: stream,
    catch: None,
    calls: Calls::NEVER,
};

/// `load`, which needs streams.
pub(crate) static LOAD: Stepped = Stepped {
    name: required("load"),
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 1,
    step: stream,
    catch: None,
    calls: Calls::NEVER,
};

fn stream(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    crate::ops::not_yet(&mut frame.context(), crate::Later::Rs82)
}

pub(crate) static LOADS: Stepped = Stepped {
    name: required("loads"),
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 16,
    step: loads,
    catch: None,
    calls: Calls::ALWAYS,
};

// The slots of `dumps`. The first is the value in hand.
const VALUE: usize = 0;
const ITEM_SEPARATOR: usize = 1;
const KEY_SEPARATOR: usize = 2;
const SINK: usize = 3;
/// A list of the containers that are open, each a list of the container, the
/// position in it and what comes next of an entry of a dictionary.
const STACK: usize = 4;
const OFFSET: usize = 5;
const MADE: usize = 6;
const COPIED: usize = 7;
const DUMPS_SLOTS: usize = 8;

// The steps of `dumps` after the first.
const WRITE_VALUE: u8 = 1;
const OPEN_QUOTE: u8 = 2;
const CHARACTERS: u8 = 3;
const CLOSE_QUOTE: u8 = 4;
const ENTER: u8 = 5;
const NEXT: u8 = 6;
const SHOWN: u8 = 7;
const COPY: u8 = 8;

fn dumps(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            reserve(frame, DUMPS_SLOTS)?;
            let sink = bytearray::empty(frame.context().heap)?;
            frame.set_slot(SINK, sink)?;
            let stack = list::new_list(frame.context().heap, &[])?;
            frame.set_slot(STACK, stack)?;
            frame.set_slot(OFFSET, small(0)?)?;
            Step::More(WRITE_VALUE)
        }
        WRITE_VALUE => write_value(frame)?,
        OPEN_QUOTE => {
            write(frame, b"\"")?;
            frame.set_slot(OFFSET, small(0)?)?;
            Step::More(CHARACTERS)
        }
        CHARACTERS => characters(frame)?,
        CLOSE_QUOTE => {
            write(frame, b"\"")?;
            frame.set_slot(OFFSET, small(0)?)?;
            Step::More(NEXT)
        }
        ENTER => {
            let container = frame.slot(VALUE)?;
            let stack = frame.slot(STACK)?;
            let mut cx = frame.context();
            let level = list::new_list(cx.heap, &[container, small(0)?, small(0)?])?;
            let cost = list::growth_cost(cx.heap, stack)?;
            cx.charge(cost);
            list::append(cx.heap, stack, level)?;
            Step::More(NEXT)
        }
        NEXT => walk(frame)?,
        SHOWN => {
            frame.pop()?;
            Step::More(NEXT)
        }
        COPY => match copy_text(frame, SINK, MADE, COPIED)? {
            Some(text) => Step::Done(text),
            None => Step::More(COPY),
        },
        _ => return Err(Fault::Corrupt),
    })
}

fn write(frame: &mut Native<'_, '_>, bytes: &[u8]) -> Result<(), Fault> {
    let sink = frame.slot(SINK)?;
    emit(&mut frame.context(), sink, bytes)
}

/// Writes a short text whole.
fn write_part(frame: &mut Native<'_, '_>, part: Part) -> Result<(), Fault> {
    let sink = frame.slot(SINK)?;
    let mut cursor = Cursor::default();
    let mut cx = frame.context();
    while !write_part_to(&mut cx, part, &mut cursor, sink)? {}
    Ok(())
}

/// Writes the next piece of a separator, `true` when it is all written.
fn write_separator(
    frame: &mut Native<'_, '_>,
    slot: usize,
    default: &'static [u8],
) -> Result<bool, Fault> {
    let separator = frame.slot(slot)?;
    if separator.is_null() {
        write(frame, default)?;
        return Ok(true);
    }
    let done = read(frame.slot(OFFSET)?)?;
    let mut piece = [0; ESCAPED];
    let mut cx = frame.context();
    let rest = string::buffer(cx.heap, separator)?.ok_or(Fault::Corrupt)?;
    let rest = rest.get(done..).ok_or(Fault::Corrupt)?;
    let len = rest.len().min(ESCAPED);
    let last = len == rest.len();
    let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(rest.get(..len).ok_or(Fault::Corrupt)?);
    cx.charge(ESCAPED / 4);
    write(frame, piece.get(..len).ok_or(Fault::Corrupt)?)?;
    frame.set_slot(OFFSET, small(if last { 0 } else { done + len })?)?;
    Ok(last)
}

fn write_value(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(VALUE)?;
    let sink = frame.slot(SINK)?;
    let show = |value| Step::Operator {
        operation: Operation::Show,
        operands: [value, sink, Value::NULL],
        then: SHOWN,
    };
    // As `instance_print`, which writes what `__repr__` gives.
    if class::text_method(&mut frame.context(), value, false)?.is_some() {
        return Ok(show(value));
    }
    let value = class::native_part(frame.context().heap, value)?;
    frame.set_slot(VALUE, value)?;
    let constant: Option<&[u8]> = match value {
        Value::NONE => Some(b"null"),
        Value::TRUE => Some(b"true"),
        Value::FALSE => Some(b"false"),
        _ => None,
    };
    if let Some(constant) = constant {
        write(frame, constant)?;
        return Ok(Step::More(NEXT));
    }
    // An exception is written as the tuple of its arguments, as in
    // MicroPython.
    if exception::is_instance(frame.context().heap, value)? {
        let args = exception::args(&mut frame.context(), value)?;
        frame.set_slot(VALUE, args)?;
        return Ok(Step::More(WRITE_VALUE));
    }
    let cx = frame.context();
    if string::text(cx.heap, value)?.is_some() {
        return Ok(Step::More(OPEN_QUOTE));
    }
    let dictionary = value.is_reference() && cx.heap.kind(value)? == Kind::Dict;
    if dictionary || seq::items(cx.heap, value)?.is_some() {
        let stack = frame.slot(STACK)?;
        let mut cx = frame.context();
        if list::len(cx.heap, stack)? >= MAX_DEPTH {
            return Err(cx.raise(Error::Recursion));
        }
        write(frame, if dictionary { b"{" } else { b"[" })?;
        return Ok(Step::More(ENTER));
    }
    // Small integers and floats; all else is written as `repr` writes it.
    if int::is_int(cx.heap, value)? && !int::is_long(cx.heap, value)?
        || crate::float::is_float(cx.heap, value)?
    {
        let part = text::repr(&cx, value)?;
        write_part(frame, part)?;
        return Ok(Step::More(NEXT));
    }
    Ok(show(value))
}

/// Escapes the next piece of the `str` or `bytes` in hand.
fn characters(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(VALUE)?;
    let from = read(frame.slot(OFFSET)?)?;
    let mut out = [0; ESCAPED * 6];
    let mut len = 0;
    let mut cx = frame.context();
    let is_str = matches!(string::text(cx.heap, value)?, Some(Text::Str(_)));
    let all = string::buffer(cx.heap, value)?.ok_or(Fault::Corrupt)?;
    let mut end = all.len().min(from + ESCAPED);
    let mut piece = all.get(from..end).ok_or(Fault::Corrupt)?;
    if !is_str && let Err(error) = core::str::from_utf8(piece) {
        // A character that the piece cuts in two comes with the next one.
        if error.error_len().is_some() || end == all.len() {
            return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
        }
        end = from + error.valid_up_to();
        piece = all.get(from..end).ok_or(Fault::Corrupt)?;
    }
    let last = end == all.len();
    const HEX: &[u8; 16] = b"0123456789abcdef";
    for &byte in piece {
        let escaped = match byte {
            b'"' | b'\\' => Some(byte),
            b'\n' => Some(b'n'),
            b'\r' => Some(b'r'),
            b'\t' => Some(b't'),
            _ => None,
        };
        let mut long = [b'\\', b'u', b'0', b'0', 0, 0];
        let short;
        let written: &[u8] = match escaped {
            Some(letter) => {
                short = [b'\\', letter];
                &short
            }
            None if byte < 32 => {
                for (digit, shift) in long.iter_mut().skip(4).zip([4, 0]) {
                    *digit = *HEX
                        .get(usize::from(byte >> shift & 15))
                        .ok_or(Fault::Corrupt)?;
                }
                &long
            }
            None => core::slice::from_ref(&byte),
        };
        let target = out.get_mut(len..len + written.len());
        target.ok_or(Fault::Corrupt)?.copy_from_slice(written);
        len += written.len();
    }
    cx.charge(ESCAPED / 2);
    write(frame, out.get(..len).ok_or(Fault::Corrupt)?)?;
    frame.set_slot(OFFSET, small(end)?)?;
    Ok(Step::More(if last { CLOSE_QUOTE } else { CHARACTERS }))
}

/// Goes on in the container that was entered last.
fn walk(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    frame.interruptible()?;
    let stack = frame.slot(STACK)?;
    let cx = frame.context();
    let depth = list::len(cx.heap, stack)?;
    let Some(top) = depth.checked_sub(1) else {
        return Ok(Step::More(COPY));
    };
    let level = list::get(cx.heap, stack, top)?.ok_or(Fault::Corrupt)?;
    let field = |at| list::get(cx.heap, level, at)?.ok_or(Fault::Corrupt);
    let (container, position, state) = (field(0)?, read(field(1)?)?, read(field(2)?)?);
    if !(container.is_reference() && cx.heap.kind(container)? == Kind::Dict) {
        let (block, len) = seq::items(cx.heap, container)?.ok_or(Fault::Corrupt)?;
        if position >= len {
            return leave(frame, stack, top, b"]");
        }
        let item = cx.heap.values(block)?.get(position).ok_or(Fault::Corrupt)?;
        if position > 0 && !write_separator(frame, ITEM_SEPARATOR, b", ")? {
            return Ok(Step::More(NEXT));
        }
        frame.set_slot(VALUE, item)?;
        list::set(frame.context().heap, level, 1, small(position + 1)?)?;
        return Ok(Step::More(WRITE_VALUE));
    }
    // A `__repr__` of the program may have changed the dictionary.
    let Some((after, key, value)) = dict::next_entry(cx.heap, container, position)? else {
        return leave(frame, stack, top, b"}");
    };
    // A key that is no `str` or `bytes` stands in quotes.
    let quoted = string::text(cx.heap, key)?.is_none();
    match state {
        0 => {
            if position > 0 && !write_separator(frame, ITEM_SEPARATOR, b", ")? {
                return Ok(Step::More(NEXT));
            }
        }
        1 => {
            if quoted {
                write(frame, b"\"")?;
            }
            frame.set_slot(VALUE, key)?;
            list::set(frame.context().heap, level, 2, small(2)?)?;
            return Ok(Step::More(WRITE_VALUE));
        }
        2 => {
            if quoted {
                write(frame, b"\"")?;
            }
        }
        3 => {
            if !write_separator(frame, KEY_SEPARATOR, b": ")? {
                return Ok(Step::More(NEXT));
            }
        }
        _ => {
            frame.set_slot(VALUE, value)?;
            let heap = frame.context().heap;
            list::set(heap, level, 1, small(after)?)?;
            list::set(heap, level, 2, small(0)?)?;
            return Ok(Step::More(WRITE_VALUE));
        }
    }
    list::set(frame.context().heap, level, 2, small(state + 1)?)?;
    Ok(Step::More(NEXT))
}

/// Closes the container at `top` of the stack.
fn leave(
    frame: &mut Native<'_, '_>,
    stack: Value,
    top: usize,
    closing: &[u8],
) -> Result<Step, Fault> {
    write(frame, closing)?;
    list::remove(frame.context().heap, stack, top)?;
    Ok(Step::More(NEXT))
}

/// Makes the `str` of what the `bytearray` in `sink` holds, over several steps
/// if it is long, with the slots `made` and `copied`.
fn copy_text(
    frame: &mut Native<'_, '_>,
    sink: usize,
    made: usize,
    copied: usize,
) -> Result<Option<Value>, Fault> {
    let sink = frame.slot(sink)?;
    let mut text = frame.slot(made)?;
    let cx = frame.context();
    let len = bytearray::len(cx.heap, sink)?;
    if len == 0 {
        return Ok(Some(names::EMPTY));
    }
    let mut done = 0;
    if text.is_null() {
        text = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
        frame.set_slot(made, text)?;
    } else {
        done = read(frame.slot(copied)?)?;
    }
    let mut cx = frame.context();
    let count = len.saturating_sub(done).min(8 * PIECE);
    // Read and written.
    cx.charge(count / 2);
    let data = bytearray::data(cx.heap, sink)?;
    cx.heap.copy_bytes(data, done, text, done, count)?;
    if done + count == len {
        return Ok(Some(text));
    }
    frame.set_slot(copied, small(done + count)?)?;
    Ok(None)
}

// The slots of `loads`. The first two are for the call of `int` or `float`,
// and the first holds the argument before that.
const CALLED: usize = 0;
const ARGUMENT: usize = 1;
const SOURCE: usize = 2;
const AT: usize = 3;
/// The containers around the one that is being filled.
const OUTER: usize = 4;
/// The container that is being filled, at the end the result, else `NULL`.
const FILLED: usize = 5;
/// The key that waits for its value. As in MicroPython there is one for all
/// dictionaries.
const KEY: usize = 6;
const NEW: usize = 7;
const TEXT: usize = 8;
const COPY_OF: usize = 9;
const PROGRESS: usize = 10;
const LOADS_SLOTS: usize = 11;

// The steps of `loads` after the first.
const TAKE_COPY: u8 = 1;
const VALIDATE: u8 = 2;
const TOKEN: u8 = 3;
const STRING: u8 = 4;
const STRING_COPY: u8 = 5;
const NUMBER: u8 = 6;
const NUMBER_COPY: u8 = 7;
const CONVERTED: u8 = 8;
const ATTACH: u8 = 9;
const DESCEND: u8 = 10;
const END: u8 = 11;
const CONVERT: u8 = 12;

fn loads(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => start(frame)?,
        TAKE_COPY => take_copy(frame)?,
        VALIDATE => validate(frame)?,
        TOKEN => token(frame)?,
        STRING => characters_in(frame)?,
        STRING_COPY => match copy_text(frame, TEXT, COPY_OF, PROGRESS)? {
            Some(text) => {
                frame.set_slot(NEW, text)?;
                frame.set_slot(TEXT, Value::NULL)?;
                frame.set_slot(COPY_OF, Value::NULL)?;
                Step::More(ATTACH)
            }
            None => Step::More(STRING_COPY),
        },
        NUMBER => number(frame)?,
        NUMBER_COPY => number_copy(frame)?,
        CONVERT => Step::Call {
            arguments: 1,
            then: CONVERTED,
        },
        CONVERTED => {
            let made = frame.top()?;
            frame.pop()?;
            frame.set_slot(NEW, made)?;
            frame.set_slot(COPY_OF, Value::NULL)?;
            frame.set_slot(AT, frame.slot(PROGRESS)?)?;
            Step::More(ATTACH)
        }
        ATTACH => attach(frame)?,
        DESCEND => {
            let (outer, filled) = (frame.slot(OUTER)?, frame.slot(FILLED)?);
            let new = frame.slot(NEW)?;
            let mut cx = frame.context();
            if list::len(cx.heap, outer)? + 1 >= MAX_DEPTH {
                return Err(cx.raise(Error::Recursion));
            }
            let cost = list::growth_cost(cx.heap, outer)?;
            cx.charge(cost);
            list::append(cx.heap, outer, filled)?;
            frame.set_slot(FILLED, new)?;
            Step::More(TOKEN)
        }
        END => end(frame)?,
        _ => return Err(Fault::Corrupt),
    })
}

fn syntax<T>(frame: &mut Native<'_, '_>) -> Result<T, Fault> {
    Err(frame.context().raise(Error::JsonSyntax))
}

/// The input, which ends at its first null byte.
fn input<'a>(frame: &'a mut Native<'_, '_>, source: Value) -> Result<&'a [u8], Fault> {
    string::buffer(frame.context().heap, source)?.ok_or(Fault::Corrupt)
}

fn byte(input: &[u8], at: usize) -> Option<u8> {
    input.get(at).copied().filter(|&byte| byte != 0)
}

fn start(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    reserve(frame, LOADS_SLOTS)?;
    let given = frame.slot(CALLED)?;
    let mut cx = frame.context();
    let source = class::native_part(cx.heap, given)?;
    memoryview::refuse_unreadable(&mut cx, source)?;
    let Some(len) = string::buffer(cx.heap, source)?.map(<[u8]>::len) else {
        return Err(cx.raise(Error::BufferRequired));
    };
    let outer = list::new_list(cx.heap, &[])?;
    // What can change under us is read once, into `bytes` of our own.
    let (step, source, copy) = match string::text(cx.heap, source)? {
        Some(Text::Str(_)) => (TOKEN, source, Value::NULL),
        Some(Text::Bytes(_)) => (VALIDATE, source, Value::NULL),
        None => {
            let copy = cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
            cx.heap.bytes_mut(copy)?.fill(0);
            (TAKE_COPY, source, copy)
        }
    };
    frame.set_slot(OUTER, outer)?;
    frame.set_slot(SOURCE, source)?;
    frame.set_slot(COPY_OF, copy)?;
    frame.set_slot(AT, small(0)?)?;
    Ok(Step::More(step))
}

fn take_copy(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (source, copy) = (frame.slot(SOURCE)?, frame.slot(COPY_OF)?);
    let at = read(frame.slot(AT)?)?;
    let mut piece = [0; PIECE];
    let mut cx = frame.context();
    let all = string::buffer(cx.heap, source)?.ok_or(Fault::Corrupt)?;
    let rest = all.get(at..).unwrap_or_default();
    let len = rest.len().min(PIECE);
    let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(rest.get(..len).ok_or(Fault::Corrupt)?);
    let last = len == rest.len();
    cx.charge(PIECE / 4);
    let target = cx.heap.bytes_mut(copy)?.get_mut(at..at + len);
    target
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(piece.get(..len).ok_or(Fault::Corrupt)?);
    if !last {
        frame.set_slot(AT, small(at + len)?)?;
        return Ok(Step::More(TAKE_COPY));
    }
    frame.set_slot(SOURCE, copy)?;
    frame.set_slot(COPY_OF, Value::NULL)?;
    frame.set_slot(AT, small(0)?)?;
    Ok(Step::More(VALIDATE))
}

/// A `str` is UTF-8, so `bytes` are checked before a part of them becomes one.
fn validate(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    let at = read(frame.slot(AT)?)?;
    frame.context().charge(PIECE / 4);
    let all = input(frame, source)?;
    let end = all.len().min(at + PIECE);
    let piece = all.get(at..end).ok_or(Fault::Corrupt)?;
    let next = match core::str::from_utf8(piece) {
        Ok(_) => end,
        Err(error) if error.error_len().is_none() && end < all.len() => at + error.valid_up_to(),
        Err(_) => {
            return Err(frame.context().raise(Error::Raised(object::UNICODE_ERROR)));
        }
    };
    let last = next == all.len();
    frame.set_slot(AT, small(if last { 0 } else { next })?)?;
    Ok(Step::More(if last { TOKEN } else { VALIDATE }))
}

/// Takes the next token, after what stands between two. Commas and colons are
/// space, as in MicroPython.
fn token(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    frame.interruptible()?;
    let source = frame.slot(SOURCE)?;
    let from = read(frame.slot(AT)?)?;
    frame.context().charge(ESCAPED / 4);
    let all = input(frame, source)?;
    let space = all
        .get(from..)
        .ok_or(Fault::Corrupt)?
        .iter()
        .take(ESCAPED)
        .take_while(|byte| matches!(byte, b',' | b':' | b' ' | b'\t' | b'\n' | b'\r'))
        .count();
    let at = from + space;
    if space == ESCAPED {
        frame.set_slot(AT, small(at)?)?;
        return Ok(Step::More(TOKEN));
    }
    let Some(first) = byte(all, at) else {
        return syntax(frame);
    };
    let word = |word: &[u8]| all.get(at..).is_some_and(|rest| rest.starts_with(word));
    let constant = match first {
        b'n' if word(b"null") => Some((Value::NONE, 4)),
        b't' if word(b"true") => Some((Value::TRUE, 4)),
        b'f' if word(b"false") => Some((Value::FALSE, 5)),
        _ => None,
    };
    if let Some((constant, len)) = constant {
        frame.set_slot(NEW, constant)?;
        frame.set_slot(AT, small(at + len)?)?;
        return Ok(Step::More(ATTACH));
    }
    match first {
        b'"' => {
            frame.set_slot(AT, small(at + 1)?)?;
            Ok(Step::More(STRING))
        }
        b'-' | b'0'..=b'9' => {
            frame.set_slot(AT, small(at)?)?;
            frame.set_slot(PROGRESS, small(at + 1)?)?;
            Ok(Step::More(NUMBER))
        }
        b'[' | b'{' => {
            let heap = frame.context().heap;
            let new = match first {
                b'[' => list::new_list(heap, &[])?,
                _ => dict::new_dict(heap)?,
            };
            frame.set_slot(NEW, new)?;
            frame.set_slot(AT, small(at + 1)?)?;
            Ok(Step::More(ATTACH))
        }
        // Which bracket closes is not looked at, as in MicroPython.
        b']' | b'}' => {
            if frame.slot(FILLED)?.is_null() {
                return syntax(frame);
            }
            frame.set_slot(AT, small(at + 1)?)?;
            let outer = frame.slot(OUTER)?;
            let heap = frame.context().heap;
            let Some(last) = list::len(heap, outer)?.checked_sub(1) else {
                return Ok(Step::More(END));
            };
            let filled = list::get(heap, outer, last)?.ok_or(Fault::Corrupt)?;
            list::remove(heap, outer, last)?;
            frame.set_slot(FILLED, filled)?;
            Ok(Step::More(TOKEN))
        }
        _ => syntax(frame),
    }
}

/// The value of four hex digits.
fn hex(input: &[u8], at: usize) -> Option<u32> {
    input.get(at..at + 4)?.iter().try_fold(0, |number, &digit| {
        Some(number << 4 | char::from(digit).to_digit(16)?)
    })
}

/// The character of a `\u` escape whose digits start at `at`, and where it
/// ends. A pair of surrogates is one character.
fn unicode(input: &[u8], at: usize) -> Option<(char, usize)> {
    let first = hex(input, at)?;
    if let Some(one) = char::from_u32(first) {
        return Some((one, at + 4));
    }
    let second = input
        .get(at + 4..)?
        .starts_with(b"\\u")
        .then(|| hex(input, at + 6))??;
    if first >= 0xdc00 || !(0xdc00..0xe000).contains(&second) {
        return None;
    }
    let both = 0x1_0000 + ((first - 0xd800) << 10) + (second - 0xdc00);
    Some((char::from_u32(both)?, at + 10))
}

/// Reads the next piece of a string.
fn characters_in(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    let mut at = read(frame.slot(AT)?)?;
    let started = !frame.slot(TEXT)?.is_null();
    // Room for the last character, which may take four.
    let mut out = [0; PIECE + 4];
    let mut len = 0;
    frame.context().charge(PIECE / 2);
    let all = input(frame, source)?;
    let closed = loop {
        if len >= PIECE {
            break false;
        }
        let Some(mut next) = byte(all, at) else {
            return syntax(frame);
        };
        at += 1;
        if next == b'"' {
            break true;
        }
        if next == b'\\' {
            let Some(letter) = byte(all, at) else {
                return syntax(frame);
            };
            at += 1;
            next = match letter {
                b'b' => 8,
                b'f' => 12,
                b'n' => b'\n',
                b'r' => b'\r',
                b't' => b'\t',
                b'u' => {
                    let Some((character, end)) = unicode(all, at) else {
                        return syntax(frame);
                    };
                    let target = out.get_mut(len..).ok_or(Fault::Corrupt)?;
                    len += character.encode_utf8(target).len();
                    at = end;
                    continue;
                }
                other => other,
            };
        }
        *out.get_mut(len).ok_or(Fault::Corrupt)? = next;
        len += 1;
    };
    let out = out.get(..len).ok_or(Fault::Corrupt)?;
    if closed && !started {
        let text = match len {
            0 => names::EMPTY,
            _ => alloc_text(frame.context().heap, Kind::Str, out)?,
        };
        frame.set_slot(NEW, text)?;
        frame.set_slot(AT, small(at)?)?;
        return Ok(Step::More(ATTACH));
    }
    if !started {
        // Made first, and the same piece is read again.
        let sink = bytearray::empty(frame.context().heap)?;
        frame.set_slot(TEXT, sink)?;
        return Ok(Step::More(STRING));
    }
    let sink = frame.slot(TEXT)?;
    emit(&mut frame.context(), sink, out)?;
    frame.set_slot(AT, small(at)?)?;
    Ok(Step::More(if closed { STRING_COPY } else { STRING }))
}

/// Looks for the end of a number. [`PROGRESS`] is where the scan is.
fn number(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    let at = read(frame.slot(AT)?)?;
    let from = read(frame.slot(PROGRESS)?)?;
    frame.context().charge(PIECE / 4);
    let all = input(frame, source)?;
    let more = all
        .get(from..)
        .ok_or(Fault::Corrupt)?
        .iter()
        .take(PIECE)
        .take_while(|byte| matches!(byte, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E'))
        .count();
    let end = from + more;
    if more == PIECE {
        frame.set_slot(PROGRESS, small(end)?)?;
        return Ok(Step::More(NUMBER));
    }
    // Most numbers are short integers, which need no call.
    let short = all
        .get(at..end)
        .filter(|number| number.len() <= 9)
        .and_then(|number| core::str::from_utf8(number).ok()?.parse().ok())
        .and_then(Value::int);
    if let Some(number) = short {
        frame.set_slot(NEW, number)?;
        frame.set_slot(AT, small(end)?)?;
        return Ok(Step::More(ATTACH));
    }
    let copy = frame
        .context()
        .heap
        .alloc_bytes_uninit(Kind::Str, end - at)?;
    frame.context().heap.bytes_mut(copy)?.fill(b'0');
    frame.set_slot(COPY_OF, copy)?;
    frame.set_slot(PROGRESS, small(end)?)?;
    frame.set_slot(ARGUMENT, small(0)?)?;
    Ok(Step::More(NUMBER_COPY))
}

/// Copies a number into a `str` of its own, and calls `int` or `float` with
/// it, which take as long a one as there is, in steps.
fn number_copy(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (source, copy) = (frame.slot(SOURCE)?, frame.slot(COPY_OF)?);
    let (at, end) = (read(frame.slot(AT)?)?, read(frame.slot(PROGRESS)?)?);
    let done = read(frame.slot(ARGUMENT)?)?;
    let mut piece = [0; PIECE];
    let len = (end - at - done).min(PIECE);
    frame.context().charge(PIECE / 4);
    let from = input(frame, source)?.get(at + done..at + done + len);
    let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(from.ok_or(Fault::Corrupt)?);
    let target = frame.context().heap.bytes_mut(copy)?;
    let target = target.get_mut(done..done + len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(piece.get(..len).ok_or(Fault::Corrupt)?);
    if done + len < end - at {
        frame.set_slot(ARGUMENT, small(done + len)?)?;
        return Ok(Step::More(NUMBER_COPY));
    }
    let all = frame.context();
    let float = string::buffer(all.heap, copy)?
        .ok_or(Fault::Corrupt)?
        .iter()
        .any(|byte| matches!(byte, b'.' | b'e' | b'E'));
    frame.set_slot(
        CALLED,
        if float {
            object::FLOAT_TYPE
        } else {
            object::INT_TYPE
        },
    )?;
    frame.set_slot(ARGUMENT, copy)?;
    // A step of its own: a call that finds no room runs its step again, which
    // must not read the slots that are set here.
    Ok(Step::More(CONVERT))
}

/// Puts the new value where it belongs.
fn attach(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (filled, new) = (frame.slot(FILLED)?, frame.slot(NEW)?);
    let cx = frame.context();
    let kind = match new.is_reference() {
        true => Some(cx.heap.kind(new)?),
        false => None,
    };
    let container = matches!(kind, Some(Kind::List | Kind::Dict));
    let next = Step::More(if container { DESCEND } else { TOKEN });
    if filled.is_null() {
        frame.set_slot(FILLED, new)?;
        return Ok(Step::More(if container { TOKEN } else { END }));
    }
    let mut cx = frame.context();
    if cx.heap.kind(filled)? == Kind::List {
        let cost = list::growth_cost(cx.heap, filled)?;
        cx.charge(cost);
        list::append(cx.heap, filled, new)?;
        return Ok(next);
    }
    let key = frame.slot(KEY)?;
    if key.is_null() {
        if container {
            return syntax(frame);
        }
        frame.set_slot(KEY, new)?;
        return Ok(next);
    }
    let mut cx = frame.context();
    let cost = dict::store_cost(cx.heap, filled, key)?;
    cx.charge(cost);
    if !dict::set_step(cx.heap, filled, key, new)? {
        return Ok(Step::More(ATTACH));
    }
    frame.set_slot(KEY, Value::NULL)?;
    Ok(next)
}

/// Only space may follow the value.
fn end(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    let from = read(frame.slot(AT)?)?;
    frame.context().charge(PIECE / 4);
    let all = input(frame, source)?;
    let space = all
        .get(from..)
        .ok_or(Fault::Corrupt)?
        .iter()
        .take(PIECE)
        .take_while(|byte| matches!(byte, b' ' | b'\t'..=b'\r'))
        .count();
    if space == PIECE {
        frame.set_slot(AT, small(from + space)?)?;
        return Ok(Step::More(END));
    }
    if byte(all, from + space).is_some() {
        return syntax(frame);
    }
    Ok(Step::Done(frame.slot(FILLED)?))
}
