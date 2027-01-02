//! `json.dumps` and `json.loads` in frames of their own. Both keep their
//! containers in a list in the arena, so nesting takes no frames and no Rust
//! stack, and both take a long text a piece a step. So nothing that grows with
//! the data is done in one step, and a stop is taken between two.
//!
//! `dumps` writes into `bytearray`s of a few KiB and joins them at the end.
//! `loads` reads a long string twice, for its length and then into its `str`.
//!
//! A step that finds no room runs again, so no step changes anything before
//! its last allocation.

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

/// The bytes after which `dumps` starts another `bytearray`, so that none
/// takes long to grow.
const CHUNK: usize = 4096;

/// The bytes that one step joins.
const JOINED: usize = 8 * PIECE;

/// The bytes of a separator. MicroPython has no such limit.
pub(crate) const MAX_SEPARATOR: usize = 64;

/// The characters of a number in `loads`, which is converted and checked in a
/// few steps. MicroPython has no such limit.
const MAX_NUMBER: usize = 4096;

/// The entries of a dictionary, deleted ones too, that one step looks at.
const WINDOW: usize = 512;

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
    // Before the steps that walk containers, which shared parts make as long as
    // `repr`. None of them keeps an offset into a text.
    calls: Calls::at(&[WRITE_VALUE, ENTER, NEXT]),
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
    // Not before the input is copied: a call can change a `bytearray` or a
    // `memoryview`, and the copy keeps its length. What is read after is ours
    // or cannot change.
    calls: Calls::at(&[
        VALIDATE,
        TOKEN,
        STRING,
        STRING_COPY,
        NUMBER,
        ATTACH,
        DESCEND,
        END,
    ]),
};

// The slots of `dumps`. The first is the value in hand.
const VALUE: usize = 0;
const ITEM_SEPARATOR: usize = 1;
const KEY_SEPARATOR: usize = 2;
const SINK: usize = 3;
/// A list of the containers that are open, each a list of the container, the
/// position in it, what comes next of an entry of a dictionary, and the key
/// and value of the entry.
const STACK: usize = 4;
/// The position in the `str` in hand, and later in the piece that is joined.
const OFFSET: usize = 5;
/// The result, which is being joined from the pieces.
const MADE: usize = 6;
const COPIED: usize = 7;
/// The `bytearray`s that are full.
const PIECES: usize = 8;
const PIECE_AT: usize = 9;
const DUMPS_SLOTS: usize = 10;

// The steps of `dumps` after the first. Those up to `NEXT` write.
const WRITE_VALUE: u8 = 1;
const OPEN_QUOTE: u8 = 2;
const CHARACTERS: u8 = 3;
const CLOSE_QUOTE: u8 = 4;
const ENTER: u8 = 5;
const NEXT: u8 = 6;
const MADE_TEXT: u8 = 7;
const FINISH: u8 = 8;
const JOIN: u8 = 9;
// Text that `repr` or a method of the program made, copied as it is.
const RAW: u8 = 10;
const STR_OF: u8 = 11;

// What comes next in a dictionary.
const FIRST: usize = 0;
const FIND: usize = 1;
const SEPARATE: usize = 2;
const KEY_PART: usize = 3;
const QUOTE: usize = 4;
const COLON: usize = 5;
const VALUE_PART: usize = 6;

fn dumps(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step != 0 {
        frame.interruptible()?;
    }
    if (WRITE_VALUE..=NEXT).contains(&step) || step == RAW {
        let sink = frame.slot(SINK)?;
        if bytearray::len(frame.context().heap, sink)? >= CHUNK {
            set_aside(frame)?;
            return Ok(Step::More(step));
        }
    }
    Ok(match step {
        0 => {
            reserve(frame, DUMPS_SLOTS)?;
            let heap = frame.context().heap;
            let sink = bytearray::empty(heap)?;
            let stack = list::new_list(heap, &[])?;
            let pieces = list::new_list(heap, &[])?;
            frame.set_slot(SINK, sink)?;
            frame.set_slot(STACK, stack)?;
            frame.set_slot(PIECES, pieces)?;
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
            let first = small(FIRST)?;
            let level = list::new_list(cx.heap, &[container, small(0)?, first, first, first])?;
            let cost = list::growth_cost(cx.heap, stack)?;
            cx.charge(cost);
            list::append(cx.heap, stack, level)?;
            Step::More(NEXT)
        }
        NEXT => walk(frame)?,
        MADE_TEXT => made_text(frame)?,
        RAW => raw(frame)?,
        STR_OF => invoke(object::STR_TYPE, frame.slot(VALUE)?),
        FINISH => {
            set_aside(frame)?;
            Step::More(JOIN)
        }
        JOIN => join(frame)?,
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

fn write_separator(
    frame: &mut Native<'_, '_>,
    slot: usize,
    default: &'static [u8],
) -> Result<(), Fault> {
    let separator = frame.slot(slot)?;
    if separator.is_null() {
        return write(frame, default);
    }
    let mut piece = [0; MAX_SEPARATOR];
    let text = string::buffer(frame.context().heap, separator)?.ok_or(Fault::Corrupt)?;
    let target = piece.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(text);
    let len = text.len();
    write(frame, piece.get(..len).ok_or(Fault::Corrupt)?)
}

/// Puts the `bytearray` that is written into with the full ones and takes a
/// new one.
fn set_aside(frame: &mut Native<'_, '_>) -> Result<(), Fault> {
    let (sink, pieces) = (frame.slot(SINK)?, frame.slot(PIECES)?);
    let mut cx = frame.context();
    let next = bytearray::empty(cx.heap)?;
    let cost = list::growth_cost(cx.heap, pieces)?;
    cx.charge(cost);
    list::append(cx.heap, pieces, sink)?;
    frame.set_slot(SINK, next)
}

/// Makes the `str` of the pieces, over several steps if it is long.
fn join(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let pieces = frame.slot(PIECES)?;
    let text = frame.slot(MADE)?;
    let mut cx = frame.context();
    if text.is_null() {
        let count = list::len(cx.heap, pieces)?;
        let mut total = 0;
        for at in 0..count {
            let piece = list::get(cx.heap, pieces, at)?.ok_or(Fault::Corrupt)?;
            total += bytearray::len(cx.heap, piece)?;
        }
        cx.charge(count * 4);
        if total == 0 {
            return Ok(Step::Done(names::EMPTY));
        }
        let text = cx.heap.alloc_bytes_uninit(Kind::Str, total)?;
        frame.set_slot(MADE, text)?;
        for slot in [PIECE_AT, OFFSET, COPIED] {
            frame.set_slot(slot, small(0)?)?;
        }
        return Ok(Step::More(JOIN));
    }
    let mut at = read(frame.slot(PIECE_AT)?)?;
    let mut from = read(frame.slot(OFFSET)?)?;
    let mut to = read(frame.slot(COPIED)?)?;
    let mut cx = frame.context();
    let mut room = JOINED;
    while room > 0 {
        let Some(piece) = list::get(cx.heap, pieces, at)? else {
            cx.charge((JOINED - room) / 2);
            return Ok(Step::Done(text));
        };
        let len = bytearray::len(cx.heap, piece)?;
        let count = len.saturating_sub(from).min(room);
        if count > 0 {
            let data = bytearray::data(cx.heap, piece)?;
            cx.heap.copy_bytes(data, from, text, to, count)?;
        }
        (from, to, room) = (from + count, to + count, room - count);
        if from == len {
            (at, from) = (at + 1, 0);
        }
    }
    // Read and written.
    cx.charge(JOINED / 2);
    frame.set_slot(PIECE_AT, small(at)?)?;
    frame.set_slot(OFFSET, small(from)?)?;
    frame.set_slot(COPIED, small(to)?)?;
    Ok(Step::More(JOIN))
}

/// Calls a function of one argument, whose result `MADE_TEXT` finds on top.
fn invoke(function: Value, argument: Value) -> Step {
    Step::Operator {
        operation: Operation::Invoke,
        operands: [function, argument, Value::NULL],
        then: MADE_TEXT,
    }
}

/// Writes the value in hand or says what writes it. The slot keeps the value
/// that was given until the last allocation of the step: a step that finds no
/// room has to find the same class again.
fn write_value(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.slot(VALUE)?;
    // As `instance_print`, which writes what `__repr__` gives.
    if let Some((function, receiver)) = class::text_method(&mut frame.context(), given, false)? {
        return Ok(invoke(function, receiver));
    }
    let value = class::native_part(frame.context().heap, given)?;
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
    // An exception is written as the tuple of its arguments, and one of a
    // class of the program as `repr` writes it, as in MicroPython.
    if exception::is_instance(frame.context().heap, value)? {
        let heap = frame.context().heap;
        if exception::class_of(heap, value)? != exception::base_class_of(heap, value)? {
            return Ok(invoke(object::REPR, value));
        }
        let args = exception::args(&mut frame.context(), value)?;
        frame.set_slot(VALUE, args)?;
        return Ok(Step::More(WRITE_VALUE));
    }
    let cx = frame.context();
    if string::text(cx.heap, value)?.is_some() {
        frame.set_slot(VALUE, value)?;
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
        frame.set_slot(VALUE, value)?;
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
    // `repr` makes a `str`, so that the sink takes it in pieces.
    Ok(invoke(object::REPR, value))
}

/// Takes what was called for. What is no `str` is written as `str` writes it.
fn made_text(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let made = frame.top()?;
    let is_str = matches!(
        string::text(frame.context().heap, made)?,
        Some(Text::Str(_))
    );
    frame.set_slot(VALUE, made)?;
    frame.set_slot(OFFSET, small(0)?)?;
    frame.pop()?;
    Ok(Step::More(if is_str { RAW } else { STR_OF }))
}

/// Copies the next piece of the `str` in hand.
fn raw(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let value = frame.slot(VALUE)?;
    let from = read(frame.slot(OFFSET)?)?;
    let mut piece = [0; PIECE];
    let mut cx = frame.context();
    let all = string::buffer(cx.heap, value)?.ok_or(Fault::Corrupt)?;
    let rest = all.get(from..).ok_or(Fault::Corrupt)?;
    let len = rest.len().min(PIECE);
    let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(rest.get(..len).ok_or(Fault::Corrupt)?);
    let last = len == rest.len();
    cx.charge(PIECE / 4);
    write(frame, piece.get(..len).ok_or(Fault::Corrupt)?)?;
    frame.set_slot(OFFSET, small(if last { 0 } else { from + len })?)?;
    Ok(Step::More(if last { NEXT } else { RAW }))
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
    let stack = frame.slot(STACK)?;
    let cx = frame.context();
    let depth = list::len(cx.heap, stack)?;
    let Some(top) = depth.checked_sub(1) else {
        return Ok(Step::More(FINISH));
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
        if position > 0 {
            write_separator(frame, ITEM_SEPARATOR, b", ")?;
        }
        frame.set_slot(VALUE, item)?;
        list::set(frame.context().heap, level, 1, small(position + 1)?)?;
        return Ok(Step::More(WRITE_VALUE));
    }
    // What a `__repr__` of the program does to the dictionary does not change
    // an entry that is begun.
    let (key, value) = (field(3)?, field(4)?);
    // A key that is no `str` or `bytes` stands in quotes.
    let quoted = string::text(cx.heap, key)?.is_none();
    let (next, step) = match state {
        FIRST | FIND => return find(frame, stack, top, level, container, position, state),
        SEPARATE => {
            write_separator(frame, ITEM_SEPARATOR, b", ")?;
            (KEY_PART, NEXT)
        }
        KEY_PART => {
            if quoted {
                write(frame, b"\"")?;
            }
            frame.set_slot(VALUE, key)?;
            (QUOTE, WRITE_VALUE)
        }
        QUOTE => {
            if quoted {
                write(frame, b"\"")?;
            }
            (COLON, NEXT)
        }
        COLON => {
            write_separator(frame, KEY_SEPARATOR, b": ")?;
            (VALUE_PART, NEXT)
        }
        VALUE_PART => {
            frame.set_slot(VALUE, value)?;
            (FIND, WRITE_VALUE)
        }
        _ => return Err(Fault::Corrupt),
    };
    list::set(frame.context().heap, level, 2, small(next)?)?;
    Ok(Step::More(step))
}

/// Looks for the next entry of a dictionary, in a part of it, and keeps its
/// key and value.
fn find(
    frame: &mut Native<'_, '_>,
    stack: Value,
    top: usize,
    level: Value,
    dictionary: Value,
    position: usize,
    state: usize,
) -> Result<Step, Fault> {
    let end = position + WINDOW;
    let mut cx = frame.context();
    let found = dict::next_entry_before(cx.heap, dictionary, position, end)?;
    let Some((after, key, value)) = found else {
        cx.charge(WINDOW * 3);
        if end < dict::used(cx.heap, dictionary)? {
            list::set(cx.heap, level, 1, small(end)?)?;
            return Ok(Step::More(NEXT));
        }
        return leave(frame, stack, top, b"}");
    };
    cx.charge((after - position) * 3);
    let next = if state == FIRST { KEY_PART } else { SEPARATE };
    for (at, value) in [(1, small(after)?), (2, small(next)?), (3, key), (4, value)] {
        list::set(cx.heap, level, at, value)?;
    }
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
/// The `str` that a long string is read into.
const TEXT: usize = 8;
/// The copy of the input, and later the length of a string that is read.
const COUNT: usize = 9;
/// Where the reading of a string is.
const PROGRESS: usize = 10;
const LOADS_SLOTS: usize = 11;

// The steps of `loads` after the first.
const TAKE_COPY: u8 = 1;
const VALIDATE: u8 = 2;
const TOKEN: u8 = 3;
const STRING: u8 = 4;
const STRING_COPY: u8 = 5;
const NUMBER: u8 = 6;
const CONVERT: u8 = 7;
const CONVERTED: u8 = 8;
const ATTACH: u8 = 9;
const DESCEND: u8 = 10;
const END: u8 = 11;

fn loads(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let step = frame.step()?;
    if step != 0 {
        frame.interruptible()?;
    }
    Ok(match step {
        0 => start(frame)?,
        TAKE_COPY => take_copy(frame)?,
        VALIDATE => validate(frame)?,
        TOKEN => token(frame)?,
        STRING => measure(frame)?,
        STRING_COPY => decode(frame)?,
        NUMBER => number(frame)?,
        CONVERT => Step::Call {
            arguments: 1,
            then: CONVERTED,
        },
        CONVERTED => {
            let made = frame.top()?;
            frame.pop()?;
            frame.set_slot(NEW, made)?;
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
            (TAKE_COPY, source, copy)
        }
    };
    frame.set_slot(OUTER, outer)?;
    frame.set_slot(SOURCE, source)?;
    frame.set_slot(COUNT, copy)?;
    frame.set_slot(AT, small(0)?)?;
    Ok(Step::More(step))
}

fn take_copy(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (source, copy) = (frame.slot(SOURCE)?, frame.slot(COUNT)?);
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
    frame.set_slot(COUNT, Value::NULL)?;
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

/// The next piece of a string, decoded.
struct Decoded {
    out: [u8; PIECE + 4],
    len: usize,
    /// Where the input goes on.
    at: usize,
    /// Whether the string ends here.
    closed: bool,
}

/// Decodes from `at` up to the end of the string or about [`PIECE`] bytes.
/// `None` is a syntax error.
fn piece_of(input: &[u8], mut at: usize) -> Result<Option<Decoded>, Fault> {
    // Room for the last character, which may take four.
    let mut out = [0; PIECE + 4];
    let mut len = 0;
    let closed = loop {
        if len >= PIECE {
            break false;
        }
        let Some(mut next) = byte(input, at) else {
            return Ok(None);
        };
        at += 1;
        if next == b'"' {
            break true;
        }
        if next == b'\\' {
            let Some(letter) = byte(input, at) else {
                return Ok(None);
            };
            at += 1;
            next = match letter {
                b'b' => 8,
                b'f' => 12,
                b'n' => b'\n',
                b'r' => b'\r',
                b't' => b'\t',
                b'u' => {
                    let Some((character, end)) = unicode(input, at) else {
                        return Ok(None);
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
    Ok(Some(Decoded {
        out,
        len,
        at,
        closed,
    }))
}

fn next_piece(frame: &mut Native<'_, '_>, from: usize) -> Result<Decoded, Fault> {
    let source = frame.slot(SOURCE)?;
    frame.context().charge(PIECE / 2);
    let decoded = piece_of(input(frame, source)?, from)?;
    match decoded {
        Some(decoded) => Ok(decoded),
        None => syntax(frame),
    }
}

/// Finds the length of a string, and makes a short one at once.
fn measure(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let start = read(frame.slot(AT)?)?;
    let counted = frame.slot(COUNT)?;
    let (before, from) = match counted.is_null() {
        true => (0, start),
        false => (read(counted)?, read(frame.slot(PROGRESS)?)?),
    };
    let piece = next_piece(frame, from)?;
    let len = before + piece.len;
    if !piece.closed {
        frame.set_slot(COUNT, small(len)?)?;
        frame.set_slot(PROGRESS, small(piece.at)?)?;
        return Ok(Step::More(STRING));
    }
    if counted.is_null() {
        let text = match len {
            0 => names::EMPTY,
            _ => {
                let out = piece.out.get(..len).ok_or(Fault::Corrupt)?;
                alloc_text(frame.context().heap, Kind::Str, out)?
            }
        };
        frame.set_slot(NEW, text)?;
        frame.set_slot(AT, small(piece.at)?)?;
        return Ok(Step::More(ATTACH));
    }
    let text = frame.context().heap.alloc_bytes_uninit(Kind::Str, len)?;
    frame.set_slot(TEXT, text)?;
    frame.set_slot(COUNT, small(0)?)?;
    frame.set_slot(PROGRESS, small(start)?)?;
    Ok(Step::More(STRING_COPY))
}

/// Reads a long string into the `str` that was made for it.
fn decode(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (text, to) = (frame.slot(TEXT)?, read(frame.slot(COUNT)?)?);
    let from = read(frame.slot(PROGRESS)?)?;
    let piece = next_piece(frame, from)?;
    let end = to + piece.len;
    let target = frame.context().heap.bytes_mut(text)?.get_mut(to..end);
    target
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(piece.out.get(..piece.len).ok_or(Fault::Corrupt)?);
    if !piece.closed {
        frame.set_slot(COUNT, small(end)?)?;
        frame.set_slot(PROGRESS, small(piece.at)?)?;
        return Ok(Step::More(STRING_COPY));
    }
    frame.set_slot(NEW, text)?;
    frame.set_slot(AT, small(piece.at)?)?;
    frame.set_slot(TEXT, Value::NULL)?;
    frame.set_slot(COUNT, Value::NULL)?;
    Ok(Step::More(ATTACH))
}

/// Reads a number. All but a short integer are converted by a call of `int`
/// or `float`, which gets a `str` of the number.
fn number(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let source = frame.slot(SOURCE)?;
    let at = read(frame.slot(AT)?)?;
    frame.context().charge(PIECE / 4);
    let all = input(frame, source)?;
    let mut float = false;
    let len = all
        .get(at..)
        .ok_or(Fault::Corrupt)?
        .iter()
        .take(MAX_NUMBER + 1)
        .take_while(|&&byte| {
            float |= matches!(byte, b'.' | b'e' | b'E');
            matches!(byte, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E')
        })
        .count();
    if len > MAX_NUMBER {
        return Err(frame.context().raise(Error::NumberTooLong));
    }
    let end = at + len;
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
    let mut cx = frame.context();
    // Read and written twice.
    cx.charge(len);
    let copy = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
    // In pieces, as a buffer for the longest number is 4 KB of stack.
    let mut piece = [0; 64];
    let mut done = 0;
    while done < len {
        let size = piece.len().min(len - done);
        let to = piece.get_mut(..size).ok_or(Fault::Corrupt)?;
        let all = input(frame, source)?;
        to.copy_from_slice(all.get(at + done..at + done + size).ok_or(Fault::Corrupt)?);
        let text = frame.context().heap.bytes_mut(copy)?;
        let into = text.get_mut(done..done + size).ok_or(Fault::Corrupt)?;
        into.copy_from_slice(piece.get(..size).ok_or(Fault::Corrupt)?);
        done += size;
    }
    frame.set_slot(
        CALLED,
        if float {
            object::FLOAT_TYPE
        } else {
            object::INT_TYPE
        },
    )?;
    frame.set_slot(ARGUMENT, copy)?;
    frame.set_slot(AT, small(end)?)?;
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
