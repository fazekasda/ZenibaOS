//! The `IMPORT_*` instructions. `module` has the rules.

use super::Vm;
use super::call::After;
use super::step::Flow;
use crate::attribute::Loaded;
use crate::code::Code;
use crate::{Error, Fault, Value, dict, module, ops};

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

    /// Pushes the name from the module on top. What a program has put into
    /// `sys.modules` may be any value, whose attribute it then is, also one
    /// that a call gives.
    pub(super) fn import_from(&mut self, code: &Code, n: u32, after: u8) -> Result<Flow, Fault> {
        let name = self.name(code, n)?;
        let module = self.operand(0)?;
        if module::is_module(module) {
            return match module::member(&mut self.context(), module, name)? {
                Some(value) => self.load(value),
                None => Err(self.context().raise(Error::CannotImportName(name))),
            };
        }
        match ops::load(&mut self.context(), module, name) {
            Ok(Loaded::Found(mut value, receiver)) => {
                if !receiver.is_null() {
                    value = self.bind(value, receiver)?;
                }
                self.load(value)
            }
            Ok(Loaded::Call(invoke)) => self.start_access(&invoke, 0, After::Next(after)),
            // MicroPython raises `ImportError` for a name that is not there.
            Err(Fault::Raise)
                if matches!(
                    self.error,
                    Some(Error::NoAttribute { .. } | Error::TypeNoAttribute { .. })
                ) =>
            {
                Err(self.context().raise(Error::CannotImportName(name)))
            }
            Err(fault) => Err(fault),
        }
    }

    /// `from module import *`. The names are stored in one step, because a
    /// module is a short table of the firmware. Storing a name again does no
    /// harm, so the instruction can run again after a collection.
    pub(super) fn import_star(&mut self, code: &Code) -> Result<Flow, Fault> {
        let module = self.operand(0)?;
        let locals = self.locals(code)?;
        let mut at = 0;
        while let Some((next, name, value)) = module::public(&mut self.context(), module, at)? {
            at = next;
            let cost = dict::store_cost(&self.heap, locals, name)?;
            self.context().charge(cost);
            dict::set(&mut self.heap, locals, name, value)?;
        }
        self.drop_operands(1)?;
        Ok(Flow::Next)
    }
}
