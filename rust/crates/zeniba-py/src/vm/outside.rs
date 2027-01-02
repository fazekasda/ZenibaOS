//! What the owner of a VM does to a paused process: the result of a wait and a
//! call that interrupts what runs (`DESIGN.md`).

use super::{Collection, Frame, State, Vm};
use crate::handle;
use crate::object::{self, Object, static_object};
use crate::text::{self, SLOTS};
use crate::vm::stepped::{INTERRUPT, LAST_CALL};
use crate::{Fault, Value};

/// Arguments that [`Vm::interrupt`] takes at most.
pub(super) const CALL_ARGUMENTS: usize = 4;
/// The function and its arguments.
pub(super) const CALL_VALUES: usize = CALL_ARGUMENTS + 1;

/// Whether a call may start before what `frame` does next. Python code takes
/// it between any two instructions.
fn takes_call(frame: &Frame) -> bool {
    !frame.code.is_null()
        || frame.waiting
        || match static_object(frame.function) {
            Some(Object::Stepped(operation)) => operation.calls.lets_in(frame.phase),
            _ => false,
        }
}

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
    ///
    /// A number is free again only after its result has been given to
    /// `deliver`, or after the operation has been cancelled and no result of it
    /// can come any more.
    pub fn deliver(&mut self, operation: u32, value: Value) -> bool {
        if !is_immediate(value) {
            return false;
        }
        let Some(n) = self.waiting_frame(operation) else {
            return false;
        };
        let Some(frame) = self.frames.get_mut(n) else {
            return false;
        };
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

    /// Whether the program still waits for `operation`. When it does not and
    /// the host has delivered no result, an exception has ended the wait, and
    /// the host cancels the operation.
    pub fn waits_for(&self, operation: u32) -> bool {
        self.waiting_frame(operation).is_some()
    }

    /// Whether a frame may still ask for what `operation` was for: it waits
    /// for it, or has its result and has not run yet. `true` may also be said
    /// of a frame that has fetched it and not gone on.
    pub fn expects(&self, operation: u32) -> bool {
        let frames = self.frames.get(..self.depth).unwrap_or_default();
        frames.iter().any(|frame| frame.wait == operation)
    }

    /// Whether a result for `operation` goes to the frame on top, which takes
    /// it before a call of [`Vm::interrupt`] starts. A wait below a call gets
    /// its result only when that call has returned. A frame that has its
    /// result lets no call in until its second part has run.
    pub fn waits_on_top(&self, operation: u32) -> bool {
        self.waiting_frame(operation)
            .is_some_and(|n| n + 1 == self.depth)
    }

    /// The number of the handle that the frame waiting for `operation` keeps
    /// first: that of the object of a `__next__`, as it is now, and 0 once it
    /// has been closed. `None` when nothing waits for the operation or the
    /// frame keeps no handle first. A handle that a frame keeps is not
    /// collected.
    pub fn waiting_handle(&self, operation: u32) -> Option<u64> {
        let frame = self.frames.get(self.waiting_frame(operation)?)?;
        // The function, then what it keeps.
        let value = self
            .stack
            .get(..frame.base as usize + usize::from(frame.sp))?;
        let value = value.get(frame.base as usize + 1)?;
        handle::number(&self.heap, *value).ok().flatten()
    }

    /// The frame that a result for `operation` goes to.
    fn waiting_frame(&self, operation: u32) -> Option<usize> {
        let frames = self.frames.get(..self.depth)?;
        // The last call is about to drop them all.
        if self.last && self.call_pending() {
            return None;
        }
        // The newest first, so an interrupting call comes before what it
        // interrupted.
        let n = frames
            .iter()
            .rposition(|frame| frame.waiting && frame.wait == operation)?;
        // A raise has ended the wait of the frame on top already.
        let ended = n + 1 == frames.len() && !self.interrupted.is_null();
        (!ended).then_some(n)
    }

    /// Calls `function` on top of what the process does, before its next step
    /// or while it waits. What runs below goes on as before and does not see
    /// the value of the call; an exception that leaves the call is raised
    /// there, as one from [`Vm::raise`]. While such an exception waits, and
    /// while another such call runs, the call stays pending. The program must
    /// still hold `function`, and the arguments are small integers, `None` or `bool`s.
    ///
    /// `false` without a running program, while a call is pending, and for
    /// arguments that do not fit these rules.
    pub fn interrupt(&mut self, function: Value, arguments: &[Value]) -> bool {
        let pending = self.call_pending();
        let [first, rest @ ..] = &mut self.call;
        if self.state != State::Running
            || pending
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
        self.call_number = None;
        true
    }

    /// As [`Vm::interrupt`], with the kept function of this number. It does
    /// not start once the number has been released. `false` also for a number
    /// that names nothing.
    pub fn interrupt_kept(&mut self, number: u32, arguments: &[Value]) -> bool {
        let Some(function) = self.callbacks.get(number) else {
            return false;
        };
        let taken = self.interrupt(function, arguments);
        if taken {
            self.call_number = Some(number);
        }
        taken
    }

    /// Ends the program with a call of `function`, which the program must
    /// still hold, without arguments. It is for a function that runs when a
    /// process ends. It starts as soon as what runs lets a call in, also while
    /// another such call runs, and also after the program has ended. Then
    /// every frame goes, so it has the whole stack and the frame table, and
    /// nothing goes on: when it returns, [`Vm::run`] says `Finished`, and an
    /// exception that leaves it is the program's end. It takes the place of a
    /// pending call, of an exception from outside and of one that the program
    /// has not handled yet. From here on [`Vm::deliver`] says `false` until
    /// the call has started. `false` while the program loads, and after it
    /// could not.
    pub fn end_with(&mut self, function: Value) -> bool {
        if function.is_null() {
            return false;
        }
        match self.state {
            State::Running => {}
            // Nothing has a frame any more.
            State::Finished | State::Failed if self.depth == 0 => {}
            _ => return false,
        }
        // Without a frame the last end is over, with all it said.
        if self.depth == 0 {
            self.raised = Value::NULL;
            self.error = None;
            self.report = None;
            self.calling = false;
        }
        self.state = State::Running;
        self.drop_call();
        self.interrupted = Value::NULL;
        self.call[0] = function;
        self.last = true;
        true
    }

    /// Whether a call of [`Vm::interrupt`] has no frame yet. That is normal
    /// while an earlier call still runs or waits: this one starts after it.
    /// It also stays so while there is no room for a frame, also when the
    /// program waits: the owner then ends the wait, or raises with
    /// [`Vm::raise`].
    pub fn call_pending(&self) -> bool {
        let released = self
            .call_number
            .is_some_and(|number| self.callbacks.get(number).is_none());
        !self.call[0].is_null() && !released
    }

    /// Whether a call of [`Vm::interrupt`] has a frame and has not returned.
    pub fn in_call(&self) -> bool {
        self.calling
    }

    /// Removes all frames, which ends what they did.
    pub(super) fn drop_frames(&mut self) -> Result<(), Fault> {
        while self.depth > 0 {
            self.pop_frame()?;
        }
        self.calling = false;
        Ok(())
    }

    /// Whether the frame on top is that of [`Vm::end_with`].
    pub(super) fn in_last_call(&self) -> Result<bool, Fault> {
        Ok(core::ptr::eq(self.operation()?, &LAST_CALL))
    }

    /// Whether a pending call can never start: the program waits, no other call
    /// runs that it would come after, and there is no room for it. The owner
    /// then ends the wait, or raises with [`Vm::raise`].
    pub fn call_stuck(&self) -> bool {
        let top = self.depth.checked_sub(1).and_then(|n| self.frames.get(n));
        self.call_pending()
            && !self.calling
            && top.is_some_and(|frame| frame.waiting)
            && !self.call_can_start()
            && self.interrupted.is_null()
    }

    /// Forgets a pending call when its program ends, so that it does not run
    /// in the next one.
    pub(super) fn drop_call(&mut self) {
        self.call = [Value::NULL; CALL_VALUES];
        self.call_arguments = 0;
        self.call_number = None;
        self.last = false;
    }

    /// The function that the host keeps under this number, for
    /// [`Vm::interrupt`]. `None` when it has been released.
    pub fn callback(&self, number: u32) -> Option<Value> {
        self.callbacks.get(number)
    }

    /// Forgets a kept function. `false` when the number is of none.
    pub fn release_callback(&mut self, number: u32) -> bool {
        self.callbacks.release(number)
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
        (frame.waiting && !self.call_can_start()).then_some(frame.wait)
    }

    /// Whether a pending call gets its frame now. None starts while an
    /// exception waits, so that it meets the code that was interrupted and no
    /// later call. None starts inside another, as MicroPython locks its
    /// scheduler. A native frame says before which of its steps one may start
    /// ([`Calls`](crate::object::Calls)). The frame table has to hold the
    /// frame of the call as well.
    pub(super) fn call_can_start(&self) -> bool {
        let Some(top) = self.depth.checked_sub(1).and_then(|n| self.frames.get(n)) else {
            // The last call of a program that has ended.
            return self.last && self.call_pending();
        };
        // A job over texts says by its operands whether one may start, and the
        // frame that asked for it has to let one in as well.
        let between = match top.function == object::TEXT_JOB {
            true => {
                let below = self.depth.checked_sub(2).and_then(|n| self.frames.get(n));
                below.is_some_and(takes_call) && self.job_is_fixed(top)
            }
            false => takes_call(top),
        };
        // The last call drops what runs, so it needs no room above it.
        between
            && self.call_pending()
            && (self.last
                || self.interrupted.is_null()
                    && !self.calling
                    && self.depth + 1 < self.frames.len()
                    && top.end() + usize::from(INTERRUPT.slots) <= self.stack.len())
    }

    /// Whether the `TEXT_JOB` of `frame` reads nothing that a call could
    /// change.
    fn job_is_fixed(&self, frame: &Frame) -> bool {
        let base = frame.base as usize;
        let slots = self.stack.get(base..base + SLOTS);
        let slots = slots.and_then(|slots| <&[Value; SLOTS]>::try_from(slots).ok());
        slots.is_some_and(|slots| text::operands_are_fixed(&self.heap, slots).unwrap_or(false))
    }

    /// Puts the frame of the pending call on top.
    pub(super) fn push_call(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        if self.last {
            self.drop_frames()?;
            self.collected = false;
        }
        let base = match self.depth {
            0 => 0,
            _ => self.frame()?.end(),
        };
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
            function: match self.last {
                true => object::LAST_CALL,
                false => object::INTERRUPT,
            },
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::from(INTERRUPT.slots),
            n_state: INTERRUPT.slots,
            sp: u16::try_from(used).map_err(|_| Fault::Corrupt)?,
            ..Frame::EMPTY
        })?;
        self.drop_call();
        self.calling = true;
        Ok(())
    }
}
