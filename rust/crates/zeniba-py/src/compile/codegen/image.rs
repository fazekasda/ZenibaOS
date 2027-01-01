//! The writer of the `.mpy` image (`py/persistentcode.c`), which grows as it is
//! written.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/persistentcode.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::block::{get, number, set};
use super::driver::Task;
use super::emit::encode_uint;
use super::error::{CompileError, Stop};
use super::scope;
use crate::float;
use crate::format::float_repr;
use crate::heap::{Heap, Kind};
use crate::int::{self, Begun, Budget, Style, TO_STR_SLOTS, ToStr};
use crate::loader::MAX_DEPTH;
use crate::names::MPY_NAME_MAX;
use crate::{Class, Fault, Value, dict, string};

/// The head: `M`, version 6, no native code, and the bits of a small integer.
const HEAD: [u8; 4] = [b'M', 6, 0, 31];
/// Bytes that one task copies, and the work on a large integer.
const PIECE: usize = 4096;
/// The bits of [`Task::WriteChildren`] for the depth, which is below them.
const CHILD_SHIFT: usize = 6;
const _: () = assert!(MAX_DEPTH < 1 << CHILD_SHIFT);

// Kinds of constants, `MP_PERSISTENT_OBJ_*`.
const OBJ_NONE: u8 = 1;
const OBJ_FALSE: u8 = 2;
const OBJ_TRUE: u8 = 3;
const OBJ_ELLIPSIS: u8 = 4;
const OBJ_STR: u8 = 5;
const OBJ_BYTES: u8 = 6;
const OBJ_INT: u8 = 7;
const OBJ_FLOAT: u8 = 8;
const OBJ_TUPLE: u8 = 10;

impl State {
    /// The block of the image with room for `more` bytes.
    fn room(&mut self, heap: &mut Heap<'_>, more: usize) -> Result<Value, Fault> {
        let mut bytes = get(heap, self.out, 0)?;
        let capacity = heap.bytes(bytes)?.len();
        let need = self.out_len + more;
        if need > capacity {
            let new = heap.alloc_bytes_uninit(Kind::Bytes, need.max(capacity * 2))?;
            heap.copy_bytes(bytes, 0, new, 0, self.out_len)?;
            heap.free(bytes)?;
            set(heap, self.out, 0, new)?;
            self.cost += (self.out_len / 32) as u32;
            bytes = new;
        }
        Ok(bytes)
    }

    pub(super) fn append(&mut self, heap: &mut Heap<'_>, data: &[u8]) -> Result<(), Stop> {
        let bytes = self.room(heap, data.len())?;
        heap.bytes_mut(bytes)?
            .get_mut(self.out_len..self.out_len + data.len())
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(data);
        self.out_len += data.len();
        Ok(())
    }

    pub(super) fn append_number(&mut self, heap: &mut Heap<'_>, n: usize) -> Result<(), Stop> {
        let (bytes, at) = encode_uint(n);
        self.append(heap, bytes.get(at..).ok_or(Fault::Corrupt)?)
    }

    pub(super) fn write_head(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        self.append(heap, &HEAD)?;
        let names = self.emit.tables.name_count(heap)?;
        self.append_number(heap, names)?;
        self.append_number(heap, self.emit.tables.const_count)?;
        self.push(heap, Task::WriteNames, Value::NULL, 0, 0)
    }

    /// One name: a static one by its number, any other by its text.
    pub(super) fn write_name(&mut self, heap: &mut Heap<'_>, at: usize) -> Result<(), Stop> {
        if at >= self.emit.tables.name_count(heap)? {
            return self.push(heap, Task::WriteConstants, Value::NULL, 0, 0);
        }
        let (name, _) = dict::entry_at(heap, self.emit.tables.names, at)?;
        match name.class() {
            // The null name is number 0.
            _ if name == Value::NONE => self.append_number(heap, 1)?,
            Class::Name(id) if id <= MPY_NAME_MAX => {
                self.append_number(heap, (id as usize) << 1 | 1)?;
            }
            _ => {
                let len = string::str_bytes(heap, name)?.len();
                self.append_number(heap, len << 1)?;
                self.push(heap, Task::WriteBytes, name, 0, 0)?;
                self.push(heap, Task::WriteByte, Value::NULL, 0, 0)?;
            }
        }
        self.push(heap, Task::WriteNames, Value::NULL, at + 1, 0)
    }

    pub(super) fn write_constants(&mut self, heap: &mut Heap<'_>, at: usize) -> Result<(), Stop> {
        if at >= self.emit.tables.const_count {
            return self.push(heap, Task::WriteFunction, Value::NULL, 0, 1);
        }
        let value = self.emit.tables.constant_at(heap, at)?;
        self.push(heap, Task::WriteConstant, value, 1, 0)?;
        self.push(heap, Task::WriteConstants, Value::NULL, at + 1, 0)
    }

    /// `save_obj`.
    pub(super) fn write_constant(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        depth: usize,
    ) -> Result<(), Stop> {
        let kind = match value.class() {
            Class::Ref(_) => Some(heap.kind(value)?),
            _ => None,
        };
        match (value.class(), kind) {
            _ if value == Value::NONE => self.append(heap, &[OBJ_NONE]),
            _ if value == Value::FALSE => self.append(heap, &[OBJ_FALSE]),
            _ if value == Value::TRUE => self.append(heap, &[OBJ_TRUE]),
            _ if value == Value::ELLIPSIS => self.append(heap, &[OBJ_ELLIPSIS]),
            _ if value == Value::EMPTY_TUPLE => self.append(heap, &[OBJ_TUPLE, 0]),
            (Class::Name(_), _) | (_, Some(Kind::Str)) => self.write_text(heap, OBJ_STR, value),
            (_, Some(Kind::Bytes)) => self.write_text(heap, OBJ_BYTES, value),
            (Class::Int(n), _) => {
                // Small integers are in tuples only.
                let mut digits = [0; 11];
                let at = decimal(&mut digits, n);
                let text = digits.get(at..).ok_or(Fault::Corrupt)?;
                self.append(heap, &[OBJ_INT, text.len() as u8])?;
                self.append(heap, text)
            }
            (_, Some(Kind::Float)) => {
                let text = float_repr(float::get(heap, value)?);
                self.append(heap, &[OBJ_FLOAT, text.as_bytes().len() as u8])?;
                self.append(heap, text.as_bytes())
            }
            (_, Some(Kind::BigInt)) => {
                self.append(heap, &[OBJ_INT])?;
                match int::to_str(heap, value, Style::DECIMAL)? {
                    Begun::Done(text) => self.write_digits(heap, text),
                    Begun::Job(job) => {
                        self.integer = job.save()?;
                        self.push(heap, Task::WriteInteger, Value::NULL, 0, 0)
                    }
                }
            }
            (_, Some(Kind::Tuple)) => {
                if depth >= MAX_DEPTH {
                    return Err(CompileError::TooDeep.into());
                }
                let len = heap.values(value)?.len();
                self.append(heap, &[OBJ_TUPLE])?;
                self.append_number(heap, len)?;
                self.push(heap, Task::WriteItems, value, 0, depth)
            }
            _ => Err(Fault::Corrupt.into()),
        }
    }

    pub(super) fn write_items(
        &mut self,
        heap: &mut Heap<'_>,
        tuple: Value,
        at: usize,
        depth: usize,
    ) -> Result<(), Stop> {
        if at < heap.values(tuple)?.len() {
            let item = get(heap, tuple, at)?;
            self.push(heap, Task::WriteConstant, item, depth + 1, 0)?;
            self.push(heap, Task::WriteItems, tuple, at + 1, depth)?;
        }
        Ok(())
    }

    /// A `str` or `bytes`: its length, its bytes and a 0.
    fn write_text(&mut self, heap: &mut Heap<'_>, kind: u8, value: Value) -> Result<(), Stop> {
        let len = bytes_of(heap, value)?.len();
        self.append(heap, &[kind])?;
        self.append_number(heap, len)?;
        self.push(heap, Task::WriteBytes, value, 0, 0)?;
        self.push(heap, Task::WriteByte, Value::NULL, 0, 0)
    }

    /// The bytes of a block, or of a static name, from `from` on.
    pub(super) fn write_bytes(
        &mut self,
        heap: &mut Heap<'_>,
        source: Value,
        from: usize,
    ) -> Result<(), Stop> {
        let left = bytes_of(heap, source)?.len().saturating_sub(from);
        let count = left.min(PIECE);
        if matches!(source.class(), Class::Ref(_)) {
            let out = self.room(heap, count)?;
            heap.copy_bytes(source, from, out, self.out_len, count)?;
            self.out_len += count;
        } else {
            // A static name, which is short.
            let mut text = [0; 64];
            let found = bytes_of(heap, source)?;
            let copy = text.get_mut(..found.len()).ok_or(Fault::Corrupt)?;
            copy.copy_from_slice(found);
            let part = copy.get(from..from + count).ok_or(Fault::Corrupt)?;
            self.append(heap, part)?;
        }
        // Read and written: a word of fuel for 32 bytes.
        self.cost += (count / 32) as u32;
        if count < left {
            self.push(heap, Task::WriteBytes, source, from + count, 0)?;
        }
        Ok(())
    }

    /// The text of an integer: its length and its bytes.
    fn write_digits(&mut self, heap: &mut Heap<'_>, text: Value) -> Result<(), Stop> {
        let len = bytes_of(heap, text)?.len();
        self.append_number(heap, len)?;
        self.push(heap, Task::WriteBytes, text, 0, 0)
    }

    /// One piece of the digits of a large integer. The job changes its blocks
    /// in place, so nothing that can fail comes after a step of it: the next
    /// task is there before, and the state keeps the `str` for it.
    pub(super) fn write_integer(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        if !self.result.is_null() {
            self.write_digits(heap, self.result)?;
            self.result = Value::NULL;
            return Ok(());
        }
        self.push(heap, Task::WriteInteger, Value::NULL, 0, 0)?;
        let mut job = ToStr::load(&self.integer)?;
        let mut budget = Budget::new(PIECE);
        let done = job.step(heap, &mut budget)?;
        self.integer = job.save()?;
        self.cost += (budget.used() / 16) as u32;
        if let Some(text) = done {
            self.integer = [Value::NULL; TO_STR_SLOTS];
            self.result = text;
        }
        Ok(())
    }

    /// `save_raw_code`: the functions of the tree, outer ones first.
    pub(super) fn write_function(
        &mut self,
        heap: &mut Heap<'_>,
        index: usize,
        depth: usize,
    ) -> Result<(), Stop> {
        if depth > MAX_DEPTH {
            return Err(CompileError::TooDeep.into());
        }
        let block = self.scope(heap, index)?;
        let code = get(heap, block, scope::CODE)?;
        let children = number(heap, block, scope::CHILD_COUNT)?;
        let len = heap.bytes(code)?.len();
        self.append_number(heap, len << 3 | usize::from(children > 0) << 2)?;
        self.push(heap, Task::WriteBytes, code, 0, 0)?;
        if children > 0 {
            self.push(heap, Task::WriteNumber, Value::NULL, children, 0)?;
            self.push(heap, Task::WriteChildren, Value::NULL, index, depth)?;
        }
        if depth == 1 {
            self.push(heap, Task::Finish, Value::NULL, 0, 0)?;
        }
        Ok(())
    }

    pub(super) fn write_children(
        &mut self,
        heap: &mut Heap<'_>,
        index: usize,
        c: usize,
    ) -> Result<(), Stop> {
        let (at, depth) = (c >> CHILD_SHIFT, c & ((1 << CHILD_SHIFT) - 1));
        let block = self.scope(heap, index)?;
        if at < number(heap, block, scope::CHILD_COUNT)? {
            let child = number(heap, get(heap, block, scope::CHILDREN)?, at)?;
            self.push(heap, Task::WriteFunction, Value::NULL, child, depth + 1)?;
            self.push(
                heap,
                Task::WriteChildren,
                Value::NULL,
                index,
                c + (1 << CHILD_SHIFT),
            )?;
        }
        Ok(())
    }

    pub(super) fn finish(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let bytes = get(heap, self.out, 0)?;
        heap.shrink_bytes(bytes, self.out_len)?;
        self.result = bytes;
        self.status = super::Status::Done;
        Ok(())
    }
}

/// The bytes of a `str` or `bytes` block or of a static name.
fn bytes_of<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    match string::text(heap, value)? {
        Some(string::Text::Str(bytes) | string::Text::Bytes(bytes)) => Ok(bytes),
        None => Err(Fault::Corrupt),
    }
}

/// The decimal text of `n` at the end of `text`, and where it starts.
fn decimal(text: &mut [u8; 11], n: i32) -> usize {
    let mut rest = n.unsigned_abs();
    let mut at = text.len();
    loop {
        at -= 1;
        if let Some(place) = text.get_mut(at) {
            *place = b'0' + (rest % 10) as u8;
        }
        rest /= 10;
        if rest == 0 {
            break;
        }
    }
    if n < 0 {
        at -= 1;
        if let Some(place) = text.get_mut(at) {
            *place = b'-';
        }
    }
    at
}
