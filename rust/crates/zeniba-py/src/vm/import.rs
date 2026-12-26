//! The `IMPORT_*` instructions. `module` has the rules.

use super::Vm;
use super::step::Flow;
use crate::code::Code;
use crate::{Error, Fault, Value, dict, module};

impl Vm<'_> {
    /// Operands: the level of a relative import below, and the names that
    /// `from` asks for, or `None`, on top. Both give way to the module.
    pub(super) fn import_name(&mut self, code: &Code, n: u32) -> Result<Flow, Fault> {
        let name = self.name(code, n)?;
        let (level, from) = (self.operand(1)?, self.operand(0)?);
        let level = level.as_int().ok_or(Fault::Corrupt)?;
        // A relative import needs a package, which only a file can be.
        if level != 0 {
            return module::not_built_in(&mut self.context());
        }
        let module = module::import(&mut self.context(), name, from != Value::NONE)?;
        self.drop_operands(1)?;
        self.set_operand(0, module)?;
        Ok(Flow::Next)
    }

    /// Pushes the name from the module on top.
    pub(super) fn import_from(&mut self, code: &Code, n: u32) -> Result<Flow, Fault> {
        let name = self.name(code, n)?;
        let module = self.operand(0)?;
        match module::member(&mut self.context(), module, name)? {
            Some(value) => self.load(value),
            None => Err(self.context().raise(Error::CannotImportName(name))),
        }
    }

    /// `from module import *`. The names are stored in one step, because a
    /// module is a short table of the firmware. Storing a name again does no
    /// harm, so the instruction can run again after a collection.
    pub(super) fn import_star(&mut self, code: &Code) -> Result<Flow, Fault> {
        let module = self.operand(0)?;
        let locals = self.locals(code)?;
        for n in 0.. {
            let Some((name, value)) = module::public(&mut self.context(), module, n)? else {
                break;
            };
            let cost = dict::store_cost(&self.heap, locals, name)?;
            self.context().charge(cost);
            dict::set(&mut self.heap, locals, name, value)?;
        }
        self.drop_operands(1)?;
        Ok(Flow::Next)
    }
}
