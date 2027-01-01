//! The loader: from a `.mpy` image in a `bytes` block to the code block of the
//! module (`py/persistentcode.c`, MIT, gives the format).
//!
//! It is a state machine that does one small piece at a time. All its state is
//! in one block, so a collection may run between two calls, and a call that
//! returns [`Fault::NoSpace`] has not moved on and can be repeated. It does not
//! recurse: tuples in tuples and functions in functions are kept on a stack of
//! its own, at most [`MAX_DEPTH`] deep.
//!
//! Every function is checked once, here, so that what reads the bytecode later
//! meets no surprise. Only the depth of the operand stack and of the handler
//! stack is not proven; the VM checks both as it runs. The check of the jumps
//! of a function needs one bit for each byte of its bytecode.

mod constants;
mod function;
#[cfg(test)]
mod tests;

use crate::code::{self, ModuleContext};
use crate::heap::{Heap, Kind};
use crate::int::{self, Begun, Budget, Failure, MAX_DIGITS, PARSE_SLOTS, Parse};
use crate::names::{Names, find_static, mpy_name};
use crate::opcode::{self, DecodeError};
use crate::{Fault, Value, dict};

/// The nesting of functions, and of the constants with their tuples.
pub const MAX_DEPTH: usize = 32;
/// The longest name, as in MicroPython.
pub(crate) const MAX_NAME_LEN: usize = 255;
/// Bytes of a `str` or `bytes` constant that one piece copies.
const COPY_PIECE: usize = 256;
/// The work of one piece on a long integer constant, in bytes and digits.
const INTEGER_PIECE: usize = 1024;
/// A decimal text that is longer, with its `-`, is beyond [`MAX_DIGITS`].
const LONGEST_INTEGER: usize = (MAX_DIGITS as u64 * 32 * 30_103 / 100_000) as usize + 3;

// Kinds of constants, `MP_PERSISTENT_OBJ_*`.
const OBJ_FUN_TABLE: u8 = 0;
const OBJ_NONE: u8 = 1;
const OBJ_FALSE: u8 = 2;
const OBJ_TRUE: u8 = 3;
const OBJ_ELLIPSIS: u8 = 4;
const OBJ_STR: u8 = 5;
const OBJ_BYTES: u8 = 6;
const OBJ_INT: u8 = 7;
const OBJ_FLOAT: u8 = 8;
const OBJ_COMPLEX: u8 = 9;
const OBJ_TUPLE: u8 = 10;

/// Why an image cannot be loaded. Python sees it as a `ValueError`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LoadError {
    /// It does not start as a `.mpy` file does.
    NotMpy,
    Version,
    NativeCode,
    /// It was compiled for larger small integers.
    SmallIntegerSize,
    Truncated,
    /// A number is too large, or a jump leads before the start.
    BadNumber,
    /// A static name that does not exist, or no name of the source file.
    BadName,
    NameTooLong,
    NotUtf8,
    BadConstant,
    /// Not made yet.
    Complex,
    TooDeep,
    BadPrelude,
    BadLineNumbers,
    BadOpcode,
    /// An index of a name, constant or child function that does not exist.
    BadIndex,
    BadLocal,
    BadArgument,
    /// A jump or handler does not lead to an instruction of its function.
    BadJump,
    RunsOffEnd,
}

/// How far a load has got.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Load {
    /// The fuel is used up.
    More,
    /// The code block of the module.
    Done(Value),
    /// The image is broken. The loader is of no further use.
    Failed(LoadError),
}

/// Why a piece of work did not end.
#[derive(Clone, Copy)]
enum Stop {
    Fault(Fault),
    Bad(LoadError),
}

impl From<Fault> for Stop {
    fn from(fault: Fault) -> Self {
        Self::Fault(fault)
    }
}

impl From<LoadError> for Stop {
    fn from(error: LoadError) -> Self {
        Self::Bad(error)
    }
}

impl From<DecodeError> for Stop {
    fn from(error: DecodeError) -> Self {
        Self::Bad(match error {
            DecodeError::UnknownOpcode => LoadError::BadOpcode,
            DecodeError::Truncated => LoadError::Truncated,
            DecodeError::Argument => LoadError::BadNumber,
        })
    }
}

/// The values of the loader block. All but the blocks are small integers.
#[derive(Clone, Copy)]
enum Field {
    Image,
    Phase,
    /// Where the reading of the file has got.
    Position,
    Stack,
    Depth,
    Context,
    /// The code block of the module.
    Root,
    NameCount,
    ConstantCount,
    /// Names still to read.
    NamesLeft,
    /// The `str` or `bytes` constant being copied, or the state of the integer
    /// constant being read, else `NULL`.
    Pending,
    Copied,
    /// Bytes of `Pending` that are known to be UTF-8.
    Checked,
    // The function being checked. Offsets are into the image.
    ChildCount,
    NState,
    NExcStack,
    ScopeFlags,
    PosArgs,
    KwOnlyArgs,
    DefPosArgs,
    Info,
    Lines,
    Cells,
    Start,
    End,
    /// Where the check of one part of the function has got.
    Cursor,
    /// Parameter names still to check.
    Parameters,
    /// One bit for each byte of bytecode, set where an instruction starts.
    Starts,
    /// The last word of `Starts` that was written.
    StartsWord,
}

const FIELDS: usize = Field::StartsWord as usize + 1;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Header,
    Names,
    Constants,
    Function,
    Parameters,
    Lines,
    Cells,
    Scan,
    Jumps,
    Emit,
    Done,
    Failed,
}

const PHASES: [Phase; 12] = [
    Phase::Header,
    Phase::Names,
    Phase::Constants,
    Phase::Function,
    Phase::Parameters,
    Phase::Lines,
    Phase::Cells,
    Phase::Scan,
    Phase::Jumps,
    Phase::Emit,
    Phase::Done,
    Phase::Failed,
];

/// A new loader of the image in a `bytes` block. The block it returns holds the
/// image and everything made from it.
pub fn new_loader(heap: &mut Heap<'_>, image: Value) -> Result<Value, Fault> {
    if heap.kind(image)? != Kind::Bytes {
        return Err(Fault::Corrupt);
    }
    let loader = heap.alloc(Kind::Values, FIELDS)?;
    let stack = heap.alloc(Kind::Values, 2 * MAX_DEPTH)?;
    set(heap, loader, Field::Image, image)?;
    set(heap, loader, Field::Stack, stack)?;
    set_number(heap, loader, Field::Depth, 0)?;
    set_number(heap, loader, Field::Position, 0)?;
    set_phase(heap, loader, Phase::Header)?;
    Ok(loader)
}

/// Does about `fuel` pieces of work, and at least one. A piece reads a name, a
/// constant or a few bytes of a function, or copies 256 bytes. The words that
/// it copies are counted in the heap, and the VM charges them after the step.
pub fn load_step(
    heap: &mut Heap<'_>,
    names: &mut Names,
    loader: Value,
    fuel: u32,
) -> Result<Load, Fault> {
    let mut fuel = fuel.max(1);
    loop {
        match piece(heap, names, loader, &mut fuel) {
            Ok(Some(code)) => return Ok(Load::Done(code)),
            Ok(None) if fuel == 0 => return Ok(Load::More),
            Ok(None) => {}
            Err(Stop::Bad(error)) => {
                set_phase(heap, loader, Phase::Failed)?;
                return Ok(Load::Failed(error));
            }
            Err(Stop::Fault(fault)) => return Err(fault),
        }
    }
}

/// One piece of work. It makes its allocations before it changes the loader.
fn piece(
    heap: &mut Heap<'_>,
    names: &mut Names,
    loader: Value,
    fuel: &mut u32,
) -> Result<Option<Value>, Stop> {
    let phase = *PHASES
        .get(number(heap, loader, Field::Phase)? as usize)
        .ok_or(Fault::Corrupt)?;
    // The scans count their own fuel.
    if !matches!(phase, Phase::Scan | Phase::Jumps) {
        *fuel -= 1;
    }
    match phase {
        Phase::Header => header(heap, loader)?,
        Phase::Names => name(heap, names, loader)?,
        Phase::Constants => constant(heap, loader)?,
        Phase::Function => function::head(heap, loader)?,
        Phase::Parameters => function::parameter(heap, loader)?,
        Phase::Lines => function::line(heap, loader)?,
        Phase::Cells => function::cell(heap, loader)?,
        Phase::Scan => function::scan(heap, loader, fuel)?,
        Phase::Jumps => function::jumps(heap, loader, fuel)?,
        Phase::Emit => return function::emit(heap, loader),
        Phase::Done => return Ok(Some(get(heap, loader, Field::Root)?)),
        Phase::Failed => return Err(Fault::Corrupt.into()),
    }
    Ok(None)
}

fn header(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let image = get(heap, loader, Field::Image)?;
    let mut reader = Reader::new(heap.bytes(image)?, 0);
    if reader.byte()? != b'M' {
        return Err(LoadError::NotMpy.into());
    }
    if reader.byte()? != 6 {
        return Err(LoadError::Version.into());
    }
    // As `mp_raw_code_load` without native code: the sub-version does not
    // matter, but the architecture and its flags must be 0.
    if reader.byte()? & !0x03 != 0 {
        return Err(LoadError::NativeCode.into());
    }
    if reader.byte()? > 31 {
        return Err(LoadError::SmallIntegerSize.into());
    }
    // Each entry takes at least a byte, so a short file cannot ask for much.
    let name_count = reader.count()?;
    let constant_count = reader.count()?;
    let position = reader.at;
    if name_count == 0 {
        return Err(LoadError::BadName.into());
    }

    let names = heap.alloc_filling(Kind::Values, name_count)?;
    let constants = heap.alloc_filling(Kind::Values, constant_count)?;
    let globals = dict::new_dict(heap)?;
    let context = code::new_context(
        heap,
        ModuleContext {
            image,
            names,
            constants,
            globals,
        },
    )?;
    set(heap, loader, Field::Context, context)?;
    set(heap, loader, Field::Pending, Value::NULL)?;
    set_number(heap, loader, Field::NameCount, name_count as u32)?;
    set_number(heap, loader, Field::NamesLeft, name_count as u32)?;
    set_number(heap, loader, Field::ConstantCount, constant_count as u32)?;
    set_number(heap, loader, Field::Position, position as u32)?;
    set_phase(heap, loader, Phase::Names)?;
    Ok(())
}

/// Reads one entry of the name table.
fn name(heap: &mut Heap<'_>, names: &mut Names, loader: Value) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let left = number(heap, loader, Field::NamesLeft)?;
    if left == 0 {
        let count = number(heap, loader, Field::ConstantCount)?;
        if count > 0 {
            push(heap, loader, context.constants, count)?;
        }
        set_phase(heap, loader, Phase::Constants)?;
        return Ok(());
    }
    let position = number(heap, loader, Field::Position)? as usize;
    let mut reader = Reader::new(heap.bytes(context.image)?, position);
    let header = reader.uint()? as usize;
    let len = header >> 1;
    let name = if header & 1 != 0 {
        // Number 0 is the null name, of parameters without one.
        let id = len as u32;
        let name = match id {
            0 => Value::NULL,
            _ => mpy_name(id).ok_or(LoadError::BadName)?,
        };
        set_number(heap, loader, Field::Position, reader.at as u32)?;
        name
    } else {
        if len > MAX_NAME_LEN {
            return Err(LoadError::NameTooLong.into());
        }
        let start = reader.at;
        let text = reader.take(len)?;
        let known = find_static(text);
        reader.byte()?;
        let end = reader.at;
        let name = match known {
            Some(name) => name,
            None => {
                let text = heap.alloc_bytes_uninit(Kind::Str, len)?;
                heap.copy_bytes(context.image, start, text, 0, len)?;
                // Read, and written.
                heap.note_read(2 * len.div_ceil(4));
                names
                    .intern_value(heap, text)?
                    .map_err(|_| LoadError::NotUtf8)?
            }
        };
        set_number(heap, loader, Field::Position, end as u32)?;
        name
    };
    // Nothing can fail from here on for lack of memory.
    let first = left == number(heap, loader, Field::NameCount)?;
    if first && name.is_null() {
        return Err(LoadError::BadName.into());
    }
    heap.fill(context.names, &[name])?;
    set_number(heap, loader, Field::NamesLeft, left - 1)?;
    Ok(())
}

/// Reads one constant, or a piece of one, or closes a tuple.
fn constant(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let pending = get(heap, loader, Field::Pending)?;
    if !pending.is_null() {
        return match heap.kind(pending)? {
            Kind::Values => integer_piece(heap, loader, pending),
            _ => copy_piece(heap, loader),
        };
    }
    if number(heap, loader, Field::Depth)? == 0 {
        set_phase(heap, loader, Phase::Function)?;
        return Ok(());
    }
    if remaining(heap, loader)? == 0 {
        pop(heap, loader)?;
        return Ok(());
    }
    let image = get(heap, loader, Field::Image)?;
    let position = number(heap, loader, Field::Position)? as usize;
    let mut reader = Reader::new(heap.bytes(image)?, position);
    let kind = reader.byte()?;
    let value = match kind {
        OBJ_NONE => Value::NONE,
        OBJ_FALSE => Value::FALSE,
        OBJ_TRUE => Value::TRUE,
        OBJ_ELLIPSIS => Value::ELLIPSIS,
        OBJ_STR | OBJ_BYTES => {
            let len = reader.uint()? as usize;
            let start = reader.at;
            let text = reader.take(len)?;
            let known = if kind == OBJ_STR && len <= MAX_NAME_LEN {
                find_static(text)
            } else {
                None
            };
            reader.byte()?;
            match known {
                Some(name) => name,
                None => {
                    let kind = if kind == OBJ_STR {
                        Kind::Str
                    } else {
                        Kind::Bytes
                    };
                    let pending = heap.alloc_bytes_uninit(kind, len)?;
                    set(heap, loader, Field::Pending, pending)?;
                    set_number(heap, loader, Field::Copied, 0)?;
                    set_number(heap, loader, Field::Checked, 0)?;
                    set_number(heap, loader, Field::Position, start as u32)?;
                    return Ok(());
                }
            }
        }
        OBJ_INT => {
            let len = reader.uint()? as usize;
            let start = reader.at;
            match constants::small_integer(reader.take(len)?)? {
                Some(value) => value,
                None => {
                    let end = reader.at;
                    return long_integer(heap, loader, image, start, end);
                }
            }
        }
        OBJ_FLOAT => {
            let len = reader.uint()? as usize;
            let start = reader.at;
            reader.take(len)?;
            let end = reader.at;
            let value = constants::float(heap, image, start, end)?;
            deliver(heap, loader, value)?;
            set_number(heap, loader, Field::Position, end as u32)?;
            return Ok(());
        }
        OBJ_COMPLEX => constants::complex()?,
        OBJ_TUPLE => {
            let len = reader.count()?;
            if len == 0 {
                Value::EMPTY_TUPLE
            } else {
                let position = reader.at;
                if number(heap, loader, Field::Depth)? as usize >= MAX_DEPTH {
                    return Err(LoadError::TooDeep.into());
                }
                let tuple = heap.alloc_filling(Kind::Tuple, len)?;
                deliver(heap, loader, tuple)?;
                push(heap, loader, tuple, len as u32)?;
                set_number(heap, loader, Field::Position, position as u32)?;
                return Ok(());
            }
        }
        OBJ_FUN_TABLE => return Err(LoadError::NativeCode.into()),
        _ => return Err(LoadError::BadConstant.into()),
    };
    let position = reader.at;
    deliver(heap, loader, value)?;
    set_number(heap, loader, Field::Position, position as u32)?;
    Ok(())
}

/// The errors of `int` as those of a load.
fn integer_failure(failure: Failure) -> Stop {
    match failure {
        Failure::Fault(fault) => Stop::Fault(fault),
        Failure::Error(_) => Stop::Bad(LoadError::BadConstant),
    }
}

/// Delivers an integer constant, unless it has more than [`MAX_DIGITS`]. No
/// larger integer can be made, so comparisons and keys need not check.
fn deliver_integer(heap: &mut Heap<'_>, loader: Value, value: Value) -> Result<(), Stop> {
    if value.is_reference()
        && heap.kind(value)? == Kind::BigInt
        && heap.payload(value)?.len() > MAX_DIGITS
    {
        return Err(Stop::Bad(LoadError::BadConstant));
    }
    Ok(deliver(heap, loader, value)?)
}

/// Makes an integer constant that lies at `start..end` of the image, or
/// begins to.
fn long_integer(
    heap: &mut Heap<'_>,
    loader: Value,
    image: Value,
    start: usize,
    end: usize,
) -> Result<(), Stop> {
    // Refused before the work of reading it.
    if end - start > LONGEST_INTEGER {
        return Err(Stop::Bad(LoadError::BadConstant));
    }
    match int::parse_constant(heap, image, start, end).map_err(integer_failure)? {
        Begun::Done(value) => deliver_integer(heap, loader, value)?,
        Begun::Job(parse) => {
            // Both blocks before the loader changes.
            let state = heap.alloc(Kind::Values, PARSE_SLOTS)?;
            save_parse(heap, state, &parse)?;
            set(heap, loader, Field::Pending, state)?;
        }
    }
    set_number(heap, loader, Field::Position, end as u32)?;
    Ok(())
}

fn save_parse(heap: &mut Heap<'_>, state: Value, parse: &Parse) -> Result<(), Fault> {
    let slots = parse.save()?;
    let mut values = heap.values_mut(state)?;
    for (at, value) in slots.into_iter().enumerate() {
        if !values.set(at, value) {
            return Err(Fault::Corrupt);
        }
    }
    Ok(())
}

/// Reads a piece of a long integer constant.
fn integer_piece(heap: &mut Heap<'_>, loader: Value, state: Value) -> Result<(), Stop> {
    let mut slots = [Value::NULL; PARSE_SLOTS];
    for (slot, value) in slots.iter_mut().zip(heap.values(state)?.iter()) {
        *slot = value;
    }
    let mut parse = Parse::load(&slots)?;
    let mut budget = Budget::new(INTEGER_PIECE);
    let done = parse.step(heap, &mut budget);
    heap.note_read(budget.used());
    let done = done.map_err(integer_failure)?;
    // The step changed blocks, so its state is kept at once.
    save_parse(heap, state, &parse)?;
    if let Some(value) = done {
        deliver_integer(heap, loader, value)?;
        set(heap, loader, Field::Pending, Value::NULL)?;
    }
    Ok(())
}

/// Copies a piece of a `str` or `bytes` constant and checks that a `str` is
/// UTF-8 so far.
fn copy_piece(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let image = get(heap, loader, Field::Image)?;
    let pending = get(heap, loader, Field::Pending)?;
    let position = number(heap, loader, Field::Position)? as usize;
    let copied = number(heap, loader, Field::Copied)? as usize;
    let len = heap.bytes(pending)?.len();
    let piece = len.saturating_sub(copied).min(COPY_PIECE);
    heap.copy_bytes(image, position + copied, pending, copied, piece)?;
    // Read, and written.
    heap.note_read(2 * piece.div_ceil(4));
    let copied = copied + piece;
    set_number(heap, loader, Field::Copied, copied as u32)?;
    if heap.kind(pending)? == Kind::Str {
        // Read once more for the check.
        heap.note_read(piece.div_ceil(4));
        let checked = number(heap, loader, Field::Checked)? as usize;
        let text = heap
            .bytes(pending)?
            .get(checked..copied)
            .ok_or(Fault::Corrupt)?;
        let valid = match core::str::from_utf8(text) {
            Ok(_) => text.len(),
            // A character that the end of the piece cuts in two is checked
            // with the next piece.
            Err(error) if error.error_len().is_none() && copied < len => error.valid_up_to(),
            Err(_) => return Err(LoadError::NotUtf8.into()),
        };
        set_number(heap, loader, Field::Checked, (checked + valid) as u32)?;
    }
    if copied == len {
        deliver(heap, loader, pending)?;
        set(heap, loader, Field::Pending, Value::NULL)?;
        // Behind the bytes comes a 0 byte.
        set_number(heap, loader, Field::Position, (position + len + 1) as u32)?;
    }
    Ok(())
}

/// Reads from the image, up to its end or the end of a part of it.
struct Reader<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl<'a> Reader<'a> {
    fn new(bytes: &'a [u8], at: usize) -> Self {
        Self { bytes, at }
    }

    fn byte(&mut self) -> Result<u8, Stop> {
        let byte = *self.bytes.get(self.at).ok_or(LoadError::Truncated)?;
        self.at += 1;
        Ok(byte)
    }

    fn uint(&mut self) -> Result<u32, Stop> {
        Ok(opcode::uint(self.bytes, &mut self.at)?)
    }

    /// A number of things that follow, each at least one byte long.
    fn count(&mut self) -> Result<usize, Stop> {
        let count = self.uint()? as usize;
        if count > self.bytes.len().saturating_sub(self.at) {
            return Err(LoadError::Truncated.into());
        }
        Ok(count)
    }

    fn take(&mut self, len: usize) -> Result<&'a [u8], Stop> {
        let end = self.at.checked_add(len).ok_or(LoadError::Truncated)?;
        let taken = self.bytes.get(self.at..end).ok_or(LoadError::Truncated)?;
        self.at = end;
        Ok(taken)
    }
}

fn get(heap: &Heap<'_>, loader: Value, field: Field) -> Result<Value, Fault> {
    heap.values(loader)?
        .get(field as usize)
        .ok_or(Fault::Corrupt)
}

fn set(heap: &mut Heap<'_>, loader: Value, field: Field, value: Value) -> Result<(), Fault> {
    if heap.values_mut(loader)?.set(field as usize, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

fn number(heap: &Heap<'_>, loader: Value, field: Field) -> Result<u32, Fault> {
    get(heap, loader, field)?
        .as_int()
        .and_then(|n| u32::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

fn set_number(heap: &mut Heap<'_>, loader: Value, field: Field, n: u32) -> Result<(), Fault> {
    set(heap, loader, field, small(n)?)
}

fn set_phase(heap: &mut Heap<'_>, loader: Value, phase: Phase) -> Result<(), Fault> {
    set_number(heap, loader, Field::Phase, phase as u32)
}

fn small(n: u32) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn module(heap: &Heap<'_>, loader: Value) -> Result<ModuleContext, Fault> {
    code::context(heap, get(heap, loader, Field::Context)?)
}

// The stack holds a block that is being filled and the number of values that it
// still needs, for each level of nesting.

fn push(heap: &mut Heap<'_>, loader: Value, block: Value, left: u32) -> Result<(), Stop> {
    let depth = number(heap, loader, Field::Depth)?;
    if depth as usize >= MAX_DEPTH {
        return Err(LoadError::TooDeep.into());
    }
    let stack = get(heap, loader, Field::Stack)?;
    let left = small(left)?;
    let mut values = heap.values_mut(stack)?;
    let at = 2 * depth as usize;
    if !(values.set(at, block) && values.set(at + 1, left)) {
        return Err(Fault::Corrupt.into());
    }
    set_number(heap, loader, Field::Depth, depth + 1)?;
    Ok(())
}

fn pop(heap: &mut Heap<'_>, loader: Value) -> Result<(), Fault> {
    let depth = number(heap, loader, Field::Depth)?;
    let depth = depth.checked_sub(1).ok_or(Fault::Corrupt)?;
    set_number(heap, loader, Field::Depth, depth)
}

/// The top entry of the stack: its index, block and number of values left.
fn top(heap: &Heap<'_>, loader: Value) -> Result<(usize, Value, u32), Fault> {
    let depth = number(heap, loader, Field::Depth)?;
    let at = (depth as usize).checked_sub(1).ok_or(Fault::Corrupt)? * 2;
    let values = heap.values(get(heap, loader, Field::Stack)?)?;
    let block = values.get(at).ok_or(Fault::Corrupt)?;
    let left = values
        .get(at + 1)
        .and_then(Value::as_int)
        .and_then(|n| u32::try_from(n).ok())
        .ok_or(Fault::Corrupt)?;
    Ok((at, block, left))
}

fn remaining(heap: &Heap<'_>, loader: Value) -> Result<u32, Fault> {
    Ok(top(heap, loader)?.2)
}

/// Gives the next value to the block on top of the stack.
fn deliver(heap: &mut Heap<'_>, loader: Value, value: Value) -> Result<(), Fault> {
    let (at, block, left) = top(heap, loader)?;
    let left = small(left.checked_sub(1).ok_or(Fault::Corrupt)?)?;
    heap.fill(block, &[value])?;
    let stack = get(heap, loader, Field::Stack)?;
    if heap.values_mut(stack)?.set(at + 1, left) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}
