//! `globals`, `locals` and `dir`, which ask the VM or walk the tables that
//! hold names.

use super::compare::{read, small};
use super::native::{Native, Step};
use crate::object::{self, Calls, Object, Stepped, static_object};
use crate::{Context, Fault, Value, class, dict, module, names, ops};

pub(crate) static GLOBALS: Stepped = stepped(names::GLOBALS, 0, globals);
pub(crate) static LOCALS: Stepped = stepped(names::LOCALS, 0, locals);
pub(crate) static DIR: Stepped = stepped(names::DIR, 1, dir);

const fn stepped(
    name: Value,
    max: u16,
    step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
) -> Stepped {
    Stepped {
        name,
        owner: Value::NULL,
        min: 0,
        max,
        slots: 12,
        step,
        catch: None,
        calls: Calls::NEVER,
    }
}

fn globals(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(Step::Done(frame.namespaces()?.0))
}

fn locals(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(Step::Done(frame.namespaces()?.1))
}

/// What is called and its argument.
const CALLED: usize = 0;
const ARGUMENT: usize = 1;
/// The value that is looked at, `NULL` for the local names.
const OBJECT: usize = 2;
/// A dictionary whose keys are the names found so far.
const NAMES: usize = 3;
/// The table that is read, and the place in it.
const TABLE: usize = 4;
const PLACE: usize = 5;

/// The names that one step takes.
const PER_STEP: usize = 32;

/// One table of names.
enum Table {
    Dict(Value),
    Members(&'static [(Value, Value)]),
    Module(Value),
    One(Value),
    Nothing,
}

/// Table `at` of those that name what `object` has, `None` past the last one.
/// The order of a class is read again for each, so a change of the class only
/// changes what is found.
fn table(cx: &mut Context<'_, '_>, object: Value, at: usize) -> Result<Option<Table>, Fault> {
    let instance = class::is_instance(cx.heap, object)?;
    if instance || class::is_class(cx.heap, object)? {
        let class = match instance {
            true => class::of(cx.heap, object)?,
            false => object,
        };
        let entries = match class.is_reference() {
            true => class::order_len(cx.heap, class)?,
            false => 0,
        };
        return Ok(match at {
            0 if instance => {
                let members = class::members(cx.heap, object)?;
                Some(match members.is_null() {
                    true => Table::Nothing,
                    false => Table::Dict(members),
                })
            }
            0 => Some(Table::Nothing),
            n if n <= entries => {
                let entry = class::order_entry(cx.heap, class, n - 1)?;
                Some(match static_object(entry) {
                    Some(Object::Type(kind)) => Table::Members(kind.members),
                    _ => Table::Dict(class::namespace(cx.heap, entry)?),
                })
            }
            n => common(n - entries - 1, instance),
        });
    }
    if module::is_module(object) {
        return Ok((at == 0).then_some(Table::Module(object)));
    }
    let kind = match static_object(object) {
        Some(Object::Type(kind)) => kind,
        _ => ops::type_of(cx, object)?,
    };
    Ok(match at {
        0 => Some(Table::Members(kind.members)),
        n => common(
            n - 1,
            !matches!(static_object(object), Some(Object::Type(_))),
        ),
    })
}

/// What every object and every type has.
fn common(at: usize, instance: bool) -> Option<Table> {
    match at {
        0 => Some(Table::Members(ops::types::OBJECT.members)),
        1 => Some(Table::One(names::__CLASS__)),
        2 if !instance => Some(Table::One(names::__NAME__)),
        _ => None,
    }
}

/// Puts `name` among the names. `false` if the step has to run again.
fn add(frame: &mut Native<'_, '_>, name: Value) -> Result<bool, Fault> {
    let found = frame.slot(NAMES)?;
    dict::set_step(frame.context().heap, found, name, Value::NONE)
}

fn dir(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            // Without an argument there is no slot yet.
            while frame.len()? <= PLACE {
                frame.push(Value::NULL)?;
            }
            let object = frame.slot(0)?;
            let found = dict::new_dict(frame.context().heap)?;
            frame.set_slot(OBJECT, object)?;
            frame.set_slot(NAMES, found)?;
            frame.set_slot(TABLE, small(0)?)?;
            frame.set_slot(PLACE, small(0)?)?;
            Step::More(1)
        }
        1 => {
            let object = frame.slot(OBJECT)?;
            if !object.is_null() && class::is_instance(frame.context().heap, object)? {
                let own = class::special(&mut frame.context(), object, names::__DIR__)?;
                if let Some((function, receiver)) = own {
                    frame.set_slot(CALLED, function)?;
                    frame.set_slot(ARGUMENT, receiver)?;
                    let arguments = usize::from(!receiver.is_null());
                    frame.set_slot(PLACE, small(arguments)?)?;
                    return Ok(Step::More(3));
                }
            }
            Step::More(2)
        }
        2 => {
            let object = frame.slot(OBJECT)?;
            let at = read(frame.slot(TABLE)?)?;
            let place = read(frame.slot(PLACE)?)?;
            let table = match object.is_null() {
                true => {
                    let locals = frame.namespaces()?.1;
                    (at == 0).then_some(Table::Dict(locals))
                }
                false => table(&mut frame.context(), object, at)?,
            };
            let Some(table) = table else {
                frame.set_slot(CALLED, object::LIST_TYPE)?;
                let found = frame.slot(NAMES)?;
                frame.set_slot(ARGUMENT, found)?;
                return Ok(Step::More(4));
            };
            // Where to go on in this table, `None` when it is read.
            let next = match table {
                Table::Dict(dictionary) => {
                    let end = place.saturating_add(PER_STEP);
                    let mut place = place;
                    while let Some((after, key, _)) =
                        dict::next_entry_before(frame.context().heap, dictionary, place, end)?
                    {
                        if !add(frame, key)? {
                            return Ok(Step::More(2));
                        }
                        place = after;
                    }
                    frame.context().charge(PER_STEP);
                    (end < dict::used(frame.context().heap, dictionary)?).then_some(end)
                }
                Table::Members(members) => {
                    for &(name, _) in members.iter().skip(place).take(PER_STEP) {
                        if !add(frame, name)? {
                            return Ok(Step::More(2));
                        }
                    }
                    let end = place.saturating_add(PER_STEP);
                    (end < members.len()).then_some(end)
                }
                Table::Module(value) => {
                    let mut at = place;
                    let end = place.saturating_add(PER_STEP);
                    let mut more = true;
                    while at < end {
                        let name = module::member_name(frame.context().modules, value, at);
                        let Some(name) = name else {
                            more = false;
                            break;
                        };
                        if !add(frame, name)? {
                            return Ok(Step::More(2));
                        }
                        at += 1;
                    }
                    more.then_some(end)
                }
                Table::One(name) => {
                    if !add(frame, name)? {
                        return Ok(Step::More(2));
                    }
                    None
                }
                Table::Nothing => None,
            };
            match next {
                Some(place) => frame.set_slot(PLACE, small(place)?)?,
                None => {
                    frame.set_slot(PLACE, small(0)?)?;
                    frame.set_slot(TABLE, small(at + 1)?)?;
                }
            }
            Step::More(2)
        }
        3 => Step::Call {
            arguments: read(frame.slot(PLACE)?)?,
            then: 5,
        },
        4 => Step::Call {
            arguments: 1,
            then: 5,
        },
        _ => Step::Done(frame.top()?),
    })
}
