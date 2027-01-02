//! Generators. A generator is a block with what its frame needs while it is
//! not running: the position, and the region of its function. To resume, both
//! are copied to the top of the stack, and `yield` copies them back.
//!
//! The frame below a generator's frame is the one that resumed it, and its
//! instruction says what it does with the outcome. So no Rust function calls
//! another for a delegation, however deep it is.

// Creating, resuming and finishing a generator follow `objgenerator.c`, and
// `YIELD_FROM` and what `FOR_ITER` does with a generator follow `vm.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objgenerator.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2017 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/vm.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use super::call::After;
use super::native::Sent;
use super::step::Flow;
use super::{Frame, Vm};
use crate::code;
use crate::handle;
use crate::heap::Kind;
use crate::opcode::{self, Arg, Instruction};
use crate::seq_builtins::adapter;
use crate::{Error, Fault, Value, exception, names, object, ops};

// Raw words of a generator block.
const STATE: usize = 0;
const IP: usize = 1;
const SP: usize = 2;
const HANDLERS: usize = 3;
const N_STATE: usize = 4;
pub(crate) const RAW_WORDS: usize = 5;
// Its values: the code block, the function, then the region.
const CODE: usize = 0;
const FUNCTION: usize = 1;
const REGION: usize = 2;

// What the state word says.
const NEW: u32 = 0;
const SUSPENDED: u32 = 1;
/// Suspended inside `yield from`, whose iterator gets what is sent or thrown.
const DELEGATING: u32 = 2;
const RUNNING: u32 = 3;
const DONE: u32 = 4;

/// The phase of `YIELD_FROM` in which the value on top is passed on.
const PASS_ON: u8 = 1;
/// The phase of `YIELD_FROM` in which the value on top is an exception for the
/// iterator.
const THROWN: u8 = 2;

/// The slots of the iterator of a `for` loop.
const ITERATOR_SLOTS: usize = 4;

impl Vm<'_> {
    pub(super) fn is_generator(&self, value: Value) -> Result<bool, Fault> {
        Ok(value.is_reference() && self.heap.kind(value)? == Kind::Generator)
    }

    /// A generator, an iterator that a built-in made, or a handle that is an
    /// iterator: what gives its items from a frame.
    pub(super) fn is_resumable(&self, value: Value) -> Result<bool, Fault> {
        Ok(value.is_reference()
            && matches!(self.heap.kind(value)?, Kind::Generator | Kind::Adapter)
            || handle::is_iterator(&self.heap, value)?)
    }

    /// The iterator of an instance that has `__next__`.
    fn is_of_a_class(&self, value: Value) -> Result<bool, Fault> {
        Ok(value.is_reference()
            && self.heap.kind(value)? == Kind::Adapter
            && adapter::which(&self.heap, value)? == adapter::NEXT)
    }

    /// Takes the next item: [`Self::resume_generator`], for a handle the frame
    /// that waits for it, or for an iterator of a built-in the frame that makes
    /// its item. It ignores what is sent.
    pub(super) fn resume(&mut self, iterator: Value, sent: Sent) -> Result<bool, Fault> {
        if self.is_generator(iterator)? {
            return self.resume_generator(iterator, sent);
        }
        if handle::is_iterator(&self.heap, iterator)? {
            // A delegation passes on neither a value nor an exception.
            if !matches!(sent, Sent::Value(Value::NONE)) {
                return Err(Fault::Corrupt);
            }
            self.next_of_handle(iterator)?;
            return Ok(true);
        }
        let zero = Value::int(0).ok_or(Fault::Corrupt)?;
        // An iterator that a class makes takes what is sent: `send`, `throw`
        // and `close`.
        let (how, what) = match sent {
            Sent::Value(Value::NONE) => (zero, Value::NULL),
            Sent::Value(value) => (Value::int(1).ok_or(Fault::Corrupt)?, value),
            Sent::Throw(raised) => (Value::int(2).ok_or(Fault::Corrupt)?, raised),
        };
        let slots = [Value::NULL, zero, iterator, how, what];
        self.push_operation(object::ADAPTER_NEXT, &slots, 0, After::Next(0))?;
        self.frame_mut()?.generator = iterator;
        Ok(true)
    }

    /// A generator that has not started, with a copy of the region at `base`,
    /// which holds the bound arguments.
    pub(super) fn new_generator(
        &mut self,
        code_block: Value,
        function: Value,
        n_state: u16,
        base: usize,
        size: usize,
    ) -> Result<Value, Fault> {
        let generator = self
            .heap
            .alloc(Kind::Generator, RAW_WORDS + REGION + size)?;
        self.set_generator_word(generator, STATE, NEW)?;
        self.set_generator_word(generator, N_STATE, u32::from(n_state))?;
        let region = self.stack.get(base..base + size).ok_or(Fault::Corrupt)?;
        let mut values = self.heap.values_mut(generator)?;
        let header = [code_block, function];
        for (at, &value) in header.iter().chain(region).enumerate() {
            if !values.set(at, value) {
                return Err(Fault::Corrupt);
            }
        }
        Ok(generator)
    }

    fn generator_word(&self, generator: Value, at: usize) -> Result<u32, Fault> {
        self.heap
            .payload(generator)?
            .get(at)
            .copied()
            .ok_or(Fault::Corrupt)
    }

    fn set_generator_word(&mut self, generator: Value, at: usize, word: u32) -> Result<(), Fault> {
        *self
            .heap
            .raw_mut(generator)?
            .get_mut(at)
            .ok_or(Fault::Corrupt)? = word;
        Ok(())
    }

    /// Whether a generator has run to its end.
    pub(super) fn is_ended(&self, generator: Value) -> Result<bool, Fault> {
        Ok(self.generator_word(generator, STATE)? == DONE)
    }

    /// Puts the frame of a generator on top and gives it what is sent to the
    /// `yield` that it stopped at. `false` for a generator that has ended,
    /// which gets no frame and ignores what is sent. The caller has made sure
    /// that it can take the outcome.
    pub(super) fn resume_generator(&mut self, generator: Value, sent: Sent) -> Result<bool, Fault> {
        let state = self.generator_word(generator, STATE)?;
        match state {
            RUNNING => return Err(self.context().raise(Error::GeneratorRunning)),
            DONE => return Ok(false),
            NEW => {
                if matches!(sent, Sent::Value(value) if value != Value::NONE) {
                    return Err(self.context().raise(Error::SendNonNone));
                }
            }
            SUSPENDED | DELEGATING => {}
            _ => return Err(Fault::Corrupt),
        }
        let values = self.heap.values(generator)?;
        let size = values.len().checked_sub(REGION).ok_or(Fault::Corrupt)?;
        let code_block = values.get(CODE).ok_or(Fault::Corrupt)?;
        let function = values.get(FUNCTION).ok_or(Fault::Corrupt)?;
        let base = self.frame()?.end();
        if self.depth >= self.frames.len() || base + size > self.stack.len() {
            return Err(self.context().raise(Error::Recursion));
        }
        // Copied here and copied back when it yields.
        self.context().charge(size.saturating_mul(4));
        let values = self.heap.values(generator)?;
        let region = self
            .stack
            .get_mut(base..base + size)
            .ok_or(Fault::Corrupt)?;
        for (n, slot) in region.iter_mut().enumerate() {
            *slot = values.get(REGION + n).ok_or(Fault::Corrupt)?;
        }
        let number = |word: u32| u16::try_from(word).map_err(|_| Fault::Corrupt);
        let frame = Frame {
            code: code_block,
            function,
            generator,
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::try_from(size).map_err(|_| Fault::Corrupt)?,
            ip: self.generator_word(generator, IP)?,
            n_state: number(self.generator_word(generator, N_STATE)?)?,
            sp: number(self.generator_word(generator, SP)?)?,
            handlers: number(self.generator_word(generator, HANDLERS)?)?,
            ..Frame::EMPTY
        };
        // The block must not keep alive what the running frame lets go of.
        let mut values = self.heap.values_mut(generator)?;
        for n in REGION..values.len() {
            if !values.set(n, Value::NULL) {
                return Err(Fault::Corrupt);
            }
        }
        self.set_generator_word(generator, STATE, RUNNING)?;
        self.push_frame(frame)?;
        match sent {
            // The slot of the yielded value takes what is sent.
            Sent::Value(value) if state != NEW => self.set_operand(0, value)?,
            Sent::Value(_) => {}
            Sent::Throw(raised) => self.throw_here(state, raised)?,
        }
        Ok(true)
    }

    /// Raises an exception where the generator frame on top stopped. A
    /// delegation passes it on to a generator first.
    fn throw_here(&mut self, state: u32, raised: Value) -> Result<(), Fault> {
        if state == DELEGATING {
            let iterator = self.operand(1)?;
            if self.is_generator(iterator)? || self.is_of_a_class(iterator)? {
                self.set_operand(0, raised)?;
                self.frame_mut()?.phase = THROWN;
                return Ok(());
            }
            // A built-in iterator cannot take it.
            let class = exception::base_class_of(&self.heap, raised)?;
            if exception::is_subclass(class, object::STOP_ITERATION) {
                self.error = Some(Error::GeneratorStopIteration);
                return Ok(());
            }
        }
        self.raised = raised;
        Ok(())
    }

    /// Takes the generator frame off the stack into its block, to go on at
    /// `ip`.
    fn suspend(&mut self, ip: u32, state: u32) -> Result<(), Fault> {
        let frame = self.frame()?;
        let generator = frame.generator;
        if generator.is_null() {
            return Err(Fault::Corrupt);
        }
        self.context()
            .charge((frame.size as usize).saturating_mul(2));
        let region = self
            .stack
            .get(frame.base as usize..frame.end())
            .ok_or(Fault::Corrupt)?;
        let mut values = self.heap.values_mut(generator)?;
        if values.len() != REGION + region.len() {
            return Err(Fault::Corrupt);
        }
        for (n, &value) in region.iter().enumerate() {
            if !values.set(REGION + n, value) {
                return Err(Fault::Corrupt);
            }
        }
        self.set_generator_word(generator, IP, ip)?;
        self.set_generator_word(generator, SP, u32::from(frame.sp))?;
        self.set_generator_word(generator, HANDLERS, u32::from(frame.handlers))?;
        self.set_generator_word(generator, STATE, state)?;
        self.pop_frame()
    }

    /// Marks a generator as ended and gives back the room of its frame.
    pub(super) fn finish_generator(&mut self, generator: Value) -> Result<(), Fault> {
        self.set_generator_word(generator, STATE, DONE)?;
        self.heap.shrink(generator, RAW_WORDS + REGION)
    }

    /// `YIELD_VALUE`. The value stays in the saved region, where the next
    /// resume puts what is sent.
    pub(super) fn yield_value(&mut self, instruction: &Instruction) -> Result<Flow, Fault> {
        let value = self.operand(0)?;
        let next = self.frame()?.ip + u32::from(instruction.len);
        self.suspend(next, SUSPENDED)?;
        self.receive_yield(value)?;
        Ok(Flow::Switched)
    }

    /// `YIELD_FROM`: the iterator below the value that is sent to it. It runs
    /// once for each value that the iterator yields.
    pub(super) fn yield_from(&mut self) -> Result<Flow, Fault> {
        match self.frame()?.phase {
            PASS_ON => {
                let value = self.operand(0)?;
                // The next resume runs this instruction again.
                let ip = self.frame()?.ip;
                self.suspend(ip, DELEGATING)?;
                self.receive_yield(value)?;
                Ok(Flow::Switched)
            }
            0 | THROWN => self.delegate(),
            _ => Err(Fault::Corrupt),
        }
    }

    fn delegate(&mut self) -> Result<Flow, Fault> {
        let (iterator, sent) = (self.operand(1)?, self.operand(0)?);
        let thrown = self.frame()?.phase == THROWN;
        if self.is_resumable(iterator)? {
            // An iterator of a built-in takes no value.
            if !self.is_generator(iterator)?
                && !self.is_of_a_class(iterator)?
                && sent != Value::NONE
            {
                let (class, name) = (ops::type_name(&self.context(), iterator)?, names::SEND);
                return Err(self.context().raise(Error::NoAttribute { class, name }));
            }
            let sent = match thrown {
                true => Sent::Throw(sent),
                false => Sent::Value(sent),
            };
            return Ok(match self.resume(iterator, sent)? {
                true => Flow::Switched,
                false => {
                    self.end_yield_from(Value::NONE)?;
                    Flow::Next
                }
            });
        }
        if thrown || !self.is_iterator(iterator)? {
            return Err(Fault::Corrupt);
        }
        if sent != Value::NONE {
            let (class, name) = (names::ITERATOR, names::SEND);
            return Err(self.context().raise(Error::NoAttribute { class, name }));
        }
        match ops::next(&mut self.context(), iterator, 0)? {
            Some((item, _)) if item.is_null() => Ok(Flow::Stay),
            Some((item, _)) => {
                self.set_operand(0, item)?;
                self.frame_mut()?.phase = PASS_ON;
                Ok(Flow::Stay)
            }
            None => {
                self.end_yield_from(Value::NONE)?;
                Ok(Flow::Next)
            }
        }
    }

    /// The result of the iterator takes its place and that of the sent value.
    /// A thrown `GeneratorExit` is raised again, even if the iterator has
    /// swallowed it.
    fn end_yield_from(&mut self, result: Value) -> Result<(), Fault> {
        if self.frame()?.phase == THROWN {
            let thrown = self.operand(0)?;
            let class = exception::base_class_of(&self.heap, thrown)?;
            if exception::is_subclass(class, object::GENERATOR_EXIT) {
                return Err(self.throw(thrown));
            }
        }
        self.drop_operands(1)?;
        self.set_operand(0, result)
    }

    /// The instruction of the top frame, which has resumed a generator.
    fn resumer(&self) -> Result<Instruction, Fault> {
        let frame = self.frame()?;
        let code = code::read(&self.heap, frame.code)?;
        opcode::decode(code.bytecode(&self.heap)?, frame.ip as usize).map_err(|_| Fault::Corrupt)
    }

    /// Gives a yielded value to the frame on top, which resumed the generator.
    pub(super) fn receive_yield(&mut self, value: Value) -> Result<(), Fault> {
        if self.frame()?.code.is_null() {
            self.push(value)?;
            self.frame_mut()?.exhausted = false;
            return Ok(());
        }
        let instruction = self.resumer()?;
        match instruction.op {
            opcode::FOR_ITER => {
                self.push(value)?;
                let frame = self.frame_mut()?;
                frame.ip += u32::from(instruction.len);
                frame.phase = 0;
            }
            opcode::YIELD_FROM => {
                self.set_operand(0, value)?;
                self.frame_mut()?.phase = PASS_ON;
            }
            _ => return Err(Fault::Corrupt),
        }
        Ok(())
    }

    /// `return` of a generator, behind its `finally` handlers: the generator
    /// ends and the frame below gets the value.
    pub(super) fn generator_returned(&mut self, value: Value) -> Result<Flow, Fault> {
        let generator = self.frame()?.generator;
        self.pop_frame()?;
        self.finish_generator(generator)?;
        self.deliver_end(value)
    }

    /// Tells the frame on top, which asked for an item, that there is none
    /// left, with what the iterator returned.
    pub(super) fn deliver_end(&mut self, value: Value) -> Result<Flow, Fault> {
        if self.frame()?.code.is_null() {
            self.push(value)?;
            self.frame_mut()?.exhausted = true;
            return Ok(Flow::Switched);
        }
        let instruction = self.resumer()?;
        match (instruction.op, instruction.arg) {
            (opcode::FOR_ITER, Arg::Jump(target)) => {
                self.drop_operands(ITERATOR_SLOTS)?;
                let frame = self.frame_mut()?;
                frame.ip = target;
                frame.phase = 0;
            }
            (opcode::YIELD_FROM, _) => {
                self.end_yield_from(value)?;
                let frame = self.frame_mut()?;
                frame.ip += u32::from(instruction.len);
                frame.phase = 0;
            }
            _ => return Err(Fault::Corrupt),
        }
        Ok(Flow::Switched)
    }

    /// Whether the frame on top is a `for` loop that waits for its item. A
    /// `StopIteration` ends such a loop, as in MicroPython.
    pub(super) fn in_for_loop(&self) -> Result<bool, Fault> {
        Ok(!self.frame()?.code.is_null() && self.resumer()?.op == opcode::FOR_ITER)
    }

    /// Whether the frame on top is inside `yield from`.
    pub(super) fn in_yield_from(&self) -> Result<bool, Fault> {
        Ok(!self.frame()?.code.is_null() && self.resumer()?.op == opcode::YIELD_FROM)
    }

    /// Takes off the frame that an exception leaves. A generator ends with it,
    /// and a `StopIteration` must not look like the end of its items, so it
    /// becomes a `RuntimeError` (PEP 479).
    pub(super) fn drop_frame(&mut self) -> Result<(), Fault> {
        let generator = self.frame()?.generator;
        self.pop_frame()?;
        if generator.is_null() {
            return Ok(());
        }
        self.finish_generator(generator)?;
        let class = exception::base_class_of(&self.heap, self.raised)?;
        if exception::is_subclass(class, object::STOP_ITERATION) {
            // The next step makes it, so this one allocates nothing.
            self.raised = Value::NULL;
            self.error = Some(Error::GeneratorStopIteration);
        }
        Ok(())
    }
}
