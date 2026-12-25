//! Loading, storing and deleting names.

use super::Vm;
use super::step::Flow;
use crate::code::{self, Code};
use crate::{Error, Fault, Value, builtins, dict};

/// Fuel for a store that has only moved a part of a dictionary that grows.
pub(super) const GROW_FUEL: u32 = 32;

impl Vm<'_> {
    /// Name `n` of the module of this code.
    pub(super) fn name(&self, code: &Code, n: u32) -> Result<Value, Fault> {
        let names = code::context(&self.heap, code.context)?.names;
        let name = self.heap.values(names)?.get(n as usize);
        name.filter(|name| !name.is_null()).ok_or(Fault::Corrupt)
    }

    fn globals(&self, code: &Code) -> Result<Value, Fault> {
        Ok(code::context(&self.heap, code.context)?.globals)
    }

    /// Where `STORE_NAME` stores: the namespace of a class body, else the
    /// globals.
    fn locals(&self, code: &Code) -> Result<Value, Fault> {
        match self.frame()?.locals {
            Value::NULL => self.globals(code),
            locals => Ok(locals),
        }
    }

    pub(super) fn load_global(&mut self, code: &Code, name: Value) -> Result<Flow, Fault> {
        let value =
            dict::get(&self.heap, self.globals(code)?, name)?.or_else(|| builtins::lookup(name));
        let Some(value) = value else {
            return Err(self.context().raise(Error::NameNotDefined(name)));
        };
        self.push(value)?;
        Ok(Flow::Next)
    }

    pub(super) fn load_name(&mut self, code: &Code, name: Value) -> Result<Flow, Fault> {
        let locals = self.locals(code)?;
        if locals != self.globals(code)?
            && let Some(value) = dict::get(&self.heap, locals, name)?
        {
            self.push(value)?;
            return Ok(Flow::Next);
        }
        self.load_global(code, name)
    }

    /// Stores the top operand. A dictionary that grows takes several runs of
    /// the instruction.
    pub(super) fn store_name(
        &mut self,
        code: &Code,
        name: Value,
        global: bool,
    ) -> Result<Flow, Fault> {
        let value = self.operand(0)?;
        let dict = match global {
            true => self.globals(code)?,
            false => self.locals(code)?,
        };
        self.dict_store(dict, name, value, 1)
    }

    /// Stores under a key that needs no Python code and drops `pop` operands.
    pub(super) fn dict_store(
        &mut self,
        dict: Value,
        key: Value,
        value: Value,
        pop: usize,
    ) -> Result<Flow, Fault> {
        let cost = dict::rebuild_cost(&self.heap, dict)?;
        self.context().charge(cost);
        if !dict::set_step(&mut self.heap, dict, key, value)? {
            self.fuel = self.fuel.saturating_sub(GROW_FUEL);
            return Ok(Flow::Stay);
        }
        self.drop_operands(pop)?;
        Ok(Flow::Next)
    }

    pub(super) fn delete_name(
        &mut self,
        code: &Code,
        name: Value,
        global: bool,
    ) -> Result<Flow, Fault> {
        let dict = match global {
            true => self.globals(code)?,
            false => self.locals(code)?,
        };
        let cost = dict::rebuild_cost(&self.heap, dict)?;
        self.context().charge(cost);
        // MicroPython raises `KeyError` here too, not `NameError`.
        if !dict::delete(&mut self.heap, dict, name)? {
            return Err(self.context().raise(Error::Key(name)));
        }
        Ok(Flow::Next)
    }
}
