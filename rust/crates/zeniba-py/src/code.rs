//! Code blocks and module contexts, which the loader makes.
//!
//! A code block is one function of a module. It refers to its module context
//! and to the code blocks of the functions inside it, and it holds offsets into
//! the image. The loader has checked the image, so a read that fails here is
//! [`Fault::Corrupt`].

// The line numbers are read as `mp_bytecode_get_source_line` reads them.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.h, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use core::ops::Range;

use crate::heap::{Heap, Kind};
use crate::{Fault, Value, opcode};

// Raw words of a code block. All offsets are into the image.
const START: usize = 0;
const END: usize = 1;
/// The list of names: of the function, then of its parameters.
const INFO: usize = 2;
const LINES: usize = 3;
/// The closure cells, where the line information ends.
const CELLS: usize = 4;
const N_STATE: usize = 5;
const N_EXC_STACK: usize = 6;
/// `n_pos_args` and, from bit 16 on, `n_kwonly_args`.
const ARGS: usize = 7;
/// `n_def_pos_args` and, from bit 16 on, the scope flags.
const DEFAULTS: usize = 8;
pub(crate) const RAW_WORDS: usize = 9;
// Values of a code block.
const CONTEXT: usize = 0;
const CHILDREN: usize = 1;
const CODE_VALUES: usize = 2;

// Values of a module context.
const IMAGE: usize = 0;
const NAMES: usize = 1;
const CONSTANTS: usize = 2;
const GLOBALS: usize = 3;
pub(crate) const CONTEXT_VALUES: usize = 4;

// The scope flags, MicroPython's `MP_SCOPE_FLAG_*`.
pub const GENERATOR: u8 = 0x01;
pub const VARKEYWORDS: u8 = 0x02;
pub const VARARGS: u8 = 0x04;
pub const DEFKWARGS: u8 = 0x08;

/// What the prelude of a function says about its frame and its parameters.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Prelude {
    /// Slots for locals and operands.
    pub n_state: u16,
    pub n_exc_stack: u16,
    pub scope_flags: u8,
    /// Closed-over values come first among them.
    pub n_pos_args: u16,
    pub n_kwonly_args: u16,
    pub n_def_pos_args: u16,
}

/// The fields of a code block, copied out for use.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Code {
    pub prelude: Prelude,
    pub context: Value,
    /// A block of code blocks, `NULL` without any.
    children: Value,
    start: u32,
    end: u32,
    info: u32,
    lines: u32,
    cells: u32,
}

/// What all functions of a module share.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ModuleContext {
    /// The `bytes` block that the module was loaded from.
    pub image: Value,
    /// A block of names. The first one is the name of the source file.
    pub names: Value,
    /// A block of constants.
    pub constants: Value,
    /// The dictionary of the module's globals.
    pub globals: Value,
}

/// The parts of a new code block, as image offsets.
pub(crate) struct Parts {
    pub prelude: Prelude,
    pub context: Value,
    pub children: Value,
    pub start: u32,
    pub end: u32,
    pub info: u32,
    pub lines: u32,
    pub cells: u32,
}

pub(crate) fn new_code(heap: &mut Heap<'_>, parts: &Parts) -> Result<Value, Fault> {
    let code = heap.alloc(Kind::Code, RAW_WORDS + CODE_VALUES)?;
    let p = parts.prelude;
    let words = [
        parts.start,
        parts.end,
        parts.info,
        parts.lines,
        parts.cells,
        u32::from(p.n_state),
        u32::from(p.n_exc_stack),
        u32::from(p.n_pos_args) | u32::from(p.n_kwonly_args) << 16,
        u32::from(p.n_def_pos_args) | u32::from(p.scope_flags) << 16,
    ];
    heap.raw_mut(code)?
        .get_mut(..RAW_WORDS)
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(&words);
    let mut values = heap.values_mut(code)?;
    if values.set(CONTEXT, parts.context) && values.set(CHILDREN, parts.children) {
        Ok(code)
    } else {
        Err(Fault::Corrupt)
    }
}

/// The dictionary that the functions of a module find their globals in.
pub(crate) fn set_globals(
    heap: &mut Heap<'_>,
    context: Value,
    globals: Value,
) -> Result<(), Fault> {
    match heap.values_mut(context)?.set(GLOBALS, globals) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

pub(crate) fn new_context(heap: &mut Heap<'_>, context: ModuleContext) -> Result<Value, Fault> {
    let block = heap.alloc(Kind::ModuleContext, CONTEXT_VALUES)?;
    let mut values = heap.values_mut(block)?;
    if values.set(IMAGE, context.image)
        && values.set(NAMES, context.names)
        && values.set(CONSTANTS, context.constants)
        && values.set(GLOBALS, context.globals)
    {
        Ok(block)
    } else {
        Err(Fault::Corrupt)
    }
}

/// The fields of a code block.
pub fn read(heap: &Heap<'_>, code: Value) -> Result<Code, Fault> {
    if heap.kind(code)? != Kind::Code {
        return Err(Fault::Corrupt);
    }
    let words = heap.payload(code)?;
    let word = |n: usize| words.get(n).copied().ok_or(Fault::Corrupt);
    let values = heap.values(code)?;
    let args = word(ARGS)?;
    let defaults = word(DEFAULTS)?;
    Ok(Code {
        prelude: Prelude {
            n_state: word(N_STATE)? as u16,
            n_exc_stack: word(N_EXC_STACK)? as u16,
            scope_flags: (defaults >> 16) as u8,
            n_pos_args: args as u16,
            n_kwonly_args: (args >> 16) as u16,
            n_def_pos_args: defaults as u16,
        },
        context: values.get(CONTEXT).ok_or(Fault::Corrupt)?,
        children: values.get(CHILDREN).ok_or(Fault::Corrupt)?,
        start: word(START)?,
        end: word(END)?,
        info: word(INFO)?,
        lines: word(LINES)?,
        cells: word(CELLS)?,
    })
}

/// The fields of a module context.
pub fn context(heap: &Heap<'_>, context: Value) -> Result<ModuleContext, Fault> {
    if heap.kind(context)? != Kind::ModuleContext {
        return Err(Fault::Corrupt);
    }
    let values = heap.values(context)?;
    let value = |n: usize| values.get(n).ok_or(Fault::Corrupt);
    Ok(ModuleContext {
        image: value(IMAGE)?,
        names: value(NAMES)?,
        constants: value(CONSTANTS)?,
        globals: value(GLOBALS)?,
    })
}

impl Code {
    /// The bytecode, for [`opcode::decode`].
    pub fn bytecode<'a>(&self, heap: &'a Heap<'_>) -> Result<&'a [u8], Fault> {
        self.part(heap, self.start..self.end)
    }

    /// The locals that start as closure cells.
    pub fn cells<'a>(&self, heap: &'a Heap<'_>) -> Result<&'a [u8], Fault> {
        self.part(heap, self.cells..self.start)
    }

    /// The code block of a function inside this one.
    pub fn child(&self, heap: &Heap<'_>, n: usize) -> Result<Value, Fault> {
        heap.values(self.children)?.get(n).ok_or(Fault::Corrupt)
    }

    /// The name of the function.
    pub fn name(&self, heap: &Heap<'_>) -> Result<Value, Fault> {
        self.listed_name(heap, 0)
    }

    /// The name of parameter `n`, positional ones first. `NULL` for one that
    /// cannot be passed by name. It takes time in proportion to `n`.
    pub fn parameter(&self, heap: &Heap<'_>, n: usize) -> Result<Value, Fault> {
        let count = usize::from(self.prelude.n_pos_args) + usize::from(self.prelude.n_kwonly_args);
        if n >= count {
            return Err(Fault::Corrupt);
        }
        self.listed_name(heap, n + 1)
    }

    /// The length of the line information.
    pub(crate) fn line_bytes(&self) -> usize {
        self.cells.saturating_sub(self.lines) as usize
    }

    /// The name of the source file.
    pub fn file(&self, heap: &Heap<'_>) -> Result<Value, Fault> {
        let names = context(heap, self.context)?.names;
        heap.values(names)?.get(0).ok_or(Fault::Corrupt)
    }

    /// The source line of the instruction at `offset` in the bytecode, as
    /// MicroPython's `mp_bytecode_get_source_line`. It takes time in proportion
    /// to the line information.
    pub fn source_line(&self, heap: &Heap<'_>, offset: u32) -> Result<u32, Fault> {
        let mut table = self.part(heap, self.lines..self.cells)?;
        let mut offset = offset;
        let mut line: u32 = 1;
        while let Some((&first, rest)) = table.split_first() {
            let (bytes, lines, rest) = if first & 0x80 == 0 {
                (first & 0x1f, u32::from(first >> 5), rest)
            } else {
                let (&low, rest) = rest.split_first().ok_or(Fault::Corrupt)?;
                let high = (u32::from(first) << 4) & 0x700;
                (first & 0x0f, high | u32::from(low), rest)
            };
            let Some(left) = offset.checked_sub(u32::from(bytes)) else {
                break;
            };
            offset = left;
            line = line.saturating_add(lines);
            table = rest;
        }
        Ok(line)
    }

    fn part<'a>(&self, heap: &'a Heap<'_>, range: Range<u32>) -> Result<&'a [u8], Fault> {
        let image = context(heap, self.context)?.image;
        heap.bytes(image)?
            .get(range.start as usize..range.end as usize)
            .ok_or(Fault::Corrupt)
    }

    /// Where the parameter with this name is among the first `count`, which are
    /// the positional and the keyword-only ones. It takes time in proportion to
    /// `count`.
    pub(crate) fn find_parameter(
        &self,
        heap: &Heap<'_>,
        name: Value,
        count: usize,
    ) -> Result<Option<usize>, Fault> {
        let list = self.part(heap, self.info..self.lines)?;
        let names = heap.values(context(heap, self.context)?.names)?;
        let mut at = 0;
        // The function's own name comes first.
        opcode::uint(list, &mut at).map_err(|_| Fault::Corrupt)?;
        for n in 0..count {
            let index = opcode::uint(list, &mut at).map_err(|_| Fault::Corrupt)?;
            if names.get(index as usize) == Some(name) {
                return Ok(Some(n));
            }
        }
        Ok(None)
    }

    fn listed_name(&self, heap: &Heap<'_>, n: usize) -> Result<Value, Fault> {
        let list = self.part(heap, self.info..self.lines)?;
        let mut at = 0;
        let mut index = 0;
        for _ in 0..=n {
            index = opcode::uint(list, &mut at).map_err(|_| Fault::Corrupt)?;
        }
        let names = context(heap, self.context)?.names;
        heap.values(names)?
            .get(index as usize)
            .ok_or(Fault::Corrupt)
    }
}
