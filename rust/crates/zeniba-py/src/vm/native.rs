//! Native frames: built-in operations that take steps, because they run a
//! generator or because their work has no bound.
//!
//! An operation is a static [`Stepped`]. Its frame has a region of the slots
//! that it asks for, the arguments first, and a step counter. All its state is
//! there. A step says what the VM does next. The counter of the next step is
//! set only when that has been done, so a step that ends in
//! [`Fault::NoSpace`], or whose request does, runs again as it was.

use super::call::{After, Site};
use super::fill::Fill;
use super::step::Flow;
use super::{Frame, Vm};
use crate::class;
use crate::int::Job;
use crate::object::{self, Object, Stepped, static_object};
use crate::ops::{self, Callee, Keyed, Operation, Outcome};
use crate::seq;
use crate::seq_builtins::adapter as adapters;
use crate::vm::stepped::{CONSTRUCT_RAISED, INTERRUPT, THROW};
use crate::{Context, Error, Fault, Value, exception, text};

/// What is sent to a generator.
#[derive(Clone, Copy)]
pub(crate) enum Sent {
    /// The value of the `yield` that it stopped at.
    Value(Value),
    /// An exception that is raised there.
    Throw(Value),
}

/// A native frame takes an outside exception at every item of this number.
/// MicroPython's built-ins take none. So a short one behaves as there, and one
/// over a long iterator can still be stopped. It divides `2^32`, so a count
/// that wraps keeps the distance.
const ITEMS_PER_LOOK: u32 = 1024;
/// The nested values that a report of an exception writes before a stop can
/// end it. A few lists can hold one another so that the text has no end.
const REPORT_WHOLE: u32 = 32 * ITEMS_PER_LOOK;

/// How a step of an operation ends.
#[derive(Clone, Copy)]
pub(crate) enum Step {
    /// The operation is over and this is its value.
    Done(Value),
    /// An iterator has ended, which a Python caller gets as
    /// `StopIteration(value)`.
    Exhausted(Value),
    /// Go on with this step.
    More(u8),
    /// The next item of the iterable in slot 0, at the position in slot 1. It
    /// is pushed, and [`Native::exhausted`] says if there was none.
    Item { then: u8 },
    /// Resume the generator in slot 0. What it yields or returns is pushed,
    /// and [`Native::exhausted`] says which.
    Resume { sent: Sent, then: u8 },
    /// Call what is in slot 0 with the `arguments` behind it. What it gives is
    /// pushed.
    Call { arguments: usize, then: u8 },
    /// Drop the frame and give the frame below, which asked for the next item
    /// of an iterator, this one, or the end for `None`.
    Yield(Value),
    /// Wait for the result of an operation, which is pushed.
    Wait { operation: u32, then: u8 },
    /// An operator, or one of the other [`Operation`]s, on values that the
    /// slots of this frame keep. The result is pushed. The third operand is
    /// the modulus of `pow` and `NULL` for every other operation.
    Operator {
        operation: Operation,
        operands: [Value; 3],
        then: u8,
    },
    /// Call what is in slot 0 with `first`, unless it is `NULL`, then the
    /// items of the tuple in slot 1 and the keywords of the dictionary in
    /// slot 2, which is `NULL` without any.
    CallPacked { first: Value, then: u8 },
    /// Call the body of a class, the function in slot 0, without arguments.
    /// Its names are stored in the dictionary in slot 3.
    Body { then: u8 },
    /// As [`Self::Call`] of the function in slot 0, with the items of the
    /// tuple in slot 1 as its arguments.
    CallStar { then: u8 },
    /// As [`Self::Call`] without arguments, of a function that is the code of
    /// a module, whose names are stored in `locals`.
    Execute { locals: Value, then: u8 },
    /// Put a value into a slot of the value stack that belongs to a frame
    /// below, and drop this frame.
    Store { at: usize, value: Value },
    /// Drop the frame and give the frame below nothing.
    Leave,
    /// The frame has done the work of an instruction that gives no value: drop
    /// it and go past the instruction.
    Pass,
}

/// What a step of an operation reaches: the slots of its frame and what the
/// built-in functions reach.
pub(crate) struct Native<'v, 'm> {
    vm: &'v mut Vm<'m>,
}

impl<'m> Native<'_, 'm> {
    /// Whether a generator has run to its end.
    pub(super) fn ended(&mut self, generator: Value) -> Result<bool, Fault> {
        self.vm.is_ended(generator)
    }

    /// The number of the step.
    pub(crate) fn step(&self) -> Result<u8, Fault> {
        Ok(self.vm.frame()?.phase)
    }

    /// Takes an exception that was raised from outside. For a step of a loop
    /// that can go on a long time and makes no jump.
    pub(crate) fn interruptible(&mut self) -> Result<(), Fault> {
        if self.vm.interrupted.is_null() {
            return Ok(());
        }
        self.vm.take_interrupt()?;
        Err(Fault::Raise)
    }

    /// The operation of the last wait of this frame.
    pub(crate) fn waited(&self) -> Result<u32, Fault> {
        Ok(self.vm.frame()?.wait)
    }

    /// The slots in use, which is the number of arguments in the first step.
    pub(crate) fn len(&self) -> Result<usize, Fault> {
        Ok(usize::from(self.vm.frame()?.sp))
    }

    /// Slot `n`, which is in use. It may be `NULL`.
    pub(crate) fn slot(&self, n: usize) -> Result<Value, Fault> {
        let below_top = self.len()?.checked_sub(n + 1).ok_or(Fault::Corrupt)?;
        self.vm.peek(below_top)
    }

    pub(crate) fn set_slot(&mut self, n: usize, value: Value) -> Result<(), Fault> {
        let below_top = self.len()?.checked_sub(n + 1).ok_or(Fault::Corrupt)?;
        self.vm.set_operand(below_top, value)
    }

    /// The slot that was taken last.
    pub(crate) fn top(&self) -> Result<Value, Fault> {
        self.vm.peek(0)
    }

    pub(crate) fn push(&mut self, value: Value) -> Result<(), Fault> {
        self.vm.push(value)
    }

    pub(crate) fn pop(&mut self) -> Result<(), Fault> {
        self.vm.drop_operands(1)
    }

    /// Whether what was pushed last ended the iterator, and is its return
    /// value and no item.
    pub(crate) fn exhausted(&self) -> Result<bool, Fault> {
        Ok(self.vm.frame()?.exhausted)
    }

    pub(crate) fn is_iterator(&self, value: Value) -> Result<bool, Fault> {
        self.vm.is_iterator(value)
    }

    pub(crate) fn context(&mut self) -> Context<'_, 'm> {
        self.vm.context()
    }

    /// The module of `__main__`.
    pub(super) fn main_module(&mut self) -> Result<Value, Fault> {
        self.vm.main_module()
    }

    /// The value that `_` stands for from now on, see [`Vm::underscore`].
    pub(super) fn keep_underscore(&mut self, value: Value) {
        self.vm.underscore = value;
    }

    /// The globals and locals of the code below this frame.
    pub(super) fn namespaces(&mut self) -> Result<(Value, Value), Fault> {
        self.vm.namespaces()
    }

    /// Starts a collection, which the loop of the VM does before the next step
    /// of this frame.
    pub(super) fn collect(&mut self) -> Result<(), Fault> {
        self.vm.start_collection()
    }

    /// Code is about to run. If this frame is the program's own, which reads a
    /// file, the program is loaded with this.
    pub(super) fn note_code_of_program(&mut self) {
        if self.vm.depth == 1 {
            self.vm.reading = false;
        }
    }

    /// Raises this exception, in place of the value of the operation.
    pub(super) fn throw(&mut self, exception: Value) -> Fault {
        self.vm.raised = exception;
        Fault::Raise
    }
}

impl<'m> Vm<'m> {
    /// Gives a call of a stepped operation its frame, with the arguments in
    /// its first slots.
    pub(super) fn call_stepped(
        &mut self,
        object: Value,
        operation: &'static Stepped,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let size = usize::from(operation.slots);
        let base = self.frame()?.end();
        if self.depth >= self.frames.len() || base + size > self.stack.len() {
            return Err(self.context().raise(Error::Recursion));
        }
        self.context().charge(size.saturating_mul(2));
        self.stack
            .get_mut(base..base + size)
            .ok_or(Fault::Corrupt)?
            .fill(Value::NULL);
        let args = self.gather(callee, site, base + size)?;
        let range = (operation.owner, operation.min, operation.max);
        self.check_builtin_args(args, range)?;
        let (from, given) = (args.start(), args.positional());
        if given > size {
            return Err(Fault::Corrupt);
        }
        // The arguments lie above the region, so the two do not overlap.
        self.stack.copy_within(from..from + given, base);
        self.clear(args)?;
        self.drop_operands(site.operands())?;
        let advance = match after {
            After::Next(length) => length,
            After::Resume(phase) => {
                self.frame_mut()?.phase = phase;
                0
            }
        };
        self.push_frame(Frame {
            function: object,
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::from(operation.slots),
            n_state: operation.slots,
            sp: u16::try_from(given).map_err(|_| Fault::Corrupt)?,
            advance,
            ..Frame::EMPTY
        })?;
        Ok(Flow::Switched)
    }

    /// Gives a job that is under way its frame, in place of the `operands` on
    /// top. Its result goes where `after` says.
    pub(super) fn start_long(
        &mut self,
        job: &Job,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = job.save()?;
        self.push_operation(object::LONG_JOB, &slots, operands, after)
    }

    /// As [`Self::start_long`], for a job on a text.
    pub(super) fn start_text(
        &mut self,
        job: &text::Job,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = job.save()?;
        self.push_operation(object::TEXT_JOB, &slots, operands, after)
    }

    /// As [`Self::start_long`], for items that move.
    pub(super) fn start_seq(
        &mut self,
        job: &seq::Job,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = job.save()?;
        self.push_operation(object::SEQ_JOB, &slots, operands, after)
    }

    /// A dictionary access with a key that is a tuple, in place of the
    /// `operands` on top.
    pub(super) fn start_keyed(
        &mut self,
        keyed: Keyed,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = keyed.slots()?;
        self.push_operation(object::KEYED, &slots, operands, after)
    }

    /// Items that go into a table.
    pub(super) fn start_fill(
        &mut self,
        fill: Fill,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = fill.slots()?;
        self.push_operation(object::FILL, &slots, operands, after)
    }

    /// `array += source`.
    pub(super) fn start_extend(
        &mut self,
        array: Value,
        source: Value,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let slots = [array, source];
        self.push_operation(object::BYTEARRAY_IEXTEND, &slots, operands, after)
    }

    /// Starts the operation that `object` stands for, with these values in its
    /// first slots, in place of the `operands` on top. None of the slots may reach
    /// into the frame below.
    pub(super) fn push_operation(
        &mut self,
        object: Value,
        slots: &[Value],
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        let base = self.frame()?.end();
        let Some(Object::Stepped(operation)) = static_object(object) else {
            return Err(Fault::Corrupt);
        };
        let size = usize::from(operation.slots);
        let used = slots.len();
        if used > size {
            return Err(Fault::Corrupt);
        }
        if self.depth >= self.frames.len() || base + size > self.stack.len() {
            return Err(self.context().raise(Error::Recursion));
        }
        self.context().charge(size);
        let region = self
            .stack
            .get_mut(base..base + size)
            .ok_or(Fault::Corrupt)?;
        region.fill(Value::NULL);
        region
            .get_mut(..used)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(slots);
        self.drop_operands(operands)?;
        let advance = match after {
            After::Next(length) => length,
            After::Resume(phase) => {
                self.frame_mut()?.phase = phase;
                0
            }
        };
        self.push_frame(Frame {
            function: object,
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::from(operation.slots),
            n_state: operation.slots,
            sp: u16::try_from(used).map_err(|_| Fault::Corrupt)?,
            advance,
            ..Frame::EMPTY
        })?;
        Ok(Flow::Switched)
    }

    pub(super) fn operation(&self) -> Result<&'static Stepped, Fault> {
        match static_object(self.frame()?.function) {
            Some(Object::Stepped(operation)) => Ok(operation),
            _ => Err(Fault::Corrupt),
        }
    }

    /// One step of the native frame on top.
    pub(super) fn native_step(&mut self) -> Result<(), Fault> {
        let operation = self.operation()?;
        // The frame of an iterator that a built-in made gives its item as a
        // generator does.
        let adapter = !self.frame()?.generator.is_null();
        match (operation.step)(&mut Native { vm: self })? {
            Step::Done(value) => {
                if adapter {
                    self.pop_frame()?;
                    self.receive_yield(value)?;
                } else {
                    self.leave_frame(value)?;
                }
            }
            Step::Exhausted(value) => {
                self.pop_frame()?;
                if !adapter {
                    return Err(self.context().raise(Error::StopIteration(value)));
                }
                self.deliver_end(value)?;
            }
            Step::Yield(value) => {
                self.pop_frame()?;
                if value == Value::NONE {
                    self.deliver_end(value)?;
                } else {
                    self.receive_yield(value)?;
                }
            }
            Step::More(then) => self.frame_mut()?.phase = then,
            Step::Item { then } => self.next_item(then)?,
            Step::Resume { sent, then } => {
                let generator = Native { vm: self }.slot(0)?;
                self.resume_from_native(generator, sent, then)?;
            }
            Step::Call { arguments, then } => self.call_from_native(arguments, then)?,
            Step::CallStar { then } => self.call_star_from_native(then)?,
            Step::Execute { locals, then } => {
                let depth = self.depth;
                self.call_from_native(0, then)?;
                if self.depth > depth {
                    self.frame_mut()?.locals = locals;
                }
            }
            Step::CallPacked { first, then } => self.call_packed_from_native(first, then)?,
            Step::Body { then } => self.call_body_from_native(then)?,
            Step::Store { at, value } => {
                *self.stack.get_mut(at).ok_or(Fault::Corrupt)? = value;
                self.pop_frame()?;
            }
            Step::Wait { operation, then } => {
                let frame = self.frame_mut()?;
                // The result needs a slot.
                if frame.sp >= frame.n_state {
                    return Err(Fault::Corrupt);
                }
                frame.waiting = true;
                frame.wait = operation;
                frame.phase = then;
            }
            Step::Operator {
                operation,
                operands: [left, right, third],
                then,
            } => {
                let mut cx = self.context();
                match ops::operate(&mut cx, operation, left, right, third)? {
                    Outcome::Value(value) => self.receive(value, false, then)?,
                    Outcome::Long(job) => {
                        self.start_long(&job, 0, After::Resume(then))?;
                    }
                    Outcome::Text(job) => {
                        self.start_text(&job, 0, After::Resume(then))?;
                    }
                    Outcome::Format(pattern, argument) => {
                        self.start_modulo(pattern, argument, 0, After::Resume(then))?;
                    }
                    Outcome::Extend(array, source) => {
                        self.start_extend(array, source, 0, After::Resume(then))?;
                    }
                    Outcome::Seq(job) => {
                        self.start_seq(&job, 0, After::Resume(then))?;
                    }
                    Outcome::Frame(object, a, b) => {
                        // Frames that ask for each other make no jump, so
                        // this is where a long walk is stopped.
                        self.walked = self.walked.wrapping_add(1);
                        // A report of an exception, which writes to the host
                        // with no sink, comes out whole up to a length. The
                        // first frame of one is asked for by another.
                        let writes =
                            |function| function == object::WRITE || function == object::WRITE_STR;
                        let look = if b.is_null() && writes(object) {
                            self.reported = match writes(self.frame()?.function) {
                                true => self.reported.saturating_add(1),
                                false => 0,
                            };
                            self.reported > REPORT_WHOLE
                        } else {
                            self.walked.is_multiple_of(ITEMS_PER_LOOK)
                        };
                        if look && !self.interrupted.is_null() {
                            self.take_interrupt()?;
                            return Err(Fault::Raise);
                        }
                        self.push_operation(object, &[a, b], 0, After::Resume(then))?;
                    }
                    Outcome::Arithmetic(code, a, b) => {
                        let code = Value::int(code).ok_or(Fault::Corrupt)?;
                        let args = [a, b, code];
                        self.push_operation(object::ARITHMETIC, &args, 0, After::Resume(then))?;
                    }
                    Outcome::Keyed(keyed) => {
                        self.start_keyed(keyed, 0, After::Resume(then))?;
                    }
                    Outcome::Fill(fill) => {
                        self.start_fill(fill, 0, After::Resume(then))?;
                    }
                }
            }
            Step::Pass => {
                let advance = self.frame()?.advance;
                self.pop_frame()?;
                let frame = self.frame_mut()?;
                frame.ip += u32::from(advance);
                frame.phase = 0;
            }
            // Only the frame of an interrupting call ends so.
            Step::Leave if self.in_last_call()? => {
                self.drop_frames()?;
                self.drop_call();
                self.interrupted = Value::NULL;
                self.state = super::State::Finished;
            }
            Step::Leave => {
                self.calling = false;
                self.pop_frame()?;
            }
        }
        Ok(())
    }

    fn call_from_native(&mut self, arguments: usize, then: u8) -> Result<(), Fault> {
        for n in 0..=arguments {
            let value = Native { vm: self }.slot(n)?;
            self.push(value)?;
        }
        let site = Site::positional(arguments);
        if let Err(fault) = self.call_from(site, After::Resume(then)) {
            // The step runs again as it was.
            self.drop_operands(arguments + 1)?;
            return Err(fault);
        }
        Ok(())
    }

    fn call_packed_from_native(&mut self, first: Value, then: u8) -> Result<(), Fault> {
        let native = Native { vm: self };
        let (called, tuple, keywords) = (native.slot(0)?, native.slot(1)?, native.slot(2)?);
        let site = Site::unpacked(!first.is_null(), !keywords.is_null());
        self.push(called)?;
        if !first.is_null() {
            self.push(first)?;
        }
        self.push(tuple)?;
        if !keywords.is_null() {
            // A `**` argument: no name, and the dictionary.
            self.push(Value::NULL)?;
            self.push(keywords)?;
        }
        // The tuple is taken apart.
        let stars = Value::int(1 << u8::from(!first.is_null()));
        self.push(stars.ok_or(Fault::Corrupt)?)?;
        if let Err(fault) = self.call_from(site, After::Resume(then)) {
            // The step runs again as it was.
            self.drop_operands(site.operands())?;
            return Err(fault);
        }
        Ok(())
    }

    fn call_body_from_native(&mut self, then: u8) -> Result<(), Fault> {
        let native = Native { vm: self };
        let (body, namespace) = (native.slot(0)?, native.slot(3)?);
        // Only a function of Python has names to store, and a generator would
        // run later.
        if !ops::is_class_body(&mut self.context(), body)? {
            return Err(self.context().raise(Error::WrongArguments));
        }
        let depth = self.depth;
        self.call_from_native(0, then)?;
        if self.depth != depth + 1 {
            return Err(Fault::Corrupt);
        }
        self.frame_mut()?.locals = namespace;
        Ok(())
    }

    fn call_star_from_native(&mut self, then: u8) -> Result<(), Fault> {
        let called = Native { vm: self }.slot(0)?;
        let arguments = Native { vm: self }.slot(1)?;
        let stars = Value::int(1).ok_or(Fault::Corrupt)?;
        for value in [called, arguments, stars] {
            self.push(value)?;
        }
        let site = Site::starred();
        if let Err(fault) = self.call_from(site, After::Resume(then)) {
            // The step runs again as it was.
            self.drop_operands(site.operands())?;
            return Err(fault);
        }
        Ok(())
    }

    fn next_item(&mut self, then: u8) -> Result<(), Fault> {
        let at = self.depth.checked_sub(1).ok_or(Fault::Corrupt)?;
        let number = self.frame()?.asked.wrapping_add(1);
        // There is no jump here, so this is where a long one is stopped.
        if number.is_multiple_of(ITEMS_PER_LOOK) && !self.interrupted.is_null() {
            self.take_interrupt()?;
            return Err(Fault::Raise);
        }
        self.request_item(then)?;
        // Counted only when the request has been made, as the step is.
        self.frames.get_mut(at).ok_or(Fault::Corrupt)?.asked = number;
        Ok(())
    }

    fn request_item(&mut self, then: u8) -> Result<(), Fault> {
        let native = Native { vm: self };
        let (container, position) = (native.slot(0)?, native.slot(1)?);
        // An instance whose class says how to walk it gets an iterator that
        // calls its methods.
        let container = match ops::instance_iterator(&mut self.context(), container)? {
            Some(walk) => {
                Native { vm: self }.set_slot(0, walk)?;
                walk
            }
            None => container,
        };
        // What an instance with a built-in base is walked as. It takes the place
        // of the instance, whose base the program may make again meanwhile: a
        // position in one value means nothing in another. A dictionary is the
        // exception. A frame reads by the instance that it is to be walked for
        // its keys, and every position is good in a dictionary.
        let part = class::native_part(&self.heap, container)?;
        let dictionary = part.is_reference() && self.heap.kind(part)? == crate::heap::Kind::Dict;
        if part != container && !dictionary {
            Native { vm: self }.set_slot(0, part)?;
        }
        let container = part;
        if self.is_resumable(container)? {
            return self.resume_from_native(container, Sent::Value(Value::NONE), then);
        }
        let position = position.as_int().and_then(|n| u32::try_from(n).ok());
        let position = position.ok_or(Fault::Corrupt)?;
        match ops::next(&mut self.context(), container, position)? {
            Some((item, after)) => {
                let after = i32::try_from(after).ok().and_then(Value::int);
                Native { vm: self }.set_slot(1, after.ok_or(Fault::Corrupt)?)?;
                // The step runs again and asks for the item again.
                if item.is_null() {
                    return Ok(());
                }
                self.receive(item, false, then)
            }
            None => self.receive(Value::NONE, true, then),
        }
    }

    fn resume_from_native(&mut self, generator: Value, sent: Sent, then: u8) -> Result<(), Fault> {
        if !self.is_resumable(generator)? {
            return Err(Fault::Corrupt);
        }
        if !self.resume(generator, sent)? {
            return self.receive(Value::NONE, true, then);
        }
        // The frame of the generator is on top now.
        let below = self.depth.checked_sub(2).ok_or(Fault::Corrupt)?;
        self.frames.get_mut(below).ok_or(Fault::Corrupt)?.phase = then;
        Ok(())
    }

    fn receive(&mut self, value: Value, exhausted: bool, then: u8) -> Result<(), Fault> {
        self.push(value)?;
        let frame = self.frame_mut()?;
        frame.exhausted = exhausted;
        frame.phase = then;
        Ok(())
    }

    /// Whether the adapter on top waits for the `__getattr__` that says how it
    /// walks, its step 13 while it is not one of `GETITEM` yet.
    fn asks_how_to_walk(&self) -> Result<bool, Fault> {
        let frame = self.frame()?;
        Ok(frame.phase == 13
            && adapters::which(&self.heap, frame.generator)? == adapters::GETATTR_ITEM)
    }

    /// Whether the adapter on top waits for the `__getattr__` that gives its
    /// `__next__`, its step 9.
    fn looks_up_next(&self) -> Result<bool, Fault> {
        let frame = self.frame()?;
        Ok(frame.phase == 9 && adapters::which(&self.heap, frame.generator)? == adapters::NEXT)
    }

    /// Whether the native frame on top is [`THROW`] while it makes its
    /// exception. If so, what was raised is what it throws.
    fn throw_constructor(&mut self) -> Result<bool, Fault> {
        if !core::ptr::eq(self.operation()?, &THROW)
            || !matches!(self.frame()?.phase, 3 | CONSTRUCT_RAISED)
        {
            return Ok(false);
        }
        let raised = core::mem::replace(&mut self.raised, Value::NULL);
        let mut frame = Native { vm: self };
        let generator = frame.slot(1)?;
        frame.set_slot(0, generator)?;
        frame.set_slot(1, raised)?;
        // The other arguments, and at step 3 what the class made, would take
        // the room of the outcome.
        while frame.len()? > 2 {
            frame.pop()?;
        }
        self.frame_mut()?.phase = 1;
        Ok(true)
    }

    /// Passes the raised exception through the native frame on top, which may
    /// end with a value instead.
    pub(super) fn unwind_native(&mut self) -> Result<(), Fault> {
        let operation = self.operation()?;
        let adapter = !self.frame()?.generator.is_null();
        if self.in_last_call()? {
            // The exception ends the program: nothing below can catch it.
            return self.drop_frames();
        }
        if !adapter && !self.in_last_call()? && self.throw_constructor()? {
            return Ok(());
        }
        // Which exceptions of a method of an instance end its walk.
        let ends = match adapter {
            true => adapters::ends_with(&self.heap, self.frame()?.generator)?,
            false => &[],
        };
        if core::ptr::eq(operation, &INTERRUPT) {
            // Its exception goes into what was interrupted.
            if self.interrupted.is_null() {
                self.interrupted = self.raised;
            }
            self.raised = Value::NULL;
            self.calling = false;
        } else if let Some(catch) = operation.catch {
            let class = exception::base_class_of(&self.heap, self.raised)?;
            if let Some(value) = catch(&mut Native { vm: self }, class)? {
                self.raised = Value::NULL;
                self.leave_frame(value)?;
                return Ok(());
            }
        }
        // The call of `__getattr__` that says how to walk is made before the
        // first item, as `mp_getiter` does, so a `StopIteration` of it ends
        // nothing.
        let asking = adapter && self.asks_how_to_walk()?;
        // A `StopIteration` while `__next__` is looked up is no end of this
        // iterator. A `for` loop and `yield from` still end at it.
        let looking_up = adapter && self.looks_up_next()?;
        let ends = if looking_up { &[] } else { ends };
        let by_item = ends.contains(&object::INDEX_ERROR);
        self.pop_frame()?;
        if adapter && !asking {
            let class = exception::base_class_of(&self.heap, self.raised)?;
            // A `StopIteration` from `throw` or `close` ends the delegation
            // with its value, also after a thrown `GeneratorExit`.
            if exception::is_subclass(class, object::STOP_ITERATION) && self.in_yield_from()? {
                self.frame_mut()?.phase = 0;
            }
            // As `vm.c`, which ends a `for` loop, and a `yield from` with the
            // value.
            if ends.iter().any(|&end| exception::is_subclass(class, end)) {
                // A walk by `__getitem__` ends without a value, as
                // `mp_obj_new_getitem_iter` does.
                let value = match !by_item && exception::is_subclass(class, object::STOP_ITERATION)
                {
                    true => exception::stop_value(&self.heap, self.raised)?,
                    false => Value::NONE,
                };
                self.raised = Value::NULL;
                self.deliver_end(value)?;
            } else if exception::is_subclass(class, object::STOP_ITERATION) {
                if self.in_for_loop()? {
                    self.raised = Value::NULL;
                    self.deliver_end(Value::NONE)?;
                } else if self.in_yield_from()? {
                    let value = exception::stop_value(&self.heap, self.raised)?;
                    self.raised = Value::NULL;
                    self.deliver_end(value)?;
                }
            }
        }
        Ok(())
    }
}
