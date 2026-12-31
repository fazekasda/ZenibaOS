//! The emitter of bytecode (`py/emitbc.c`).
//!
//! A scope is compiled in passes: the scope pass, one for the depth of the
//! stack, one for the size of the code and then one or more that write it. The
//! emitter is a plain value that the compiler keeps. A method may run again
//! after it failed, with the value that the emitter had before: all that it
//! changes in the arena comes out the same the second time.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/emitbc.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// The layout of the prelude is that of:
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.h, MIT.

#![allow(
    dead_code,
    reason = "each instruction of emitbc.c is here; later parts emit the rest"
)]

use super::block::{self, get, number, set, set_number};
use super::error::{CompileError, Stop};
use super::scope::{self, IS_PARAM, IdKind};
use super::tables::Tables;
use crate::heap::{Heap, Kind};
use crate::{BinaryOp, Fault, UnaryOp, Value, opcode};

/// A jump out of a `for` loop, together with the depth of the handlers.
pub(super) const BREAK_FROM_FOR: u16 = 0x8000;
/// The slots of `for` over an iterator on the stack.
const ITER_SLOTS: i32 = 4;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Pass {
    Scope,
    StackSize,
    CodeSize,
    Emit,
}

const PASSES: [Pass; 4] = [Pass::Scope, Pass::StackSize, Pass::CodeSize, Pass::Emit];

/// `MP_EMIT_SETUP_BLOCK_*`.
#[derive(Clone, Copy, Debug)]
pub(super) enum Setup {
    With,
    Except,
    Finally,
}

/// The kind of a comprehension, for [`Emit::store_comp`].
#[derive(Clone, Copy, Debug)]
pub(super) enum Comprehension {
    List,
    Dict,
    Set,
}

/// The number of values of [`Emit::save`].
pub(super) const EMIT_FIELDS: usize = 20;

#[derive(Clone, Copy)]
pub(super) struct Emit {
    pub tables: Tables,
    /// The fuel that a step used in here, like `State::cost`.
    pub cost: u32,
    /// A raw block with the offset of each label, `NULL` in the scope pass.
    pub labels: Value,
    pub pass: Pass,
    /// The block of the scope.
    pub scope: Value,
    /// The code is dead, after a jump away, until the next label.
    suppress: bool,
    overflow: bool,
    line_offset: usize,
    line: u32,
    stack: i32,
    bytecode_offset: usize,
    pub(super) info_offset: usize,
    bytecode_size: usize,
    info_size: usize,
    /// The bytes of the names and lines, and the number of cells, of the pass
    /// before.
    info: usize,
    cells: usize,
    /// The code block of the scope, `NULL` before the pass that writes.
    code: Value,
    /// The functions that this pass has made so far.
    children: usize,
}

impl Emit {
    pub fn new(tables: Tables) -> Self {
        Self {
            tables,
            cost: 0,
            labels: Value::NULL,
            pass: Pass::Scope,
            scope: Value::NULL,
            suppress: false,
            overflow: false,
            line_offset: 0,
            line: 1,
            stack: 0,
            bytecode_offset: 0,
            info_offset: 0,
            bytecode_size: 0,
            info_size: 0,
            info: 0,
            cells: 0,
            code: Value::NULL,
            children: 0,
        }
    }

    pub fn save(&self) -> Result<[Value; EMIT_FIELDS], Fault> {
        let int = block::int;
        Ok([
            self.tables.names,
            self.tables.consts,
            int(self.tables.const_count)?,
            self.labels,
            int(self.pass as usize)?,
            self.scope,
            int(self.suppress.into())?,
            int(self.overflow.into())?,
            int(self.line_offset)?,
            int(self.line as usize)?,
            int(usize::try_from(self.stack).map_err(|_| Fault::Corrupt)?)?,
            int(self.bytecode_offset)?,
            int(self.info_offset)?,
            int(self.bytecode_size)?,
            int(self.info_size)?,
            int(self.info)?,
            int(self.cells)?,
            self.code,
            int(self.children)?,
            Value::NULL,
        ])
    }

    pub fn load(values: &[Value; EMIT_FIELDS]) -> Result<Self, Fault> {
        let [
            names,
            consts,
            const_count,
            labels,
            pass,
            scope,
            suppress,
            overflow,
            line_offset,
            line,
            stack,
            bytecode_offset,
            info_offset,
            bytecode_size,
            info_size,
            info,
            cells,
            code,
            children,
            _,
        ] = *values;
        let int = |v: Value| {
            v.as_int()
                .and_then(|n| usize::try_from(n).ok())
                .ok_or(Fault::Corrupt)
        };
        Ok(Self {
            tables: Tables {
                names,
                consts,
                const_count: int(const_count)?,
            },
            cost: 0,
            labels,
            pass: *PASSES.get(int(pass)?).ok_or(Fault::Corrupt)?,
            scope,
            suppress: int(suppress)? != 0,
            overflow: int(overflow)? != 0,
            line_offset: int(line_offset)?,
            line: int(line)? as u32,
            stack: int(stack)? as i32,
            bytecode_offset: int(bytecode_offset)?,
            info_offset: int(info_offset)?,
            bytecode_size: int(bytecode_size)?,
            info_size: int(info_size)?,
            info: int(info)?,
            cells: int(cells)?,
            code,
            children: int(children)?,
        })
    }

    /// The last line that [`Emit::set_source_line`] was given in this pass.
    pub fn line(&self) -> u32 {
        self.line
    }

    // Writing bytes.

    fn write(&mut self, heap: &mut Heap<'_>, at: usize, bytes: &[u8]) -> Result<(), Fault> {
        heap.bytes_mut(self.code)?
            .get_mut(at..at + bytes.len())
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(bytes);
        Ok(())
    }

    /// To the part in front of the bytecode.
    fn info_bytes(&mut self, heap: &mut Heap<'_>, bytes: &[u8]) -> Result<(), Fault> {
        if self.pass == Pass::Emit {
            self.write(heap, self.info_offset, bytes)?;
        }
        self.info_offset += bytes.len();
        Ok(())
    }

    fn code_bytes(&mut self, heap: &mut Heap<'_>, bytes: &[u8]) -> Result<(), Fault> {
        if self.suppress {
            return Ok(());
        }
        if self.pass == Pass::Emit {
            self.write(heap, self.info_size + self.bytecode_offset, bytes)?;
        }
        self.bytecode_offset += bytes.len();
        Ok(())
    }

    /// An unsigned number as `mp_encode_uint`.
    fn uint(&mut self, heap: &mut Heap<'_>, value: usize) -> Result<(), Fault> {
        let (bytes, at) = encode_uint(value);
        self.code_bytes(heap, bytes.get(at..).ok_or(Fault::Corrupt)?)
    }

    /// The depth of the stack after an instruction.
    pub fn adjust(&mut self, heap: &mut Heap<'_>, delta: i32) -> Result<(), Fault> {
        if self.pass == Pass::Scope {
            return Ok(());
        }
        self.stack += delta;
        let stack = usize::try_from(self.stack).map_err(|_| Fault::Corrupt)?;
        if stack > number(heap, self.scope, scope::STACK)? {
            set_number(heap, self.scope, scope::STACK, stack)?;
        }
        Ok(())
    }

    fn op(&mut self, heap: &mut Heap<'_>, delta: i32, op: u8) -> Result<(), Fault> {
        self.adjust(heap, delta)?;
        self.code_bytes(heap, &[op])
    }

    fn op_uint(
        &mut self,
        heap: &mut Heap<'_>,
        delta: i32,
        op: u8,
        value: usize,
    ) -> Result<(), Fault> {
        self.op(heap, delta, op)?;
        self.uint(heap, value)
    }

    /// The number of a name in the table, and the fuel for the two hashes that
    /// finding it may take. `NULL` stands for no name.
    fn table_name(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<usize, Stop> {
        if !name.is_null() {
            self.cost += 2 * scope::lookup_fuel(heap, name)?;
        }
        self.tables.name(heap, name)
    }

    fn op_name(
        &mut self,
        heap: &mut Heap<'_>,
        delta: i32,
        op: u8,
        name: Value,
    ) -> Result<(), Stop> {
        self.adjust(heap, delta)?;
        let index = self.table_name(heap, name)?;
        self.code_bytes(heap, &[op])?;
        Ok(self.uint(heap, index)?)
    }

    fn info_name(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        let index = self.table_name(heap, name)?;
        let (bytes, at) = encode_uint(index);
        Ok(self.info_bytes(heap, bytes.get(at..).ok_or(Fault::Corrupt)?)?)
    }

    // The passes.

    /// `mp_emit_bc_start_pass`: the prelude up to the names of the parameters.
    pub fn start_pass(
        &mut self,
        heap: &mut Heap<'_>,
        pass: Pass,
        scope: Value,
    ) -> Result<(), Stop> {
        self.pass = pass;
        self.scope = scope;
        self.stack = 0;
        self.suppress = false;
        self.overflow = false;
        self.line_offset = 0;
        self.line = 1;
        self.bytecode_offset = 0;
        self.info_offset = 0;
        self.children = 0;

        let field = |heap: &Heap<'_>, at| number(heap, scope, at);
        let n_state = (field(heap, scope::LOCALS)? + field(heap, scope::STACK)?).max(1);
        // The loader and MicroPython keep this in 16 bits.
        if n_state > usize::from(u16::MAX) {
            return Err(CompileError::TooMuchState.into());
        }
        self.signature(
            heap,
            [
                n_state,
                field(heap, scope::EXC_STACK)?,
                field(heap, scope::FLAGS)? & 0x0f,
                field(heap, scope::POS)?,
                field(heap, scope::KWONLY)?,
                field(heap, scope::DEF_POS)?,
            ],
        )?;
        if pass >= Pass::CodeSize {
            self.size(heap)?;
        }
        self.info = self.info_offset;
        self.info_name(heap, get(heap, scope, scope::NAME)?)
    }

    /// `MP_BC_PRELUDE_SIG_ENCODE`.
    fn signature(&mut self, heap: &mut Heap<'_>, parts: [usize; 6]) -> Result<(), Fault> {
        let [state, mut e, mut f, mut a, mut k, mut d] = parts;
        let mut s = state - 1;
        let mut z = (s & 0xf) << 3 | (e & 1) << 2 | (a & 3);
        s >>= 4;
        e >>= 1;
        a >>= 2;
        while s | e | f | a | k | d != 0 {
            self.info_bytes(heap, &[0x80 | z as u8])?;
            z = (f & 1) << 6 | (s & 3) << 4 | (k & 1) << 3 | (a & 1) << 2 | (e & 1) << 1 | (d & 1);
            s >>= 2;
            e >>= 1;
            f >>= 1;
            a >>= 1;
            k >>= 1;
            d >>= 1;
        }
        self.info_bytes(heap, &[z as u8])
    }

    /// `MP_BC_PRELUDE_SIZE_ENCODE`.
    fn size(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        let (mut info, mut cells) = (self.info, self.cells);
        loop {
            let mut z = (info & 0x3f) << 1 | (cells & 1);
            cells >>= 1;
            info >>= 6;
            if cells | info != 0 {
                z |= 0x80;
            }
            self.info_bytes(heap, &[z as u8])?;
            if cells | info == 0 {
                return Ok(());
            }
        }
    }

    /// The number of parameters, whose names follow in the prelude.
    pub fn argument_count(&self, heap: &Heap<'_>) -> Result<usize, Fault> {
        Ok(number(heap, self.scope, scope::POS)? + number(heap, self.scope, scope::KWONLY)?)
    }

    /// The name of the parameter `i`, by which arguments are passed. A
    /// position without one gets the null name.
    ///
    /// The parameters are the first names of their scope, in the order of
    /// their positions. The positions before the first of them are those of
    /// the free variables. A comprehension has no parameter of that
    /// kind, only the iterator, whose name is null.
    pub fn argument_name(&mut self, heap: &mut Heap<'_>, i: usize) -> Result<(), Stop> {
        let mut name = Value::NULL;
        if i >= number(heap, self.scope, scope::POS_ONLY)? {
            let (_, first) = scope::id_at(heap, self.scope, 0)?;
            if let Some(at) = i.checked_sub(first.local) {
                let (found, id) = scope::id_at(heap, self.scope, at)?;
                if id.flags & IS_PARAM != 0 && id.local == i {
                    name = found;
                }
            }
        }
        self.info_name(heap, name)
    }

    /// The cells among `len` names from `at` on, which end the prelude. The
    /// first piece, at 0, also ends the names and lines. Gives the next name.
    pub fn cells(&mut self, heap: &mut Heap<'_>, at: usize, len: usize) -> Result<usize, Stop> {
        if at == 0 {
            self.info = self.info_offset - self.info;
            self.cells = 0;
        }
        let end = scope::id_count(heap, self.scope)?.min(at + len);
        for at in at..end {
            let (_, id) = scope::id_at(heap, self.scope, at)?;
            if id.kind == IdKind::Cell {
                let local = u8::try_from(id.local).map_err(|_| CompileError::TooManyClosedOver)?;
                self.info_bytes(heap, &[local])?;
                self.cells += 1;
            }
        }
        Ok(end)
    }

    /// `mp_emit_bc_end_pass`, after [`Self::cells`]. `false` if the code has
    /// to be written again, since it came out shorter than the pass before said.
    pub fn end_pass(&mut self, heap: &mut Heap<'_>) -> Result<bool, Stop> {
        if self.pass == Pass::Scope {
            return Ok(true);
        }
        if self.stack != 0 {
            return Err(Fault::Corrupt.into());
        }
        match self.pass {
            Pass::CodeSize => {
                self.info_size = self.info_offset;
                self.bytecode_size = self.bytecode_offset;
                let len = self.info_size + self.bytecode_size;
                self.code = heap.alloc_bytes_uninit(Kind::Bytes, len)?;
                set(heap, self.scope, scope::CODE, self.code)?;
            }
            Pass::Emit => {
                if (self.info_offset, self.bytecode_offset) != (self.info_size, self.bytecode_size)
                {
                    self.info_size = self.info_offset;
                    self.bytecode_size = self.bytecode_offset;
                    return Ok(false);
                }
                if self.overflow {
                    return Err(CompileError::BytecodeOverflow.into());
                }
                heap.shrink_bytes(self.code, self.info_size + self.bytecode_size)?;
                set_number(heap, self.scope, scope::CHILD_COUNT, self.children)?;
            }
            Pass::Scope | Pass::StackSize => {}
        }
        Ok(true)
    }

    /// The instructions from here on are on `line`.
    pub fn set_source_line(&mut self, heap: &mut Heap<'_>, line: u32) -> Result<(), Fault> {
        if line <= self.line {
            return Ok(());
        }
        let mut bytes = self.bytecode_offset - self.line_offset;
        let mut lines = (line - self.line) as usize;
        while bytes > 0 || lines > 0 {
            let (b, l);
            if lines <= 6 || bytes > 0xf {
                b = bytes.min(0x1f);
                l = if b < bytes { 0 } else { lines.min(3) };
                self.info_bytes(heap, &[(b | l << 5) as u8])?;
            } else {
                b = bytes.min(0xf);
                l = lines.min(0x7ff);
                self.info_bytes(heap, &[(0x80 | b | (l >> 4 & 0x70)) as u8, l as u8])?;
            }
            bytes -= b;
            lines -= l;
        }
        self.line_offset = self.bytecode_offset;
        self.line = line;
        Ok(())
    }

    // Labels and jumps.

    pub fn label_assign(&mut self, heap: &mut Heap<'_>, label: usize) -> Result<(), Fault> {
        self.suppress = false;
        if self.pass == Pass::Scope {
            return Ok(());
        }
        let offset = self.bytecode_offset as u32;
        *heap
            .raw_mut(self.labels)?
            .get_mut(label)
            .ok_or(Fault::Corrupt)? = offset;
        Ok(())
    }

    /// An instruction with the offset to a label, one byte of it or two. The
    /// size is known only once the offsets are, and can only shrink.
    fn jump_op(
        &mut self,
        heap: &mut Heap<'_>,
        delta: i32,
        op: u8,
        label: usize,
    ) -> Result<(), Fault> {
        self.adjust(heap, delta)?;
        if self.suppress {
            return Ok(());
        }
        let signed = op <= opcode::POP_JUMP_IF_FALSE;
        let mut short = false;
        let mut offset: i64 = 0;
        if self.pass >= Pass::CodeSize {
            let target = heap.payload(self.labels)?.get(label);
            let target = *target.ok_or(Fault::Corrupt)?;
            offset = i64::from(target) - self.bytecode_offset as i64 - 2;
            short = if signed {
                (-64..=63).contains(&offset)
            } else {
                (0..=127).contains(&offset)
            };
            offset -= i64::from(!short);
        }
        if short {
            if signed {
                offset += 0x40;
            }
            self.code_bytes(heap, &[op, offset as u8])
        } else {
            if signed {
                offset += 0x4000;
            }
            if self.pass == Pass::Emit && !(0..=0x7fff).contains(&offset) {
                self.overflow = true;
            }
            self.code_bytes(
                heap,
                &[op, 0x80 | (offset & 0x7f) as u8, (offset >> 7) as u8],
            )
        }
    }

    pub fn jump(&mut self, heap: &mut Heap<'_>, label: usize) -> Result<(), Fault> {
        self.jump_op(heap, 0, opcode::JUMP, label)?;
        self.suppress = true;
        Ok(())
    }

    pub fn pop_jump_if(
        &mut self,
        heap: &mut Heap<'_>,
        cond: bool,
        label: usize,
    ) -> Result<(), Fault> {
        let op = if cond {
            opcode::POP_JUMP_IF_TRUE
        } else {
            opcode::POP_JUMP_IF_FALSE
        };
        self.jump_op(heap, -1, op, label)
    }

    pub fn jump_if_or_pop(
        &mut self,
        heap: &mut Heap<'_>,
        cond: bool,
        label: usize,
    ) -> Result<(), Fault> {
        let op = if cond {
            opcode::JUMP_IF_TRUE_OR_POP
        } else {
            opcode::JUMP_IF_FALSE_OR_POP
        };
        self.jump_op(heap, -1, op, label)
    }

    /// A jump that leaves `depth` handlers, of `break`, `continue` and
    /// `return`. `depth` may have [`BREAK_FROM_FOR`].
    pub fn unwind_jump(
        &mut self,
        heap: &mut Heap<'_>,
        label: usize,
        depth: u16,
    ) -> Result<(), Stop> {
        let from_for = depth & BREAK_FROM_FOR != 0;
        // The byte of the instruction has 7 bits for the depth.
        let depth = u8::try_from(depth & !BREAK_FROM_FOR)
            .ok()
            .filter(|&depth| depth < 0x80)
            .ok_or(CompileError::TooDeep)?;
        if depth == 0 {
            if from_for {
                for _ in 0..ITER_SLOTS {
                    self.code_bytes(heap, &[opcode::POP_TOP])?;
                }
            }
            self.jump_op(heap, 0, opcode::JUMP, label)?;
        } else {
            self.jump_op(heap, 0, opcode::UNWIND_JUMP, label)?;
            self.code_bytes(heap, &[u8::from(from_for) << 7 | depth])?;
        }
        self.suppress = true;
        Ok(())
    }

    pub fn setup_block(
        &mut self,
        heap: &mut Heap<'_>,
        kind: Setup,
        label: usize,
    ) -> Result<(), Fault> {
        let delta = if matches!(kind, Setup::With) { 2 } else { 0 };
        let op = match kind {
            Setup::With => opcode::SETUP_WITH,
            Setup::Except => opcode::SETUP_EXCEPT,
            Setup::Finally => opcode::SETUP_FINALLY,
        };
        self.jump_op(heap, delta, op, label)
    }

    pub fn with_cleanup(&mut self, heap: &mut Heap<'_>, label: usize) -> Result<(), Fault> {
        self.load_none(heap)?;
        self.label_assign(heap, label)?;
        self.op(heap, 2, opcode::WITH_CLEANUP)?;
        self.adjust(heap, -4)
    }

    pub fn end_finally(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -1, opcode::END_FINALLY)
    }

    pub fn get_iter(&mut self, heap: &mut Heap<'_>, use_stack: bool) -> Result<(), Fault> {
        if use_stack {
            self.op(heap, ITER_SLOTS - 1, opcode::GET_ITER_STACK)
        } else {
            self.op(heap, 0, opcode::GET_ITER)
        }
    }

    pub fn for_iter(&mut self, heap: &mut Heap<'_>, label: usize) -> Result<(), Fault> {
        self.jump_op(heap, 1, opcode::FOR_ITER, label)
    }

    pub fn for_iter_end(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.adjust(heap, -ITER_SLOTS)
    }

    pub fn pop_except_jump(&mut self, heap: &mut Heap<'_>, label: usize) -> Result<(), Fault> {
        self.jump_op(heap, 0, opcode::POP_EXCEPT_JUMP, label)?;
        self.suppress = true;
        Ok(())
    }

    pub fn start_except_handler(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.adjust(heap, 4)
    }

    pub fn end_except_handler(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.adjust(heap, -3)
    }

    // Constants.

    pub fn load_none(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 1, opcode::LOAD_CONST_NONE)
    }

    pub fn load_bool(&mut self, heap: &mut Heap<'_>, value: bool) -> Result<(), Fault> {
        let op = if value {
            opcode::LOAD_CONST_TRUE
        } else {
            opcode::LOAD_CONST_FALSE
        };
        self.op(heap, 1, op)
    }

    pub fn load_null(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 1, opcode::LOAD_NULL)
    }

    pub fn load_small_int(&mut self, heap: &mut Heap<'_>, value: i32) -> Result<(), Fault> {
        if (-16..48).contains(&value) {
            let op = i32::from(opcode::LOAD_CONST_SMALL_INT_MULTI) + 16 + value;
            return self.op(heap, 1, op as u8);
        }
        self.op(heap, 1, opcode::LOAD_CONST_SMALL_INT)?;
        // Groups of 7 bits, the highest first, whose top one carries the sign.
        let mut bytes = [0; 8];
        let mut at = bytes.len();
        let mut rest = value;
        loop {
            at -= 1;
            set_byte(&mut bytes, at, (rest & 0x7f) as u8)?;
            rest >>= 7;
            if rest == 0 || rest == -1 {
                break;
            }
        }
        let top = bytes.get(at).copied().ok_or(Fault::Corrupt)?;
        if rest == -1 && top & 0x40 == 0 {
            at -= 1;
            set_byte(&mut bytes, at, 0x7f)?;
        } else if rest == 0 && top & 0x40 != 0 {
            at -= 1;
            set_byte(&mut bytes, at, 0)?;
        }
        let last = bytes.len() - 1;
        for byte in bytes.get_mut(at..last).ok_or(Fault::Corrupt)? {
            *byte |= 0x80;
        }
        self.code_bytes(heap, bytes.get(at..).ok_or(Fault::Corrupt)?)
    }

    /// A short `str`, which is a name of the image.
    pub fn load_str(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, 1, opcode::LOAD_CONST_STRING, name)
    }

    /// A constant of the table of constants.
    pub fn load_object(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.adjust(heap, 1)?;
        let index = self.tables.constant(heap, value, &mut self.cost)?;
        self.code_bytes(heap, &[opcode::LOAD_CONST_OBJ])?;
        Ok(self.uint(heap, index)?)
    }

    pub fn load_build_class(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 1, opcode::LOAD_BUILD_CLASS)
    }

    // Names, attributes and subscripts.

    pub fn load_global(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, 1, opcode::LOAD_GLOBAL, name)
    }

    pub fn load_id(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.id(heap, name, Access::Load)
    }

    pub fn store_id(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.id(heap, name, Access::Store)
    }

    pub fn delete_id(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.id(heap, name, Access::Delete)
    }

    /// The load, store or delete of a name. The scope pass only records what
    /// the scope does with it; the later passes emit what it has become.
    fn id(&mut self, heap: &mut Heap<'_>, name: Value, access: Access) -> Result<(), Stop> {
        self.cost += scope::lookup_fuel(heap, name)?;
        if self.pass == Pass::Scope {
            let done = match access {
                Access::Load => {
                    scope::find_or_add(heap, self.scope, name, IdKind::GlobalImplicit)?.is_some()
                }
                Access::Store | Access::Delete => scope::modify(heap, self.scope, name)?,
            };
            return if done { Ok(()) } else { Err(Stop::Again) };
        }
        let id = scope::find(heap, self.scope, name)?.ok_or(Fault::Corrupt)?;
        let delta = access.delta();
        match id.kind {
            IdKind::GlobalImplicit | IdKind::GlobalImplicitAssigned => {
                self.op_name(heap, delta, access.of_name(), name)
            }
            IdKind::GlobalExplicit => self.op_name(heap, delta, access.of_global(), name),
            IdKind::Local => {
                match access {
                    Access::Load if id.local <= 15 => {
                        self.op(heap, 1, opcode::LOAD_FAST_MULTI + id.local as u8)?;
                    }
                    Access::Store if id.local <= 15 => {
                        self.op(heap, -1, opcode::STORE_FAST_MULTI + id.local as u8)?;
                    }
                    Access::Load => self.op_uint(heap, 1, opcode::LOAD_FAST_N, id.local)?,
                    Access::Store => self.op_uint(heap, -1, opcode::STORE_FAST_N, id.local)?,
                    Access::Delete => self.op_uint(heap, 0, opcode::DELETE_FAST, id.local)?,
                }
                Ok(())
            }
            IdKind::Cell | IdKind::Free => {
                let op = match access {
                    Access::Load => opcode::LOAD_DEREF,
                    Access::Store => opcode::STORE_DEREF,
                    Access::Delete => opcode::DELETE_DEREF,
                };
                Ok(self.op_uint(heap, delta, op, id.local)?)
            }
            IdKind::Undecided => Err(Fault::Corrupt.into()),
        }
    }

    /// The load of a local by its number, which makes closures.
    pub fn load_fast(&mut self, heap: &mut Heap<'_>, local: usize) -> Result<(), Fault> {
        if local <= 15 {
            self.op(heap, 1, opcode::LOAD_FAST_MULTI + local as u8)
        } else {
            self.op_uint(heap, 1, opcode::LOAD_FAST_N, local)
        }
    }

    pub fn load_method(
        &mut self,
        heap: &mut Heap<'_>,
        name: Value,
        is_super: bool,
    ) -> Result<(), Stop> {
        if is_super {
            self.op_name(heap, -1, opcode::LOAD_SUPER_METHOD, name)
        } else {
            self.op_name(heap, 1, opcode::LOAD_METHOD, name)
        }
    }

    pub fn load_attr(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, 0, opcode::LOAD_ATTR, name)
    }

    pub fn store_attr(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, -2, opcode::STORE_ATTR, name)
    }

    pub fn delete_attr(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.load_null(heap)?;
        self.rot_two(heap)?;
        self.store_attr(heap, name)
    }

    pub fn load_subscr(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -1, opcode::LOAD_SUBSCR)
    }

    pub fn store_subscr(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -3, opcode::STORE_SUBSCR)
    }

    pub fn delete_subscr(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.load_null(heap)?;
        self.rot_three(heap)?;
        self.store_subscr(heap)
    }

    // The stack.

    pub fn dup_top(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 1, opcode::DUP_TOP)
    }

    pub fn dup_top_two(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 2, opcode::DUP_TOP_TWO)
    }

    pub fn pop_top(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -1, opcode::POP_TOP)
    }

    pub fn rot_two(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 0, opcode::ROT_TWO)
    }

    pub fn rot_three(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, 0, opcode::ROT_THREE)
    }

    // Operators and containers.

    pub fn unary_op(&mut self, heap: &mut Heap<'_>, op: UnaryOp) -> Result<(), Fault> {
        self.op(heap, 0, opcode::UNARY_OP_MULTI + op as u8)
    }

    /// `invert` for `not in` and `is not`, which are `in` and `is` and a `not`.
    pub fn binary_op(
        &mut self,
        heap: &mut Heap<'_>,
        op: BinaryOp,
        invert: bool,
    ) -> Result<(), Fault> {
        self.op(heap, -1, opcode::BINARY_OP_MULTI + op as u8)?;
        if invert {
            self.unary_op(heap, UnaryOp::Not)?;
        }
        Ok(())
    }

    /// `op` is one of the `BUILD_*`, `n` the number of items, or for a map the
    /// size to start with.
    pub fn build(&mut self, heap: &mut Heap<'_>, op: u8, n: usize) -> Result<(), Fault> {
        let delta = if op == opcode::BUILD_MAP {
            1
        } else {
            1 - i32::try_from(n).map_err(|_| Fault::Corrupt)?
        };
        self.op_uint(heap, delta, op, n)
    }

    pub fn store_map(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -2, opcode::STORE_MAP)
    }

    /// Adds to the comprehension that is `index` slots below the value.
    pub fn store_comp(
        &mut self,
        heap: &mut Heap<'_>,
        kind: Comprehension,
        index: usize,
    ) -> Result<(), Fault> {
        let (kind, extra) = match kind {
            Comprehension::List => (0, 0),
            Comprehension::Dict => (1, 1),
            Comprehension::Set => (2, 0),
        };
        self.op_uint(
            heap,
            -1 - extra,
            opcode::STORE_COMP,
            (index + extra as usize) << 2 | kind,
        )
    }

    pub fn unpack_sequence(&mut self, heap: &mut Heap<'_>, n: usize) -> Result<(), Fault> {
        let delta = i32::try_from(n).map_err(|_| Fault::Corrupt)? - 1;
        self.op_uint(heap, delta, opcode::UNPACK_SEQUENCE, n)
    }

    pub fn unpack_ex(
        &mut self,
        heap: &mut Heap<'_>,
        left: usize,
        right: usize,
    ) -> Result<(), Stop> {
        // The argument has 8 bits for each side.
        if left > 0xff || right > 0xff {
            return Err(CompileError::TooManyTargets.into());
        }
        let delta = i32::try_from(left + right).map_err(|_| Fault::Corrupt)?;
        Ok(self.op_uint(heap, delta, opcode::UNPACK_EX, left | right << 8)?)
    }

    // Functions and calls.

    /// Makes the function of the scope with the index `child`, with its closed
    /// over variables and, `defaults`, the tuple and dictionary of defaults on
    /// the stack.
    pub fn make_function(
        &mut self,
        heap: &mut Heap<'_>,
        child: usize,
        closed_over: usize,
        defaults: bool,
    ) -> Result<(), Stop> {
        let count = u8::try_from(closed_over).map_err(|_| CompileError::TooManyClosedOver)?;
        let (mut delta, op) = match (closed_over, defaults) {
            (0, false) => (1, opcode::MAKE_FUNCTION),
            (0, true) => (-1, opcode::MAKE_FUNCTION_DEFARGS),
            (_, false) => (1, opcode::MAKE_CLOSURE),
            (_, true) => (-1, opcode::MAKE_CLOSURE_DEFARGS),
        };
        delta -= i32::from(count);
        let index = self.child(heap, child)?;
        self.op_uint(heap, delta, op, index)?;
        if closed_over > 0 {
            self.code_bytes(heap, &[count])?;
        }
        Ok(())
    }

    /// Enters a scope among the functions that this scope makes, in the order
    /// of the instructions, dead ones too.
    fn child(&mut self, heap: &mut Heap<'_>, child: usize) -> Result<usize, Fault> {
        let at = self.children;
        let mut array = get(heap, self.scope, scope::CHILDREN)?;
        if array.is_null() {
            array = heap.alloc(Kind::Values, 4)?;
            set(heap, self.scope, scope::CHILDREN, array)?;
        }
        let grown = block::grow(heap, &mut array, at, at + 1)?;
        if grown > 0 {
            set(heap, self.scope, scope::CHILDREN, array)?;
            self.cost += (grown / 16) as u32;
        }
        set_number(heap, array, at, child)?;
        self.children = at + 1;
        Ok(at)
    }

    /// A call of the function on the stack, or with `method` of what
    /// [`Emit::load_method`] left. `star` if a `*` or `**` argument is there.
    pub fn call(
        &mut self,
        heap: &mut Heap<'_>,
        method: bool,
        positional: usize,
        keyword: usize,
        star: bool,
    ) -> Result<(), Stop> {
        // The argument has 8 bits for each count.
        if positional > 0xff || keyword > 0xff {
            return Err(CompileError::TooManyArguments.into());
        }
        let taken = i32::try_from(positional + 2 * keyword + usize::from(star))
            .map_err(|_| Fault::Corrupt)?;
        let delta = -taken - i32::from(method);
        let base = if method {
            opcode::CALL_METHOD
        } else {
            opcode::CALL_FUNCTION
        };
        let n = keyword << 8 | positional;
        Ok(self.op_uint(heap, delta, base + u8::from(star), n)?)
    }

    pub fn return_value(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -1, opcode::RETURN_VALUE)?;
        self.suppress = true;
        Ok(())
    }

    /// `n` is the number of values: none to raise again, an exception, or an
    /// exception and its cause.
    pub fn raise(&mut self, heap: &mut Heap<'_>, n: u8) -> Result<(), Fault> {
        self.op(heap, -i32::from(n), opcode::RAISE_LAST + n)?;
        self.suppress = true;
        Ok(())
    }

    /// `yield`, or with `from` `yield from`. Either makes a generator.
    pub fn yield_value(&mut self, heap: &mut Heap<'_>, from: bool) -> Result<(), Fault> {
        let op = if from {
            opcode::YIELD_FROM
        } else {
            opcode::YIELD_VALUE
        };
        self.op(heap, -i32::from(from), op)?;
        let flags = number(heap, self.scope, scope::FLAGS)?;
        set_number(
            heap,
            self.scope,
            scope::FLAGS,
            flags | usize::from(crate::code::GENERATOR),
        )
    }

    pub fn import_name(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, -1, opcode::IMPORT_NAME, name)
    }

    pub fn import_from(&mut self, heap: &mut Heap<'_>, name: Value) -> Result<(), Stop> {
        self.op_name(heap, 1, opcode::IMPORT_FROM, name)
    }

    pub fn import_star(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.op(heap, -1, opcode::IMPORT_STAR)
    }
}

#[derive(Clone, Copy)]
enum Access {
    Load,
    Store,
    Delete,
}

impl Access {
    fn delta(self) -> i32 {
        match self {
            Self::Load => 1,
            Self::Store => -1,
            Self::Delete => 0,
        }
    }

    /// The instruction for a name of the module, or of a class.
    fn of_name(self) -> u8 {
        match self {
            Self::Load => opcode::LOAD_NAME,
            Self::Store => opcode::STORE_NAME,
            Self::Delete => opcode::DELETE_NAME,
        }
    }

    fn of_global(self) -> u8 {
        match self {
            Self::Load => opcode::LOAD_GLOBAL,
            Self::Store => opcode::STORE_GLOBAL,
            Self::Delete => opcode::DELETE_GLOBAL,
        }
    }
}

fn set_byte(bytes: &mut [u8], at: usize, byte: u8) -> Result<(), Fault> {
    *bytes.get_mut(at).ok_or(Fault::Corrupt)? = byte;
    Ok(())
}

/// `mp_encode_uint`: groups of 7 bits, the highest first, with the top bit on
/// all but the last. The bytes are those from the returned index on.
pub(super) fn encode_uint(value: usize) -> ([u8; 10], usize) {
    let mut bytes = [0; 10];
    let mut rest = value;
    let mut at = bytes.len();
    let mut more = 0;
    for (i, byte) in bytes.iter_mut().enumerate().rev() {
        *byte = (rest & 0x7f) as u8 | more;
        more = 0x80;
        rest >>= 7;
        at = i;
        if rest == 0 {
            break;
        }
    }
    (bytes, at)
}
