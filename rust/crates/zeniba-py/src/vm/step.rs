//! One instruction (`py/vm.c`, MIT, gives the behaviour).
//!
//! An instruction reads its operands where they are, does what may fail, and
//! only then drops them and moves on. So one that ends in [`Fault::NoSpace`]
//! can run again.

use super::Vm;
use crate::code::{self, Code};
use crate::heap::Kind;
use crate::opcode::{self, Arg, Instruction};
use crate::{Error, Fault, Later, Value};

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
        let code = code::read(&self.heap, frame.code)?;
        let instruction = opcode::decode(code.bytecode(&self.heap)?, frame.ip as usize)
            .map_err(|_| Fault::Corrupt)?;
        let next = frame.ip + u32::from(instruction.len);
        match self.execute(&code, &instruction)? {
            Flow::Next => self.frame_mut()?.ip = next,
            Flow::Jump(target) => self.frame_mut()?.ip = target,
            Flow::Stay | Flow::Switched => {}
        }
        Ok(())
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

            (opcode::YIELD_VALUE | opcode::YIELD_FROM, _) => self.later(Later::Rs11d),
            (
                opcode::SETUP_WITH
                | opcode::SETUP_EXCEPT
                | opcode::SETUP_FINALLY
                | opcode::POP_EXCEPT_JUMP
                | opcode::END_FINALLY
                | opcode::WITH_CLEANUP
                | opcode::UNWIND_JUMP
                | opcode::RAISE_LAST
                | opcode::RAISE_OBJ
                | opcode::RAISE_FROM,
                _,
            ) => self.later(Later::Rs11c),
            (opcode::IMPORT_NAME | opcode::IMPORT_FROM | opcode::IMPORT_STAR, _) => {
                self.later(Later::Rs32)
            }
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

    fn later(&mut self, part: Later) -> Result<Flow, Fault> {
        Err(self.context().raise(Error::NotImplemented(part)))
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

    fn return_value(&mut self) -> Result<Flow, Fault> {
        let value = self.operand(0)?;
        self.pop_frame()?;
        if self.depth == 0 {
            self.state = super::State::Finished;
        } else {
            self.push(value)?;
        }
        Ok(Flow::Switched)
    }
}
