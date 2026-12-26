//! The frame of a function of a module that waits: the first part has started
//! an operation of the host, and the second part makes the value when the
//! result has been delivered.
//!
//! The frame keeps the function in its first slot and then the values that the
//! first part keeps, so a collection frees none of them. `Vm::deliver` puts the
//! outcome behind them. An exception from outside drops the frame, and the
//! host, which asks `Vm::waits_for`, cancels the operation.

use super::Vm;
use super::call::{After, Site};
use super::native::{Native, Step};
use super::step::Flow;
use crate::bind::{Function, MAX_KEPT};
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

fn finish(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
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
    Ok(Step::Done(function.finish(&mut cx, args)?))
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
        let Some(Object::Stepped(operation)) = static_object(object::WAIT_JOB) else {
            return Err(Fault::Corrupt);
        };
        // The host starts the operation, so the frame has to fit before.
        let base = self.frame()?.end();
        if self.depth >= self.frames.len() || base + usize::from(operation.slots) > self.stack.len()
        {
            return Err(self.context().raise(Error::Recursion));
        }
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
        let started = function.start(&mut context, positional, keywords)?;
        self.clear(args)?;
        let mut slots = [Value::NULL; SLOTS - 1];
        let (first, kept) = slots.split_first_mut().ok_or(Fault::Corrupt)?;
        *first = called;
        kept.copy_from_slice(&started.kept);
        let used = slots.get(..1 + started.count).ok_or(Fault::Corrupt)?;
        let flow = self.push_operation(object::WAIT_JOB, used, site.operands(), after)?;
        let frame = self.frame_mut()?;
        frame.waiting = true;
        frame.wait = started.operation;
        Ok(flow)
    }
}
