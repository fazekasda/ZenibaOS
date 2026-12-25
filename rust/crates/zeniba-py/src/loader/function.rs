//! The check of one function, in the order of its bytes: the prelude, the names
//! of the parameters, the line numbers, the closure cells, every instruction
//! and then every jump. It ends with the code block.

// The prelude decoding follows two macros of MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.h, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::{
    Field, LoadError, MAX_DEPTH, Phase, Reader, Stop, deliver, get, module, number, pop, push,
    remaining, set, set_number, set_phase,
};
use crate::code::{self, Parts, Prelude};
use crate::heap::{Heap, Kind};
use crate::opcode::{self, Arg, Instruction};
use crate::{Fault, Value};

/// Extension bytes of the signature or of the sizes. Each gives at least one
/// more bit of every number, so this is enough for numbers of 16 bits.
const PRELUDE_BYTES: u32 = 16;

/// The kind and length of a function and its prelude.
pub(super) fn head(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let position = number(heap, loader, Field::Position)? as usize;
    let image = heap.bytes(context.image)?;
    let mut reader = Reader::new(image, position);
    let kind = reader.uint()?;
    if kind & 3 != 0 {
        return Err(LoadError::NativeCode.into());
    }
    let start = reader.at;
    reader.take((kind >> 3) as usize)?;
    let end = reader.at;
    let child_count = if kind & 4 != 0 { reader.count()? } else { 0 };
    // The children, or else the next function, start here.
    let next = reader.at;

    let mut reader = Reader::new(image.get(..end).ok_or(Fault::Corrupt)?, start);
    let prelude = signature(&mut reader)?;
    let (info_len, cell_count) = sizes(&mut reader)?;
    let info = reader.at;
    reader.take(info_len)?;
    let cells = reader.at;
    reader.take(cell_count)?;
    let code_start = reader.at;
    let parameters = u32::from(prelude.n_pos_args) + u32::from(prelude.n_kwonly_args);
    let star = |flag| u32::from(prelude.scope_flags & flag != 0);
    if code_start == end
        || prelude.n_def_pos_args > prelude.n_pos_args
        || parameters + star(code::VARARGS) + star(code::VARKEYWORDS) > u32::from(prelude.n_state)
        || cell_count > usize::from(prelude.n_state)
    {
        return Err(LoadError::BadPrelude.into());
    }

    let mut list = Reader::new(image.get(..cells).ok_or(Fault::Corrupt)?, info);
    let name = list.uint().map_err(|_| LoadError::BadPrelude)?;
    let cursor = list.at;
    if listed_name(heap, context.names, name)?.is_null() {
        return Err(LoadError::BadName.into());
    }

    for (field, value) in [
        (Field::Position, next),
        (Field::ChildCount, child_count),
        (Field::NState, usize::from(prelude.n_state)),
        (Field::NExcStack, usize::from(prelude.n_exc_stack)),
        (Field::ScopeFlags, usize::from(prelude.scope_flags)),
        (Field::PosArgs, usize::from(prelude.n_pos_args)),
        (Field::KwOnlyArgs, usize::from(prelude.n_kwonly_args)),
        (Field::DefPosArgs, usize::from(prelude.n_def_pos_args)),
        (Field::Info, info),
        (Field::Cells, cells),
        (Field::Start, code_start),
        (Field::End, end),
        (Field::Cursor, cursor),
        (Field::Parameters, parameters as usize),
    ] {
        set_number(heap, loader, field, value as u32)?;
    }
    set_phase(heap, loader, Phase::Parameters)?;
    Ok(())
}

/// The six numbers of the signature, whose bits are interleaved
/// (`MP_BC_PRELUDE_SIG_DECODE_INTO` in `py/bc.h`).
fn signature(reader: &mut Reader<'_>) -> Result<Prelude, Stop> {
    let mut z = u64::from(reader.byte()?);
    let mut state = (z >> 3) & 0xf;
    let mut exceptions = (z >> 2) & 1;
    let mut flags = 0;
    let mut positional = z & 3;
    let mut keyword = 0;
    let mut defaults = 0;
    let mut n = 0;
    while z & 0x80 != 0 {
        if n == PRELUDE_BYTES {
            return Err(LoadError::BadPrelude.into());
        }
        z = u64::from(reader.byte()?);
        state |= (z & 0x30) << (2 * n);
        exceptions |= (z & 0x02) << n;
        flags |= ((z & 0x40) >> 6) << n;
        positional |= (z & 0x04) << n;
        keyword |= ((z & 0x08) >> 3) << n;
        defaults |= (z & 0x01) << n;
        n += 1;
    }
    let short = |n: u64| u16::try_from(n).map_err(|_| Stop::from(LoadError::BadPrelude));
    if flags > 0x0f {
        return Err(LoadError::BadPrelude.into());
    }
    Ok(Prelude {
        n_state: short(state + 1)?,
        n_exc_stack: short(exceptions)?,
        scope_flags: flags as u8,
        n_pos_args: short(positional)?,
        n_kwonly_args: short(keyword)?,
        n_def_pos_args: short(defaults)?,
    })
}

/// The length of the names with the line numbers, and the number of cells
/// (`MP_BC_PRELUDE_SIZE_DECODE_INTO`).
fn sizes(reader: &mut Reader<'_>) -> Result<(usize, usize), Stop> {
    let mut info: u64 = 0;
    let mut cells: u64 = 0;
    for n in 0..PRELUDE_BYTES {
        let z = reader.byte()?;
        cells |= u64::from(z & 1) << n;
        let part = u64::from((z & 0x7e) >> 1);
        // Four bytes hold 24 bits of length, more than an image can have.
        if n >= 4 && part != 0 {
            break;
        }
        info |= part << (6 * n.min(3));
        if z & 0x80 == 0 {
            return Ok((info as usize, cells as usize));
        }
    }
    Err(LoadError::BadPrelude.into())
}

/// Checks the name of one parameter.
pub(super) fn parameter(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let left = number(heap, loader, Field::Parameters)?;
    if left == 0 {
        // The line numbers follow the names.
        let cursor = number(heap, loader, Field::Cursor)?;
        set_number(heap, loader, Field::Lines, cursor)?;
        set_phase(heap, loader, Phase::Lines)?;
        return Ok(());
    }
    let context = module(heap, loader)?;
    let cells = number(heap, loader, Field::Cells)? as usize;
    let cursor = number(heap, loader, Field::Cursor)? as usize;
    let image = heap.bytes(context.image)?;
    let mut list = Reader::new(image.get(..cells).ok_or(Fault::Corrupt)?, cursor);
    let name = list.uint().map_err(|_| LoadError::BadPrelude)?;
    let cursor = list.at;
    listed_name(heap, context.names, name)?;
    set_number(heap, loader, Field::Cursor, cursor as u32)?;
    set_number(heap, loader, Field::Parameters, left - 1)?;
    Ok(())
}

/// Checks that one entry of the line numbers is whole.
pub(super) fn line(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let cells = number(heap, loader, Field::Cells)? as usize;
    let cursor = number(heap, loader, Field::Cursor)? as usize;
    if cursor == cells {
        set_phase(heap, loader, Phase::Cells)?;
        return Ok(());
    }
    let first = *heap
        .bytes(context.image)?
        .get(cursor)
        .ok_or(Fault::Corrupt)?;
    let cursor = cursor + if first & 0x80 == 0 { 1 } else { 2 };
    if cursor > cells {
        return Err(LoadError::BadLineNumbers.into());
    }
    set_number(heap, loader, Field::Cursor, cursor as u32)?;
    Ok(())
}

/// Checks one closure cell, and at the end makes room for the instruction
/// starts.
pub(super) fn cell(heap: &mut Heap<'_>, loader: Value) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let cursor = number(heap, loader, Field::Cursor)? as usize;
    let start = number(heap, loader, Field::Start)?;
    if cursor < start as usize {
        let local = *heap
            .bytes(context.image)?
            .get(cursor)
            .ok_or(Fault::Corrupt)?;
        if u32::from(local) >= number(heap, loader, Field::NState)? {
            return Err(LoadError::BadLocal.into());
        }
        set_number(heap, loader, Field::Cursor, cursor as u32 + 1)?;
        return Ok(());
    }
    let len = number(heap, loader, Field::End)?.saturating_sub(start);
    // The scan writes each word before it reads it.
    let starts = heap.alloc_uninit(len.div_ceil(u32::BITS) as usize)?;
    set(heap, loader, Field::Starts, starts)?;
    set_number(heap, loader, Field::StartsWord, 0)?;
    set_number(heap, loader, Field::Cursor, 0)?;
    set_phase(heap, loader, Phase::Scan)?;
    Ok(())
}

/// The instruction at `at` of the function, and the function's length.
fn instruction(
    heap: &Heap<'_>,
    image: Value,
    bytecode: (usize, usize),
    at: usize,
) -> Result<Instruction, Stop> {
    let code = heap
        .bytes(image)?
        .get(bytecode.0..bytecode.1)
        .ok_or(Fault::Corrupt)?;
    Ok(opcode::decode(code, at)?)
}

/// Checks instructions and notes where each of them starts.
pub(super) fn scan(heap: &mut Heap<'_>, loader: Value, fuel: &mut u32) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let constants = number(heap, loader, Field::ConstantCount)?;
    let children = number(heap, loader, Field::ChildCount)?;
    let locals = number(heap, loader, Field::NState)?;
    let generator = number(heap, loader, Field::ScopeFlags)? & u32::from(code::GENERATOR) != 0;
    let bytecode = (
        number(heap, loader, Field::Start)? as usize,
        number(heap, loader, Field::End)? as usize,
    );
    let len = bytecode.1.saturating_sub(bytecode.0);
    let starts = get(heap, loader, Field::Starts)?;
    // No word is written yet when the scan is at offset 0.
    let mut written = number(heap, loader, Field::StartsWord)? as usize;
    let mut at = number(heap, loader, Field::Cursor)? as usize;

    while at < len && *fuel > 0 {
        *fuel -= 1;
        let instruction = instruction(heap, context.image, bytecode, at)?;
        let index_ok = match instruction.arg {
            Arg::Name(n) => !listed_name(heap, context.names, n)?.is_null(),
            Arg::Constant(n) => n < constants,
            Arg::Child(n) => n < children,
            Arg::Local(n) => {
                if n >= locals {
                    return Err(LoadError::BadLocal.into());
                }
                true
            }
            _ => true,
        };
        if !index_ok {
            return Err(LoadError::BadIndex.into());
        }
        let argument_ok = match (instruction.op, instruction.arg) {
            (opcode::BUILD_SLICE, Arg::Uint(n)) => n == 2 || n == 3,
            (opcode::STORE_COMP, Arg::Uint(n)) => n & 3 != 3,
            (opcode::YIELD_VALUE | opcode::YIELD_FROM, _) => generator,
            _ => true,
        };
        if !argument_ok {
            return Err(LoadError::BadArgument.into());
        }
        let next = at + usize::from(instruction.len);
        if next >= len && opcode::falls_through(instruction.op) {
            return Err(LoadError::RunsOffEnd.into());
        }
        // Instructions are shorter than 32 bytes, so no word is skipped
        // before the last instruction.
        let index = at / 32;
        let bit = 1 << (at % 32);
        let word = heap.raw_mut(starts)?.get_mut(index).ok_or(Fault::Corrupt)?;
        if at == 0 || index != written {
            *word = bit;
        } else {
            *word |= bit;
        }
        written = index;
        at = next;
    }

    set_number(heap, loader, Field::StartsWord, written as u32)?;
    if at < len {
        set_number(heap, loader, Field::Cursor, at as u32)?;
        return Ok(());
    }
    // The end of the last instruction can reach into a word of its own.
    heap.raw_mut(starts)?
        .get_mut(written + 1..)
        .ok_or(Fault::Corrupt)?
        .fill(0);
    set_number(heap, loader, Field::Cursor, 0)?;
    set_phase(heap, loader, Phase::Jumps)?;
    Ok(())
}

/// Checks that each jump and handler leads to an instruction.
pub(super) fn jumps(heap: &mut Heap<'_>, loader: Value, fuel: &mut u32) -> Result<(), Stop> {
    let context = module(heap, loader)?;
    let bytecode = (
        number(heap, loader, Field::Start)? as usize,
        number(heap, loader, Field::End)? as usize,
    );
    let len = bytecode.1.saturating_sub(bytecode.0);
    let starts = get(heap, loader, Field::Starts)?;
    let mut at = number(heap, loader, Field::Cursor)? as usize;

    while at < len && *fuel > 0 {
        *fuel -= 1;
        let instruction = instruction(heap, context.image, bytecode, at)?;
        if let Arg::Jump(target) = instruction.arg {
            let target = target as usize;
            let starts_one = target < len
                && heap
                    .payload(starts)?
                    .get(target / 32)
                    .is_some_and(|word| word & (1 << (target % 32)) != 0);
            if !starts_one {
                return Err(LoadError::BadJump.into());
            }
        }
        at += usize::from(instruction.len);
    }

    set_number(heap, loader, Field::Cursor, at as u32)?;
    if at >= len {
        set_phase(heap, loader, Phase::Emit)?;
    }
    Ok(())
}

/// Makes the code block of the checked function and goes on with the next one.
pub(super) fn emit(heap: &mut Heap<'_>, loader: Value) -> Result<Option<Value>, Stop> {
    let short = |heap: &Heap<'_>, field| {
        number(heap, loader, field).and_then(|n| u16::try_from(n).map_err(|_| Fault::Corrupt))
    };
    let prelude = Prelude {
        n_state: short(heap, Field::NState)?,
        n_exc_stack: short(heap, Field::NExcStack)?,
        scope_flags: short(heap, Field::ScopeFlags)? as u8,
        n_pos_args: short(heap, Field::PosArgs)?,
        n_kwonly_args: short(heap, Field::KwOnlyArgs)?,
        n_def_pos_args: short(heap, Field::DefPosArgs)?,
    };
    let child_count = number(heap, loader, Field::ChildCount)?;
    let depth = number(heap, loader, Field::Depth)?;
    if child_count > 0 && depth as usize >= MAX_DEPTH {
        return Err(LoadError::TooDeep.into());
    }
    let children = if child_count > 0 {
        heap.alloc_filling(Kind::Values, child_count as usize)?
    } else {
        Value::NULL
    };
    let parts = Parts {
        prelude,
        context: get(heap, loader, Field::Context)?,
        children,
        start: number(heap, loader, Field::Start)?,
        end: number(heap, loader, Field::End)?,
        info: number(heap, loader, Field::Info)?,
        lines: number(heap, loader, Field::Lines)?,
        cells: number(heap, loader, Field::Cells)?,
    };
    let code = code::new_code(heap, &parts)?;

    // Nothing can fail from here on for lack of memory.
    let starts = get(heap, loader, Field::Starts)?;
    set(heap, loader, Field::Starts, Value::NULL)?;
    heap.free(starts)?;
    if depth == 0 {
        set(heap, loader, Field::Root, code)?;
    } else {
        deliver(heap, loader, code)?;
    }
    if child_count > 0 {
        push(heap, loader, children, child_count)?;
    }
    while number(heap, loader, Field::Depth)? > 0 && remaining(heap, loader)? == 0 {
        pop(heap, loader)?;
    }
    if number(heap, loader, Field::Depth)? == 0 {
        set_phase(heap, loader, Phase::Done)?;
        return Ok(Some(get(heap, loader, Field::Root)?));
    }
    set_phase(heap, loader, Phase::Function)?;
    Ok(None)
}

/// The name at an index of the name table, which a file gives.
fn listed_name(heap: &Heap<'_>, names: Value, index: u32) -> Result<Value, Stop> {
    heap.values(names)?
        .get(index as usize)
        .ok_or(Stop::from(LoadError::BadIndex))
}
