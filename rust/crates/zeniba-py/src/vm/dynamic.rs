//! Source that becomes code while the program runs: `compile`, `eval`, `exec`
//! and what starts a VM from a source. MicroPython does the same in
//! `py/builtinevex.c`, in one go; here the parser, the compiler and the loader
//! take steps, and their state is one block.

// What the functions take and which namespaces the code gets follow
// `builtinevex.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/builtinevex.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use core::fmt::Write;

use super::Vm;
use super::native::{Native, Step};
use crate::class;
use crate::code;
use crate::compile::codegen::{Compiled, compile_step, new_compiler};
use crate::compile::parser::{Input, Parsed, new_parser, parse_step};
use crate::exception::{self, trace};
use crate::heap::{Heap, Kind};
use crate::loader::{Load, load_step, new_loader};
use crate::object::{self, Calls, Stepped};
use crate::string::{self, Text};
use crate::{Context, Error, Fault, Value, names, ops};

// The values of a build: how far it is, the parser, compiler or loader that
// is at work, the name of the source file and what the source is.
const STAGE: usize = 0;
const WORK: usize = 1;
const FILE: usize = 2;
const INPUT: usize = 3;
const BUILD: usize = 4;

const PARSE: i32 = 0;
const COMPILE: i32 = 1;
const LOAD: i32 = 2;

const INPUTS: [Input; 3] = [Input::File, Input::Single, Input::Eval];

/// What a step of a build gives.
pub(super) enum Progress {
    More,
    /// The code block of the module.
    Code(Value),
    /// The source is wrong, and this is the exception that says so.
    Raise(Value),
}

fn small(n: i32) -> Result<Value, Fault> {
    Value::int(n).ok_or(Fault::Corrupt)
}

fn item(heap: &Heap<'_>, block: Value, at: usize) -> Result<Value, Fault> {
    heap.values(block)?.get(at).ok_or(Fault::Corrupt)
}

pub(super) fn set_item(
    heap: &mut Heap<'_>,
    block: Value,
    at: usize,
    value: Value,
) -> Result<(), Fault> {
    match heap.values_mut(block)?.set(at, value) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

/// The work on a source: `source` is a `str` or `bytes`, which nothing can
/// change, and `file` a `str`.
pub(super) fn new_build(
    heap: &mut Heap<'_>,
    source: Value,
    file: Value,
    input: Input,
) -> Result<Value, Fault> {
    let parser = new_parser(heap, source, input)?;
    let build = heap.alloc(Kind::Values, BUILD)?;
    let input = INPUTS.iter().position(|&i| i == input);
    let input = input.and_then(|i| i32::try_from(i).ok());
    set_item(heap, build, STAGE, small(PARSE)?)?;
    set_item(heap, build, WORK, parser)?;
    set_item(heap, build, FILE, file)?;
    set_item(heap, build, INPUT, small(input.ok_or(Fault::Corrupt)?)?)?;
    Ok(build)
}

/// A build of an image that is in the arena already.
pub(super) fn new_image_build(
    heap: &mut Heap<'_>,
    image: Value,
    file: Value,
) -> Result<Value, Fault> {
    let loader = new_loader(heap, image)?;
    let build = heap.alloc(Kind::Values, BUILD)?;
    set_item(heap, build, STAGE, small(LOAD)?)?;
    set_item(heap, build, WORK, loader)?;
    set_item(heap, build, FILE, file)?;
    Ok(build)
}

/// Goes on with a build until the fuel of the context is used up or a stage
/// ends. After [`Fault::NoSpace`] the same call can be repeated.
pub(super) fn build_step(cx: &mut Context<'_, '_>, build: Value) -> Result<Progress, Fault> {
    let stage = item(cx.heap, build, STAGE)?
        .as_int()
        .ok_or(Fault::Corrupt)?;
    let work = item(cx.heap, build, WORK)?;
    let file = item(cx.heap, build, FILE)?;
    match stage {
        PARSE => match parse_step(cx.heap, cx.names, work, cx.fuel)? {
            Parsed::More => Ok(Progress::More),
            Parsed::Done(root) => {
                let input = item(cx.heap, build, INPUT)?.as_int();
                let input = input.and_then(|i| usize::try_from(i).ok());
                let input = input.and_then(|i| INPUTS.get(i).copied());
                let input = input.ok_or(Fault::Corrupt)?;
                let compiler = new_compiler(cx.heap, root, file, input)?;
                set_item(cx.heap, build, WORK, compiler)?;
                set_item(cx.heap, build, STAGE, small(COMPILE)?)?;
                Ok(Progress::More)
            }
            Parsed::Failed { error, line } => {
                let message = format_args!("{error}");
                let exception = new_message(cx.heap, error.class(), message)?;
                // A parse has no block to name.
                note(cx.heap, exception, file, line, Value::NULL)?;
                Ok(Progress::Raise(exception))
            }
        },
        COMPILE => match compile_step(cx.heap, work, cx.fuel)? {
            Compiled::More => Ok(Progress::More),
            Compiled::Done(image) => {
                let loader = new_loader(cx.heap, image)?;
                set_item(cx.heap, build, WORK, loader)?;
                set_item(cx.heap, build, STAGE, small(LOAD)?)?;
                Ok(Progress::More)
            }
            Compiled::Failed { error, line, block } => {
                let message = format_args!("{error}");
                let exception = new_message(cx.heap, error.class(), message)?;
                note(cx.heap, exception, file, line, block)?;
                Ok(Progress::Raise(exception))
            }
        },
        LOAD => {
            cx.charge(16);
            match load_step(cx.heap, cx.names, work, 1)? {
                Load::More => Ok(Progress::More),
                Load::Done(code) => Ok(Progress::Code(code)),
                // What our compiler writes, our loader takes, short of a
                // limit of the loader.
                Load::Failed(error) => Err(cx.raise(Error::Load(error))),
            }
        }
        _ => Err(Fault::Corrupt),
    }
}

/// A short message without memory of its own.
struct Message {
    bytes: [u8; 96],
    len: usize,
}

impl Write for Message {
    fn write_str(&mut self, text: &str) -> core::fmt::Result {
        let end = self.len.checked_add(text.len()).ok_or(core::fmt::Error)?;
        let room = self.bytes.get_mut(self.len..end).ok_or(core::fmt::Error)?;
        room.copy_from_slice(text.as_bytes());
        self.len = end;
        Ok(())
    }
}

/// An exception of `class` with this message as its argument.
pub(super) fn new_message(
    heap: &mut Heap<'_>,
    class: Value,
    message: core::fmt::Arguments<'_>,
) -> Result<Value, Fault> {
    let mut text = Message {
        bytes: [0; 96],
        len: 0,
    };
    text.write_fmt(message).map_err(|_| Fault::Corrupt)?;
    let text = text.bytes.get(..text.len).ok_or(Fault::Corrupt)?;
    let text = string::new_str(heap, text)?.ok_or(Fault::Corrupt)?;
    let args = heap.alloc_filling(Kind::Tuple, 1)?;
    heap.fill(args, &[text])?;
    exception::new(heap, class, args)
}

/// Puts the place in the source into the traceback.
fn note(
    heap: &mut Heap<'_>,
    exception: Value,
    file: Value,
    line: u32,
    function: Value,
) -> Result<(), Fault> {
    trace::reserve(heap, exception, 1)?;
    let entry = trace::Entry {
        file,
        line,
        function,
    };
    trace::add(heap, exception, entry)
}

/// A code object of this code block.
fn new_code_object(heap: &mut Heap<'_>, block: Value) -> Result<Value, Fault> {
    let object = heap.alloc(Kind::CodeObject, 1)?;
    set_item(heap, object, 0, block)?;
    Ok(object)
}

fn is_code_object(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::CodeObject)
}

pub(crate) fn print_code(cx: &mut Context<'_, '_>, _: Value) -> Result<(), Fault> {
    cx.host.write(b"<code>");
    Ok(())
}

// The slots of the three functions: the arguments first, filled up with
// `None`, then what the frame keeps.
const ARGUMENTS: usize = 6;
/// The source, the build or the code block.
const STATE: usize = 6;
const GLOBALS: usize = 7;
const LOCALS: usize = 8;
const NAME: usize = 9;
/// A copy of a source that could change, and how far it is.
const COPY: usize = 10;
const COPIED: usize = 11;
const SLOTS: u16 = 14;
/// Bytes of a source that one step copies.
const COPY_PIECE: usize = 4096;
/// Bytes that one step of `__repl_print__` writes, as `print` does.
const PRINT_PIECE: usize = 256;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Builtin {
    Compile,
    Eval,
    Exec,
}

const fn dynamic(
    name: Value,
    min: u16,
    max: u16,
    step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
) -> Stepped {
    Stepped {
        name,
        owner: Value::NULL,
        min,
        max,
        slots: SLOTS,
        step,
        catch: None,
        // Parsing and compiling a long source takes a long time. No call may
        // start between the pieces of the copy, step 1: it could change the
        // source.
        calls: Calls::at(&[2]),
    }
}

pub(crate) static COMPILE_FUNCTION: Stepped =
    dynamic(names::COMPILE, 3, 6, |frame| run(frame, Builtin::Compile));
pub(crate) static EVAL_FUNCTION: Stepped =
    dynamic(names::EVAL, 1, 3, |frame| run(frame, Builtin::Eval));
pub(crate) static EXEC_FUNCTION: Stepped =
    dynamic(names::EXEC, 1, 3, |frame| run(frame, Builtin::Exec));

// Steps: 0 the arguments, 1 a copy of the source, 2 the build, 3 the code is
// called, 4 it has returned.
fn run(frame: &mut Native<'_, '_>, builtin: Builtin) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => arguments(frame, builtin)?,
        1 => copy(frame)?,
        2 => {
            let build = frame.slot(STATE)?;
            match build_step(&mut frame.context(), build)? {
                Progress::More => Step::More(2),
                Progress::Raise(exception) => return Err(frame.throw(exception)),
                Progress::Code(block) if builtin == Builtin::Compile => {
                    let object = new_code_object(frame.context().heap, block)?;
                    Step::Done(object)
                }
                Progress::Code(block) => {
                    frame.set_slot(STATE, block)?;
                    Step::More(3)
                }
            }
        }
        3 => {
            let block = frame.slot(STATE)?;
            let globals = frame.slot(GLOBALS)?;
            let locals = frame.slot(LOCALS)?;
            let context = frame.context();
            let function = context
                .heap
                .alloc(Kind::Function, super::call::FUNCTION_VALUES)?;
            set_item(context.heap, function, 0, block)?;
            // As `code_execute`: the functions that the code makes have these
            // globals.
            let module = code::read(context.heap, block)?.context;
            code::set_globals(context.heap, module, globals)?;
            frame.set_slot(0, function)?;
            Step::Execute { locals, then: 4 }
        }
        _ => Step::Done(frame.top()?),
    })
}

/// Checks the arguments and settles what the code is to see.
fn arguments(frame: &mut Native<'_, '_>, builtin: Builtin) -> Result<Step, Fault> {
    let given = frame.len()?;
    let argument = |frame: &Native<'_, '_>, n: usize| match n < given {
        true => frame.slot(n),
        false => Ok(Value::NONE),
    };
    let mut source = argument(frame, 0)?;
    // `eval` and `exec` take the text of a subclass of `str`, `compile` does
    // not, as in MicroPython.
    if builtin != Builtin::Compile {
        source = class::native_part(frame.context().heap, source)?;
    }
    let (mut globals, mut locals) = (Value::NULL, Value::NULL);
    let input;
    let mut name = names::STRING_SOURCE;
    if builtin == Builtin::Compile {
        let (file, mode) = (argument(frame, 1)?, argument(frame, 2)?);
        let mut context = frame.context();
        // The source is a `str` or `bytes`, the name and the mode are `str`.
        for (value, bytes_too) in [(source, true), (file, false), (mode, false)] {
            let fits = match string::text(context.heap, value)? {
                Some(Text::Str(_)) => true,
                Some(Text::Bytes(_)) => bytes_too,
                None => false,
            };
            if !fits {
                let given = ops::type_name(&context, value)?;
                return Err(context.raise(Error::NotStr(given)));
            }
        }
        name = file;
        input = match string::text(context.heap, mode)? {
            Some(Text::Str(mode)) => match mode {
                b"single" => Input::Single,
                b"exec" => Input::File,
                b"eval" => Input::Eval,
                _ => {
                    let message = format_args!("bad compile mode");
                    let exception = new_message(context.heap, object::VALUE_ERROR, message)?;
                    return Err(frame.throw(exception));
                }
            },
            _ => return Err(Fault::Corrupt),
        };
    } else {
        (globals, locals) = frame.namespaces()?;
        for n in 1..3 {
            let value = argument(frame, n)?;
            if value == Value::NONE {
                continue;
            }
            let context = frame.context();
            if !(value.is_reference() && context.heap.kind(value)? == Kind::Dict) {
                let exception =
                    exception::new(context.heap, object::TYPE_ERROR, Value::EMPTY_TUPLE)?;
                return Err(frame.throw(exception));
            }
            locals = value;
            if n == 1 {
                globals = value;
            }
        }
        input = match builtin {
            Builtin::Eval => Input::Eval,
            _ => Input::File,
        };
    }
    let is_code = builtin != Builtin::Compile && is_code_object(frame.context().heap, source)?;
    let mut fixed = true;
    let mut state = source;
    if is_code {
        state = item(frame.context().heap, source, 0)?;
    } else if string::text(frame.context().heap, source)?.is_none() {
        let context = frame.context();
        if string::buffer(context.heap, source)?.is_none() {
            let message = format_args!("object with buffer protocol required");
            let exception = new_message(context.heap, object::TYPE_ERROR, message)?;
            return Err(frame.throw(exception));
        }
        fixed = false;
    }
    let code = INPUTS.iter().position(|&i| i == input);
    let code = code.and_then(|i| i32::try_from(i).ok());
    // Nothing below can fail for lack of memory: the slots are there.
    while frame.len()? < ARGUMENTS {
        frame.push(Value::NONE)?;
    }
    frame.push(state)?;
    frame.push(globals)?;
    frame.push(locals)?;
    frame.push(name)?;
    frame.push(Value::NULL)?;
    frame.push(small(code.ok_or(Fault::Corrupt)?)?)?;
    Ok(match (is_code, fixed) {
        (true, _) => Step::More(3),
        (false, true) => {
            frame.set_slot(COPIED, small(-1)?)?;
            frame.set_slot(COPY, small(code.ok_or(Fault::Corrupt)?)?)?;
            Step::More(1)
        }
        (false, false) => {
            frame.set_slot(COPIED, small(0)?)?;
            frame.set_slot(COPY, Value::NULL)?;
            frame.set_slot(0, source)?;
            frame.set_slot(1, small(code.ok_or(Fault::Corrupt)?)?)?;
            Step::More(1)
        }
    })
}

/// Makes the build. A `bytearray` or `memoryview` is copied first, a piece in
/// a step, as Python code can change it between two steps.
fn copy(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let done = frame.slot(COPIED)?.as_int().ok_or(Fault::Corrupt)?;
    let (source, input) = match usize::try_from(done) {
        // Nothing to copy.
        Err(_) => (frame.slot(STATE)?, frame.slot(COPY)?),
        Ok(done) => {
            let original = frame.slot(0)?;
            let mut copy = frame.slot(COPY)?;
            let context = frame.context();
            let len = string::buffer(context.heap, original)?.map_or(0, <[u8]>::len);
            if copy.is_null() {
                copy = context.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
                frame.set_slot(COPY, copy)?;
                return Ok(Step::More(1));
            }
            let end = context.heap.bytes(copy)?.len();
            let mut piece = [0; 256];
            let mut at = done;
            while at < end && at < done.saturating_add(COPY_PIECE) {
                let bytes = string::buffer(context.heap, original)?.unwrap_or_default();
                let take = piece.len().min(end - at);
                let part = bytes.get(at..).unwrap_or_default();
                let got = take.min(part.len());
                piece.fill(b' ');
                piece
                    .get_mut(..got)
                    .ok_or(Fault::Corrupt)?
                    .copy_from_slice(part.get(..got).ok_or(Fault::Corrupt)?);
                context
                    .heap
                    .bytes_mut(copy)?
                    .get_mut(at..at + take)
                    .ok_or(Fault::Corrupt)?
                    .copy_from_slice(piece.get(..take).ok_or(Fault::Corrupt)?);
                at += take;
            }
            *context.fuel = context.fuel.saturating_sub((COPY_PIECE / 64) as u32);
            if at < end {
                let at = i32::try_from(at).map_err(|_| Fault::Corrupt)?;
                frame.set_slot(COPIED, small(at)?)?;
                return Ok(Step::More(1));
            }
            (copy, frame.slot(1)?)
        }
    };
    let input = input.as_int().and_then(|i| usize::try_from(i).ok());
    let input = input.and_then(|i| INPUTS.get(i).copied());
    let input = input.ok_or(Fault::Corrupt)?;
    let name = frame.slot(NAME)?;
    let build = new_build(frame.context().heap, source, name, input)?;
    frame.set_slot(STATE, build)?;
    // A copy of a changeable source is for the build only, and can be large.
    frame.set_slot(COPY, Value::NULL)?;
    Ok(Step::More(2))
}

/// `__repl_print__`: what an expression statement of an interactive source
/// does with its value.
pub(crate) static REPL_PRINT: Stepped = Stepped {
    name: names::__REPL_PRINT__,
    owner: Value::NULL,
    min: 1,
    max: 1,
    slots: 6,
    step: repl_print,
    catch: None,
    calls: Calls::NEVER,
};

fn repl_print(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let value = frame.slot(0)?;
            if value == Value::NONE {
                return Ok(Step::Done(Value::NONE));
            }
            // The argument of `repr`, and the value again to be kept in `_`.
            frame.push(value)?;
            frame.push(value)?;
            frame.set_slot(0, object::REPR)?;
            Step::More(3)
        }
        // In a step of its own, so that it can run again.
        3 => Step::Call {
            arguments: 1,
            then: 1,
        },
        1 => {
            // From here on the slot of `repr` counts the bytes written.
            frame.set_slot(0, small(0)?)?;
            Step::More(2)
        }
        2 => {
            // A long text takes many steps and no jump.
            frame.interruptible()?;
            let text = frame.top()?;
            let done = frame.slot(0)?.as_int().ok_or(Fault::Corrupt)?;
            let done = usize::try_from(done).map_err(|_| Fault::Corrupt)?;
            let mut context = frame.context();
            context.charge(PRINT_PIECE / 4);
            let text = string::str_bytes(context.heap, text)?;
            let end = text.len().min(done.saturating_add(PRINT_PIECE));
            context
                .host
                .write(text.get(done..end).ok_or(Fault::Corrupt)?);
            if end < text.len() {
                let end = i32::try_from(end).map_err(|_| Fault::Corrupt)?;
                frame.set_slot(0, small(end)?)?;
                return Ok(Step::More(2));
            }
            context.host.write(b"\n");
            let value = frame.slot(2)?;
            frame.keep_underscore(value);
            Step::Done(Value::NONE)
        }
        _ => return Err(Fault::Corrupt),
    })
}

impl Vm<'_> {
    /// The globals and the locals of the code that is running, for code that
    /// is compiled while it runs. A function has its globals and, as in
    /// MicroPython, the locals of the module or class body that it was called
    /// under.
    pub(super) fn namespaces(&mut self) -> Result<(Value, Value), Fault> {
        let below = self.frames.get(..self.depth).ok_or(Fault::Corrupt)?;
        let mut globals = None;
        let mut locals = self.globals;
        let mut walked = 0;
        for frame in below.iter().rev() {
            walked += 1;
            if frame.code.is_null() {
                continue;
            }
            if globals.is_none() {
                let context = code::read(&self.heap, frame.code)?.context;
                globals = Some(code::context(&self.heap, context)?.globals);
            }
            if !frame.locals.is_null() {
                locals = frame.locals;
                break;
            }
        }
        self.context().charge(walked);
        Ok((globals.ok_or(Fault::Corrupt)?, locals))
    }
}
