//! `globals`, `locals` and `dir`, which ask the VM or walk the tables that
//! hold names.

use super::compare::{read, small};
use super::native::{Native, Step};
use crate::object::{self, Calls, Object, Stepped, static_object};
use crate::string;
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

/// The words of keys that one step hashes, after which it ends. A single key
/// can have more.
const HASHED_PER_STEP: usize = 4096;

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
            // Only a class of the program is a block, and `object()` is an
            // instance of no such class.
            n if n == entries + 1 => Some(match class.is_reference() {
                true => Table::One(names::__DICT__),
                false => Table::Nothing,
            }),
            n => common(n - entries - 2, instance),
        });
    }
    if module::is_module(object) {
        return Ok(match at {
            0 => Some(Table::Module(object)),
            1 => Some(Table::One(names::__CLASS__)),
            2 => Some(Table::One(names::__NAME__)),
            _ => None,
        });
    }
    // A module that was imported from a file has its globals.
    if let Some(globals) = module::globals_of(cx.heap, object)? {
        return Ok(match at {
            0 => Some(Table::Dict(globals)),
            1 => Some(Table::One(names::__CLASS__)),
            2 => Some(Table::One(names::__DICT__)),
            _ => None,
        });
    }
    let at = match ops::types::has_function_names(cx, object)? {
        true => match at {
            0 => return Ok(Some(Table::One(names::__NAME__))),
            1 => return Ok(Some(Table::One(names::__GLOBALS__))),
            n => n - 2,
        },
        false => at,
    };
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

/// Puts `name` among the names and gives the words that it hashed. `None` if
/// the step has to run again: the place in the table is then still that of
/// `name`, as the caller records it after each name that is in.
///
/// A key that cannot be hashed here, such as a tuple in the globals, is added
/// without a search. Only `dir()` lists such a key, and it reads one table.
fn add(frame: &mut Native<'_, '_>, name: Value) -> Result<Option<usize>, Fault> {
    let found = frame.slot(NAMES)?;
    let mut context = frame.context();
    // As for a new key, since a piece of a rebuild is done whatever the name.
    let cost = dict::store_cost(context.heap, found, Value::NONE)?;
    context.charge(cost);
    // Room first, so that no rebuild is ever completed in one go.
    if !dict::reserve_step(context.heap, found)? {
        return Ok(None);
    }
    // Hashing reads all of the text of a key, so it is done once.
    let len = match string::text(context.heap, name)? {
        Some(string::Text::Str(text)) => text.len(),
        Some(string::Text::Bytes(bytes)) => bytes.len(),
        None => 0,
    };
    context.charge(len / 4);
    let heap = context.heap;
    let hash = match dict::direct_hash(heap, name)? {
        Some(hash) if dict::get_hashed(heap, found, name, hash)?.is_some() => {
            return Ok(Some(len / 4));
        }
        Some(hash) => hash,
        None => name.bits() & string::HASH_MASK,
    };
    if !dict::insert_new(heap, found, name, hash, Value::NONE)? {
        return Err(Fault::Corrupt);
    }
    Ok(Some(len / 4))
}

/// `dir` of a value lists only the names that are a `str`, as MicroPython
/// looks for names that are interned. Without a value it lists every key.
fn listed(frame: &mut Native<'_, '_>, name: Value) -> Result<bool, Fault> {
    if frame.slot(OBJECT)?.is_null() {
        return Ok(true);
    }
    let text = string::text(frame.context().heap, name)?;
    Ok(matches!(text, Some(string::Text::Str(_))))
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
                    let mut hashed: usize = 0;
                    loop {
                        let mut context = frame.context();
                        let left = end.saturating_sub(place);
                        let (found, read) =
                            dict::next_entry_within(context.heap, dictionary, place, left)?;
                        context.charge(read);
                        let (after, key) = match found {
                            dict::Stretch::Entry(after, key, _) => (after, key),
                            dict::Stretch::More(after) => break Some(after),
                            dict::Stretch::End => break None,
                        };
                        if listed(frame, key)? {
                            let Some(words) = add(frame, key)? else {
                                return Ok(Step::More(2));
                            };
                            hashed = hashed.saturating_add(words);
                        }
                        place = after;
                        frame.set_slot(PLACE, small(place)?)?;
                        if hashed >= HASHED_PER_STEP {
                            break Some(place);
                        }
                    }
                }
                Table::Members(members) => {
                    let end = place.saturating_add(PER_STEP).min(members.len());
                    for at in place..end {
                        let &(name, _) = members.get(at).ok_or(Fault::Corrupt)?;
                        // The names of the tables of the VM are short.
                        if add(frame, name)?.is_none() {
                            return Ok(Step::More(2));
                        }
                        frame.set_slot(PLACE, small(at + 1)?)?;
                    }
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
                        if add(frame, name)?.is_none() {
                            return Ok(Step::More(2));
                        }
                        at += 1;
                        frame.set_slot(PLACE, small(at)?)?;
                    }
                    more.then_some(end)
                }
                Table::One(name) => {
                    if add(frame, name)?.is_none() {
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
