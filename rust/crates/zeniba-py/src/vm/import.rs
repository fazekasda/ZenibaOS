//! The `IMPORT_*` instructions. `module` has the rules.

use super::Vm;
use super::call::After;
use super::native::{Native, Step};
use super::step::Flow;
use crate::attribute::Loaded;
use crate::code::Code;
use crate::heap::Kind;
use crate::names::find_static;
use crate::object::{self, Calls, Stepped};
use crate::string::{self, Text};
use crate::{Error, Fault, Value, class, dict, exception, list, module, names, ops};

/// The longest name of a module.
const MAX_NAME: usize = 255;

impl Vm<'_> {
    /// Operands: the level of a relative import below, and the names that
    /// `from` asks for, or `None`, on top. Both give way to the module.
    pub(super) fn import_name(&mut self, code: &Code, n: u32, length: u8) -> Result<Flow, Fault> {
        let name = self.name(code, n)?;
        let (level, from) = (self.operand(1)?, self.operand(0)?);
        let level = level.as_int().ok_or(Fault::Corrupt)?;
        let found = match level {
            0 => module::import(&mut self.context(), name, from != Value::NONE)?,
            _ => None,
        };
        let found = match found {
            None if name == names::__MAIN__ && level == 0 => Some(self.main_module()?),
            found => found,
        };
        let Some(module) = found else {
            // A file has to be looked for, in a frame of its own.
            let level = Value::int(level).ok_or(Fault::Corrupt)?;
            let slots = [name, Value::NONE, Value::NONE, from, level];
            return self.push_operation(object::IMPORT, &slots, 2, After::Next(length));
        };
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
        if let Some(flow) = self.import_submodule(module, name, after)? {
            return Ok(flow);
        }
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

    /// `from package import name` of a submodule that is not loaded: the
    /// import of `package.name`, as `mp_import_from`. `None` if the module has
    /// the attribute or is no package.
    fn import_submodule(
        &mut self,
        module: Value,
        name: Value,
        length: u8,
    ) -> Result<Option<Flow>, Fault> {
        let Some(globals) = module::globals_of(&self.heap, module)? else {
            return Ok(None);
        };
        // What every module has, and what is not in its globals.
        if [names::__DICT__, names::__CLASS__].contains(&name)
            || dict::get(&self.heap, globals, name)?.is_some()
            || dict::get(&self.heap, globals, names::__GETATTR__)?.is_some()
            || dict::get(&self.heap, globals, names::__PATH__)?.is_none()
        {
            return Ok(None);
        }
        let Some(package) = dict::get(&self.heap, globals, names::__NAME__)? else {
            return Ok(None);
        };
        let Some(Text::Str(package)) = string::text(&self.heap, package)? else {
            return Ok(None);
        };
        let part = string::str_bytes(&self.heap, name)?;
        let mut full = [0; MAX_NAME];
        let len = package.len() + 1 + part.len();
        let Some(room) = full.get_mut(..len) else {
            return Err(self.context().raise(Error::NameTooLong));
        };
        let (before, after) = room
            .split_at_mut_checked(package.len())
            .ok_or(Fault::Corrupt)?;
        before.copy_from_slice(package);
        let (dot, rest) = after.split_first_mut().ok_or(Fault::Corrupt)?;
        *dot = b'.';
        rest.copy_from_slice(part);
        let full = string::new_str(&mut self.heap, room)?.ok_or(Fault::Corrupt)?;
        let level = Value::int(0).ok_or(Fault::Corrupt)?;
        // Anything but `None` asks for the last module of the name.
        let slots = [full, Value::NONE, Value::NONE, Value::TRUE, level];
        self.push_operation(object::IMPORT, &slots, 0, After::Next(length))
            .map(Some)
    }

    /// `from module import *`, which takes a frame: the names of the module
    /// may go into a long dictionary.
    pub(super) fn import_star(&mut self, code: &Code, length: u8) -> Result<Flow, Fault> {
        let module = self.operand(0)?;
        let locals = self.locals(code)?;
        let at = Value::int(0).ok_or(Fault::Corrupt)?;
        let mut slots = [Value::NULL; STAR_SLOTS];
        for (slot, value) in [(MODULE, module), (LOCALS, locals), (AT, at)] {
            *slots.get_mut(slot).ok_or(Fault::Corrupt)? = value;
        }
        self.push_operation(object::IMPORT_STAR, &slots, 1, After::Next(length))
    }
}

// The slots of `import *`. The first ones are for the call of `getattr`.
const MODULE: usize = 3;
const LOCALS: usize = 4;
const AT: usize = 5;
/// The dictionary of the module, or its `__all__`.
const SOURCE: usize = 6;
/// The name that `__all__` gives, and its value.
const NAME: usize = 7;
const VALUE: usize = 8;
const STAR_SLOTS: usize = 9;
/// Entries of a dictionary that one step goes over.
const SCAN: usize = 64;

pub(crate) static IMPORT_STAR: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 0,
    max: 0,
    // More for the copies of `getattr` and its three arguments.
    slots: STAR_SLOTS as u16 + 4,
    step: star,
    catch: None,
    calls: Calls::NEVER,
};

fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn position(frame: &Native<'_, '_>) -> Result<usize, Fault> {
    let at = frame.slot(AT)?.as_int();
    at.and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

/// Stores `value` under `name` among the locals. `false` if the dictionary is
/// growing, and the step comes again.
fn bind(frame: &mut Native<'_, '_>, name: Value, value: Value) -> Result<bool, Fault> {
    let locals = frame.slot(LOCALS)?;
    let mut cx = frame.context();
    let cost = dict::store_cost(cx.heap, locals, name)?;
    cx.charge(cost);
    dict::set_step(cx.heap, locals, name, value)
}

/// The attribute of a value that is no built-in module, if it needs no call.
fn attribute(frame: &mut Native<'_, '_>, name: Value) -> Result<Option<Value>, Fault> {
    let module = frame.slot(MODULE)?;
    let mut cx = frame.context();
    if let Some(globals) = module::globals_of(cx.heap, module)? {
        // `__getattr__` is not asked for `__all__` or `__dict__`.
        return match name == names::__DICT__ {
            true => Ok(Some(globals)),
            false => dict::get(cx.heap, globals, name),
        };
    }
    match ops::load(&mut cx, module, name) {
        Ok(Loaded::Found(value, receiver)) if receiver.is_null() => Ok(Some(value)),
        Ok(_) => Ok(None),
        Err(Fault::Raise) if cx.pending_is_missing() => {
            cx.forget_error();
            Ok(None)
        }
        Err(fault) => Err(fault),
    }
}

// Steps: 0 what there is, 1 a name of a built-in module, 2 one of the
// dictionary, 3 the next of `__all__`, 4 its value, 5 it is stored, 6 what
// `__getattr__` gave for `__all__`, 7 the dictionary.
fn star(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let module = frame.slot(MODULE)?;
            if module::is_module(module) {
                return Ok(Step::More(1));
            }
            if let Some(all) = attribute(frame, names::__ALL__)? {
                frame.set_slot(SOURCE, all)?;
                return Ok(Step::More(3));
            }
            // `__getattr__` of a module is asked, and only `AttributeError` of
            // it counts as no `__all__`: the module stands for that.
            let cx = frame.context();
            let getter = match module::globals_of(cx.heap, module)? {
                Some(globals) => dict::get(cx.heap, globals, names::__GETATTR__)?,
                None => None,
            };
            if getter.is_some() {
                frame.set_slot(0, object::GETATTR)?;
                frame.set_slot(1, module)?;
                frame.set_slot(2, names::__ALL__)?;
                frame.set_slot(3, module)?;
                return Ok(Step::Call {
                    arguments: 3,
                    then: 6,
                });
            }
            Step::More(7)
        }
        6 => {
            let all = frame.top()?;
            frame.pop()?;
            if all == frame.slot(MODULE)? {
                return Ok(Step::More(7));
            }
            frame.set_slot(SOURCE, all)?;
            Step::More(3)
        }
        7 => {
            let Some(names) = attribute(frame, names::__DICT__)? else {
                let module = frame.slot(MODULE)?;
                let mut cx = frame.context();
                let class = ops::type_name(&cx, module)?;
                let name = names::__DICT__;
                return Err(cx.raise(Error::NoAttribute { class, name }));
            };
            let cx = frame.context();
            if !(names.is_reference() && cx.heap.kind(names)? == Kind::Dict) {
                let error = exception::new(cx.heap, object::TYPE_ERROR, Value::EMPTY_TUPLE)?;
                return Err(frame.throw(error));
            }
            frame.set_slot(SOURCE, names)?;
            Step::More(2)
        }
        1 => {
            let module = frame.slot(MODULE)?;
            let at = position(frame)?;
            let mut cx = frame.context();
            let Some((next, name, value)) = module::public(&mut cx, module, at)? else {
                return Ok(Step::Pass);
            };
            if bind(frame, name, value)? {
                frame.set_slot(AT, small(next)?)?;
            }
            Step::More(1)
        }
        2 => {
            let (names, mut at) = (frame.slot(SOURCE)?, position(frame)?);
            // One allowance for the entries that this step looks at, deleted
            // ones too.
            let mut left = SCAN;
            while left > 0 {
                let mut cx = frame.context();
                cx.charge(8);
                let (found, read) = dict::next_entry_within(cx.heap, names, at, left)?;
                cx.charge(read);
                let (next, name, value) = match found {
                    dict::Stretch::Entry(next, name, value) => (next, name, value),
                    dict::Stretch::More(next) => {
                        at = next;
                        break;
                    }
                    dict::Stretch::End => return Ok(Step::Pass),
                };
                left = left.saturating_sub(next - at);
                let public = match string::text(cx.heap, name)? {
                    Some(Text::Str(text)) => !text.starts_with(b"_"),
                    _ => false,
                };
                if public && !bind(frame, name, value)? {
                    break;
                }
                at = next;
            }
            frame.set_slot(AT, small(at)?)?;
            Step::More(2)
        }
        3 => {
            let (all, at) = (frame.slot(SOURCE)?, position(frame)?);
            let mut cx = frame.context();
            cx.charge(16);
            let items = class::native_part(cx.heap, all)?;
            let kind = match items.is_reference() {
                true => Some(cx.heap.kind(items)?),
                false => None,
            };
            let item = match kind {
                Some(Kind::List) => list::get(cx.heap, items, at)?,
                Some(Kind::Tuple) => cx.heap.values(items)?.get(at),
                _ if items == Value::EMPTY_TUPLE => None,
                _ => {
                    let class = ops::type_name(&cx, items)?;
                    return Err(cx.raise(Error::NotTupleOrList(class)));
                }
            };
            let Some(item) = item else {
                return Ok(Step::Pass);
            };
            let Some(Text::Str(text)) = string::text(cx.heap, item)? else {
                let class = ops::type_name(&cx, item)?;
                return Err(cx.raise(Error::NotStr(class)));
            };
            let mut buffer = [0; MAX_NAME];
            let Some(room) = buffer.get_mut(..text.len()) else {
                return Err(cx.raise(Error::NameTooLong));
            };
            room.copy_from_slice(text);
            let name = match find_static(room) {
                Some(name) => name,
                None => cx
                    .names
                    .intern(cx.heap, room)?
                    .map_err(|_| Fault::Corrupt)?,
            };
            let module = frame.slot(MODULE)?;
            frame.set_slot(NAME, name)?;
            frame.set_slot(0, object::GETATTR)?;
            frame.set_slot(1, module)?;
            frame.set_slot(2, name)?;
            Step::Call {
                arguments: 2,
                then: 4,
            }
        }
        4 => {
            let value = frame.top()?;
            frame.set_slot(VALUE, value)?;
            frame.pop()?;
            Step::More(5)
        }
        5 => {
            let (name, value) = (frame.slot(NAME)?, frame.slot(VALUE)?);
            if !bind(frame, name, value)? {
                return Ok(Step::More(5));
            }
            let at = position(frame)?;
            frame.set_slot(AT, small(at + 1)?)?;
            Step::More(3)
        }
        _ => return Err(Fault::Corrupt),
    })
}
