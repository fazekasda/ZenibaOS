//! The frames that run Python to make a class or an instance:
//! `__build_class__` (`py/modbuiltins.c`) and the call of a class with
//! `__new__` or `__init__` (`py/objtype.c`).

// The order of the calls and their checks follow these two files.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtype.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

use super::native::{Native, Step};
use crate::heap::Kind;
use crate::object::{Calls, Stepped};
use crate::{Error, Fault, Value, attribute, class, dict, exception, list, names, object, ops};

/// `__build_class__`. Slots: the function of the class body, the name, the
/// tuple of bases and the namespace.
pub(crate) static BUILD_CLASS: Stepped = Stepped {
    name: names::__BUILD_CLASS__,
    owner: Value::NULL,
    min: 2,
    max: u16::MAX,
    // The body, the name, the bases and the namespace, a call of
    // `__set_name__` and its result.
    slots: 7,
    step: build_class,
    catch: None,
    calls: Calls::NEVER,
};

fn build_class(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => {
            let namespace = crate::dict::new_dict(frame.context().heap)?;
            frame.set_slot(3, namespace)?;
            Step::More(1)
        }
        // The body stores its names in the namespace.
        1 => Step::Body { then: 2 },
        2 => {
            let cell = frame.top()?;
            let (name, bases, namespace) = (frame.slot(1)?, frame.slot(2)?, frame.slot(3)?);
            let mut cx = frame.context();
            let made = class::new(&mut cx, name, bases, namespace)?;
            // The body returns the cell of `__class__` for `super`, else `None`.
            if cell != Value::NONE {
                if !cell.is_reference() || cx.heap.kind(cell)? != Kind::Cell {
                    return Err(Fault::Corrupt);
                }
                if !cx.heap.values_mut(cell)?.set(0, made) {
                    return Err(Fault::Corrupt);
                }
            }
            frame.set_slot(0, object::SET_NAMES)?;
            frame.set_slot(1, made)?;
            // The call is a step of its own, so one that finds no room does
            // not make the class again.
            Step::More(3)
        }
        3 => Step::Call {
            arguments: 1,
            then: 4,
        },
        // What `__set_name__` calls leave behind them is the class.
        _ => Step::Done(frame.top()?),
    })
}

/// The calls of `__set_name__` of a class that was just made. All are
/// collected first, so that a call that changes the namespace changes no call.
/// Slots: a function and its arguments for a call, the class, the position in
/// the namespace and then in the list, and the list of calls.
pub(crate) static SET_NAMES: Stepped = Stepped {
    name: Value::NULL,
    owner: Value::NULL,
    min: 1,
    max: 1,
    // With room for a copy of the function and its arguments and the result.
    slots: SET_SLOTS as u16 + 5,
    step: set_names,
    catch: None,
    calls: Calls::NEVER,
};

const SET_CLASS: usize = 4;
const POSITION: usize = 5;
const CALLS: usize = 6;
const SET_SLOTS: usize = 7;
/// The names of a namespace that one step looks at. Each can take a look-up in
/// 64 classes, which is 1,024 words.
const NAMES_PER_STEP: usize = 3;
/// The price of one name, apart from the look-up in the classes.
const NAME_WORDS: usize = 16;
/// The entries of a namespace that one step goes over, deleted ones included.
const SCAN_PER_STEP: usize = 128;
/// The price of one entry that is gone over, in words.
const ENTRY_WORDS: usize = 3;

fn set_names(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let zero = Value::int(0).ok_or(Fault::Corrupt)?;
    Ok(match frame.step()? {
        0 => {
            let class = frame.slot(0)?;
            while frame.len()? < SET_SLOTS {
                frame.push(Value::NULL)?;
            }
            let calls = list::new_list(frame.context().heap, &[])?;
            frame.set_slot(SET_CLASS, class)?;
            frame.set_slot(POSITION, zero)?;
            frame.set_slot(CALLS, calls)?;
            Step::More(1)
        }
        1 => collect(frame)?,
        2 => {
            let (calls, at) = (frame.slot(CALLS)?, position(frame)?);
            let heap = frame.context().heap;
            if at >= list::len(heap, calls)? {
                return Ok(Step::Done(frame.slot(SET_CLASS)?));
            }
            let call = list::get(heap, calls, at)?.ok_or(Fault::Corrupt)?;
            let part = |n| heap.values(call)?.get(n).ok_or(Fault::Corrupt);
            let (function, receiver, name) = (part(0)?, part(1)?, part(2)?);
            let class = frame.slot(SET_CLASS)?;
            for (n, value) in [function, receiver, class, name].into_iter().enumerate() {
                frame.set_slot(n, value)?;
            }
            Step::More(3)
        }
        3 => Step::Call {
            arguments: 3,
            then: 4,
        },
        _ => {
            let next = small(position(frame)? + 1)?;
            frame.set_slot(POSITION, next)?;
            frame.pop()?;
            Step::More(2)
        }
    })
}

fn position(frame: &Native<'_, '_>) -> Result<usize, Fault> {
    let at = frame.slot(POSITION)?.as_int();
    at.and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

fn small(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

/// Looks at some names of the namespace, up to the first that has a
/// `__set_name__`, whose call goes into the list.
fn collect(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (class, calls) = (frame.slot(SET_CLASS)?, frame.slot(CALLS)?);
    let mut from = position(frame)?;
    let end = from.saturating_add(SCAN_PER_STEP);
    let mut cx = frame.context();
    let namespace = class::namespace(cx.heap, class)?;
    for _ in 0..NAMES_PER_STEP {
        let found = dict::next_entry_before(cx.heap, namespace, from, end)?;
        let used = dict::used(cx.heap, namespace)?;
        let next = found.map_or(end.min(used), |(next, ..)| next);
        cx.charge(next.saturating_sub(from).saturating_mul(ENTRY_WORDS));
        from = next;
        let Some((_, name, value)) = found else {
            if end >= used {
                frame.set_slot(POSITION, small(0)?)?;
                return Ok(Step::More(2));
            }
            break;
        };
        cx.charge(NAME_WORDS);
        // Only a call that is bound, as `setname_maybe_bind_append`: an
        // attribute of the value itself or a static method is none.
        let Some((function, receiver)) = attribute::method(&mut cx, value, names::__SET_NAME__)?
        else {
            continue;
        };
        if receiver.is_null() {
            continue;
        }
        let call = attribute::alloc(cx.heap, Kind::Tuple, &[function, receiver, name])?;
        let cost = list::growth_cost(cx.heap, calls)?;
        cx.charge(cost);
        list::append(cx.heap, calls, call)?;
        break;
    }
    frame.set_slot(POSITION, small(from)?)?;
    Ok(Step::More(1))
}

/// A call of a class. Slots: what is called, the tuple of positional
/// arguments, the dictionary of keywords or `NULL`, the class and the
/// instance. The rest is room for the call.
pub(crate) static CONSTRUCT: Stepped = Stepped {
    name: names::TYPE,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 11,
    step: construct,
    catch: None,
    calls: Calls::NEVER,
};

const CALLED: usize = 0;
const POSITIONAL: usize = 1;
const KEYWORDS: usize = 2;
const CLASS: usize = 3;
const INSTANCE: usize = 4;

fn construct(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let class = frame.slot(CLASS)?;
    Ok(match frame.step()? {
        0 => match class::lookup(&mut frame.context(), class, names::__NEW__)? {
            // `__new__` is a static method, which gets the class.
            Some(new) => {
                let (new, _) = attribute::convert(&mut frame.context(), new, Value::NULL, class)?;
                frame.set_slot(CALLED, new)?;
                Step::CallPacked {
                    first: class,
                    then: 1,
                }
            }
            None => {
                let instance = class::new_instance(frame.context().heap, class)?;
                frame.set_slot(INSTANCE, instance)?;
                Step::More(2)
            }
        },
        1 => {
            let made = frame.top()?;
            // What is no instance of this class is the result, without
            // `__init__`.
            let heap = frame.context().heap;
            if !class::is_instance(heap, made)? || class::of(heap, made)? != class {
                return Ok(Step::Done(made));
            }
            frame.set_slot(INSTANCE, made)?;
            frame.pop()?;
            // An exception that was made before has its built-in base, which
            // takes nothing from this call.
            let heap = frame.context().heap;
            match exception::is_instance(heap, made)? && exception::given(heap, made)? {
                true => Step::More(4),
                false => Step::More(2),
            }
        }
        2 => {
            let (instance, positional) = (frame.slot(INSTANCE)?, frame.slot(POSITIONAL)?);
            let heap = frame.context().heap;
            // A built-in exception has the arguments of the call unless
            // `__init__` gives it others.
            if exception::is_instance(heap, instance)? {
                exception::give_args(heap, instance, positional)?;
            }
            match class::lookup(&mut frame.context(), class, names::__INIT__)? {
                Some(init) => {
                    // Only a function of Python takes the instance.
                    let (init, bound) =
                        attribute::convert(&mut frame.context(), init, instance, class)?;
                    frame.set_slot(CALLED, init)?;
                    Step::CallPacked {
                        first: bound,
                        then: 3,
                    }
                }
                None => constructed(frame)?,
            }
        }
        // As step 2, for an instance that was made before.
        4 => {
            let instance = frame.slot(INSTANCE)?;
            match class::lookup(&mut frame.context(), class, names::__INIT__)? {
                Some(init) => {
                    let (init, bound) =
                        attribute::convert(&mut frame.context(), init, instance, class)?;
                    frame.set_slot(CALLED, init)?;
                    Step::CallPacked {
                        first: bound,
                        then: 5,
                    }
                }
                None => Step::Done(instance),
            }
        }
        then @ (3 | 5) => {
            let returned = frame.top()?;
            if returned != Value::NONE {
                let mut cx = frame.context();
                let name = ops::type_name(&cx, returned)?;
                return Err(cx.raise(Error::InitNotNone(name)));
            }
            match then {
                5 => Step::Done(frame.slot(INSTANCE)?),
                _ => {
                    // The `None` goes in a step of its own: what follows can
                    // run again, which must not look at what is below.
                    frame.pop()?;
                    Step::More(7)
                }
            }
        }
        7 => constructed(frame)?,
        // What the constructor of the built-in base made.
        _ => {
            let (instance, part) = (frame.slot(INSTANCE)?, frame.top()?);
            class::set_native_part(frame.context().heap, instance, part)?;
            Step::Done(instance)
        }
    })
}

/// `__init__` of a built-in base that is not an exception, as
/// `native_base_init_wrapper`. Slots: the built-in type, the tuple of
/// arguments, the dictionary of keywords or `NULL` and the instance.
pub(crate) static NATIVE_INIT: Stepped = Stepped {
    name: names::__INIT__,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 11,
    step: native_init,
    catch: None,
    calls: Calls::NEVER,
};

fn native_init(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    Ok(match frame.step()? {
        0 => Step::CallPacked {
            first: Value::NULL,
            then: 1,
        },
        _ => {
            let (instance, part) = (frame.slot(3)?, frame.top()?);
            class::set_native_part(frame.context().heap, instance, part)?;
            Step::Done(Value::NONE)
        }
    })
}

/// The instance, when `__init__` is done. A built-in exception that was not
/// given arguments there takes no keywords.
fn constructed(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let (instance, keywords) = (frame.slot(INSTANCE)?, frame.slot(KEYWORDS)?);
    let mut cx = frame.context();
    if !keywords.is_null()
        && exception::is_instance(cx.heap, instance)?
        && !exception::initialised(cx.heap, instance)?
    {
        return Err(cx.raise(Error::NoKeywords));
    }
    // A built-in base that `__init__` has not made gets the arguments of the
    // call.
    let native = class::unmade_part(cx.heap, instance)?;
    if !native.is_null() {
        frame.set_slot(CALLED, native)?;
        return Ok(Step::CallPacked {
            first: Value::NULL,
            then: 6,
        });
    }
    Ok(Step::Done(instance))
}
