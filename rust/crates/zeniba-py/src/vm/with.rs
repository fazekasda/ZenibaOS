//! `with`, which calls Python twice (`py/vm.c`, MIT, gives the behaviour).
//!
//! Each of the two instructions runs several times. `Frame::phase` says how
//! far it is, and a call from them puts its value on the operand stack and
//! leaves the instruction offset where it is.

// The operand layouts and the cases of the two instructions follow `vm.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/vm.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use super::Vm;
use super::call::{After, Site};
use super::step::Flow;
use crate::{Fault, Value, exception, names, ops};

// The phases of `WITH_CLEANUP`, by what was on top of `__exit__` and `self`.
const NORMAL: u8 = 1;
const PENDING: u8 = 2;
const RAISED: u8 = 3;
/// Added to them when `__exit__` has returned.
const RETURNED: u8 = 3;

impl Vm<'_> {
    /// `SETUP_WITH`: the context manager becomes `__exit__` and `self`, then
    /// `__enter__` is called and its value pushed behind a new handler.
    pub(super) fn setup_with(&mut self, n_exc_stack: u16, target: u32) -> Result<Flow, Fault> {
        match self.frame()?.phase {
            0 => {
                let manager = self.operand(0)?;
                let cx = &mut self.context();
                let (exit, exit_self) = ops::attribute(cx, manager, names::__EXIT__)?;
                let (enter, enter_self) = ops::attribute(cx, manager, names::__ENTER__)?;
                self.check_room(3)?;
                self.set_operand(0, exit)?;
                self.push(exit_self)?;
                self.push(enter)?;
                self.push(enter_self)?;
                self.frame_mut()?.phase = 1;
                Ok(Flow::Stay)
            }
            1 => self.call_from(Site::method(0), After::Resume(2)),
            2 => {
                let depth = usize::from(self.frame()?.sp)
                    .checked_sub(1)
                    .ok_or(Fault::Corrupt)?;
                self.push_handler(n_exc_stack, target, depth, true)?;
                Ok(Flow::Next)
            }
            _ => Err(Fault::Corrupt),
        }
    }

    /// `WITH_CLEANUP`: calls `__exit__` and leaves what `END_FINALLY` needs.
    pub(super) fn with_cleanup(&mut self) -> Result<Flow, Fault> {
        match self.frame()?.phase {
            0 => self.lay_out_exit(),
            phase @ (NORMAL | PENDING | RAISED) => {
                self.call_from(Site::method(3), After::Resume(phase + RETURNED))
            }
            phase => self.after_exit(phase.checked_sub(RETURNED).ok_or(Fault::Corrupt)?),
        }
    }

    /// Lays out `__exit__(self, type, value, None)`.
    fn lay_out_exit(&mut self) -> Result<Flow, Fault> {
        let top = self.peek(0)?;
        let (phase, class, value, below) = if top == Value::NONE {
            (NORMAL, Value::NONE, Value::NONE, 1)
        } else if top == Value::MARKER {
            if self.peek(1)? != Value::MARKER {
                return Err(Fault::Corrupt);
            }
            (PENDING, Value::NONE, Value::NONE, 2)
        } else if exception::is_instance(&self.heap, top)? {
            // The handler keeps it: the call consumes its arguments.
            let at = self.running_finally()?;
            self.set_handler_data(at, top)?;
            (RAISED, exception::class_of(&self.heap, top)?, top, 1)
        } else {
            return Err(Fault::Corrupt);
        };
        self.check_room(3 - below)?;
        self.drop_operands(below)?;
        for argument in [class, value, Value::NONE] {
            self.push(argument)?;
        }
        self.frame_mut()?.phase = phase;
        Ok(Flow::Stay)
    }

    fn after_exit(&mut self, phase: u8) -> Result<Flow, Fault> {
        let result = self.operand(0)?;
        match phase {
            NORMAL => self.set_operand(0, Value::NONE)?,
            PENDING => {
                self.check_room(1)?;
                self.set_operand(0, Value::MARKER)?;
                self.push(Value::MARKER)?;
            }
            RAISED => {
                let silence = ops::truth(&mut self.context(), result)?;
                let at = self.running_finally()?;
                let exception = self.handler_data(at)?;
                if !exception::is_instance(&self.heap, exception)? {
                    return Err(Fault::Corrupt);
                }
                self.set_handler_data(at, Value::NULL)?;
                self.set_operand(0, if silence { Value::NONE } else { exception })?;
            }
            _ => return Err(Fault::Corrupt),
        }
        Ok(Flow::Next)
    }
}
