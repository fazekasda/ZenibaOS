//! The instructions that work on values: operators, attributes, items,
//! containers, unpacking, iteration and the jumps that test a value.

use super::Vm;
use super::call::After;
use super::fill::{Fill, Filling};
use super::native::Sent;
use super::special::{self, Gives};
use super::step::Flow;
use crate::attribute::{self, Invoke, Loaded, Stored};
use crate::class;
use crate::code::Code;
use crate::heap::Kind;
use crate::object;
use crate::opcode::{self, Arg, Instruction};
use crate::ops::{self, Access, BinaryOp, Item, Keyed, Outcome, Reply, UnaryOp, types};
use crate::{Error, Fault, Value, dict, list, names, seq};

/// The slots of an iterator that `GET_ITER_STACK` lays out on the stack.
const ITER_SLOTS: usize = 4;
/// The phase of `and` and `or` once a method has said the truth of the value.
const TRUTHED: u8 = 200;
/// The first of them, when the iterator is in the slots themselves.
const IN_SLOTS: i32 = 0;
/// The phase of a store whose frame has done the work.
const STORED: u8 = 1;
/// The phase of a load of a method whose frame has left the value.
const LOADED: u8 = 1;

/// The most items of a set display that one step looks at and stores.
const SET_AT_ONCE: usize = 8;

/// A number of operands, which the instruction gives.
fn count(n: u32) -> Result<usize, Fault> {
    usize::try_from(n).map_err(|_| Fault::Corrupt)
}

impl Vm<'_> {
    pub(super) fn execute_data(
        &mut self,
        code: &Code,
        instruction: &Instruction,
    ) -> Result<Flow, Fault> {
        match (instruction.op, instruction.arg) {
            (opcode::UNARY_OP_MULTI, Arg::Uint(n)) => {
                let op = UnaryOp::from_code(n).ok_or(Fault::Corrupt)?;
                let operand = self.operand(0)?;
                if op == UnaryOp::Not
                    && let Some(slots) = special::truth(&mut self.context(), operand)?
                {
                    return self.start_special(&slots, 1, After::Resume(0));
                }
                if let Some(slots) = special::unary(&mut self.context(), op, operand)? {
                    return self.start_special(&slots, 1, After::Next(instruction.len));
                }
                let result = ops::unary(&mut self.context(), op, operand)?;
                self.set_operand(0, result)?;
                Ok(Flow::Next)
            }
            (opcode::BINARY_OP_MULTI, Arg::Uint(n)) => {
                let op = BinaryOp::from_code(n).ok_or(Fault::Corrupt)?;
                // The match of an exception takes a marker too and says no.
                let left = match op {
                    BinaryOp::ExceptionMatch => self.peek(1)?,
                    _ => self.operand(1)?,
                };
                if left.is_null() {
                    return Err(Fault::Corrupt);
                }
                let right = self.operand(0)?;
                match ops::binary(&mut self.context(), op, left, right)? {
                    Outcome::Value(result) => {
                        self.drop_operands(1)?;
                        self.set_operand(0, result)?;
                        Ok(Flow::Next)
                    }
                    // A frame finishes it and leaves the result here, as a
                    // call does.
                    Outcome::Long(job) => self.start_long(&job, 2, After::Next(instruction.len)),
                    Outcome::Text(job) => self.start_text(&job, 2, After::Next(instruction.len)),
                    Outcome::Format(pattern, argument) => {
                        self.start_modulo(pattern, argument, 2, After::Next(instruction.len))
                    }
                    Outcome::Extend(array, source) => {
                        self.start_extend(array, source, 2, After::Next(instruction.len))
                    }
                    Outcome::Seq(job) => self.start_seq(&job, 2, After::Next(instruction.len)),
                    Outcome::Keyed(keyed) => {
                        self.start_keyed(keyed, 2, After::Next(instruction.len))
                    }
                    Outcome::Fill(fill) => self.start_fill(fill, 2, After::Next(instruction.len)),
                    Outcome::Frame(object, a, b) => {
                        self.push_operation(object, &[a, b], 2, After::Next(instruction.len))
                    }
                    Outcome::Arithmetic(code, a, b) => {
                        let code = Value::int(code).ok_or(Fault::Corrupt)?;
                        let after = After::Next(instruction.len);
                        self.push_operation(object::ARITHMETIC, &[a, b, code], 2, after)
                    }
                }
            }
            (opcode::POP_JUMP_IF_TRUE, Arg::Jump(target)) => self.pop_jump(target, true),
            (opcode::POP_JUMP_IF_FALSE, Arg::Jump(target)) => self.pop_jump(target, false),
            (opcode::JUMP_IF_TRUE_OR_POP, Arg::Jump(target)) => self.jump_or_pop(target, true),
            (opcode::JUMP_IF_FALSE_OR_POP, Arg::Jump(target)) => self.jump_or_pop(target, false),

            (opcode::LOAD_ATTR, Arg::Name(n)) => {
                let (name, object) = (self.name(code, n)?, self.operand(0)?);
                match ops::load(&mut self.context(), object, name)? {
                    Loaded::Found(mut value, receiver) => {
                        if !receiver.is_null() {
                            value = self.bind(value, receiver)?;
                        }
                        self.set_operand(0, value)?;
                        Ok(Flow::Next)
                    }
                    Loaded::Call(invoke) => {
                        self.start_access(&invoke, 1, After::Next(instruction.len))
                    }
                }
            }
            (opcode::LOAD_METHOD, Arg::Name(n)) => {
                // What a call gave is no method of anything.
                if self.frame()?.phase == LOADED {
                    self.push(Value::NULL)?;
                    self.frame_mut()?.phase = 0;
                    return Ok(Flow::Next);
                }
                let (name, object) = (self.name(code, n)?, self.operand(0)?);
                match ops::load(&mut self.context(), object, name)? {
                    Loaded::Found(value, receiver) => {
                        // The second slot first: it is the one that can be missing.
                        self.push(receiver)?;
                        self.set_operand(1, value)?;
                        Ok(Flow::Next)
                    }
                    Loaded::Call(invoke) => self.start_access(&invoke, 1, After::Resume(LOADED)),
                }
            }
            (opcode::LOAD_SUPER_METHOD, Arg::Name(n)) => {
                let class = self.operand(1)?;
                if ops::type_of(&self.context(), class)?.object != crate::object::TYPE_TYPE {
                    return Err(self.context().raise(Error::SuperNotClass));
                }
                // The object that `super` would make is left out, as is its
                // check of the two.
                let (name, instance) = (self.name(code, n)?, self.operand(0)?);
                let (value, receiver) =
                    attribute::of_super(&mut self.context(), class, instance, name)?;
                self.set_operand(2, value)?;
                self.set_operand(1, receiver)?;
                self.drop_operands(1)?;
                Ok(Flow::Next)
            }
            (opcode::LOAD_BUILD_CLASS, _) => self.load(crate::object::BUILD_CLASS),
            (opcode::STORE_ATTR, Arg::Name(n)) => {
                if self.stored()? {
                    return Ok(Flow::Next);
                }
                // A `NULL` value deletes the attribute.
                let (name, object) = (self.name(code, n)?, self.operand(0)?);
                let value = self.peek_value(1)?;
                match ops::store(&mut self.context(), object, name, value)? {
                    Stored::Done => self.after_store(Reply::Value(Value::NONE), 2),
                    Stored::More => Ok(Flow::Stay),
                    Stored::Call(invoke) => self.start_access(&invoke, 2, After::Resume(STORED)),
                }
            }
            (opcode::LOAD_SUBSCR, _) => {
                let (object, index) = (self.operand(1)?, self.operand(0)?);
                let (name, gives) = (names::__GETITEM__, Gives::Itself);
                let found = special::method(&mut self.context(), object, name, &[index], gives)?;
                if let Some(slots) = found {
                    return self.start_special(&slots, 2, After::Next(instruction.len));
                }
                match ops::item(&mut self.context(), object, index, Item::Load)? {
                    Reply::Value(value) => {
                        self.drop_operands(1)?;
                        self.set_operand(0, value)?;
                        Ok(Flow::Next)
                    }
                    Reply::Text(job) => self.start_text(&job, 2, After::Next(instruction.len)),
                    Reply::Seq(job) => self.start_seq(&job, 2, After::Next(instruction.len)),
                    Reply::Keyed(keyed) => self.start_keyed(keyed, 2, After::Next(instruction.len)),
                    _ => Ok(Flow::Stay),
                }
            }
            (opcode::STORE_SUBSCR, _) => {
                if self.stored()? {
                    return Ok(Flow::Next);
                }
                let (object, index) = (self.operand(1)?, self.operand(0)?);
                let action = match self.peek_value(2)? {
                    Value::NULL => Item::Delete,
                    value => Item::Store(value),
                };
                let gives = Gives::Nothing;
                let found = match action {
                    Item::Store(value) => {
                        let (name, args) = (names::__SETITEM__, [index, value]);
                        special::method(&mut self.context(), object, name, &args, gives)?
                    }
                    _ => {
                        let (name, args) = (names::__DELITEM__, [index]);
                        special::method(&mut self.context(), object, name, &args, gives)?
                    }
                };
                if let Some(slots) = found {
                    return self.start_special(&slots, 3, After::Resume(STORED));
                }
                let reply = ops::item(&mut self.context(), object, index, action)?;
                match reply {
                    Reply::Text(job) => self.start_text(&job, 3, After::Resume(STORED)),
                    Reply::Seq(job) => self.start_seq(&job, 3, After::Resume(STORED)),
                    Reply::Keyed(keyed) => self.start_keyed(keyed, 3, After::Resume(STORED)),
                    reply => self.after_store(reply, 3),
                }
            }

            (opcode::BUILD_TUPLE, Arg::Uint(n)) => {
                let n = count(n)?;
                let range = self.operands(n)?;
                let tuple = if n == 0 {
                    Value::EMPTY_TUPLE
                } else {
                    let tuple = self.heap.alloc_filling(Kind::Tuple, n)?;
                    let items = self.stack.get(range).ok_or(Fault::Corrupt)?;
                    self.heap.fill(tuple, items)?;
                    tuple
                };
                self.replace(n, tuple)
            }
            (opcode::BUILD_LIST, Arg::Uint(n)) => {
                let n = count(n)?;
                let range = self.operands(n)?;
                let items = self.stack.get(range).ok_or(Fault::Corrupt)?;
                let new = list::new_list(&mut self.heap, items)?;
                self.replace(n, new)
            }
            (opcode::BUILD_MAP, Arg::Uint(_)) => {
                // The count is a hint; the dictionary grows as it fills.
                let new = dict::new_dict(&mut self.heap)?;
                self.load(new)
            }
            (opcode::BUILD_SET, Arg::Uint(n)) => {
                let n = count(n)?;
                let range = self.operands(n)?;
                let keys = dict::new_dict(&mut self.heap)?;
                // A frame fills a larger set, and one with an instance: a look
                // through the classes of an item can be long.
                let mut framed = n > SET_AT_ONCE;
                for at in range.clone() {
                    if framed {
                        break;
                    }
                    let item = self.stack.get(at).copied().ok_or(Fault::Corrupt)?;
                    framed = ops::may_need_frame(&self.heap, item)?;
                }
                let mut walked = Value::NULL;
                if framed {
                    // A frame adds them one by one.
                    let items = self.stack.get(range.clone()).ok_or(Fault::Corrupt)?;
                    walked = list::new_list(&mut self.heap, items)?;
                }
                for at in range.filter(|_| !framed) {
                    let item = self.stack.get(at).copied().ok_or(Fault::Corrupt)?;
                    ops::check_key(&mut self.context(), item)?;
                    dict::set(&mut self.heap, keys, item, Value::NONE)?;
                }
                let set = self.heap.alloc(Kind::Set, 1)?;
                if !self.heap.values_mut(set)?.set(0, keys) {
                    return Err(Fault::Corrupt);
                }
                if framed {
                    let fill = Fill {
                        filling: Filling::Add,
                        ..Fill::pairs(walked, set, set)
                    };
                    return self.start_fill(fill, n, After::Next(instruction.len));
                }
                self.replace(n, set)
            }
            (opcode::BUILD_SLICE, Arg::Uint(n)) => {
                let n = count(n)?;
                let range = self.operands(n)?;
                let slice = self.heap.alloc(Kind::Slice, 3)?;
                let parts = self.stack.get(range).ok_or(Fault::Corrupt)?;
                let step = parts.get(2).copied().unwrap_or(Value::NONE);
                let mut values = self.heap.values_mut(slice)?;
                let &[start, stop, ..] = parts else {
                    return Err(Fault::Corrupt);
                };
                if !(values.set(0, start) && values.set(1, stop) && values.set(2, step)) {
                    return Err(Fault::Corrupt);
                }
                self.replace(n, slice)
            }
            (opcode::STORE_MAP, _) => {
                if self.stored()? {
                    return Ok(Flow::Next);
                }
                let (target, value, key) = (self.operand(2)?, self.operand(1)?, self.operand(0)?);
                if self.heap.kind(target)? != Kind::Dict {
                    return Err(Fault::Corrupt);
                }
                let reply = ops::item(&mut self.context(), target, key, Item::Store(value))?;
                match reply {
                    Reply::Keyed(keyed) => self.start_keyed(keyed, 2, After::Resume(STORED)),
                    reply => self.after_store(reply, 2),
                }
            }
            (opcode::STORE_COMP, Arg::Uint(n)) => self.store_comprehension(n),

            (opcode::UNPACK_SEQUENCE, Arg::Uint(n)) => self.unpack(count(n)?),
            (opcode::UNPACK_EX, Arg::Uint(n)) => {
                self.unpack_star(count(n & 0xff)?, count((n >> 8) & 0xff)?)
            }

            (opcode::GET_ITER, _) => {
                if let Some(flow) = self.iter_special()? {
                    return Ok(flow);
                }
                let value = self.operand(0)?;
                let iterator = ops::get_iter(&mut self.context(), value)?;
                self.set_operand(0, iterator)?;
                Ok(Flow::Next)
            }
            (opcode::GET_ITER_STACK, _) => self.get_iter_stack(),
            (opcode::FOR_ITER, Arg::Jump(target)) => self.for_iter(target),
            // Every opcode that the loader lets through is listed here or in
            // `execute`.
            _ => Err(Fault::Corrupt),
        }
    }

    fn pop_jump(&mut self, target: u32, when: bool) -> Result<Flow, Fault> {
        let value = self.operand(0)?;
        if let Some(slots) = special::truth(&mut self.context(), value)? {
            return self.start_special(&slots, 1, After::Resume(0));
        }
        let truth = ops::truth(&mut self.context(), value)?;
        self.drop_operands(1)?;
        Ok(match truth == when {
            true => Flow::Jump(target),
            false => Flow::Next,
        })
    }

    fn jump_or_pop(&mut self, target: u32, when: bool) -> Result<Flow, Fault> {
        // A method that says the truth takes the value along, and leaves it in
        // its place for a jump, and `None` to go on. So the stack is no deeper
        // than the compiler counted.
        let jumps = if self.frame()?.phase == TRUTHED {
            self.frame_mut()?.phase = 0;
            self.operand(0)? != Value::NONE
        } else {
            let value = self.operand(0)?;
            if let Some(mut slots) = special::truth(&mut self.context(), value)? {
                special::keep_if(&mut slots, value, when)?;
                return self.start_special(&slots, 1, After::Resume(TRUTHED));
            }
            ops::truth(&mut self.context(), value)? == when
        };
        if jumps {
            return Ok(Flow::Jump(target));
        }
        self.drop_operands(1)?;
        Ok(Flow::Next)
    }

    /// The frame of a call that a load or a store needs, in place of the
    /// `operands` on top.
    pub(super) fn start_access(
        &mut self,
        invoke: &Invoke,
        operands: usize,
        after: After,
    ) -> Result<Flow, Fault> {
        self.push_operation(object::ACCESS, &invoke.slots(), operands, after)
    }

    /// A method bound to the object that it was taken from.
    pub(super) fn bind(&mut self, method: Value, object: Value) -> Result<Value, Fault> {
        ops::bind(&mut self.heap, method, object)
    }

    /// Whether a frame has done the store of this instruction, and left its
    /// `None`, which goes.
    fn stored(&mut self) -> Result<bool, Fault> {
        if self.frame()?.phase != STORED {
            return Ok(false);
        }
        self.frame_mut()?.phase = 0;
        self.drop_operands(1)?;
        Ok(true)
    }

    /// The end of an instruction that stores: it drops its operands, unless the
    /// container only grew a part of the way.
    fn after_store(&mut self, reply: Reply, pop: usize) -> Result<Flow, Fault> {
        match reply {
            Reply::Value(_) => {
                self.drop_operands(pop)?;
                Ok(Flow::Next)
            }
            _ => Ok(Flow::Stay),
        }
    }

    /// Replaces the top `n` operands with one value and pays for them.
    fn replace(&mut self, n: usize, value: Value) -> Result<Flow, Fault> {
        self.context().charge(n);
        self.drop_operands(n)?;
        self.load(value)
    }

    fn store_comprehension(&mut self, arg: u32) -> Result<Flow, Fault> {
        if self.stored()? {
            return Ok(Flow::Next);
        }
        let target = self.operand(count(arg >> 2)?)?;
        let value = self.operand(0)?;
        match (arg & 3, self.heap.kind(target)?) {
            (0, Kind::List) => {
                let cost = list::growth_cost(&self.heap, target)?;
                self.context().charge(cost);
                list::append(&mut self.heap, target, value)?;
                self.after_store(Reply::Value(Value::NONE), 1)
            }
            (1, Kind::Dict) => {
                // The key is on top.
                let item = Item::Store(self.operand(1)?);
                let reply = ops::item(&mut self.context(), target, value, item)?;
                match reply {
                    Reply::Keyed(keyed) => self.start_keyed(keyed, 2, After::Resume(STORED)),
                    reply => self.after_store(reply, 2),
                }
            }
            (2, Kind::Set) => {
                let keys = types::set_keys(&self.context(), target)?;
                if ops::takes_frame(&mut self.context(), keys, value)? {
                    let keyed = Keyed::new(Access::Store, keys, value, Value::NONE);
                    return self.start_keyed(keyed, 1, After::Resume(STORED));
                }
                let reply = types::store(&mut self.context(), keys, value, Value::NONE)?;
                self.after_store(reply, 1)
            }
            _ => Err(Fault::Corrupt),
        }
    }

    /// The length of the tuple or list that is being unpacked, `None` for any
    /// other value.
    fn unpack_len(&mut self, source: Value) -> Result<Option<usize>, Fault> {
        // A class that says how to walk its instances is walked so.
        if ops::walks_by_method(&mut self.context(), source)? {
            return Ok(None);
        }
        Ok(seq::items(&self.heap, source)?.map(|(_, len)| len))
    }

    /// Item `at` of a tuple or list, which has it.
    fn unpack_item(&self, source: Value, at: usize) -> Result<Value, Fault> {
        match self.heap.kind(source)? {
            Kind::List => list::get(&self.heap, source, at)?.ok_or(Fault::Corrupt),
            _ => self.heap.values(source)?.get(at).ok_or(Fault::Corrupt),
        }
    }

    /// Makes a list of at most `limit` items of an iterable, which takes its
    /// place in the operand `from_top`, and runs the instruction again.
    pub(super) fn collect_into_list(
        &mut self,
        source: Value,
        from_top: usize,
        limit: usize,
    ) -> Result<Flow, Fault> {
        ops::check_iterable(&mut self.context(), source)?;
        let frame = self.frame()?;
        let at = (frame.base as usize + usize::from(frame.sp))
            .checked_sub(from_top + 1)
            .ok_or(Fault::Corrupt)?;
        let number = |n: usize| {
            let n = i32::try_from(n).ok().and_then(Value::int);
            n.ok_or(Fault::Corrupt)
        };
        let slots = [source, number(0)?, Value::NULL, number(at)?, number(limit)?];
        self.push_operation(object::COLLECT, &slots, 0, After::Resume(0))
    }

    /// Makes a `dict` of a mapping, which takes its place in the operand
    /// `from_top`, and runs the instruction again.
    pub(super) fn collect_mapping(
        &mut self,
        source: Value,
        from_top: usize,
    ) -> Result<Flow, Fault> {
        let (method, receiver) = ops::attribute(&mut self.context(), source, names::KEYS)?;
        let method = match receiver.is_null() {
            true => method,
            false => ops::bind(&mut self.heap, method, receiver)?,
        };
        let frame = self.frame()?;
        let at = (frame.base as usize + usize::from(frame.sp))
            .checked_sub(from_top + 1)
            .ok_or(Fault::Corrupt)?;
        let number = |n: usize| {
            let n = i32::try_from(n).ok().and_then(Value::int);
            n.ok_or(Fault::Corrupt)
        };
        let slots = [method, number(0)?, source, number(at)?];
        // `None` for the key: the entries are taken.
        self.set_operand(from_top + 1, Value::NONE)?;
        self.push_operation(object::MAPPING, &slots, 0, After::Resume(0))
    }

    /// Whether `pushed` more operands than now fit the frame.
    pub(super) fn check_room(&self, pushed: usize) -> Result<(), Fault> {
        let frame = self.frame()?;
        if usize::from(frame.sp) + pushed <= usize::from(frame.n_state) {
            Ok(())
        } else {
            Err(Fault::Corrupt)
        }
    }

    /// Replaces a sequence by its `n` items, the first one on top.
    fn unpack(&mut self, n: usize) -> Result<Flow, Fault> {
        let source = self.operand(0)?;
        let Some(len) = self.unpack_len(source)? else {
            // One item more than wanted says that there are too many.
            return self.collect_into_list(source, 0, n.saturating_add(1));
        };
        let short = |n: usize| u32::try_from(n).unwrap_or(u32::MAX);
        if len < n {
            return Err(self.context().raise(Error::TooFewValues(short(len))));
        }
        if len > n {
            return Err(self.context().raise(Error::TooManyValues(short(n))));
        }
        let Some(added) = n.checked_sub(1) else {
            self.drop_operands(1)?;
            return Ok(Flow::Next);
        };
        // Nothing can fail from here on but corrupt bytecode.
        self.check_room(added)?;
        self.context().charge(n);
        for _ in 0..added {
            self.push(Value::NONE)?;
        }
        for at in 0..n {
            let item = self.unpack_item(source, at)?;
            self.set_operand(at, item)?;
        }
        Ok(Flow::Next)
    }

    /// As [`Self::unpack`] with a list of what is left between the first
    /// `left` and the last `right` items.
    fn unpack_star(&mut self, left: usize, right: usize) -> Result<Flow, Fault> {
        let source = self.operand(0)?;
        let Some(len) = self.unpack_len(source)? else {
            return self.collect_into_list(source, 0, Value::INT_MAX as usize);
        };
        let Some(middle) = len.checked_sub(left + right) else {
            let len = u32::try_from(len).unwrap_or(u32::MAX);
            return Err(self.context().raise(Error::TooFewValues(len)));
        };
        let added = left + right;
        self.check_room(added)?;
        self.context().charge(len.saturating_mul(2));
        let rest = list::copy_of(&mut self.heap, source, left, middle)?;
        for _ in 0..added {
            self.push(Value::NONE)?;
        }
        // Operand `at` counts down from the top, which gets the first item.
        for at in 0..left {
            let item = self.unpack_item(source, at)?;
            self.set_operand(at, item)?;
        }
        self.set_operand(left, rest)?;
        for n in 0..right {
            let item = self.unpack_item(source, len - right + n)?;
            self.set_operand(left + 1 + n, item)?;
        }
        Ok(Flow::Next)
    }

    /// Whether `GET_ITER` has nothing to do: an iterator object or a
    /// generator.
    pub(super) fn is_iterator(&self, value: Value) -> Result<bool, Fault> {
        ops::is_iterator(&self.heap, value)
    }

    fn get_iter_stack(&mut self) -> Result<Flow, Fault> {
        if let Some(flow) = self.iter_special()? {
            return Ok(flow);
        }
        let given = self.operand(0)?;
        if let Some(walk) = ops::instance_iterator(&mut self.context(), given)? {
            self.set_operand(0, walk)?;
        }
        // A loop over an instance with a built-in base goes over that.
        let original = self.operand(0)?;
        let value = class::native_part(&self.heap, original)?;
        let zero = Value::int(IN_SLOTS).ok_or(Fault::Corrupt)?;
        let slots = if self.is_iterator(value)? {
            [Value::NULL, value, Value::NULL, Value::NULL]
        } else {
            ops::check_iterable(&mut self.context(), original)?;
            [zero, value, zero, Value::NULL]
        };
        self.check_room(ITER_SLOTS - 1)?;
        let [first, rest @ ..] = slots;
        self.set_operand(0, first)?;
        for slot in rest {
            self.push(slot)?;
        }
        Ok(Flow::Next)
    }

    /// The next item of the iterator in the top four slots, or a jump behind
    /// the loop without them.
    fn for_iter(&mut self, target: u32) -> Result<Flow, Fault> {
        let (first, second, third) = (self.peek(3)?, self.peek(2)?, self.peek(1)?);
        self.peek(0)?;
        // An iterator object, or the slots as `GET_ITER_STACK` fills them.
        let (container, position) = if first.is_null() {
            if !self.is_iterator(second)? {
                return Err(Fault::Corrupt);
            }
            (second, 0)
        } else if first.as_int() == Some(IN_SLOTS) {
            let position = third.as_int().and_then(|n| u32::try_from(n).ok());
            (second, position.ok_or(Fault::Corrupt)?)
        } else {
            return Err(Fault::Corrupt);
        };
        if ops::type_of(&self.context(), container)?.iterate.is_none() {
            return Err(Fault::Corrupt);
        }
        self.check_room(1)?;
        if self.is_resumable(container)? {
            // Its frame tells this instruction what came out of it.
            let sent = Sent::Value(Value::NONE);
            return Ok(match self.resume(container, sent)? {
                true => Flow::Switched,
                false => {
                    self.drop_operands(ITER_SLOTS)?;
                    Flow::Jump(target)
                }
            });
        }
        let Some((item, after)) = ops::next(&mut self.context(), container, position)? else {
            self.drop_operands(ITER_SLOTS)?;
            return Ok(Flow::Jump(target));
        };
        if !first.is_null() {
            let after = i32::try_from(after)
                .ok()
                .and_then(Value::int)
                .ok_or(Fault::Corrupt)?;
            self.set_operand(1, after)?;
        }
        if item.is_null() {
            return Ok(Flow::Stay);
        }
        self.load(item)
    }
}
