//! `str.format` and `%`: one native frame that walks the format string and
//! writes each piece into a block that grows.
//!
//! A step does about [`TEXT_STEP`] bytes of work and then saves its state in
//! the slots. It saves only when it went through, so a step that ran out of
//! memory runs again. It writes behind the text that the saved state has, so
//! the second run writes the same bytes. The one step that takes text back,
//! the end of a nested specification, ends at once.
//!
//! A value that is not a `str` and needs its `str` or `repr` is asked for by a
//! call of `str` or `repr`, so what a later task adds to them works here.

// What a field and a conversion take, and in which order they fail, follows
// `mp_obj_str_format_helper` and `str_modulo_format`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::Vm;
use super::call::{After, Args, Site};
use super::native::{Native, Step};
use super::number_stepped::step_to_str;
use super::step::Flow;
use crate::class;
use crate::error::FormatText;
use crate::format::{self, Align, Amount, Field, FormatError, Integer, Item, Percent, Range, Spec};
use crate::heap::{Heap, Kind, MAX_WORDS};
use crate::int::{self, Begun, Style, TO_STR_SLOTS};
use crate::number_builtins::word;
use crate::object::{self, Calls, Stepped};
use crate::ops::{self, Callee, number};
use crate::string::{self, Text, buffer};
use crate::text::{self, TEXT_STEP};
use crate::{Context, Error, Fault, Value, bytearray, dict, float, names};

// The values of the frame. A call takes its function and argument from the
// first two.
const CALLEE: usize = 0;
const CALL_ARG: usize = 1;
const PATTERN: usize = 2;
/// The tuple of the positional arguments of `format`, or the right operand of
/// `%`.
const ARGS: usize = 3;
/// The keyword arguments of `format`, or the dictionary of `%`, else `NULL`.
const DICT: usize = 4;
/// The block of the text so far, and the larger one that is being filled from
/// it.
const OUT: usize = 5;
const GROWN: usize = 6;
/// The value of the field in hand.
const VALUE: usize = 7;
const VALUES: usize = 8;

// The numbers.
const FLAGS: usize = 0;
/// Where the walk of the format string is.
const POS: usize = 1;
/// The length of the text so far.
const LEN: usize = 2;
/// The next argument. `format` keeps `arg_i + 1`, so that 0 is the manual
/// numbering.
const NEXT: usize = 3;
/// How many specifications are being formatted inside one another.
const DEPTH: usize = 4;
/// The three numbers of a [`Spec`].
const SPEC: usize = 5;
/// The bytes of the piece that are written, or of the check at the end.
const DONE: usize = 8;
/// The bytes of a run or of a text that are taken; before the piece is known,
/// the start of a specification.
const CUT: usize = 9;
/// Where a run starts; before that, the end of a specification.
const FROM: usize = 10;
/// The bytes that are in the grown block.
const MOVED: usize = 11;
const STAGE: usize = 12;
const NUMBERS: usize = 13;

/// Nested specifications. MicroPython has as many as its C stack allows.
const MAX_NESTING: usize = 4;
/// Each level keeps its value, where its text starts and where its
/// specification ends.
const NEST: usize = VALUES + NUMBERS;
const LEVEL: usize = 3;
/// The job that writes the digits of a large integer.
const JOB: usize = NEST + LEVEL * MAX_NESTING;
/// The slots in use, which the call needs two more than.
const USED: usize = JOB + TO_STR_SLOTS;

// Bits of `FLAGS`.
const MODULO_FLAG: u32 = 1;
const BYTES_OUT: u32 = 2;
/// Bytes of a `bytes` value went into a `str`, which the end checks.
const RAW: u32 = 4;
const NEGATIVE: u32 = 8;
const HAS_SPEC: u32 = 16;
/// A step has used all its work, so the operation is a long one, which an
/// exception from outside may end.
const LONG: u32 = 256;
/// The kind of the piece in two bits from here on.
const PIECE_AT: u32 = 5;
/// The text is the `format` of a `bytearray`, and so is the result.
const ARRAY: u32 = 128;

/// The kinds of pieces.
const RUN: u32 = 0;
const TEXT_PIECE: u32 = 1;
const FLOAT_PIECE: u32 = 2;
const INT_PIECE: u32 = 3;

// The stages.
const SCAN: u32 = 0;
const APPLY: u32 = 1;
const EMIT: u32 = 2;
const FINISH: u32 = 3;

// The steps of the frame.
const SETUP: u8 = 0;
const WORK: u8 = 1;
const CALL: u8 = 2;
const RECEIVE: u8 = 3;
const DIGITS: u8 = 4;

/// The room of the block at first, besides the length of the format string.
const FIRST_ROOM: usize = 32;
/// The least work of a piece of the format string, so that one step does not
/// walk very many of the shortest ones.
const PIECE_COST: usize = 16;
/// The work of a field, besides its bytes.
const FIELD_COST: usize = 32;
/// The most bytes that a text can have.
const MAX_BYTES: usize = MAX_WORDS * 4;

// Every number of a frame fits a slot: positions and lengths are below
// `MAX_BYTES`, a packed specification is made so (`format/spec.rs`), and the
// index of an argument is one of a tuple that is in the arena.
const _: () = assert!(MAX_BYTES <= Value::INT_MAX as usize);

const fn format_frame(name: Value, owner: Value) -> Stepped {
    Stepped {
        name,
        owner,
        min: 1,
        max: u16::MAX,
        slots: (USED + 2) as u16,
        step: format_step,
        catch: None,
        calls: Calls::NEVER,
    }
}

pub(crate) static STR_FORMAT: Stepped = format_frame(names::FORMAT, object::STR_TYPE);
pub(crate) static BYTES_FORMAT: Stepped = format_frame(names::FORMAT, object::BYTES_TYPE);
pub(crate) static BYTEARRAY_FORMAT: Stepped = format_frame(names::FORMAT, object::BYTEARRAY_TYPE);
pub(crate) static MODULO: Stepped = format_frame(Value::NULL, Value::NULL);

/// Whether this is a `format` method, which takes keywords.
pub(super) fn is_format(operation: &'static Stepped) -> bool {
    [&STR_FORMAT, &BYTES_FORMAT, &BYTEARRAY_FORMAT]
        .into_iter()
        .any(|format| core::ptr::eq(operation, format))
}

fn small(n: usize) -> Result<Value, Fault> {
    let n = i32::try_from(n).ok().and_then(Value::int);
    n.ok_or(Fault::Corrupt)
}

/// The slots of a new frame.
fn initial(pattern: Value, args: Value, dict: Value, modulo: bool) -> Result<[Value; USED], Fault> {
    let mut slots = [Value::NULL; USED];
    for slot in slots.iter_mut().skip(VALUES).take(NUMBERS) {
        *slot = small(0)?;
    }
    for (at, value) in [(PATTERN, pattern), (ARGS, args), (DICT, dict)] {
        *slots.get_mut(at).ok_or(Fault::Corrupt)? = value;
    }
    let flags = if modulo { MODULO_FLAG } else { 0 };
    *slots.get_mut(VALUES + FLAGS).ok_or(Fault::Corrupt)? = small(flags as usize)?;
    Ok(slots)
}

impl Vm<'_> {
    /// Whether the format on top has had a step that used all its work.
    pub(super) fn format_is_long(&self) -> Result<bool, Fault> {
        let below_top = usize::from(self.frame()?.sp).checked_sub(VALUES + FLAGS + 1);
        let flags = self.peek(below_top.ok_or(Fault::Corrupt)?)?.as_int();
        Ok(flags.ok_or(Fault::Corrupt)? as u32 & LONG != 0)
    }

    /// Starts `pattern % argument` in place of the `operands` on top.
    pub(super) fn start_modulo(
        &mut self,
        pattern: Value,
        argument: Value,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let is_dict = argument.is_reference() && self.heap.kind(argument)? == Kind::Dict;
        let dict = if is_dict { argument } else { Value::NULL };
        let slots = initial(pattern, argument, dict, true)?;
        self.push_operation(object::MODULO, &slots, operands, after)
    }

    /// Calls `str.format` or `bytes.format`, which keeps its arguments in a
    /// tuple and a dictionary.
    pub(super) fn call_format(
        &mut self,
        object: Value,
        operation: &'static Stepped,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        if args.positional() == 0 {
            return Err(self.context().raise(Error::ArgumentsMissing(1)));
        }
        let pattern = self.at(args.start())?;
        ops::check_receiver(&mut self.context(), operation.owner, Some(pattern))?;
        let tuple = self.positional_tuple(args)?;
        let keywords = self.keyword_dict(args)?;
        let slots = initial(pattern, tuple, keywords, false)?;
        self.clear(args)?;
        self.push_operation(object, &slots, site.operands(), after)
    }

    /// The positional arguments behind the first.
    fn positional_tuple(&mut self, args: Args) -> Result<Value, Fault> {
        let count = args.positional().saturating_sub(1);
        if count == 0 {
            return Ok(Value::EMPTY_TUPLE);
        }
        let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
        let first = args.start() + 1;
        let items = self.stack.get(first..first + count).ok_or(Fault::Corrupt)?;
        self.heap.fill(tuple, items)?;
        Ok(tuple)
    }

    /// The keyword arguments in a dictionary, in their order, `NULL` without
    /// any. One that is given twice, by name and by `**`, is an error.
    pub(super) fn keyword_dict(&mut self, args: Args) -> Result<Value, Fault> {
        if args.keywords() == 0 {
            return Ok(Value::NULL);
        }
        let made = dict::new_dict(&mut self.heap)?;
        for n in 0..args.keywords() {
            let at = args.start() + args.positional() + 2 * n;
            let (key, value) = (self.at(at)?, self.at(at + 1)?);
            if dict::get(&self.heap, made, key)?.is_some() {
                return Err(self.context().raise(Error::MultipleValues(key)));
            }
            let cost = dict::rebuild_cost(&self.heap, made)?;
            self.context().charge(cost);
            dict::set(&mut self.heap, made, key, value)?;
        }
        Ok(made)
    }
}

/// What the loop of a step does next.
enum Turn {
    Go,
    /// Save the state and go on with this step of the frame.
    Stop(u8),
    Done(Value),
}

#[derive(Clone, Copy)]
struct State {
    v: [Value; VALUES],
    n: [u32; NUMBERS],
    nest: [Value; LEVEL * MAX_NESTING],
}

impl State {
    fn load(frame: &Native<'_, '_>) -> Result<Self, Fault> {
        let mut state = Self {
            v: [Value::NULL; VALUES],
            n: [0; NUMBERS],
            nest: [Value::NULL; LEVEL * MAX_NESTING],
        };
        for (at, value) in state.v.iter_mut().enumerate() {
            *value = frame.slot(at)?;
        }
        for (at, n) in state.n.iter_mut().enumerate() {
            let value = frame.slot(VALUES + at)?.as_int();
            *n = value
                .and_then(|v| u32::try_from(v).ok())
                .ok_or(Fault::Corrupt)?;
        }
        for (at, value) in state.nest.iter_mut().enumerate() {
            *value = frame.slot(NEST + at)?;
        }
        Ok(state)
    }

    fn save(&self, frame: &mut Native<'_, '_>) -> Result<(), Fault> {
        for (at, &value) in self.v.iter().enumerate() {
            frame.set_slot(at, value)?;
        }
        for (at, &n) in self.n.iter().enumerate() {
            frame.set_slot(VALUES + at, small(n as usize)?)?;
        }
        for (at, &value) in self.nest.iter().enumerate() {
            frame.set_slot(NEST + at, value)?;
        }
        Ok(())
    }

    fn get(&self, at: usize) -> u32 {
        self.n.get(at).copied().unwrap_or(0)
    }

    fn set(&mut self, at: usize, n: u32) {
        if let Some(slot) = self.n.get_mut(at) {
            *slot = n;
        }
    }

    fn size(&self, at: usize) -> usize {
        self.get(at) as usize
    }

    fn set_size(&mut self, at: usize, n: usize) -> Result<(), Fault> {
        self.set(at, u32::try_from(n).map_err(|_| Fault::Corrupt)?);
        Ok(())
    }

    fn value(&self, at: usize) -> Value {
        self.v.get(at).copied().unwrap_or(Value::NULL)
    }

    fn set_value(&mut self, at: usize, value: Value) {
        if let Some(slot) = self.v.get_mut(at) {
            *slot = value;
        }
    }

    fn flag(&self, flag: u32) -> bool {
        self.get(FLAGS) & flag != 0
    }

    fn set_flag(&mut self, flag: u32, on: bool) {
        let flags = self.get(FLAGS);
        self.set(FLAGS, if on { flags | flag } else { flags & !flag });
    }

    fn piece(&self) -> u32 {
        self.get(FLAGS) >> PIECE_AT & 3
    }

    fn spec(&self) -> Spec {
        Spec::unpack([self.get(SPEC), self.get(SPEC + 1), self.get(SPEC + 2)])
    }

    fn set_spec(&mut self, spec: &Spec) {
        for (at, n) in spec.pack().into_iter().enumerate() {
            self.set(SPEC + at, n);
        }
    }

    /// Goes on to write a piece of this kind.
    fn emit(&mut self, kind: u32, spec: &Spec) {
        self.set_spec(spec);
        let flags = self.get(FLAGS) & !(3 << PIECE_AT);
        self.set(FLAGS, flags | kind << PIECE_AT);
        self.set(DONE, 0);
        self.set(STAGE, EMIT);
    }

    /// Goes on to write `len` bytes of the format string from `from` on.
    fn run(&mut self, from: usize, len: usize) -> Result<(), Fault> {
        self.set_size(FROM, from)?;
        self.set_size(CUT, len)?;
        self.emit(RUN, &Spec::PERCENT);
        Ok(())
    }

    /// Asks `str` or `repr` for a text of the value, which the field then has.
    fn convert(&mut self, repr: bool) -> Turn {
        let callee = if repr { object::REPR } else { object::STR_NEW };
        self.set_value(CALLEE, callee);
        self.set_value(CALL_ARG, self.value(VALUE));
        Turn::Stop(CALL)
    }
}

fn format_step(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        SETUP => return set_up(frame),
        WORK => return work(frame),
        CALL => Step::Call {
            arguments: 1,
            then: RECEIVE,
        },
        RECEIVE => {
            let result = frame.top()?;
            frame.pop()?;
            frame.set_slot(VALUE, result)?;
            frame.set_slot(VALUES + STAGE, small(APPLY as usize)?)?;
            Step::More(WORK)
        }
        DIGITS => match step_to_str(frame, JOB)? {
            Some(text) => {
                frame.set_slot(VALUE, text)?;
                Step::More(WORK)
            }
            None => {
                let flags = frame.slot(VALUES + FLAGS)?.as_int();
                let flags = flags.ok_or(Fault::Corrupt)? as u32 | LONG;
                frame.set_slot(VALUES + FLAGS, small(flags as usize)?)?;
                Step::More(DIGITS)
            }
        },
        _ => return Err(Fault::Corrupt),
    })
}

/// Allocates the block of the text.
fn set_up(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut state = State::load(frame)?;
    let cx = &mut frame.context();
    let mut pattern = state.value(PATTERN);
    let len = bytes(cx.heap, pattern)?.len();
    // A `bytearray` could change while a call of the frame runs, so the
    // frame walks a copy, which it makes in one go.
    if bytearray::is(cx.heap, pattern)? {
        let copy = cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
        text::copy(cx.heap, pattern, 0, copy, 0, len)?;
        cx.charge(len / 4);
        pattern = copy;
        state.set_value(PATTERN, copy);
        state.set_flag(ARRAY, true);
    }
    let str = matches!(string::text(cx.heap, pattern)?, Some(Text::Str(_)));
    let kind = if str { Kind::Str } else { Kind::Bytes };
    let room = len.saturating_add(FIRST_ROOM).min(MAX_BYTES);
    state.set_value(OUT, cx.heap.alloc_bytes_uninit(kind, room)?);
    state.set_flag(BYTES_OUT, !str);
    // `format` starts at automatic numbering 0.
    let first = if state.flag(MODULO_FLAG) { 0 } else { 1 };
    state.set(NEXT, first);
    state.save(frame)?;
    Ok(Step::More(WORK))
}

fn work(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let mut state = State::load(frame)?;
    let mut budget = TEXT_STEP;
    let mut job = [Value::NULL; TO_STR_SLOTS];
    let turn = loop {
        if budget == 0 {
            break Turn::Stop(WORK);
        }
        let mut cx = frame.context();
        match advance(&mut cx, &mut state, &mut job, &mut budget)? {
            Turn::Go => {}
            turn => break turn,
        }
    };
    frame.context().charge((TEXT_STEP - budget) / 4);
    let then = match turn {
        Turn::Done(value) => return Ok(Step::Done(value)),
        Turn::Stop(then) => then,
        Turn::Go => return Err(Fault::Corrupt),
    };
    if then == WORK && budget == 0 {
        state.set_flag(LONG, true);
    }
    if then == DIGITS {
        for (at, value) in job.into_iter().enumerate() {
            frame.set_slot(JOB + at, value)?;
        }
    }
    state.save(frame)?;
    Ok(Step::More(then))
}

fn advance(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    budget: &mut usize,
) -> Result<Turn, Fault> {
    match state.get(STAGE) {
        SCAN => scan(cx, state, job, budget),
        APPLY => {
            spend(budget, FIELD_COST);
            match state.flag(MODULO_FLAG) {
                true => apply_percent(cx, state, job),
                false => apply_field(cx, state, job, budget),
            }
        }
        EMIT => emit(cx, state, budget),
        _ => finish(cx, state, budget),
    }
}

fn spend(budget: &mut usize, n: usize) {
    *budget = budget.saturating_sub(n);
}

fn bytes<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    buffer(heap, value)?.ok_or(Fault::Corrupt)
}

fn refuse(cx: &mut Context<'_, '_>, what: FormatText) -> Fault {
    cx.raise(Error::Format(what))
}

/// The error of a specification for a value.
fn spec_error(cx: &mut Context<'_, '_>, error: FormatError, value: Value) -> Result<Fault, Fault> {
    let what = match error {
        FormatError::Invalid => FormatText::Invalid,
        FormatError::SignInString => FormatText::SignInString,
        FormatError::SignWithChar => FormatText::SignWithChar,
        FormatError::EqualsInString => FormatText::EqualsInString,
        FormatError::UnknownCode(code) => {
            let class = ops::type_name(cx, value)?;
            return Ok(cx.raise(Error::UnknownFormat { code, class }));
        }
    };
    Ok(refuse(cx, what))
}

/// The number of arguments that `%` and `format` take by position.
fn count(heap: &Heap<'_>, args: Value) -> Result<usize, Fault> {
    if args == Value::EMPTY_TUPLE {
        return Ok(0);
    }
    let tuple = args.is_reference() && heap.kind(args)? == Kind::Tuple;
    Ok(match tuple {
        true => heap.values(args)?.len(),
        false => 1,
    })
}

/// Argument `n`, which is below [`count`].
fn argument(heap: &Heap<'_>, args: Value, n: usize) -> Result<Value, Fault> {
    let tuple = args.is_reference() && heap.kind(args)? == Kind::Tuple;
    Ok(match tuple {
        true => heap.values(args)?.get(n).ok_or(Fault::Corrupt)?,
        false => args,
    })
}

fn scan(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    budget: &mut usize,
) -> Result<Turn, Fault> {
    let depth = state.size(DEPTH);
    let at = state.size(POS);
    let length = bytes(cx.heap, state.value(PATTERN))?.len();
    let end = match depth.checked_sub(1) {
        Some(level) => {
            let end = state
                .nest
                .get(level * LEVEL + 2)
                .copied()
                .and_then(Value::as_int);
            end.and_then(|n| usize::try_from(n).ok())
                .ok_or(Fault::Corrupt)?
        }
        None => length,
    };
    if at >= end {
        return match depth {
            0 => {
                state.set(STAGE, FINISH);
                state.set(DONE, 0);
                Ok(Turn::Go)
            }
            _ => close(cx, state, job, end),
        };
    }
    match state.flag(MODULO_FLAG) {
        true => scan_percent(cx, state, budget),
        false => scan_format(cx, state, end, budget),
    }
}

/// The nested specification is done: parses the text that it made, takes it
/// back and formats the value of its field. The step ends here, so that the
/// state is saved before anything is written over that text.
fn close(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    end: usize,
) -> Result<Turn, Fault> {
    let depth = state.size(DEPTH).checked_sub(1).ok_or(Fault::Corrupt)?;
    let base = depth * LEVEL;
    let value = state.nest.get(base).copied().ok_or(Fault::Corrupt)?;
    let mark = state.nest.get(base + 1).copied().and_then(Value::as_int);
    let mark = mark
        .and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)?;
    let numeric = looks_numeric(cx, value)?;
    let text = cx.heap.bytes(state.value(OUT))?;
    let text = text.get(mark..state.size(LEN)).ok_or(Fault::Corrupt)?;
    let length = text.len();
    let parsed = parse_spec(text, numeric);
    state.set_size(LEN, mark)?;
    state.set_size(POS, end + 1)?;
    state.set_size(DEPTH, depth)?;
    for slot in state.nest.iter_mut().skip(base).take(LEVEL) {
        *slot = Value::NULL;
    }
    state.set_value(VALUE, value);
    cx.charge(length / 4);
    let spec = match parsed {
        Ok(spec) => spec,
        Err(error) => return Err(spec_error(cx, error, value)?),
    };
    Ok(match apply_spec(cx, state, job, &spec)? {
        Turn::Go => Turn::Stop(WORK),
        turn => turn,
    })
}

/// A specification ends at a NUL byte, as the C string of MicroPython does.
fn parse_spec(text: &[u8], numeric: bool) -> Result<Spec, FormatError> {
    let end = text.iter().position(|&b| b == 0).unwrap_or(text.len());
    Spec::parse(text.get(..end).unwrap_or_default(), numeric)
}

fn scan_format(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    end: usize,
    budget: &mut usize,
) -> Result<Turn, Fault> {
    let at = state.size(POS);
    let pattern = bytes(cx.heap, state.value(PATTERN))?;
    let piece = format::item(pattern, at, end);
    let piece = match piece {
        Ok(piece) => piece,
        Err(what) => return Err(refuse(cx, what)),
    };
    match piece {
        Item::Literal { from, len, next } => {
            state.set_size(POS, next)?;
            state.run(from, len)?;
            spend(budget, PIECE_COST);
        }
        Item::Field {
            name,
            conversion,
            spec,
            next,
        } => {
            state.set_size(POS, next)?;
            spend(budget, FIELD_COST + (next - at));
            let value = field_value(cx, state, name)?;
            state.set_value(VALUE, value);
            state.set_flag(HAS_SPEC, spec.is_some());
            if let Some(Range { from, to }) = spec {
                state.set_size(CUT, from)?;
                state.set_size(FROM, to)?;
            }
            state.set(STAGE, APPLY);
            // Without a specification the value is written as `str` does.
            if conversion.is_some() || spec.is_none() {
                let repr = conversion == Some(b'r');
                let str = matches!(string::text(cx.heap, value)?, Some(Text::Str(_)));
                if repr || !str {
                    return Ok(state.convert(repr));
                }
            }
        }
    }
    Ok(Turn::Go)
}

/// The argument that a field names.
fn field_value(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    name: Option<Range>,
) -> Result<Value, Fault> {
    let args = state.value(ARGS);
    let arguments = count(cx.heap, args)?;
    let Some(Range { from, to }) = name else {
        let Some(next) = state.size(NEXT).checked_sub(1) else {
            return Err(refuse(cx, FormatText::ToAutomatic));
        };
        if next >= arguments {
            return Err(cx.raise(Error::IndexRange(names::TUPLE)));
        }
        state.set_size(NEXT, next + 2)?;
        return argument(cx.heap, args, next);
    };
    let pattern = bytes(cx.heap, state.value(PATTERN))?;
    let name = pattern.get(from..to).ok_or(Fault::Corrupt)?;
    if name.first().is_some_and(u8::is_ascii_digit) {
        let digits = name.iter().take_while(|b| b.is_ascii_digit()).count();
        let index = name.iter().take(digits).fold(0usize, |n, &b| {
            n.saturating_mul(10).saturating_add(usize::from(b - b'0'))
        });
        let rest = digits < name.len();
        if state.get(NEXT) > 1 {
            return Err(refuse(cx, FormatText::ToManual));
        }
        if index >= arguments {
            return Err(cx.raise(Error::IndexRange(names::TUPLE)));
        }
        state.set(NEXT, 0);
        if rest {
            return Err(cx.raise(Error::AttributesUnsupported));
        }
        return argument(cx.heap, args, index);
    }
    let end = name.iter().position(|&b| b == b'.' || b == b'[');
    let end = end.map_or(to, |end| from + end);
    let key = key(cx, state.value(PATTERN), from, end)?;
    let keywords = state.value(DICT);
    let found = match keywords.is_null() {
        true => None,
        false => dict::get(cx.heap, keywords, key)?,
    };
    let Some(found) = found else {
        return Err(cx.raise(Error::Key(key)));
    };
    if end < to {
        return Err(cx.raise(Error::AttributesUnsupported));
    }
    Ok(found)
}

/// The `str` of bytes of the format string, which names a key.
fn key(cx: &mut Context<'_, '_>, pattern: Value, from: usize, to: usize) -> Result<Value, Fault> {
    let name = bytes(cx.heap, pattern)?
        .get(from..to)
        .ok_or(Fault::Corrupt)?;
    if core::str::from_utf8(name).is_err() {
        return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
    }
    // A copy, because interning allocates.
    let len = name.len();
    cx.charge(len / 4);
    let value = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
    text::copy(cx.heap, pattern, from, value, 0, len)?;
    let interned = cx.names.intern_value(cx.heap, value)?;
    interned.map_err(|_| Fault::Corrupt)
}

/// Whether a value is a number for the defaults of a specification.
fn looks_numeric(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    let number = ops::as_number(class::native_part(cx.heap, value)?);
    Ok(int::is_int(cx.heap, number)? || float::is_float(cx.heap, number)?)
}

/// What a field of `format` does with its value once that is what it is to
/// write.
fn apply_field(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    budget: &mut usize,
) -> Result<Turn, Fault> {
    let value = state.value(VALUE);
    if !state.flag(HAS_SPEC) {
        return apply_spec(
            cx,
            state,
            job,
            &Spec {
                align: Align::Left,
                percent: false,
                ..Spec::PERCENT
            },
        );
    }
    state.set_flag(HAS_SPEC, false);
    let (from, to) = (state.size(CUT), state.size(FROM));
    let numeric = looks_numeric(cx, value)?;
    let text = bytes(cx.heap, state.value(PATTERN))?;
    let text = text.get(from..to).ok_or(Fault::Corrupt)?;
    spend(budget, text.len());
    if !text.iter().any(|&b| b == b'{' || b == b'}') {
        let parsed = parse_spec(text, numeric);
        return match parsed {
            Ok(spec) => apply_spec(cx, state, job, &spec),
            Err(error) => Err(spec_error(cx, error, value)?),
        };
    }
    // The fields inside are formatted first.
    let depth = state.size(DEPTH);
    if depth >= MAX_NESTING {
        return Err(cx.raise(Error::Recursion));
    }
    let level = [value, small(state.size(LEN))?, small(to)?];
    for (slot, value) in state.nest.iter_mut().skip(depth * LEVEL).zip(level) {
        *slot = value;
    }
    state.set_size(DEPTH, depth + 1)?;
    state.set_size(POS, from)?;
    state.set(STAGE, SCAN);
    Ok(Turn::Go)
}

/// Formats the value of a field of `format` with its specification.
fn apply_spec(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    spec: &Spec,
) -> Result<Turn, Fault> {
    let value = state.value(VALUE);
    let number = ops::as_number(class::native_part(cx.heap, value)?);
    if int::is_int(cx.heap, number)? {
        return match spec.integer() {
            Ok(Integer::Digits(style)) => digits(cx, state, job, number, style, spec),
            Ok(Integer::Char) => character(cx, state, number, spec),
            Ok(Integer::Float) => real(cx, state, spec),
            Err(error) => Err(spec_error(cx, error, value)?),
        };
    }
    if float::is_float(cx.heap, number)? {
        return real(cx, state, spec);
    }
    if let Err(error) = spec.check_text() {
        return Err(spec_error(cx, error, value)?);
    }
    if string::text(cx.heap, value)?.is_none() {
        let given = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::NotStr(given)));
    }
    write_text(cx, state, spec)
}

/// A float, or an integer as one.
fn float_of(cx: &Context<'_, '_>, value: Value) -> Result<f32, Fault> {
    let value = class::native_part(cx.heap, value)?;
    match float::is_float(cx.heap, value)? {
        true => float::get(cx.heap, value),
        false => int::to_f32(cx.heap, ops::as_number(value)),
    }
}

/// Goes on to write the value as a float, which the specification must allow.
fn real(cx: &mut Context<'_, '_>, state: &mut State, spec: &Spec) -> Result<Turn, Fault> {
    let value = state.value(VALUE);
    let x = float_of(cx, value)?;
    if let Err(error) = format::float_field(x, spec) {
        return Err(spec_error(cx, error, value)?);
    }
    state.emit(FLOAT_PIECE, spec);
    Ok(Turn::Go)
}

/// Goes on to write an integer with digits in the given style.
fn digits(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
    number: Value,
    style: Style,
    spec: &Spec,
) -> Result<Turn, Fault> {
    let zero = small(0)?;
    let negative = int::compare(cx.heap, number, zero)?.is_lt();
    let style = Style {
        sign: false,
        ..style
    };
    state.set_flag(NEGATIVE, negative);
    match int::to_str(cx.heap, number, style)? {
        Begun::Done(text) => {
            state.set_value(VALUE, text);
            state.emit(INT_PIECE, spec);
            Ok(Turn::Go)
        }
        Begun::Job(made) => {
            *job = made.save()?;
            state.emit(INT_PIECE, spec);
            Ok(Turn::Stop(DIGITS))
        }
    }
}

/// Goes on to write the character with this number.
fn character(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    value: Value,
    spec: &Spec,
) -> Result<Turn, Fault> {
    let code = u32::try_from(word(cx, value)?).ok();
    let Some(code) = code.filter(|&code| code < 0x11_0000) else {
        return Err(cx.raise(Error::CharOverflow));
    };
    // A surrogate is no character that a `str` can hold.
    let Some(char) = char::from_u32(code) else {
        return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
    };
    let made = text::intern(cx, char.encode_utf8(&mut [0; 4]).as_bytes())?;
    state.set_value(VALUE, made);
    state.set_size(CUT, char.len_utf8())?;
    state.emit(TEXT_PIECE, spec);
    Ok(Turn::Go)
}

/// Goes on to write the text in the value, cut to the precision. A cut goes
/// between characters of a `str`.
fn write_text(cx: &mut Context<'_, '_>, state: &mut State, spec: &Spec) -> Result<Turn, Fault> {
    let value = state.value(VALUE);
    let str = matches!(string::text(cx.heap, value)?, Some(Text::Str(_)));
    let text = bytes(cx.heap, value)?;
    let len = text.len();
    let mut cut = spec.precision.map_or(len, |p| len.min(p as usize));
    if str {
        // At most 3 bytes go on with a character.
        while cut > 0 && cut < len && text.get(cut).is_some_and(|&b| text::is_continuation(b)) {
            cut -= 1;
        }
    } else if !state.flag(BYTES_OUT) {
        state.set_flag(RAW, true);
    }
    state.set_size(CUT, cut)?;
    state.emit(TEXT_PIECE, spec);
    Ok(Turn::Go)
}

fn scan_percent(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    budget: &mut usize,
) -> Result<Turn, Fault> {
    let at = state.size(POS);
    let pattern = state.value(PATTERN);
    let piece = format::percent(bytes(cx.heap, pattern)?, at);
    let piece = match piece {
        Ok(piece) => piece,
        Err(what) => return Err(refuse(cx, what)),
    };
    let (mut from, mut value) = (at + 1, None);
    match piece {
        Percent::Literal { from, len, next } => {
            state.set_size(POS, next)?;
            state.run(from, len)?;
            spend(budget, PIECE_COST);
            return Ok(Turn::Go);
        }
        Percent::Key { key: name } => {
            let dict_of = state.value(DICT);
            if dict_of.is_null() {
                return Err(cx.raise(Error::FormatNeedsDict));
            }
            let Some(Range { from: start, to }) = name else {
                return Err(refuse(cx, FormatText::IncompleteKey));
            };
            state.set(NEXT, 1);
            let name = key(cx, pattern, start, to)?;
            let Some(found) = dict::get(cx.heap, dict_of, name)? else {
                return Err(cx.raise(Error::Key(name)));
            };
            (from, value) = (to + 1, Some(found));
        }
        Percent::Plain => {}
    }
    let conversion = format::conversion(bytes(cx.heap, pattern)?, from);
    let mut spec = conversion.spec;
    let width = amount(cx, state, conversion.width)?;
    let precision = amount(cx, state, conversion.precision)?;
    spec.width = width;
    spec.precision = precision;
    let Some(code) = conversion.code else {
        return Err(refuse(cx, FormatText::Incomplete));
    };
    let value = match value {
        Some(value) => value,
        None => take(cx, state)?,
    };
    if !b"cdiueEfFgGorsxX".contains(&code) {
        let index = u32::try_from(conversion.at).map_err(|_| Fault::Corrupt)?;
        return Err(cx.raise(Error::UnsupportedFormat { code, index }));
    }
    spec.kind = Some(match code {
        b'i' | b'u' => b'd',
        code => code,
    });
    spend(budget, FIELD_COST + (conversion.at - at));
    state.set_size(POS, conversion.at + 1)?;
    state.set_value(VALUE, value);
    state.set_spec(&spec);
    state.set(STAGE, APPLY);
    if matches!(code, b'r' | b's') {
        let repr = code == b'r';
        // A `str` is its own `str`, and `bytes` go as they are into `bytes`.
        let as_is = match string::text(cx.heap, value)? {
            Some(Text::Str(_)) => !repr,
            Some(Text::Bytes(_)) => !repr && state.flag(BYTES_OUT),
            None => false,
        };
        if !as_is {
            return Ok(state.convert(repr));
        }
    }
    Ok(Turn::Go)
}

/// The next argument of `%`.
fn take(cx: &mut Context<'_, '_>, state: &mut State) -> Result<Value, Fault> {
    let args = state.value(ARGS);
    let next = state.size(NEXT);
    if next >= count(cx.heap, args)? {
        return Err(cx.raise(Error::NotEnoughArguments));
    }
    state.set_size(NEXT, next + 1)?;
    argument(cx.heap, args, next)
}

/// A width or precision. A negative one of `*` counts as not given.
fn amount(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    amount: Amount,
) -> Result<Option<u32>, Fault> {
    Ok(match amount {
        Amount::None => None,
        Amount::Given(n) => Some(n),
        Amount::Star => {
            let value = take(cx, state)?;
            u32::try_from(word(cx, value)?).ok()
        }
    })
}

/// Formats the value of a conversion of `%`.
fn apply_percent(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    job: &mut [Value; TO_STR_SLOTS],
) -> Result<Turn, Fault> {
    let value = state.value(VALUE);
    let mut spec = state.spec();
    let code = spec.kind.ok_or(Fault::Corrupt)?;
    let number = ops::as_number(class::native_part(cx.heap, value)?);
    let is_int = int::is_int(cx.heap, number)?;
    let is_float = float::is_float(cx.heap, number)?;
    match code {
        // Text has no zeros in front.
        b'c' | b'r' | b's' => {
            spec.after_sign = false;
            spec.fill = b' ';
            if code == b'c' {
                spec.precision = None;
                spec.kind = None;
                if let Some(Text::Str(text)) = string::text(cx.heap, value)? {
                    if text.len() != 1 {
                        return Err(cx.raise(Error::CharNeeded));
                    }
                    return write_text(cx, state, &spec);
                }
                if !is_int {
                    return Err(cx.raise(Error::IntegerNeeded));
                }
                return character(cx, state, number, &spec);
            }
            spec.kind = None;
            write_text(cx, state, &spec)
        }
        b'd' | b'o' | b'x' | b'X' => {
            let number = match () {
                () if is_int => number,
                () if is_float && code == b'd' => {
                    let x = float::get(cx.heap, number)?;
                    let made = int::from_f32(cx.heap, x);
                    made.map_err(|failure| number::int_fault(cx, failure))?
                }
                () => {
                    let name = ops::type_name(cx, value)?;
                    return Err(cx.raise(Error::CannotConvertInt(name)));
                }
            };
            let style = Style {
                base: match code {
                    b'd' => 10,
                    b'o' => 8,
                    _ => 16,
                },
                upper: code == b'X',
                ..Style::DECIMAL
            };
            state.set_value(VALUE, number);
            digits(cx, state, job, number, style, &spec)
        }
        _ => {
            if !is_int && !is_float {
                let name = ops::type_name(cx, value)?;
                return Err(cx.raise(Error::CannotConvertFloat(name)));
            }
            real(cx, state, &spec)
        }
    }
}

/// The piece in hand as a field. A run has none.
fn field(cx: &Context<'_, '_>, state: &State) -> Result<Field, Fault> {
    let spec = state.spec();
    let value = state.value(VALUE);
    match state.piece() {
        TEXT_PIECE => Ok(format::text_field(value, state.size(CUT), &spec)),
        FLOAT_PIECE => {
            let x = float_of(cx, value)?;
            format::float_field(x, &spec).map_err(|_| Fault::Corrupt)
        }
        INT_PIECE => format::integer_field(cx.heap, value, state.flag(NEGATIVE), &spec),
        _ => Err(Fault::Corrupt),
    }
}

/// Writes the piece behind the text, growing the block first if it must.
fn emit(cx: &mut Context<'_, '_>, state: &mut State, budget: &mut usize) -> Result<Turn, Fault> {
    let run = state.piece() == RUN;
    let made = match run {
        true => None,
        false => Some(field(cx, state)?),
    };
    let piece = made.map_or(state.size(CUT), |field| field.len());
    let len = state.size(LEN);
    let need = len.checked_add(piece).ok_or(Fault::NoSpace)?;
    if need > MAX_BYTES {
        return Err(Fault::NoSpace);
    }
    let out = state.value(OUT);
    let room = cx.heap.bytes(out)?.len();
    if need > room {
        return grow(cx, state, need, room, budget);
    }
    let mut done = state.size(DONE);
    let complete = match made {
        Some(field) => field.copy_step(cx.heap, out, len, &mut done, budget)?,
        None => {
            let count = (piece - done).min(*budget);
            let from = state.size(FROM) + done;
            text::copy(cx.heap, state.value(PATTERN), from, out, len + done, count)?;
            done += count;
            spend(budget, count.max(1));
            done >= piece
        }
    };
    match complete {
        true => {
            state.set_size(LEN, need)?;
            state.set(STAGE, SCAN);
        }
        false => state.set_size(DONE, done)?,
    }
    Ok(Turn::Go)
}

/// Makes the block at least `need` bytes long, a piece of the copy at a time.
fn grow(
    cx: &mut Context<'_, '_>,
    state: &mut State,
    need: usize,
    room: usize,
    budget: &mut usize,
) -> Result<Turn, Fault> {
    if state.value(GROWN).is_null() {
        let larger = room.saturating_mul(2).max(need).min(MAX_BYTES);
        let kind = cx.heap.kind(state.value(OUT))?;
        state.set_value(GROWN, cx.heap.alloc_bytes_uninit(kind, larger)?);
        state.set(MOVED, 0);
    }
    let (moved, len) = (state.size(MOVED), state.size(LEN));
    let count = len.saturating_sub(moved).min(*budget);
    let grown = state.value(GROWN);
    cx.heap
        .copy_bytes(state.value(OUT), moved, grown, moved, count)?;
    spend(budget, count.max(1));
    state.set_size(MOVED, moved + count)?;
    if moved + count >= len {
        state.set_value(OUT, grown);
        state.set_value(GROWN, Value::NULL);
    }
    Ok(Turn::Go)
}

/// Checks that `%` used all its arguments and that a `str` is UTF-8, and cuts
/// the block to the text.
fn finish(cx: &mut Context<'_, '_>, state: &mut State, budget: &mut usize) -> Result<Turn, Fault> {
    if state.flag(MODULO_FLAG)
        && state.value(DICT).is_null()
        && state.size(NEXT) != count(cx.heap, state.value(ARGS))?
    {
        return Err(cx.raise(Error::NotAllConverted));
    }
    let out = state.value(OUT);
    let len = state.size(LEN);
    if state.flag(RAW) {
        let at = state.size(DONE);
        if at < len {
            let text = cx.heap.bytes(out)?;
            let end = len.min(at + text::CHUNK);
            let chunk = text.get(at..end).ok_or(Fault::Corrupt)?;
            let Some(valid) = text::valid_utf8(chunk, end == len) else {
                return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
            };
            state.set_size(DONE, at + valid)?;
            spend(budget, valid);
            return Ok(Turn::Go);
        }
    }
    cx.heap.shrink_bytes(out, len)?;
    if state.flag(ARRAY) {
        return bytearray::wrap(cx.heap, out).map(Turn::Done);
    }
    text::shared(cx, out).map(Turn::Done)
}
