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
use crate::{Error, Fault, Value, attribute, class, names, ops};

/// `__build_class__`. Slots: the function of the class body, the name, the
/// tuple of bases and the namespace.
pub(crate) static BUILD_CLASS: Stepped = Stepped {
    name: names::__BUILD_CLASS__,
    owner: Value::NULL,
    min: 2,
    max: u16::MAX,
    slots: 5,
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
        _ => {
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
            Step::Done(made)
        }
    })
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
const CLASS: usize = 3;
const INSTANCE: usize = 4;

fn construct(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    let class = frame.slot(CLASS)?;
    Ok(match frame.step()? {
        0 => match class::lookup(&mut frame.context(), class, names::__NEW__)? {
            // `__new__` is a static method, which gets the class.
            Some(new) => {
                let (new, _) =
                    attribute::convert(&mut frame.context(), new, Value::NULL, class)?;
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
            Step::More(2)
        }
        2 => {
            let instance = frame.slot(INSTANCE)?;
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
                None => Step::Done(instance),
            }
        }
        _ => {
            let returned = frame.top()?;
            if returned != Value::NONE {
                let mut cx = frame.context();
                let name = ops::type_name(&cx, returned)?;
                return Err(cx.raise(Error::InitNotNone(name)));
            }
            Step::Done(frame.slot(INSTANCE)?)
        }
    })
}
