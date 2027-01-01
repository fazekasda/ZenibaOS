//! One instruction (`py/vm.c`, MIT, gives the behaviour).
//!
//! An instruction reads its operands where they are, does what may fail, and
//! only then drops them and moves on. So one that ends in [`Fault::NoSpace`]
//! can run again.

use super::Vm;
use super::call::After;
use crate::code::{self, Code};
use crate::heap::Kind;
use crate::opcode::{self, Arg, Instruction};
use crate::{Error, Fault, Value, class, exception, names, object};

/// The phase of a `raise` that waits for the call of its class.
const RAISING: u8 = 1;

/// Where the frame goes after an instruction.
pub(super) enum Flow {
    Next,
    /// To an offset in the bytecode.
    Jump(u32),
    /// The same instruction runs again: its work is not finished.
    Stay,
    /// Another frame is on top, or none. It is where it has to be.
    Switched,
}

impl Vm<'_> {
    pub(super) fn step(&mut self) -> Result<(), Fault> {
        let frame = self.frame()?;
        if frame.code.is_null() {
            return self.native_step();
        }
        let code = code::read(&self.heap, frame.code)?;
        let instruction = opcode::decode(code.bytecode(&self.heap)?, frame.ip as usize)
            .map_err(|_| Fault::Corrupt)?;
        let next = frame.ip + u32::from(instruction.len);
        match self.execute(&code, &instruction)? {
            Flow::Next => self.move_to(next)?,
            Flow::Jump(target) => self.move_to(target)?,
            Flow::Stay | Flow::Switched => {}
        }
        Ok(())
    }

    /// Goes to another instruction, which starts in its first phase.
    fn move_to(&mut self, ip: u32) -> Result<(), Fault> {
        let frame = self.frame_mut()?;
        frame.ip = ip;
        frame.phase = 0;
        Ok(())
    }

    /// Raises an exception that exists already.
    pub(super) fn throw(&mut self, exception: Value) -> Fault {
        self.raised = exception;
        Fault::Raise
    }

    /// `raise object`, as `mp_make_raise_obj` of `py/runtime.c`.
    fn raise_object(&mut self, object: Value) -> Result<Flow, Fault> {
        if exception::is_instance(&self.heap, object)? {
            return Err(self.throw(object));
        }
        if exception::is_exception_type(object) {
            let made = exception::new(&mut self.heap, object, Value::EMPTY_TUPLE)?;
            return Err(self.throw(made));
        }
        Err(self.context().raise(Error::NotException))
    }

    /// `raise` of the operand `from_top`: of a class of the program, or what
    /// [`Self::raise_object`] takes. `operands` are those of the instruction.
    fn raise_operand(&mut self, from_top: usize, operands: usize) -> Result<Flow, Fault> {
        let object = self.operand(from_top)?;
        if !exception::is_instance(&self.heap, object)?
            && !exception::is_exception_type(object)
            && exception::is_raisable_class(&self.heap, object)?
        {
            return self.raise_class(object, operands);
        }
        self.raise_object(object)
    }

    /// `raise` of a class of the program. One with `__new__` or `__init__` is
    /// called, in place of the operands, so that its result has a slot.
    fn raise_class(&mut self, class: Value, operands: usize) -> Result<Flow, Fault> {
        let new = class::lookup(&mut self.context(), class, names::__NEW__)?;
        let init = class::lookup(&mut self.context(), class, names::__INIT__)?;
        if new.is_none() && init.is_none() {
            let made = class::new_instance(&mut self.heap, class)?;
            exception::give_args(&mut self.heap, made, Value::EMPTY_TUPLE)?;
            return Err(self.throw(made));
        }
        let slots = [
            Value::NULL,
            Value::EMPTY_TUPLE,
            Value::NULL,
            class,
            Value::NULL,
        ];
        self.push_operation(object::CONSTRUCT, &slots, operands, After::Resume(RAISING))
    }

    fn execute(&mut self, code: &Code, instruction: &Instruction) -> Result<Flow, Fault> {
        let op = instruction.op;
        match (op, instruction.arg) {
            (opcode::LOAD_CONST_FALSE, _) => self.load(Value::FALSE),
            (opcode::LOAD_CONST_NONE, _) => self.load(Value::NONE),
            (opcode::LOAD_CONST_TRUE, _) => self.load(Value::TRUE),
            (opcode::LOAD_NULL, _) => self.load(Value::NULL),
            (opcode::LOAD_CONST_SMALL_INT | opcode::LOAD_CONST_SMALL_INT_MULTI, Arg::Int(n)) => {
                self.load(Value::int(n).ok_or(Fault::Corrupt)?)
            }
            (opcode::LOAD_CONST_STRING, Arg::Name(n)) => {
                let name = self.name(code, n)?;
                self.load(name)
            }
            (opcode::LOAD_CONST_OBJ, Arg::Constant(n)) => {
                let constants = code::context(&self.heap, code.context)?.constants;
                let value = self.heap.values(constants)?.get(n as usize);
                self.load(value.ok_or(Fault::Corrupt)?)
            }

            (opcode::LOAD_FAST_N | opcode::LOAD_FAST_MULTI, Arg::Local(n)) => {
                let value = self.local(n)?;
                self.load_bound(value)
            }
            (opcode::STORE_FAST_N | opcode::STORE_FAST_MULTI, Arg::Local(n)) => {
                let value = self.operand(0)?;
                self.set_local(n, value)?;
                self.drop_operands(1)?;
                Ok(Flow::Next)
            }
            (opcode::DELETE_FAST, Arg::Local(n)) => {
                if self.local(n)?.is_null() {
                    return Err(self.context().raise(Error::LocalUnbound));
                }
                self.set_local(n, Value::NULL)?;
                Ok(Flow::Next)
            }
            (opcode::LOAD_DEREF, Arg::Local(n)) => {
                let value = self.cell_value(self.cell(n)?)?;
                self.load_bound(value)
            }
            (opcode::STORE_DEREF, Arg::Local(n)) => {
                let (cell, value) = (self.cell(n)?, self.operand(0)?);
                self.set_cell(cell, value)?;
                self.drop_operands(1)?;
                Ok(Flow::Next)
            }
            (opcode::DELETE_DEREF, Arg::Local(n)) => {
                let cell = self.cell(n)?;
                if self.cell_value(cell)?.is_null() {
                    return Err(self.context().raise(Error::LocalUnbound));
                }
                self.set_cell(cell, Value::NULL)?;
                Ok(Flow::Next)
            }

            (
                opcode::LOAD_NAME
                | opcode::LOAD_GLOBAL
                | opcode::STORE_NAME
                | opcode::STORE_GLOBAL
                | opcode::DELETE_NAME
                | opcode::DELETE_GLOBAL,
                Arg::Name(n),
            ) => {
                let name = self.name(code, n)?;
                match op {
                    opcode::LOAD_NAME => self.load_name(code, name),
                    opcode::LOAD_GLOBAL => self.load_global(code, name),
                    opcode::STORE_NAME => self.store_name(code, name, false),
                    opcode::STORE_GLOBAL => self.store_name(code, name, true),
                    opcode::DELETE_NAME => self.delete_name(code, name, false),
                    _ => self.delete_name(code, name, true),
                }
            }

            (opcode::DUP_TOP, _) => {
                let top = self.peek(0)?;
                self.load(top)
            }
            (opcode::DUP_TOP_TWO, _) => {
                let (below, top) = (self.peek(1)?, self.peek(0)?);
                self.push(below)?;
                self.load(top)
            }
            (opcode::POP_TOP, _) => {
                self.drop_operands(1)?;
                Ok(Flow::Next)
            }
            (opcode::ROT_TWO, _) => {
                let (top, below) = (self.peek(0)?, self.peek(1)?);
                self.set_operand(0, below)?;
                self.set_operand(1, top)?;
                Ok(Flow::Next)
            }
            (opcode::ROT_THREE, _) => {
                let (top, second, third) = (self.peek(0)?, self.peek(1)?, self.peek(2)?);
                self.set_operand(0, second)?;
                self.set_operand(1, third)?;
                self.set_operand(2, top)?;
                Ok(Flow::Next)
            }

            (opcode::JUMP, Arg::Jump(target)) => Ok(Flow::Jump(target)),
            (opcode::RETURN_VALUE, _) => self.return_value(),

            (opcode::SETUP_EXCEPT | opcode::SETUP_FINALLY, Arg::Jump(target)) => {
                let depth = usize::from(self.frame()?.sp);
                let finally = op == opcode::SETUP_FINALLY;
                self.push_handler(code.prelude.n_exc_stack, target, depth, finally)?;
                Ok(Flow::Next)
            }
            (opcode::SETUP_WITH, Arg::Jump(target)) => {
                self.setup_with(code.prelude.n_exc_stack, target)
            }
            (opcode::WITH_CLEANUP, _) => self.with_cleanup(),
            (opcode::POP_EXCEPT_JUMP, Arg::Jump(target)) => self.pop_except_jump(target),
            (opcode::END_FINALLY, _) => self.end_finally(),
            (opcode::UNWIND_JUMP, Arg::Jump(target)) => self.unwind_jump(target, instruction.extra),

            (opcode::RAISE_LAST, _) => match self.active_exception()? {
                Some(exception) => Err(self.throw(exception)),
                None => Err(self.context().raise(Error::NoActiveException)),
            },
            // What the call of a class gave is on top, in place of the
            // operands. It has to be an exception already.
            (opcode::RAISE_OBJ | opcode::RAISE_FROM, _) if self.frame()?.phase == RAISING => {
                self.frame_mut()?.phase = 0;
                let made = self.operand(0)?;
                if !exception::is_instance(&self.heap, made)? {
                    return Err(self.context().raise(Error::NotException));
                }
                Err(self.throw(made))
            }
            (opcode::RAISE_OBJ, _) => self.raise_operand(0, 1),
            (opcode::RAISE_FROM, _) => {
                // The cause is ignored, as MicroPython does.
                self.operand(0)?;
                self.raise_operand(1, 2)
            }
            (opcode::YIELD_VALUE, _) => self.yield_value(instruction),
            (opcode::YIELD_FROM, _) => self.yield_from(),
            (opcode::IMPORT_NAME, Arg::Name(n)) => self.import_name(code, n, instruction.len),
            (opcode::IMPORT_FROM, Arg::Name(n)) => self.import_from(code, n, instruction.len),
            (opcode::IMPORT_STAR, _) => self.import_star(code, instruction.len),
            (
                opcode::MAKE_FUNCTION
                | opcode::MAKE_FUNCTION_DEFARGS
                | opcode::MAKE_CLOSURE
                | opcode::MAKE_CLOSURE_DEFARGS,
                Arg::Child(n),
            ) => self.make_function(code, instruction, n),
            (
                opcode::CALL_FUNCTION
                | opcode::CALL_FUNCTION_VAR_KW
                | opcode::CALL_METHOD
                | opcode::CALL_METHOD_VAR_KW,
                Arg::Uint(n),
            ) => self.call(instruction, n),
            _ => self.execute_data(code, instruction),
        }
    }

    /// Pushes a value and goes on.
    pub(super) fn load(&mut self, value: Value) -> Result<Flow, Fault> {
        self.push(value)?;
        Ok(Flow::Next)
    }

    /// As [`Self::load`] for a local or a cell, which can be empty.
    fn load_bound(&mut self, value: Value) -> Result<Flow, Fault> {
        if value.is_null() {
            return Err(self.context().raise(Error::LocalUnbound));
        }
        self.load(value)
    }

    /// The cell in local `n`.
    fn cell(&self, n: u32) -> Result<Value, Fault> {
        let cell = self.local(n)?;
        if self.heap.kind(cell)? == Kind::Cell {
            Ok(cell)
        } else {
            Err(Fault::Corrupt)
        }
    }

    fn cell_value(&self, cell: Value) -> Result<Value, Fault> {
        self.heap.values(cell)?.get(0).ok_or(Fault::Corrupt)
    }

    fn set_cell(&mut self, cell: Value, value: Value) -> Result<(), Fault> {
        if self.heap.values_mut(cell)?.set(0, value) {
            Ok(())
        } else {
            Err(Fault::Corrupt)
        }
    }
}
