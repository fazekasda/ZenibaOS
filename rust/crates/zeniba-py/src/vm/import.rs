//! The `IMPORT_*` instructions. `module` has the rules.

use super::Vm;
use super::call::After;
use super::native::{Native, Step};
use super::step::Flow;
use crate::attribute::Loaded;
use crate::code::Code;
use crate::object::{self, Calls, Stepped};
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

    /// `from module import *`, which takes a frame: the names of the module
    /// may go into a long dictionary.
    pub(super) fn import_star(&mut self, code: &Code, length: u8) -> Result<Flow, Fault> {
        let module = self.operand(0)?;
        let at = Value::int(0).ok_or(Fault::Corrupt)?;
        let slots = [module, self.locals(code)?, at];
        self.push_operation(object::IMPORT_STAR, &slots, 1, After::Next(length))
    }
}

// The slots of `import *`.
const MODULE: usize = 0;
const LOCALS: usize = 1;
const AT: usize = 2;

pub(crate) static IMPORT_STAR: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 3,
    step: star,
    catch: None,
    calls: Calls::NEVER,
};

/// Stores one name in each step. A dictionary that grows is rebuilt over
/// several, and then the same name comes again.
fn star(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (module, locals) = (frame.slot(MODULE)?, frame.slot(LOCALS)?);
    let at = frame.slot(AT)?.as_int();
    let at = at.and_then(|n| usize::try_from(n).ok());
    let mut cx = frame.context();
    let Some((next, name, value)) = module::public(&mut cx, module, at.ok_or(Fault::Corrupt)?)?
    else {
        return Ok(Step::Pass);
    };
    let cost = dict::store_cost(cx.heap, locals, name)?;
    cx.charge(cost);
    if dict::set_step(cx.heap, locals, name, value)? {
        let next = i32::try_from(next).ok().and_then(Value::int);
        frame.set_slot(AT, next.ok_or(Fault::Corrupt)?)?;
    }
    Ok(Step::More(0))
}
