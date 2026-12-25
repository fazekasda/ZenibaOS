//! What the owner of a VM does to a paused process: the result of a wait and a
//! call that interrupts what runs (`DESIGN.md`).

use super::{Collection, Frame, State, Vm};
use crate::object;
use crate::vm::stepped::INTERRUPT;
use crate::{Fault, Value};

/// Arguments that [`Vm::interrupt`] takes at most.
pub(super) const CALL_ARGUMENTS: usize = 4;
/// The function and its arguments.
pub(super) const CALL_VALUES: usize = CALL_ARGUMENTS + 1;

/// Whether a value from outside needs nothing that a collection could free.
fn is_immediate(value: Value) -> bool {
    !value.is_reference() && !value.is_null() && value != Value::MARKER
}

impl Vm<'_> {
    /// Gives the result of `operation` to what waits for it, which goes on at
    /// its next step. The value is a small integer, `None` or a `bool`; an
    /// operation reads anything larger from the host itself. `false` when
    /// nothing waits for the operation, or when [`Vm::raise`] has ended the
    /// wait.
    pub fn deliver(&mut self, operation: u32, value: Value) -> bool {
        if !is_immediate(value) {
            return false;
        }
        let Some(frames) = self.frames.get_mut(..self.depth) else {
            return false;
        };
        let top = frames.len().wrapping_sub(1);
        // The newest first, so an interrupting call comes before what it
        // interrupted.
        let Some((n, frame)) = frames
            .iter_mut()
            .enumerate()
            .rev()
            .find(|(_, frame)| frame.waiting && frame.wait == operation)
        else {
            return false;
        };
        if n == top && !self.interrupted.is_null() {
            return false;
        }
        let at = frame.base as usize + usize::from(frame.sp);
        let Some(slot) = self.stack.get_mut(at) else {
            return false;
        };
        *slot = value;
        frame.sp += 1;
        frame.waiting = false;
        frame.exhausted = false;
        true
    }

    /// Calls `function` on top of what the process does, before its next step
    /// or while it waits. What runs below goes on as before and does not see
    /// the value of the call; an exception that leaves the call is raised
    /// there, as one from [`Vm::raise`]. The program must still hold
    /// `function`, and the arguments are small integers, `None` or `bool`s.
    ///
    /// `false` without a running program, while a call is pending, and for
    /// arguments that do not fit these rules.
    pub fn interrupt(&mut self, function: Value, arguments: &[Value]) -> bool {
        let [first, rest @ ..] = &mut self.call;
        if self.state != State::Running
            || !first.is_null()
            || function.is_null()
            || !arguments.iter().all(|&value| is_immediate(value))
        {
            return false;
        }
        let Some(rest) = rest.get_mut(..arguments.len()) else {
            return false;
        };
        rest.copy_from_slice(arguments);
        *first = function;
        self.call_arguments = arguments.len();
        true
    }

    /// The operation that the process waits for, if nothing else can happen
    /// before it gets the result.
    pub(super) fn blocked(&self) -> Option<u32> {
        let nothing_raised = self.error.is_none() && self.raised.is_null();
        if self.state != State::Running
            || self.collection != Collection::Off
            || !nothing_raised
            || !self.interrupted.is_null()
        {
            return None;
        }
        let frame = self.frames.get(self.depth.checked_sub(1)?)?;
        let call_next = !self.call[0].is_null() && self.room_for_call();
        (frame.waiting && !call_next).then_some(frame.wait)
    }

    /// Whether the frame of a pending call fits on top.
    pub(super) fn room_for_call(&self) -> bool {
        let Some(top) = self.depth.checked_sub(1).and_then(|n| self.frames.get(n)) else {
            return false;
        };
        self.depth < self.frames.len()
            && top.end() + usize::from(INTERRUPT.slots) <= self.stack.len()
    }

    /// Puts the frame of the pending call on top.
    pub(super) fn push_call(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        let base = self.frame()?.end();
        let size = usize::from(INTERRUPT.slots);
        let used = self.call_arguments + 1;
        let region = self
            .stack
            .get_mut(base..base + size)
            .ok_or(Fault::Corrupt)?;
        region.fill(Value::NULL);
        region
            .get_mut(..used)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(self.call.get(..used).ok_or(Fault::Corrupt)?);
        self.push_frame(Frame {
            function: object::INTERRUPT,
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::from(INTERRUPT.slots),
            n_state: INTERRUPT.slots,
            sp: u16::try_from(used).map_err(|_| Fault::Corrupt)?,
            ..Frame::EMPTY
        })?;
        self.call = [Value::NULL; CALL_VALUES];
        self.call_arguments = 0;
        Ok(())
    }
}
