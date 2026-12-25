//! The record of one call, and the operand stack of the top one.
//!
//! The region of a Python frame on the value stack is MicroPython's: `n_state`
//! slots, where local 0 is the last one and operands grow from the first, then
//! five slots for each exception handler.

use core::ops::Range;

use super::Vm;
use crate::{Fault, Value};

/// Slots of one exception handler.
pub(crate) const HANDLER_SLOTS: usize = 5;

/// One active call. A frame without code is native: its function is the object
/// of a stepped operation, and its `phase` the number of the step. The caller
/// of [`Vm::new`] owns the table of them.
#[derive(Clone, Copy, Debug)]
pub struct Frame {
    /// The code block.
    pub(super) code: Value,
    /// The function that was called, `NULL` for a module.
    pub(super) function: Value,
    /// Where names are stored: `NULL` for the globals.
    pub(super) locals: Value,
    /// The generator whose frame this is, else `NULL`.
    pub(super) generator: Value,
    /// The first slot of the region.
    pub(super) base: u32,
    /// The size of the region.
    pub(super) size: u32,
    /// The offset of the current instruction in the bytecode.
    pub(super) ip: u32,
    pub(super) n_state: u16,
    /// Operands on the stack.
    pub(super) sp: u16,
    /// Active handlers.
    pub(super) handlers: u16,
    /// How far an instruction that calls with resume has got. 0 at every new
    /// instruction.
    pub(super) phase: u8,
    /// What the caller's offset moves on when this frame returns. 0 for an
    /// instruction that runs again.
    pub(super) advance: u8,
    /// Of a native frame: what it got last ended an iterator.
    pub(super) exhausted: bool,
    /// Of a native frame: it waits for the result of the operation `wait`.
    pub(super) waiting: bool,
    pub(super) wait: u32,
    /// Of a native frame: the items that it has asked for, which may wrap.
    pub(super) asked: u32,
}

impl Default for Frame {
    fn default() -> Self {
        Self::EMPTY
    }
}

impl Frame {
    pub const EMPTY: Self = Self {
        code: Value::NULL,
        function: Value::NULL,
        locals: Value::NULL,
        generator: Value::NULL,
        base: 0,
        size: 0,
        ip: 0,
        n_state: 0,
        sp: 0,
        handlers: 0,
        phase: 0,
        advance: 0,
        exhausted: false,
        waiting: false,
        wait: 0,
        asked: 0,
    };

    pub(super) fn end(&self) -> usize {
        self.base as usize + self.size as usize
    }
}

impl Vm<'_> {
    pub(super) fn frame(&self) -> Result<Frame, Fault> {
        let top = self.depth.checked_sub(1).ok_or(Fault::Corrupt)?;
        self.frames.get(top).copied().ok_or(Fault::Corrupt)
    }

    pub(super) fn frame_mut(&mut self) -> Result<&mut Frame, Fault> {
        let top = self.depth.checked_sub(1).ok_or(Fault::Corrupt)?;
        self.frames.get_mut(top).ok_or(Fault::Corrupt)
    }

    /// The slot of the operand `n` below the top one.
    fn operand_slot(&self, n: usize) -> Result<usize, Fault> {
        let frame = self.frame()?;
        let below = usize::from(frame.sp)
            .checked_sub(n)
            .and_then(|sp| sp.checked_sub(1))
            .ok_or(Fault::Corrupt)?;
        Ok(frame.base as usize + below)
    }

    fn slot(&self, at: usize) -> Result<Value, Fault> {
        self.stack.get(at).copied().ok_or(Fault::Corrupt)
    }

    fn set_slot(&mut self, at: usize, value: Value) -> Result<(), Fault> {
        *self.stack.get_mut(at).ok_or(Fault::Corrupt)? = value;
        Ok(())
    }

    /// The operand `n` below the top one, which may be `NULL`.
    pub(super) fn peek(&self, n: usize) -> Result<Value, Fault> {
        self.slot(self.operand_slot(n)?)
    }

    /// The operand `n` below the top one, which may be `NULL` but no marker.
    pub(super) fn peek_value(&self, n: usize) -> Result<Value, Fault> {
        match self.peek(n)? {
            Value::MARKER => Err(Fault::Corrupt),
            value => Ok(value),
        }
    }

    /// The operand `n` below the top one, where only a Python value will do.
    pub(super) fn operand(&self, n: usize) -> Result<Value, Fault> {
        let value = self.peek_value(n)?;
        if value.is_null() {
            Err(Fault::Corrupt)
        } else {
            Ok(value)
        }
    }

    pub(super) fn set_operand(&mut self, n: usize, value: Value) -> Result<(), Fault> {
        let at = self.operand_slot(n)?;
        self.set_slot(at, value)
    }

    pub(super) fn push(&mut self, value: Value) -> Result<(), Fault> {
        let frame = self.frame()?;
        if frame.sp >= frame.n_state {
            return Err(Fault::Corrupt);
        }
        self.set_slot(frame.base as usize + usize::from(frame.sp), value)?;
        self.frame_mut()?.sp = frame.sp + 1;
        Ok(())
    }

    /// Drops the top `n` operands.
    pub(super) fn drop_operands(&mut self, n: usize) -> Result<(), Fault> {
        for _ in 0..n {
            self.set_operand(0, Value::NULL)?;
            let frame = self.frame_mut()?;
            frame.sp = frame.sp.checked_sub(1).ok_or(Fault::Corrupt)?;
        }
        Ok(())
    }

    fn local_slot(&self, n: u32) -> Result<usize, Fault> {
        let frame = self.frame()?;
        let back = u32::from(frame.n_state)
            .checked_sub(n)
            .and_then(|back| back.checked_sub(1))
            .ok_or(Fault::Corrupt)?;
        Ok(frame.base as usize + back as usize)
    }

    pub(super) fn local(&self, n: u32) -> Result<Value, Fault> {
        self.slot(self.local_slot(n)?)
    }

    pub(super) fn set_local(&mut self, n: u32, value: Value) -> Result<(), Fault> {
        let at = self.local_slot(n)?;
        self.set_slot(at, value)
    }

    /// Where the top `n` operands lie, all of which must be Python values.
    pub(super) fn operands(&self, n: usize) -> Result<Range<usize>, Fault> {
        let frame = self.frame()?;
        let end = frame.base as usize + usize::from(frame.sp);
        let start = usize::from(frame.sp).checked_sub(n).ok_or(Fault::Corrupt)?;
        let range = frame.base as usize + start..end;
        let values = self.stack.get(range.clone()).ok_or(Fault::Corrupt)?;
        let refused = |value: &Value| value.is_null() || *value == Value::MARKER;
        if values.iter().any(refused) {
            return Err(Fault::Corrupt);
        }
        Ok(range)
    }

    /// Puts a frame with a cleared region on top.
    pub(super) fn push_frame(&mut self, frame: Frame) -> Result<(), Fault> {
        *self.frames.get_mut(self.depth).ok_or(Fault::Corrupt)? = frame;
        self.depth += 1;
        Ok(())
    }

    /// Removes the top frame and clears its region.
    pub(super) fn pop_frame(&mut self) -> Result<(), Fault> {
        let frame = self.frame()?;
        self.stack
            .get_mut(frame.base as usize..frame.end())
            .ok_or(Fault::Corrupt)?
            .fill(Value::NULL);
        self.depth -= 1;
        *self.frames.get_mut(self.depth).ok_or(Fault::Corrupt)? = Frame::EMPTY;
        Ok(())
    }
}
