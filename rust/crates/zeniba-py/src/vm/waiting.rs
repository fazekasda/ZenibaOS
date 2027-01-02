//! The frame of a function of a module that waits: the first part has started
//! an operation of the host, and the second part makes the value when the
//! result has been delivered.
//!
//! The frame keeps the function in its first slot and then the values that the
//! first part keeps, so a collection frees none of them. `Vm::deliver` puts the
//! outcome behind them. An exception from outside drops the frame, and the
//! host, which asks `Vm::waits_for`, cancels the operation.
//!
//! The next item of a handle is such a frame too, on top of the loop or the
//! `next` that asked for it. Its `None` says that there is no item left.

use super::Vm;
use super::call::{After, Site};
use super::native::{Native, Step};
use super::step::Flow;
use crate::bind::{Function, MAX_KEPT, Started};
use crate::handle;
use crate::object::{self, Calls, Object, Stepped, static_object};
use crate::ops::{self, Callee, Target};
use crate::{Context, Error, Fault, Value, names};

/// The function, the kept values and the outcome.
const SLOTS: usize = 1 + MAX_KEPT + 1;

pub(crate) static FINISH: Stepped = Stepped {
    name: names::FUNCTION,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16,
    step: finish,
    catch: None,
    calls: Calls::NEVER,
};

/// As [`FINISH`], of the `__next__` of a handle.
pub(crate) static NEXT: Stepped = Stepped {
    name: names::FUNCTION,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16,
    step: next,
    catch: None,
    calls: Calls::NEVER,
};

/// As [`FINISH`], of the `__next__` of a handle that the program calls: its
/// end is a `StopIteration`.
pub(crate) static CALLED_NEXT: Stepped = Stepped {
    name: names::FUNCTION,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: SLOTS as u16,
    step: called_next,
    catch: None,
    calls: Calls::NEVER,
};

fn called_next(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match outcome(frame)? {
        Value::NONE => Step::Exhausted(Value::NONE),
        item => Step::Done(item),
    })
}

fn finish(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(Step::Done(outcome(frame)?))
}

fn next(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(Step::Yield(outcome(frame)?))
}

/// What the second part of the function makes of the result.
fn outcome(frame: &mut Native<'_, '_>) -> Result<Value, Fault> {
    let len = frame.len()?;
    let outcome = len.checked_sub(1).ok_or(Fault::Corrupt)?;
    let mut args = [Value::NULL; SLOTS - 1];
    let (first, kept) = args.split_first_mut().ok_or(Fault::Corrupt)?;
    *first = frame.slot(outcome)?;
    for (at, target) in kept.iter_mut().enumerate().take(outcome.saturating_sub(1)) {
        *target = frame.slot(at + 1)?;
    }
    let called = frame.slot(0)?;
    let mut cx = frame.context();
    let Target::Module(function) = ops::callee(&mut cx, called)?.target else {
        return Err(Fault::Corrupt);
    };
    let args = args.get(..outcome).ok_or(Fault::Corrupt)?;
    function.finish(&mut cx, args)
}

impl Vm<'_> {
    /// Calls a function that waits.
    pub(super) fn call_waiting(
        &mut self,
        function: &'static Function,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        // The host starts the operation, so the frame has to fit before.
        let base = self.room_to_wait(object::WAIT_JOB)?;
        let called = self.operand(site.operands() - 1)?;
        let args = self.gather(callee, site, base)?;
        let given = self.stack.get(base..args.end()).ok_or(Fault::Corrupt)?;
        let (positional, keywords) = given
            .split_at_checked(args.positional())
            .ok_or(Fault::Corrupt)?;
        let mut context = Context {
            heap: &mut self.heap,
            names: &mut self.names,
            host: &mut *self.host,
            fuel: &mut self.fuel,
            modules: self.modules,
            callbacks: &mut self.callbacks,
            error: &mut self.error,
        };
        let first = positional.first().copied();
        let started = function.start(&mut context, positional, keywords)?;
        let next = match first {
            Some(first) => handle::is_next(&self.context(), first, function)?,
            None => false,
        };
        let job = match next {
            true => object::CALLED_NEXT_JOB,
            false => object::WAIT_JOB,
        };
        if next {
            keeps_receiver(&started, first)?;
        }
        self.clear(args)?;
        self.wait_for(job, called, started, site.operands(), after)
    }

    /// Asks a handle for its next item.
    pub(super) fn next_of_handle(&mut self, handle: Value) -> Result<(), Fault> {
        self.room_to_wait(object::NEXT_WAIT_JOB)?;
        let (called, function) = handle::next_of(&self.context(), handle)?;
        let started = function.start(&mut self.context(), &[handle], &[])?;
        keeps_receiver(&started, Some(handle))?;
        self.wait_for(object::NEXT_WAIT_JOB, called, started, 0, After::Next(0))?;
        Ok(())
    }

    /// The base of the frame of `job`, `RuntimeError` if it does not fit.
    fn room_to_wait(&mut self, job: Value) -> Result<usize, Fault> {
        let Some(Object::Stepped(operation)) = static_object(job) else {
            return Err(Fault::Corrupt);
        };
        let base = self.frame()?.end();
        if self.depth >= self.frames.len() || base + usize::from(operation.slots) > self.stack.len()
        {
            return Err(self.context().raise(Error::Recursion));
        }
        Ok(base)
    }

    /// Puts the frame on top that waits for the operation of `started`.
    fn wait_for(
        &mut self,
        job: Value,
        called: Value,
        started: Started,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let mut slots = [Value::NULL; SLOTS - 1];
        let (first, kept) = slots.split_first_mut().ok_or(Fault::Corrupt)?;
        *first = called;
        kept.copy_from_slice(&started.kept);
        let used = slots.get(..1 + started.count).ok_or(Fault::Corrupt)?;
        let flow = self.push_operation(job, used, operands, after)?;
        let frame = self.frame_mut()?;
        frame.waiting = true;
        frame.wait = started.operation;
        Ok(flow)
    }
}

/// The second part of `__next__` takes the first kept value, and so raises for
/// a closed iterator only if that is the handle of the call. The types of the
/// module say that it is a handle of this type, not which one.
fn keeps_receiver(started: &Started, handle: Option<Value>) -> Result<(), Fault> {
    match started.kept.first().copied() == handle {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}
