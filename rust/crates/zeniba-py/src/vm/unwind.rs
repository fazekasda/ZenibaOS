//! Handlers, unwinding and the jumps and returns that wait for a `finally`
//! (`py/vm.c`, MIT, gives the behaviour).
//!
//! Each handler has five slots behind the `n_state` slots of its frame: the
//! target, the operand depth with the kind, the exception that entered it and
//! the pending jump or return. No instruction reaches them, so what they hold
//! can be trusted, unlike the operands.

// The handlers, the pending jumps and returns and `END_FINALLY` follow
// `vm.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/vm.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use super::Vm;
use super::frame::HANDLER_SLOTS;
use super::step::Flow;
use crate::{Fault, Value, exception};

// The slots of a handler.
const TARGET: usize = 0;
/// The depth, shifted left by one, and whether it is a `finally`.
const SHAPE: usize = 1;
const SAVED: usize = 2;
/// The value of a pending return, the target of a pending jump, or the
/// exception that `__exit__` is being called for.
const DATA: usize = 3;
/// -1 for a pending return, the count byte of a pending jump, else `NULL`.
const COUNT: usize = 4;

/// The count of a pending return.
const RETURN: i32 = -1;
/// The bit of the count that drops the iterator of a `for` loop too.
const DROP_ITERATOR: u32 = 0x80;
const ITERATOR_SLOTS: usize = 4;

/// What a handler is.
#[derive(Clone, Copy)]
pub(super) struct Handler {
    pub(super) target: u32,
    /// Operands on the stack when it was set up.
    depth: usize,
    /// A `finally` or a `with`, not an `except`.
    finally: bool,
}

/// What goes on after the `finally` handlers on the way have run.
#[derive(Clone, Copy)]
enum Pending {
    Return(Value),
    /// The destination, and the byte with the handlers still to leave.
    Jump {
        target: u32,
        count: u32,
    },
}

fn int(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn number(value: Value) -> Result<i32, Fault> {
    value.as_int().ok_or(Fault::Corrupt)
}

impl Vm<'_> {
    /// The first slot of handler `n` of the top frame, which must be active.
    fn handler_base(&self, n: usize) -> Result<usize, Fault> {
        let frame = self.frame()?;
        if n >= usize::from(frame.handlers) {
            return Err(Fault::Corrupt);
        }
        Ok(frame.base as usize + usize::from(frame.n_state) + n * HANDLER_SLOTS)
    }

    fn field(&self, handler: usize, field: usize) -> Result<Value, Fault> {
        let at = self.handler_base(handler)? + field;
        self.stack.get(at).copied().ok_or(Fault::Corrupt)
    }

    fn set_field(&mut self, handler: usize, field: usize, value: Value) -> Result<(), Fault> {
        let at = self.handler_base(handler)? + field;
        *self.stack.get_mut(at).ok_or(Fault::Corrupt)? = value;
        Ok(())
    }

    fn handler(&self, n: usize) -> Result<Handler, Fault> {
        let shape = number(self.field(n, SHAPE)?)?;
        let target = number(self.field(n, TARGET)?)?;
        Ok(Handler {
            target: u32::try_from(target).map_err(|_| Fault::Corrupt)?,
            depth: usize::try_from(shape >> 1).map_err(|_| Fault::Corrupt)?,
            finally: shape & 1 != 0,
        })
    }

    /// The innermost handler with its number, `Corrupt` without one.
    fn innermost(&self) -> Result<(usize, Handler), Fault> {
        let top = usize::from(self.frame()?.handlers)
            .checked_sub(1)
            .ok_or(Fault::Corrupt)?;
        Ok((top, self.handler(top)?))
    }

    /// The innermost handler if it is a `finally` that is running, which is
    /// what a marker and `WITH_CLEANUP` need.
    pub(super) fn running_finally(&self) -> Result<usize, Fault> {
        let (at, handler) = self.innermost()?;
        if !handler.finally || self.frame()?.ip < handler.target {
            return Err(Fault::Corrupt);
        }
        Ok(at)
    }

    /// `SETUP_EXCEPT`, `SETUP_FINALLY` and the end of `SETUP_WITH`.
    pub(super) fn push_handler(
        &mut self,
        n_exc_stack: u16,
        target: u32,
        depth: usize,
        finally: bool,
    ) -> Result<(), Fault> {
        let frame = self.frame()?;
        if frame.handlers >= n_exc_stack {
            return Err(Fault::Corrupt);
        }
        let at = usize::from(frame.handlers);
        let region = usize::from(frame.n_state) + (at + 1) * HANDLER_SLOTS;
        if region > frame.size as usize {
            return Err(Fault::Corrupt);
        }
        self.frame_mut()?.handlers += 1;
        self.set_field(at, TARGET, int(target as usize)?)?;
        self.set_field(at, SHAPE, int(depth << 1 | usize::from(finally))?)?;
        for field in [SAVED, DATA, COUNT] {
            self.set_field(at, field, Value::NULL)?;
        }
        Ok(())
    }

    fn pop_handler(&mut self) -> Result<(), Fault> {
        let (at, _) = self.innermost()?;
        for field in [TARGET, SHAPE, SAVED, DATA, COUNT] {
            self.set_field(at, field, Value::NULL)?;
        }
        self.frame_mut()?.handlers -= 1;
        Ok(())
    }

    /// Cuts the operand stack back to a handler's depth.
    fn cut(&mut self, depth: usize) -> Result<(), Fault> {
        let above = usize::from(self.frame()?.sp)
            .checked_sub(depth)
            .ok_or(Fault::Corrupt)?;
        self.context().charge(above);
        self.drop_operands(above)
    }

    /// `POP_EXCEPT_JUMP`.
    pub(super) fn pop_except_jump(&mut self, target: u32) -> Result<Flow, Fault> {
        self.pop_handler()?;
        Ok(Flow::Jump(target))
    }

    /// `RETURN_VALUE`: through the `finally` handlers, then out of the frame.
    pub(super) fn return_value(&mut self) -> Result<Flow, Fault> {
        let value = self.operand(0)?;
        self.resume_pending(Pending::Return(value))
    }

    /// `UNWIND_JUMP`.
    pub(super) fn unwind_jump(&mut self, target: u32, count: u8) -> Result<Flow, Fault> {
        self.resume_pending(Pending::Jump {
            target,
            count: u32::from(count),
        })
    }

    /// Leaves handlers from the innermost one, until a `finally` that has not
    /// run takes over or the jump or return can be done.
    fn resume_pending(&mut self, mut pending: Pending) -> Result<Flow, Fault> {
        let ip = self.frame()?.ip;
        loop {
            let left = match pending {
                Pending::Return(_) => u32::from(self.frame()?.handlers),
                Pending::Jump { count, .. } => count & !DROP_ITERATOR,
            };
            if left == 0 {
                break;
            }
            let (at, handler) = self.innermost()?;
            self.context().charge(HANDLER_SLOTS);
            if let Pending::Jump { count, .. } = &mut pending {
                *count -= 1;
            }
            if handler.finally {
                if ip < handler.target {
                    return self.run_finally(at, handler, pending);
                }
                // A running `finally` is given up with what it held.
                self.cut(handler.depth)?;
            }
            self.pop_handler()?;
        }
        match pending {
            Pending::Return(value) => self.leave_frame(value),
            Pending::Jump { target, count } => {
                if count & DROP_ITERATOR != 0 {
                    self.drop_operands(ITERATOR_SLOTS)?;
                }
                Ok(Flow::Jump(target))
            }
        }
    }

    /// Runs a `finally` handler on behalf of a jump or return: its data waits
    /// in the handler, and two markers stand on the operand stack.
    fn run_finally(
        &mut self,
        at: usize,
        handler: Handler,
        pending: Pending,
    ) -> Result<Flow, Fault> {
        let (data, count) = match pending {
            Pending::Return(value) => (value, Value::int(RETURN).ok_or(Fault::Corrupt)?),
            Pending::Jump { target, count } => (int(target as usize)?, int(count as usize)?),
        };
        self.cut(handler.depth)?;
        self.set_field(at, DATA, data)?;
        self.set_field(at, COUNT, count)?;
        self.push(Value::MARKER)?;
        self.push(Value::MARKER)?;
        Ok(Flow::Jump(handler.target))
    }

    /// Takes the finished frame off and gives its value to the caller.
    pub(super) fn leave_frame(&mut self, value: Value) -> Result<Flow, Fault> {
        if !self.frame()?.generator.is_null() {
            return self.generator_returned(value);
        }
        let advance = self.frame()?.advance;
        self.pop_frame()?;
        if self.depth == 0 {
            self.drop_call();
            // What left an interrupting call and was never taken ends the
            // program. A class that `raise` asked for is dropped, so it does
            // not stop the next one.
            if exception::is_instance(&self.heap, self.interrupted)? {
                self.raised = core::mem::replace(&mut self.interrupted, Value::NULL);
                self.state = super::State::Failed;
            } else {
                self.interrupted = Value::NULL;
                self.state = super::State::Finished;
            }
            return Ok(Flow::Switched);
        }
        self.push(value)?;
        self.frame_mut()?.exhausted = false;
        // An instruction that calls with resume stays where it is.
        if advance != 0 {
            let frame = self.frame_mut()?;
            frame.ip += u32::from(advance);
            frame.phase = 0;
        }
        Ok(Flow::Switched)
    }

    /// `END_FINALLY`: go on, go on with what was pending, or raise again.
    pub(super) fn end_finally(&mut self) -> Result<Flow, Fault> {
        let top = self.peek(0)?;
        if top == Value::MARKER {
            if self.peek(1)? != Value::MARKER {
                return Err(Fault::Corrupt);
            }
            let at = self.running_finally()?;
            let (data, count) = (self.field(at, DATA)?, self.field(at, COUNT)?);
            if data.is_null() || count.is_null() {
                return Err(Fault::Corrupt);
            }
            let count = number(count)?;
            let pending = if count == RETURN {
                Pending::Return(data)
            } else {
                Pending::Jump {
                    target: u32::try_from(number(data)?).map_err(|_| Fault::Corrupt)?,
                    count: u32::try_from(count).map_err(|_| Fault::Corrupt)?,
                }
            };
            self.pop_handler()?;
            self.drop_operands(2)?;
            return self.resume_pending(pending);
        }
        if top == Value::NONE {
            self.pop_handler()?;
            self.drop_operands(1)?;
            return Ok(Flow::Next);
        }
        if !exception::is_instance(&self.heap, top)? {
            return Err(Fault::Corrupt);
        }
        self.pop_handler()?;
        Err(self.throw(top))
    }

    /// The innermost exception that a handler of this frame was entered with.
    pub(super) fn active_exception(&mut self) -> Result<Option<Value>, Fault> {
        for n in (0..usize::from(self.frame()?.handlers)).rev() {
            self.context().charge(HANDLER_SLOTS);
            let saved = self.field(n, SAVED)?;
            if !saved.is_null() {
                return Ok(Some(saved));
            }
        }
        Ok(None)
    }

    /// The data of handler `at`, which `WITH_CLEANUP` keeps the exception in.
    pub(super) fn handler_data(&self, at: usize) -> Result<Value, Fault> {
        self.field(at, DATA)
    }

    pub(super) fn set_handler_data(&mut self, at: usize, value: Value) -> Result<(), Fault> {
        self.set_field(at, DATA, value)
    }

    /// Passes the raised exception on from the top frame: into a handler of
    /// the frame, or out of it. One frame for each step.
    pub(super) fn unwind(&mut self) -> Result<(), Fault> {
        if self.depth == 0 {
            // A build or a load that failed is let go: the next source needs
            // the room.
            self.loader = Value::NULL;
            self.module = Value::NULL;
            // The program ends with its own exception. A pending one is
            // dropped, so it does not stop the next program.
            self.drop_call();
            self.interrupted = Value::NULL;
            self.state = super::State::Failed;
            return Ok(());
        }
        if self.frame()?.code.is_null() {
            return self.unwind_native();
        }
        // The only allocation of the step comes before anything changes.
        self.add_traceback()?;
        let ip = self.frame()?.ip;
        // Handlers that run cannot catch what happens in their own body.
        while self.frame()?.handlers != 0 {
            let (_, handler) = self.innermost()?;
            if ip < handler.target {
                break;
            }
            self.context().charge(HANDLER_SLOTS);
            self.pop_handler()?;
        }
        if self.frame()?.handlers == 0 {
            return self.drop_frame();
        }
        let (at, handler) = self.innermost()?;
        self.cut(handler.depth)?;
        self.set_field(at, SAVED, self.raised)?;
        // A handler that is entered again has nothing pending from before.
        self.set_field(at, DATA, Value::NULL)?;
        self.set_field(at, COUNT, Value::NULL)?;
        self.push(self.raised)?;
        let frame = self.frame_mut()?;
        frame.ip = handler.target;
        frame.phase = 0;
        self.raised = Value::NULL;
        Ok(())
    }
}
