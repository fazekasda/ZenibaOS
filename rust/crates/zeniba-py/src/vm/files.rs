//! `import` of files and folders, `__import__` and `execfile`: one frame that
//! looks for the file, reads it in pieces, builds it and runs it.

// What is looked for and in which order, the names of relative imports, what
// `sys.modules` holds and when, follow `builtinimport.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/builtinimport.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky
// Copyright (c) 2021 Jim Mussared

use super::dynamic::{self, Progress, new_message};
use super::native::{Native, Step};
use super::{Frame, State, Vm};
use crate::attribute::Loaded;
use crate::heap::{Heap, Kind};
use crate::host::{Answer, MARK_MASK, Stat};
use crate::module;
use crate::names::{self, find_static};
use crate::object::{self, Calls, Stepped};
use crate::string::{self, Text};
use crate::{Error, Fault, Value, class, code, dict, exception, list, ops, system};

// The arguments of `__import__`. Once they are read, the first slots are for
// the calls that the frame makes.
const NAME_ARG: usize = 0;
const GLOBALS_ARG: usize = 1;
const FROM_ARG: usize = 3;
const LEVEL_ARG: usize = 4;
const ARGUMENTS: usize = 5;

/// The absolute name of what is imported.
const FULL: usize = 5;
/// How many bytes of it have been imported.
const END: usize = 6;
const TOP: usize = 7;
/// The module of the last part.
const OUTER: usize = 8;
/// The module that is being loaded.
const MODULE: usize = 9;
/// The path without `.py` or `.mpy`.
const PATH: usize = 10;
/// The entry of `sys.path` that is being tried.
const ENTRY: usize = 11;
/// The path of the file that is asked about or read.
const FILE: usize = 12;
const SIZE: usize = 13;
/// The content of the file, filled up to `DONE`.
const DATA: usize = 14;
const DONE: usize = 15;
/// The build, then the code block.
const WORK: usize = 16;
/// The name of the current part, with all before it.
const KEY: usize = 17;
/// Set while `sys.modules` has a module that has not finished loading.
const ADDED: usize = 18;
/// The names that `from` asks for.
const FROM: usize = 19;
/// The last part of `KEY`.
const PART: usize = 20;
/// The globals that `execfile` gives the code, `NULL` for `import`.
const GLOBALS: usize = 21;
const LOCALS: usize = 22;
/// The mark that `stat` gave for `FILE`.
const MARK: usize = 23;
/// Not `NULL` once `-m` of a package has gone on to its `__main__`.
const FALLBACK: usize = 24;
const SLOTS: usize = 25;
/// Slots on top of them: a call is made from copies of the callee and its
/// three arguments at most, and leaves its result there.
const SPARE: u16 = 4;

/// `FROM` of the frame that runs the module of [`Vm::start_module`], which no
/// program can give to `__import__`.
const AS_MAIN: Value = Value::MARKER;

/// Bytes that one step reads from a file.
const PIECE: usize = 4096;
/// The longest path. MicroPython takes the number from its port.
const PATH_MAX: usize = 512;
/// The longest name of a module, as that of any name.
const NAME_MAX: usize = 255;
/// The longest `__name__` that a relative import walks, so that its one step
/// has a bound.
const GLOBAL_NAME_MAX: usize = 4096;
/// `EIO`, for a file that has become shorter.
const EIO: i32 = 5;

pub(crate) static IMPORT: Stepped = Stepped {
    name: names::__IMPORT__,
    owner: Value::NULL,
    min: 1,
    max: ARGUMENTS as u16,
    slots: SLOTS as u16 + SPARE,
    step: run,
    catch: Some(forget),
    // Reading and building a file take long.
    calls: Calls::at(&[READ, BUILD]),
};

pub(crate) static EXECFILE: Stepped = Stepped {
    name: names::EXECFILE,
    owner: Value::NULL,
    min: 1,
    max: 3,
    slots: SLOTS as u16 + SPARE,
    step: execfile,
    catch: None,
    calls: Calls::at(&[READ, BUILD]),
};

// The steps. A step that asks the host comes again when the host answers
// later.
const SETUP: u8 = 0;
const NEXT_PART: u8 = 1;
const LOOK_UP: u8 = 2;
const PATH_OF_PACKAGE: u8 = 3;
const CANDIDATE: u8 = 4;
const STAT_FOLDER: u8 = 5;
const STAT_PY: u8 = 6;
const STAT_MPY: u8 = 7;
const NEW_MODULE: u8 = 8;
const REGISTER: u8 = 9;
const STAT_INIT_PY: u8 = 10;
const STAT_INIT_MPY: u8 = 11;
const SET_FILE: u8 = 12;
const OPEN: u8 = 13;
const READ: u8 = 14;
const BUILD: u8 = 15;
const EXECUTE: u8 = 16;
const EXECUTED: u8 = 17;
const ADOPT: u8 = 18;
const ADOPTED: u8 = 19;
const SIZE_OF_FILE: u8 = 20;
/// Raises the `OSError` of the number in `SIZE`.
const FAILED: u8 = 21;
const REGISTER_MAIN: u8 = 22;

fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn number(value: Value) -> Result<usize, Fault> {
    value
        .as_int()
        .and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

/// A path in a buffer of its own.
struct Path {
    bytes: [u8; PATH_MAX],
    len: usize,
}

impl Path {
    const fn new() -> Self {
        Self {
            bytes: [0; PATH_MAX],
            len: 0,
        }
    }

    fn push(&mut self, text: &[u8]) -> Result<(), Fault> {
        let end = self.len.checked_add(text.len()).ok_or(Fault::Corrupt)?;
        let room = self.bytes.get_mut(self.len..end).ok_or(Fault::Raise)?;
        room.copy_from_slice(text);
        self.len = end;
        Ok(())
    }

    fn bytes(&self) -> &[u8] {
        self.bytes.get(..self.len).unwrap_or_default()
    }
}

/// The text of a slot that holds a `str`. A program can give `execfile` one
/// that is longer than a path, which MicroPython refuses as a name.
fn copy_of(frame: &mut Native<'_, '_>, slot: usize) -> Result<Path, Fault> {
    let value = frame.slot(slot)?;
    let mut path = Path::new();
    match path.push(string::str_bytes(frame.context().heap, value)?) {
        Err(Fault::Raise) => Err(frame.context().raise(Error::NameTooLong)),
        other => other.map(|()| path),
    }
}

/// Appends and reports a path that is too long as MicroPython does.
fn append(frame: &mut Native<'_, '_>, path: &mut Path, text: &[u8]) -> Result<(), Fault> {
    let pushed = path.push(text);
    fitted(frame, pushed)
}

/// Gives a text that did not fit into a [`Path`] its exception.
fn fitted(frame: &mut Native<'_, '_>, pushed: Result<(), Fault>) -> Result<(), Fault> {
    match pushed {
        Err(Fault::Raise) => Err(too_long(frame)?),
        other => other,
    }
}

/// The `RuntimeError` without a text that MicroPython raises for a path that
/// is longer than it holds.
fn too_long(frame: &mut Native<'_, '_>) -> Result<Fault, Fault> {
    let context = frame.context();
    let error = exception::new(context.heap, object::RUNTIME_ERROR, Value::EMPTY_TUPLE)?;
    Ok(frame.throw(error))
}

fn new_str(heap: &mut Heap<'_>, text: &[u8]) -> Result<Value, Fault> {
    string::new_str(heap, text)?.ok_or(Fault::Corrupt)
}

fn os_error(frame: &mut Native<'_, '_>, errno: i32) -> Result<Fault, Fault> {
    let context = frame.context();
    let errno = Value::int(errno).ok_or(Fault::Corrupt)?;
    let args = context.heap.alloc_filling(Kind::Tuple, 1)?;
    context.heap.fill(args, &[errno])?;
    let error = exception::new(context.heap, object::OS_ERROR, args)?;
    Ok(frame.throw(error))
}

fn value_error(frame: &mut Native<'_, '_>) -> Result<Fault, Fault> {
    let context = frame.context();
    let error = exception::new(context.heap, object::VALUE_ERROR, Value::EMPTY_TUPLE)?;
    Ok(frame.throw(error))
}

/// What the host says about the path in `FILE`.
fn stat(frame: &mut Native<'_, '_>) -> Result<Answer<Stat>, Fault> {
    let path = copy_of(frame, FILE)?;
    let context = frame.context();
    Ok(match context.host.files() {
        Some(files) => files.stat(path.bytes()),
        None => Answer::Now(Stat::Missing),
    })
}

/// The host has failed with this number. The next step raises it: a step that
/// has asked the host must not need memory, or it would ask again.
fn failed(frame: &mut Native<'_, '_>, errno: i32) -> Result<Step, Fault> {
    // A number that is none is a mistake of the host.
    let errno = match Value::int(errno) {
        Some(errno) => errno,
        None => Value::int(EIO).ok_or(Fault::Corrupt)?,
    };
    frame.set_slot(SIZE, errno)?;
    Ok(Step::More(FAILED))
}

/// Makes `FILE` from `PATH` and a suffix, unless it is there, and asks what is
/// at it. `Err` is the step that comes instead: this one again.
fn look(frame: &mut Native<'_, '_>, suffix: &[u8], again: u8) -> Result<Result<Stat, Step>, Fault> {
    if frame.slot(FILE)?.is_null() {
        let mut path = copy_of(frame, PATH)?;
        // A module that has no room for its suffix is not asked for, and the
        // search goes on. A folder that was found without room for the name of
        // its `__init__` raises.
        if suffix.starts_with(b".") && path.len + suffix.len() > PATH_MAX {
            return Ok(Ok(Stat::Missing));
        }
        append(frame, &mut path, suffix)?;
        let file = new_str(frame.context().heap, path.bytes())?;
        frame.set_slot(FILE, file)?;
        return Ok(Err(Step::More(again)));
    }
    Ok(match stat(frame)? {
        Answer::Now(stat) => Ok(stat),
        // MicroPython takes a `stat` that fails for a path that is not there.
        Answer::Failed(_) => Ok(Stat::Missing),
        Answer::Later(operation) => Err(Step::Wait {
            operation,
            then: again,
        }),
    })
}

/// The dictionary of `sys.modules`.
fn modules(frame: &mut Native<'_, '_>) -> Result<Value, Fault> {
    let context = frame.context();
    system::get(context.heap, context.modules.state(), system::MODULES)
}

/// The list or tuple of `sys.path`.
fn search_path(frame: &mut Native<'_, '_>) -> Result<Value, Fault> {
    let context = frame.context();
    system::get(context.heap, context.modules.state(), system::PATH)
}

/// Item `n` of a list or tuple, `None` behind the end, and whether it is
/// empty. Another value raises `TypeError`, as `mp_obj_get_array`.
fn item(frame: &mut Native<'_, '_>, items: Value, n: usize) -> Result<Option<Value>, Fault> {
    let mut context = frame.context();
    let items = class::native_part(context.heap, items)?;
    if items == Value::EMPTY_TUPLE {
        return Ok(None);
    }
    match items
        .is_reference()
        .then(|| context.heap.kind(items))
        .transpose()?
    {
        Some(Kind::List) => list::get(context.heap, items, n),
        Some(Kind::Tuple) => Ok(context.heap.values(items)?.get(n)),
        _ => {
            let class = ops::type_name(&context, items)?;
            Err(context.raise(Error::NotTupleOrList(class)))
        }
    }
}

/// The name in `KEY` without all before its last dot.
fn last_part(full: &[u8]) -> &[u8] {
    full.rsplit(|&byte| byte == b'.').next().unwrap_or(full)
}

fn run(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    // What was delivered for a wait is not used: the host is asked again, and
    // told which call this is.
    let mut resumed = None;
    if frame.len()? > SLOTS {
        frame.pop()?;
        resumed = Some(frame.waited()?);
    }
    if let Some(files) = frame.context().host.files() {
        files.resume(resumed);
    }
    let step = frame.step()?;
    // A stop is taken in every step: a long `sys.path` makes many without a
    // branch of the program.
    frame.interruptible()?;
    match step {
        SETUP => setup(frame),
        NEXT_PART => next_part(frame),
        LOOK_UP => look_up(frame),
        PATH_OF_PACKAGE => path_of_package(frame),
        CANDIDATE => candidate(frame),
        STAT_FOLDER => Ok(match look(frame, b"", STAT_FOLDER)? {
            Err(step) => step,
            Ok(Stat::Folder) => {
                frame.set_slot(SIZE, Value::NULL)?;
                Step::More(NEW_MODULE)
            }
            Ok(_) => {
                frame.set_slot(FILE, Value::NULL)?;
                Step::More(STAT_PY)
            }
        }),
        STAT_PY => Ok(match look(frame, b".py", STAT_PY)? {
            Err(step) => step,
            Ok(Stat::File { size, mark }) => found(frame, size, mark, NEW_MODULE)?,
            Ok(_) => {
                frame.set_slot(FILE, Value::NULL)?;
                Step::More(STAT_MPY)
            }
        }),
        STAT_MPY => match look(frame, b".mpy", STAT_MPY)? {
            Err(step) => Ok(step),
            Ok(Stat::File { size, mark }) => found(frame, size, mark, NEW_MODULE),
            Ok(_) => {
                frame.set_slot(FILE, Value::NULL)?;
                let entry = frame.slot(ENTRY)?;
                if entry.is_null() {
                    return missing(frame);
                }
                frame.set_slot(ENTRY, small(number(entry)? + 1)?)?;
                Ok(Step::More(CANDIDATE))
            }
        },
        NEW_MODULE => new_module(frame),
        REGISTER => register(frame),
        REGISTER_MAIN => register_main(frame),
        STAT_INIT_PY => Ok(match look(frame, b"/__init__.py", STAT_INIT_PY)? {
            Err(step) => step,
            Ok(Stat::File { size, mark }) => found(frame, size, mark, SET_FILE)?,
            Ok(_) => {
                frame.set_slot(FILE, Value::NULL)?;
                Step::More(STAT_INIT_MPY)
            }
        }),
        STAT_INIT_MPY => Ok(match look(frame, b"/__init__.mpy", STAT_INIT_MPY)? {
            Err(step) => step,
            Ok(Stat::File { size, mark }) => found(frame, size, mark, SET_FILE)?,
            // A folder without one has nothing to run.
            Ok(_) => Step::More(ADOPT),
        }),
        SET_FILE => set_file(frame),
        OPEN => open(frame),
        READ => read(frame),
        BUILD => build(frame),
        EXECUTE => execute(frame),
        // What the code of the module gives has been taken off above.
        EXECUTED => Ok(if frame.slot(GLOBALS)?.is_null() {
            Step::More(ADOPT)
        } else {
            Step::Done(Value::NONE)
        }),
        ADOPT => adopt(frame),
        // The parent has the submodule only now: a `__setattr__` that raises
        // leaves it to `forget`.
        ADOPTED => {
            frame.set_slot(ADDED, Value::NULL)?;
            advance(frame)
        }
        SIZE_OF_FILE => size_of_file(frame),
        FAILED => {
            let errno = frame.slot(SIZE)?.as_int().ok_or(Fault::Corrupt)?;
            Err(os_error(frame, errno)?)
        }
        _ => Err(Fault::Corrupt),
    }
}

/// A file of `size` bytes is at `FILE`.
fn found(frame: &mut Native<'_, '_>, size: u32, mark: u32, then: u8) -> Result<Step, Fault> {
    let mark = i32::try_from(mark & MARK_MASK).map_err(|_| Fault::Corrupt)?;
    frame.set_slot(MARK, Value::int(mark).ok_or(Fault::Corrupt)?)?;
    // A larger one does not fit in any arena.
    let size = match i32::try_from(size).ok().and_then(Value::int) {
        Some(size) => size,
        None => return Err(frame.context().raise(Error::MemoryError)),
    };
    frame.set_slot(SIZE, size)?;
    Ok(Step::More(then))
}

/// Checks the arguments of `__import__` and makes the name absolute.
fn setup(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let given = frame.len()?;
    let argument = |frame: &Native<'_, '_>, n: usize| match n < given {
        true => frame.slot(n),
        false => Ok(Value::NONE),
    };
    let name = argument(frame, NAME_ARG)?;
    let name = class::native_part(frame.context().heap, name)?;
    let from = argument(frame, FROM_ARG)?;
    let level = argument(frame, LEVEL_ARG)?;
    let level = match level {
        Value::NONE if given <= LEVEL_ARG => 0,
        level => match level.as_int() {
            Some(level) => level,
            None => {
                let mut context = frame.context();
                let class = ops::type_name(&context, level)?;
                return Err(context.raise(Error::NotStr(class)));
            }
        },
    };
    let Ok(mut level) = usize::try_from(level) else {
        return Err(value_error(frame)?);
    };
    let mut context = frame.context();
    let Some(Text::Str(text)) = string::text(context.heap, name)? else {
        let class = ops::type_name(&context, name)?;
        return Err(context.raise(Error::NotStr(class)));
    };
    let mut full = Path::new();
    let too_long = text.len() > NAME_MAX;
    if !too_long {
        full.push(text)?;
    }
    if too_long {
        return Err(context.raise(Error::NameTooLong));
    }
    if level != 0 {
        let mut globals = argument(frame, GLOBALS_ARG)?;
        if globals == Value::NONE {
            globals = frame.namespaces()?.0;
        }
        let mut context = frame.context();
        if !(globals.is_reference() && context.heap.kind(globals)? == Kind::Dict) {
            let error = exception::new(context.heap, object::TYPE_ERROR, Value::EMPTY_TUPLE)?;
            return Err(frame.throw(error));
        }
        let package = dict::get(context.heap, globals, names::__PATH__)?.is_some();
        // A package counts as one level of its own.
        level -= usize::from(package);
        let Some(mut current) = dict::get(context.heap, globals, names::__NAME__)? else {
            let args = context.heap.alloc_filling(Kind::Tuple, 1)?;
            context.heap.fill(args, &[names::__NAME__])?;
            let error = exception::new(context.heap, object::KEY_ERROR, args)?;
            return Err(frame.throw(error));
        };
        // The module of `-m` has its own name under `__main__`.
        if current == names::__MAIN__
            && let Some(own) = dict::get(context.heap, globals, names::__MAIN__)?
            && matches!(string::text(context.heap, own)?, Some(Text::Str(_)))
        {
            current = own;
        }
        // Read where it is: it may be longer than any name that comes of it.
        let Some(Text::Str(current) | Text::Bytes(current)) = string::text(context.heap, current)?
        else {
            let class = ops::type_name(&context, current)?;
            return Err(context.raise(Error::NotStr(class)));
        };
        if current.len() > GLOBAL_NAME_MAX {
            return Err(context.raise(Error::NameTooLong));
        }
        let mut at = current.len();
        while level != 0 && at > 0 {
            at -= 1;
            if current.get(at) == Some(&b'.') {
                level -= 1;
            }
        }
        let walked = current.len();
        let mut joined = Path::new();
        let mut fits = joined
            .push(current.get(..at).ok_or(Fault::Corrupt)?)
            .is_ok();
        context.charge(walked / 4);
        if at == 0 {
            let message = format_args!("can't perform relative import");
            let error = new_message(context.heap, object::IMPORT_ERROR, message)?;
            return Err(frame.throw(error));
        }
        if full.len != 0 {
            fits &= joined.push(b".").is_ok();
            fits &= joined.push(full.bytes()).is_ok();
        }
        if !fits {
            return Err(context.raise(Error::NameTooLong));
        }
        full = joined;
    }
    if full.len == 0 {
        return Err(value_error(frame)?);
    }
    if full.len > NAME_MAX {
        return Err(frame.context().raise(Error::NameTooLong));
    }
    let full = new_str(frame.context().heap, full.bytes())?;
    // Nothing below can fail for lack of memory: the slots are there.
    while frame.len()? < ARGUMENTS {
        frame.push(Value::NONE)?;
    }
    while frame.len()? < SLOTS {
        frame.push(Value::NULL)?;
    }
    frame.set_slot(FULL, full)?;
    frame.set_slot(END, small(0)?)?;
    frame.set_slot(FROM, from)?;
    for slot in 0..ARGUMENTS {
        frame.set_slot(slot, Value::NULL)?;
    }
    Ok(Step::More(NEXT_PART))
}

/// Goes on with the part behind `END`, or ends.
fn next_part(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let full = copy_of(frame, FULL)?;
    let done = number(frame.slot(END)?)?;
    if done >= full.len {
        let from = frame.slot(FROM)?;
        let which = if from == Value::NONE { TOP } else { OUTER };
        let module = frame.slot(which)?;
        if from == AS_MAIN && run_package(frame, module, full)? {
            return Ok(Step::More(NEXT_PART));
        }
        return Ok(Step::Done(module));
    }
    // A part has at least one byte, so each round gets on. A dot at the start
    // of the name belongs to the first part, as in the reference.
    let start = if done == 0 { 0 } else { done + 1 };
    let from = if done == 0 { 1 } else { start };
    let rest = full.bytes().get(from..).unwrap_or_default();
    let dot = rest.iter().position(|&b| b == b'.');
    let end = dot.map_or(full.len, |at| from + at);
    let empty = start == full.len || (done != 0 && full.bytes().get(start) == Some(&b'.'));
    let prefix = full
        .bytes()
        .get(..if empty { start } else { end })
        .ok_or(Fault::Corrupt)?;
    let mut context = frame.context();
    // Each prefix is hashed and looked up.
    context.charge(end / 4);
    let key = match find_static(prefix) {
        Some(name) => name,
        None => context
            .names
            .intern(context.heap, prefix)?
            .map_err(|_| Fault::Corrupt)?,
    };
    if empty {
        return Err(context.raise(Error::NoModule(key)));
    }
    frame.set_slot(KEY, key)?;
    Ok(Step::More(LOOK_UP))
}

/// `-m` of a package goes on with its module `__main__`, once.
fn run_package(frame: &mut Native<'_, '_>, module: Value, mut full: Path) -> Result<bool, Fault> {
    let heap = frame.context().heap;
    let Some(globals) = module::globals_of(heap, module)? else {
        return Ok(false);
    };
    let path = dict::get(heap, globals, names::__PATH__)?;
    if path.is_none() || !frame.slot(FALLBACK)?.is_null() {
        return Ok(false);
    }
    append(frame, &mut full, b".__main__")?;
    if full.len > NAME_MAX {
        return Err(frame.context().raise(Error::NameTooLong));
    }
    let name = new_str(frame.context().heap, full.bytes())?;
    frame.set_slot(FULL, name)?;
    frame.set_slot(FALLBACK, Value::TRUE)?;
    Ok(true)
}

/// Looks for the part in `sys.modules` and in the built-in modules.
fn look_up(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let key = frame.slot(KEY)?;
    let loaded = modules(frame)?;
    // With an empty `sys.path` only the built-in modules count, as in
    // MicroPython.
    let path = search_path(frame)?;
    let searching = item(frame, path, 0)?.is_some();
    if searching && let Some(value) = dict::get(frame.context().heap, loaded, key)? {
        return take(frame, value);
    }
    let text = copy_of(frame, KEY)?;
    let outer = frame.slot(OUTER)?;
    // The first part may begin with a dot, so it is all of the key.
    let part = match outer.is_null() {
        true => find_static(text.bytes()),
        false => find_static(last_part(text.bytes())),
    };
    if key == names::__MAIN__ {
        let main = frame.main_module()?;
        return take(frame, main);
    }
    if outer.is_null() {
        let context = frame.context();
        if let Some(name) = part
            && let Some(found) = module::built_in(context.modules, name, false)?
        {
            return take(frame, found);
        }
        frame.set_slot(PART, key)?;
        frame.set_slot(ENTRY, small(0)?)?;
        return Ok(Step::More(CANDIDATE));
    }
    if let Some(name) = part
        && let Some(found) = module::submodule(frame.context().modules, outer, name)?
    {
        return take(frame, found);
    }
    Ok(Step::More(PATH_OF_PACKAGE))
}

/// A part is here already: goes on with the next.
fn take(frame: &mut Native<'_, '_>, module: Value) -> Result<Step, Fault> {
    frame.set_slot(MODULE, module)?;
    advance(frame)
}

/// The part in `KEY` is `MODULE`.
fn advance(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let module = frame.slot(MODULE)?;
    let key = frame.slot(KEY)?;
    let len = string::str_bytes(frame.context().heap, key)?.len();
    frame.set_slot(OUTER, module)?;
    if frame.slot(TOP)?.is_null() {
        frame.set_slot(TOP, module)?;
    }
    frame.set_slot(END, small(len)?)?;
    for slot in [MODULE, PATH, ENTRY, FILE, SIZE, DATA, WORK, PART] {
        frame.set_slot(slot, Value::NULL)?;
    }
    Ok(Step::More(NEXT_PART))
}

/// The `__path__` of the package in `OUTER`, in which the part is looked for.
/// A module without one is no package.
fn path_of_package(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let outer = frame.slot(OUTER)?;
    let mut context = frame.context();
    let path = match module::globals_of(context.heap, outer)? {
        Some(globals) => dict::get(context.heap, globals, names::__PATH__)?,
        // A built-in module has none. What a program has put into
        // `sys.modules` may have one; a property that Python would run for it
        // is not asked.
        None if module::is_module(outer) => None,
        None => match ops::load(&mut context, outer, names::__PATH__) {
            Ok(Loaded::Found(value, receiver)) if receiver.is_null() => Some(value),
            Ok(_) => None,
            Err(Fault::Raise) if context.pending_is_missing() => {
                context.forget_error();
                None
            }
            Err(fault) => return Err(fault),
        },
    };
    let Some(path) = path else {
        return missing(frame);
    };
    let Some(Text::Str(text)) = string::text(context.heap, path)? else {
        let class = ops::type_name(&context, path)?;
        return Err(context.raise(Error::NotStr(class)));
    };
    let mut joined = Path::new();
    let pushed = joined.push(text);
    let key = copy_of(frame, KEY)?;
    fitted(frame, pushed)?;
    append(frame, &mut joined, b"/")?;
    append(frame, &mut joined, last_part(key.bytes()))?;
    let joined = new_str(frame.context().heap, joined.bytes())?;
    frame.set_slot(PATH, joined)?;
    Ok(Step::More(STAT_FOLDER))
}

/// The path of the part under entry `ENTRY` of `sys.path`.
fn candidate(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let path = search_path(frame)?;
    let n = number(frame.slot(ENTRY)?)?;
    let Some(entry) = item(frame, path, n)? else {
        return missing(frame);
    };
    let key = copy_of(frame, KEY)?;
    let mut context = frame.context();
    let Some(Text::Str(text)) = string::text(context.heap, entry)? else {
        let class = ops::type_name(&context, entry)?;
        return Err(context.raise(Error::NotStr(class)));
    };
    let mut joined = Path::new();
    let mut fits = joined.push(text).is_ok();
    context.charge(joined.len / 4);
    if joined.len != 0 {
        fits &= joined.push(b"/").is_ok();
    }
    fits &= joined.push(key.bytes()).is_ok();
    // An entry under which the module has no path is passed over.
    if !fits {
        frame.set_slot(ENTRY, small(n + 1)?)?;
        return Ok(Step::More(CANDIDATE));
    }
    let joined = new_str(context.heap, joined.bytes())?;
    frame.set_slot(PATH, joined)?;
    Ok(Step::More(STAT_FOLDER))
}

/// Nothing has the name.
fn missing(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let key = frame.slot(KEY)?;
    // While the host was asked, a call from outside may have imported it, and
    // changed `sys.path` so that this search did not find it.
    let loaded = modules(frame)?;
    let path = search_path(frame)?;
    if item(frame, path, 0)?.is_some()
        && let Some(there) = dict::get(frame.context().heap, loaded, key)?
    {
        return take(frame, there);
    }
    let text = copy_of(frame, KEY)?;
    // An extensible built-in module stands behind the files.
    if frame.slot(OUTER)?.is_null()
        && let Some(name) = find_static(text.bytes())
        && let Some(found) = module::built_in(frame.context().modules, name, true)?
    {
        return take(frame, found);
    }
    Err(frame.context().raise(Error::NoModule(key)))
}

/// A module with its name and where it is from.
fn new_module(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let key = frame.slot(KEY)?;
    let folder = frame.slot(SIZE)?.is_null();
    let (name, value) = match folder {
        true => (names::__PATH__, frame.slot(PATH)?),
        false => (names::__FILE__, frame.slot(FILE)?),
    };
    let heap = frame.context().heap;
    let globals = dict::new_dict(heap)?;
    dict::set(heap, globals, names::__NAME__, key)?;
    dict::set(heap, globals, name, value)?;
    let module = module::new_file_module(heap, globals)?;
    // The last part of what `-m` names runs as `__main__`, unless it is a
    // package, as with `MICROPY_MODULE_OVERRIDE_MAIN_IMPORT`. Its own name
    // stays for the relative imports.
    if !folder && frame.slot(FROM)? == AS_MAIN && is_last(frame)? {
        let heap = frame.context().heap;
        dict::set(heap, globals, names::__NAME__, names::__MAIN__)?;
        dict::set(heap, globals, names::__MAIN__, key)?;
    }
    frame.set_slot(MODULE, module)?;
    Ok(Step::More(REGISTER))
}

/// Whether the part in `KEY` is the last of the name.
fn is_last(frame: &mut Native<'_, '_>) -> Result<bool, Fault> {
    let (full, key) = (frame.slot(FULL)?, frame.slot(KEY)?);
    let heap = frame.context().heap;
    Ok(string::str_bytes(heap, full)?.len() == string::str_bytes(heap, key)?.len())
}

/// Puts the module into `sys.modules` before its code runs, so that a circular
/// import finds it.
fn register(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let loaded = modules(frame)?;
    let (key, module) = (frame.slot(KEY)?, frame.slot(MODULE)?);
    // While the host was asked, a call from outside may have imported it. Then
    // that one is the module, and the parent gets it.
    if let Some(there) = dict::get(frame.context().heap, loaded, key)? {
        frame.set_slot(MODULE, there)?;
        return Ok(Step::More(ADOPT));
    }
    let mut context = frame.context();
    context.charge(dict::store_cost(context.heap, loaded, key)?);
    if !dict::set_step(context.heap, loaded, key, module)? {
        return Ok(Step::More(REGISTER));
    }
    frame.set_slot(ADDED, Value::TRUE)?;
    if frame.slot(FROM)? == AS_MAIN && frame.slot(SIZE)? != Value::NULL && is_last(frame)? {
        // It is also `sys.modules["__main__"]`.
        return Ok(Step::More(REGISTER_MAIN));
    }
    Ok(if frame.slot(SIZE)?.is_null() {
        frame.set_slot(FILE, Value::NULL)?;
        Step::More(STAT_INIT_PY)
    } else {
        Step::More(OPEN)
    })
}

/// Puts the module of `-m` into `sys.modules` under `__main__` too.
fn register_main(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let loaded = modules(frame)?;
    let module = frame.slot(MODULE)?;
    let mut context = frame.context();
    context.charge(dict::store_cost(context.heap, loaded, names::__MAIN__)?);
    Ok(
        match dict::set_step(context.heap, loaded, names::__MAIN__, module)? {
            true => Step::More(OPEN),
            false => Step::More(REGISTER_MAIN),
        },
    )
}

/// `__file__` of a package with an `__init__`.
fn set_file(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (module, file) = (frame.slot(MODULE)?, frame.slot(FILE)?);
    let mut context = frame.context();
    let globals = module::globals_of(context.heap, module)?.ok_or(Fault::Corrupt)?;
    context.charge(dict::store_cost(context.heap, globals, names::__FILE__)?);
    Ok(
        match dict::set_step(context.heap, globals, names::__FILE__, file)? {
            true => Step::More(OPEN),
            false => Step::More(SET_FILE),
        },
    )
}

/// Takes the memory for the file. It is not cleared: nothing reads a byte
/// before the host has written it.
fn open(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let size = number(frame.slot(SIZE)?)?;
    let data = frame.context().heap.alloc_bytes_uninit(Kind::Bytes, size)?;
    frame.set_slot(DATA, data)?;
    frame.set_slot(DONE, small(0)?)?;
    Ok(Step::More(READ))
}

/// Reads a piece of the file.
fn read(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let path = copy_of(frame, FILE)?;
    let data = frame.slot(DATA)?;
    let size = number(frame.slot(SIZE)?)?;
    let done = number(frame.slot(DONE)?)?;
    let mark = u32::try_from(number(frame.slot(MARK)?)?).map_err(|_| Fault::Corrupt)?;
    let end = size.min(done.saturating_add(PIECE));
    let mut context = frame.context();
    context.charge((end - done) / 2);
    let target = context.heap.bytes_mut(data)?;
    let into = target.get_mut(done..end).ok_or(Fault::Corrupt)?;
    // A host that takes its files back, and an error number that is none, are
    // mistakes of the host: the read fails.
    let Some(files) = context.host.files() else {
        return failed(frame, EIO);
    };
    let offset = u32::try_from(done).map_err(|_| Fault::Corrupt)?;
    let count = match files.read(path.bytes(), mark, offset, into) {
        Answer::Now(count) => count,
        Answer::Later(operation) => {
            return Ok(Step::Wait {
                operation,
                then: READ,
            });
        }
        Answer::Failed(errno) => return failed(frame, errno),
    };
    // Shorter than `stat` said: what was not written must not be read.
    if count > into.len() || (count == 0 && done < size) {
        return failed(frame, EIO);
    }
    let done = done + count;
    if done < size {
        frame.set_slot(DONE, small(done)?)?;
        return Ok(Step::More(READ));
    }
    frame.set_slot(DONE, small(0)?)?;
    frame.set_slot(WORK, Value::NULL)?;
    Ok(Step::More(BUILD))
}

/// Parses, compiles and loads the source, or loads the image.
fn build(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let work = frame.slot(WORK)?;
    if work.is_null() {
        // `execfile` takes every file for a source. An import and a program
        // that is a file take the suffix.
        let by_suffix = frame.slot(GLOBALS)?.is_null() || frame.slot(FROM)? == AS_MAIN;
        let (data, file) = (frame.slot(DATA)?, frame.slot(FILE)?);
        let path = copy_of(frame, FILE)?;
        let heap = frame.context().heap;
        // A file whose whole name is `.mpy` has no suffix.
        let stem = path.bytes().strip_suffix(b".mpy");
        let named = stem.is_some_and(|stem| !stem.is_empty() && !stem.ends_with(b"/"));
        let image = named && by_suffix;
        let work = match image {
            true => dynamic::new_image_build(heap, data, file)?,
            false => dynamic::new_build(heap, data, file, crate::compile::parser::Input::File)?,
        };
        frame.set_slot(WORK, work)?;
        // The build keeps what it still needs.
        frame.set_slot(DATA, Value::NULL)?;
        return Ok(Step::More(BUILD));
    }
    Ok(match dynamic::build_step(&mut frame.context(), work)? {
        Progress::More => Step::More(BUILD),
        Progress::Raise(exception) => return Err(frame.throw(exception)),
        Progress::Code(block) => {
            frame.set_slot(WORK, block)?;
            Step::More(EXECUTE)
        }
    })
}

/// Runs the code with the dictionary of the module as its globals.
fn execute(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let block = frame.slot(WORK)?;
    let mut globals = frame.slot(GLOBALS)?;
    let mut locals = frame.slot(LOCALS)?;
    let module = frame.slot(MODULE)?;
    let context = frame.context();
    if globals.is_null() {
        globals = module::globals_of(context.heap, module)?.ok_or(Fault::Corrupt)?;
        locals = globals;
    }
    let function = context
        .heap
        .alloc(Kind::Function, super::call::FUNCTION_VALUES)?;
    dynamic::set_item(context.heap, function, 0, block)?;
    let module_context = code::read(context.heap, block)?.context;
    code::set_globals(context.heap, module_context, globals)?;
    frame.set_slot(0, function)?;
    frame.set_slot(WORK, Value::NULL)?;
    // The first code of a program that is a file: it is loaded.
    frame.note_code_of_program();
    Ok(Step::Execute {
        locals,
        then: EXECUTED,
    })
}

/// Makes a submodule an attribute of its package.
fn adopt(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (outer, module) = (frame.slot(OUTER)?, frame.slot(MODULE)?);
    if outer.is_null() {
        frame.set_slot(ADDED, Value::NULL)?;
        return advance(frame);
    }
    let key = copy_of(frame, KEY)?;
    let part = last_part(key.bytes());
    let mut context = frame.context();
    let part = match find_static(part) {
        Some(name) => name,
        None => context
            .names
            .intern(context.heap, part)?
            .map_err(|_| Fault::Corrupt)?,
    };
    if let Some(globals) = module::globals_of(context.heap, outer)? {
        context.charge(dict::store_cost(context.heap, globals, part)?);
        if !dict::set_step(context.heap, globals, part, module)? {
            return Ok(Step::More(ADOPT));
        }
        frame.set_slot(ADDED, Value::NULL)?;
        return advance(frame);
    }
    // Any other value stores as `setattr` does.
    frame.set_slot(0, object::SETATTR)?;
    frame.set_slot(1, outer)?;
    frame.set_slot(2, part)?;
    frame.set_slot(3, module)?;
    Ok(Step::Call {
        arguments: 3,
        then: ADOPTED,
    })
}

/// A module that did not load is taken out of `sys.modules`, as the reference
/// does: only that one, not its packages.
fn forget(frame: &mut Native<'_, '_>, _: Value) -> Result<Option<Value>, Fault> {
    if frame.len()? >= SLOTS && !frame.slot(ADDED)?.is_null() {
        let loaded = modules(frame)?;
        let key = frame.slot(KEY)?;
        let mut context = frame.context();
        context.charge(dict::delete_cost(context.heap, loaded, key)?);
        dict::delete(context.heap, loaded, key)?;
    }
    Ok(None)
}

/// `execfile(path, globals, locals)`: the code of a file in the namespaces of
/// `eval`.
fn execfile(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    if frame.step()? != SETUP {
        return run(frame);
    }
    let given = frame.len()?;
    let (mut globals, mut locals) = frame.namespaces()?;
    for n in 1..given.min(3) {
        let value = frame.slot(n)?;
        if value == Value::NONE {
            continue;
        }
        let context = frame.context();
        if !(value.is_reference() && context.heap.kind(value)? == Kind::Dict) {
            let error = exception::new(context.heap, object::TYPE_ERROR, Value::EMPTY_TUPLE)?;
            return Err(frame.throw(error));
        }
        locals = value;
        if n == 1 {
            globals = value;
        }
    }
    let path = frame.slot(0)?;
    let mut context = frame.context();
    let Some(Text::Str(_)) = string::text(context.heap, path)? else {
        let class = ops::type_name(&context, path)?;
        return Err(context.raise(Error::NotStr(class)));
    };
    while frame.len()? < SLOTS {
        frame.push(Value::NULL)?;
    }
    frame.set_slot(FILE, path)?;
    frame.set_slot(GLOBALS, globals)?;
    frame.set_slot(LOCALS, locals)?;
    Ok(Step::More(SIZE_OF_FILE))
}

/// The size of the file of `execfile`.
fn size_of_file(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    match stat(frame)? {
        Answer::Now(Stat::File { size, mark }) => found(frame, size, mark, OPEN),
        // `EISDIR` and `ENOENT`.
        Answer::Now(Stat::Folder) => failed(frame, 21),
        Answer::Now(Stat::Missing) => failed(frame, 2),
        Answer::Failed(errno) => failed(frame, errno),
        Answer::Later(operation) => Ok(Step::Wait {
            operation,
            then: SIZE_OF_FILE,
        }),
    }
}

impl Vm<'_> {
    /// Takes the Python file at this path of [`Host::files`] as the program:
    /// [`Vm::run`] reads it in pieces, builds it and runs it as `__main__`. A
    /// path that ends in `.mpy` is an image. A file that is not there raises
    /// `OSError` in the program.
    ///
    /// [`Host::files`]: crate::Host::files
    pub fn start_file(&mut self, path: &str) -> Result<(), Fault> {
        self.start_program(path, false)
    }

    /// Takes a module as the program, as `-m` of MicroPython's Unix program
    /// does: it is looked for as `import` does and runs as `__main__`. Of a
    /// package, its module `__main__` runs after it.
    pub fn start_module(&mut self, name: &str) -> Result<(), Fault> {
        self.start_program(name, true)
    }

    fn start_program(&mut self, text: &str, module: bool) -> Result<(), Fault> {
        self.prepare()?;
        let globals = dict::new_dict(&mut self.heap)?;
        dict::set(&mut self.heap, globals, names::__NAME__, names::__MAIN__)?;
        let text = string::new_str(&mut self.heap, text.as_bytes())?.ok_or(Fault::Corrupt)?;
        if !module {
            dict::set(&mut self.heap, globals, names::__FILE__, text)?;
        }
        self.globals = globals;
        self.loader = text;
        self.module = Value::bool(module);
        self.reading = true;
        self.state = State::Opening;
        Ok(())
    }

    /// The first step of [`Vm::start_file`] and [`Vm::start_module`]: gives the
    /// program the frame of `__import__`, which ends the program when it is
    /// done.
    pub(super) fn open_program(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        let slots = SLOTS + usize::from(SPARE);
        if self.frames.is_empty() || slots > self.stack.len() {
            return Err(self.context().raise(Error::Recursion));
        }
        let module = self.module == Value::TRUE;
        let (given, phase) = match module {
            true => (ARGUMENTS, SETUP),
            false => (SLOTS, SIZE_OF_FILE),
        };
        let region = self.stack.get_mut(..slots).ok_or(Fault::Corrupt)?;
        region.fill(Value::NULL);
        let mut set = |at: usize, value: Value| {
            *region.get_mut(at).ok_or(Fault::Corrupt)? = value;
            Ok::<(), Fault>(())
        };
        if module {
            set(NAME_ARG, self.loader)?;
            set(GLOBALS_ARG, Value::NONE)?;
            set(GLOBALS_ARG + 1, Value::NONE)?;
            set(FROM_ARG, AS_MAIN)?;
            set(LEVEL_ARG, Value::int(0).ok_or(Fault::Corrupt)?)?;
        } else {
            set(FILE, self.loader)?;
            set(GLOBALS, self.globals)?;
            set(LOCALS, self.globals)?;
            set(FROM, AS_MAIN)?;
        }
        self.push_frame(Frame {
            function: object::IMPORT,
            size: u32::try_from(slots).map_err(|_| Fault::Corrupt)?,
            n_state: u16::try_from(slots).map_err(|_| Fault::Corrupt)?,
            sp: u16::try_from(given).map_err(|_| Fault::Corrupt)?,
            phase,
            ..Frame::EMPTY
        })?;
        self.loader = Value::NULL;
        self.module = Value::NULL;
        self.state = State::Running;
        Ok(())
    }

    /// The module of `__main__`, which `import __main__` gives.
    pub(super) fn main_module(&mut self) -> Result<Value, Fault> {
        if self.main_module.is_null() {
            self.main_module = module::new_file_module(&mut self.heap, self.globals)?;
        }
        Ok(self.main_module)
    }
}
