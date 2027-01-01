//! Loading, storing and deleting attributes of classes, instances and `super`
//! objects, with the descriptors of Python (`py/objtype.c`).
//!
//! Nothing here runs Python. A load or a store that needs it answers with the
//! call, see `DESIGN.md`.

// The order of the steps of a load and a store, and how a member of a class is
// bound, follow `objtype.c` and `mp_convert_member_lookup` of `runtime.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtype.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/runtime.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use crate::heap::{Heap, Kind};
use crate::object::Builtin;
use crate::{Context, Error, Fault, Value, class, dict, exception, names, object, ops};

/// The most arguments of a call that a load or a store asks for.
pub(crate) const ARGUMENTS: usize = 3;

/// A call that a load or a store needs.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Invoke {
    pub(crate) function: Value,
    /// The arguments, then `NULL` for the rest.
    pub(crate) args: [Value; ARGUMENTS],
}

impl Invoke {
    /// A call of `function`, with `receiver` first unless it is `NULL`.
    pub(crate) fn new(function: Value, receiver: Value, rest: &[Value]) -> Result<Self, Fault> {
        let mut args = [Value::NULL; ARGUMENTS];
        let first = Some(receiver).filter(|value| !value.is_null());
        for (at, value) in first.into_iter().chain(rest.iter().copied()).enumerate() {
            *args.get_mut(at).ok_or(Fault::Corrupt)? = value;
        }
        Ok(Self { function, args })
    }

    /// The function and the arguments, as a native frame takes them.
    pub(crate) fn slots(&self) -> [Value; ARGUMENTS + 1] {
        let [a, b, c] = self.args;
        [self.function, a, b, c]
    }
}

/// How a load ends.
#[derive(Clone, Copy, Debug)]
pub(crate) enum Loaded {
    /// The value and what it is bound to, `NULL` for no method.
    Found(Value, Value),
    /// What this call gives is the value.
    Call(Invoke),
}

/// How a store or a delete ends.
#[derive(Clone, Copy, Debug)]
pub(crate) enum Stored {
    Done,
    /// A dictionary has grown a part of the way, and the store runs again.
    More,
    /// This call does it.
    Call(Invoke),
}

fn kind_of(heap: &Heap<'_>, value: Value) -> Result<Option<Kind>, Fault> {
    Ok(match value.is_reference() {
        true => Some(heap.kind(value)?),
        false => None,
    })
}

/// The value that a `staticmethod` or `classmethod` wraps.
fn wrapped(heap: &Heap<'_>, wrapper: Value) -> Result<Value, Fault> {
    heap.values(wrapper)?.get(0).ok_or(Fault::Corrupt)
}

/// A member of a class as an attribute (`mp_convert_member_lookup`): the value
/// and what it is bound to. `instance` is `NULL` for a load from the class
/// `class` itself.
pub(crate) fn convert(
    cx: &mut Context<'_, '_>,
    member: Value,
    instance: Value,
    class: Value,
) -> Result<(Value, Value), Fault> {
    Ok(match kind_of(cx.heap, member)? {
        Some(Kind::Function | Kind::Closure) => (member, instance),
        Some(Kind::StaticMethod) => (wrapped(cx.heap, member)?, Value::NULL),
        Some(Kind::ClassMethod) => {
            let of = match instance {
                Value::NULL => class,
                // `super(C, cls)` in a class method.
                _ if class::is_class(cx.heap, instance)? => instance,
                _ => ops::type_value(cx, instance)?,
            };
            (wrapped(cx.heap, member)?, of)
        }
        _ => (member, Value::NULL),
    })
}

/// A method of an instance, such as `__get__`: its own attribute or that of
/// its classes, `None` for a value that is no instance of a class of the
/// program.
pub(crate) fn method(
    cx: &mut Context<'_, '_>,
    value: Value,
    name: Value,
) -> Result<Option<(Value, Value)>, Fault> {
    if !class::is_instance(cx.heap, value)? {
        return Ok(None);
    }
    let members = class::members(cx.heap, value)?;
    if members.is_null() {
        return Ok(None);
    }
    if let Some(own) = class::get_charged(cx, members, name)? {
        return Ok(Some((own, Value::NULL)));
    }
    let class = class::of(cx.heap, value)?;
    let Some(member) = class::lookup(cx, class, name)? else {
        return Ok(None);
    };
    // A method of the built-in base gets the built-in part, as in
    // [`of_instance`]. There is none before it is made.
    let native = class::native(cx.heap, class)?;
    if class::native_member(native, name) == Some(member) {
        let part = class::native_part(cx.heap, value)?;
        return Ok((part != value).then_some((member, part)));
    }
    convert(cx, member, value, class).map(Some)
}

/// Whether an instance holds an attribute of this name itself.
pub(crate) fn holds(cx: &mut Context<'_, '_>, value: Value, name: Value) -> Result<bool, Fault> {
    if !class::is_instance(cx.heap, value)? {
        return Ok(false);
    }
    let members = class::members(cx.heap, value)?;
    Ok(!members.is_null() && class::get_charged(cx, members, name)?.is_some())
}

/// A tuple of one value, or the empty one for `NULL`.
pub(crate) fn one_or_none(cx: &mut Context<'_, '_>, item: Value) -> Result<Value, Fault> {
    if item.is_null() {
        return Ok(Value::EMPTY_TUPLE);
    }
    let tuple = cx.heap.alloc_filling(Kind::Tuple, 1)?;
    cx.heap.fill(tuple, &[item])?;
    Ok(tuple)
}

/// A copy of a dictionary of attributes, so that a change of it reaches
/// nothing.
fn dict_copy(cx: &mut Context<'_, '_>, dict: Value) -> Result<Value, Fault> {
    // A copy writes about four words for each entry.
    let cost = dict::used(cx.heap, dict)?;
    cx.charge(cost.saturating_mul(4));
    dict::copy(cx.heap, dict)
}

/// Names that `__getattr__` is not asked for.
fn own_protocol(name: Value) -> bool {
    matches!(
        name,
        names::__GETATTR__
            | names::__GET__
            | names::__SET__
            | names::__DELETE__
            | names::__SET_NAME__
            | names::__SETATTR__
            | names::__DELATTR__
    )
}

fn missing<T>(cx: &mut Context<'_, '_>, object: Value, name: Value) -> Result<T, Fault> {
    let class = ops::type_name(cx, object)?;
    Err(cx.raise(Error::NoAttribute { class, name }))
}

/// An attribute of an instance of a class of the program or of `object`, as
/// `mp_obj_instance_load_attr`: its own attributes first, then those of the
/// classes, then `__getattr__`.
pub(crate) fn of_instance(
    cx: &mut Context<'_, '_>,
    instance: Value,
    name: Value,
) -> Result<Loaded, Fault> {
    let class = class::of(cx.heap, instance)?;
    let members = class::members(cx.heap, instance)?;
    if members.is_null() {
        return match object_member(name, instance) {
            Some((value, bound)) => Ok(Loaded::Found(value, bound)),
            None => missing(cx, instance, name),
        };
    }
    if let Some(value) = class::get_charged(cx, members, name)? {
        return Ok(Loaded::Found(value, Value::NULL));
    }
    if name == names::__DICT__ {
        return Ok(Loaded::Found(dict_copy(cx, members)?, Value::NULL));
    }
    let found = class::lookup(cx, class, name)?;
    if let Some((method, kind)) = class_method(cx.heap, class, name, found)? {
        return Ok(Loaded::Found(method, kind));
    }
    if let Some(member) = found {
        if kind_of(cx.heap, member)? == Some(Kind::Property) {
            let getter = property_part(cx.heap, member, 0)?;
            if getter == Value::NONE {
                return Err(cx.raise(Error::Unreadable));
            }
            return Ok(Loaded::Call(Invoke::new(getter, instance, &[])?));
        }
        // A method of the built-in base gets the built-in part.
        let native = class::native(cx.heap, class)?;
        if class::native_member(native, name) == Some(member) {
            let part = class::native_part(cx.heap, instance)?;
            if part == instance {
                return missing(cx, instance, name);
            }
            return Ok(Loaded::Found(member, part));
        }
        let (value, bound) = convert(cx, member, instance, class)?;
        // A descriptor is asked for its value.
        if let Some((get, receiver)) = method(cx, value, names::__GET__)? {
            return Ok(Loaded::Call(Invoke::new(
                get,
                receiver,
                &[instance, class],
            )?));
        }
        return Ok(Loaded::Found(value, bound));
    }
    if exception::is_instance(cx.heap, instance)?
        && let Some(value) = exception::attribute(cx, instance, name)?
    {
        return Ok(Loaded::Found(value, Value::NULL));
    }
    if !own_protocol(name)
        && let Some((getattr, receiver)) = method(cx, instance, names::__GETATTR__)?
    {
        return Ok(Loaded::Call(Invoke::new(getattr, receiver, &[name])?));
    }
    missing(cx, instance, name)
}

/// What every object of a class of the program gets from `object`, when no
/// class of its order has the name.
fn object_member(name: Value, instance: Value) -> Option<(Value, Value)> {
    Some(match name {
        names::__INIT__ => (object::OBJECT_INIT, instance),
        names::__NEW__ => (object::OBJECT_NEW, Value::NULL),
        names::__SETATTR__ => (object::OBJECT_SETATTR, instance),
        names::__DELATTR__ => (object::OBJECT_DELATTR, instance),
        _ => return None,
    })
}

/// An attribute of a class of the program, as `type_attr`. No `__get__` and no
/// property runs.
pub(crate) fn of_class(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
) -> Result<(Value, Value), Fault> {
    if name == names::__NAME__ {
        return Ok((class::name(cx.heap, class)?, Value::NULL));
    }
    if name == names::__DICT__ {
        let namespace = class::namespace(cx.heap, class)?;
        return Ok((dict_copy(cx, namespace)?, Value::NULL));
    }
    if name == names::__BASES__ {
        let bases = class::bases(cx.heap, class)?;
        return Ok(match bases {
            Value::EMPTY_TUPLE => (one_or_none(cx, object::OBJECT_TYPE)?, Value::NULL),
            bases => (bases, Value::NULL),
        });
    }
    let found = class::lookup(cx, class, name)?;
    if let Some(bound) = class_method(cx.heap, class, name, found)? {
        return Ok(bound);
    }
    if let Some(member) = found {
        return convert(cx, member, Value::NULL, class);
    }
    let class = class::name(cx.heap, class)?;
    Err(cx.raise(Error::TypeNoAttribute { class, name }))
}

/// A class method of the built-in base, which gets that type and no instance.
/// `None` if a class of the program has something else under the name.
fn class_method(
    heap: &Heap<'_>,
    class: Value,
    name: Value,
    found: Option<Value>,
) -> Result<Option<(Value, Value)>, Fault> {
    let native = class::native(heap, class)?;
    let (method, kind) = match name {
        names::FROM_BYTES if native == object::INT_TYPE => (object::INT_FROM_BYTES, native),
        names::FROMKEYS if native == object::DICT_TYPE => (object::DICT_FROMKEYS, native),
        names::FROMHEX if native == object::BYTES_TYPE || native == object::BYTEARRAY_TYPE => {
            (object::BYTES_FROMHEX, native)
        }
        _ => return Ok(None),
    };
    let own = found.is_some_and(|f| f != method && class::native_member(native, name) != Some(f));
    Ok((!own).then_some((method, kind)))
}

/// An attribute of `super(of, object)`, as `super_attr`: the classes of the
/// order of `of` after `of` itself, then `object`. A property that is found
/// this way is not run, as in MicroPython.
pub(crate) fn of_super(
    cx: &mut Context<'_, '_>,
    of: Value,
    instance: Value,
    name: Value,
) -> Result<(Value, Value), Fault> {
    if name == names::__CLASS__ {
        return Ok((object::SUPER_TYPE, Value::NULL));
    }
    let found = match class::is_class(cx.heap, of)? {
        true => class::lookup_after(cx, of, name)?,
        false => None,
    };
    // A class method of the built-in base binds its type, also through `super`.
    if class::is_class(cx.heap, of)?
        && let Some(method) = class_method(cx.heap, of, name, found)?
    {
        return Ok(method);
    }
    if let Some(member) = found {
        if member == object::EXCEPTION_INIT || member == object::NATIVE_INIT {
            return Ok((member, instance));
        }
        if let Some(class) = class_of_instance(cx, instance)?
            && class::native_member(class::native(cx.heap, class)?, name) == Some(member)
        {
            let part = class::native_part(cx.heap, instance)?;
            // Before the built-in base is made it has no methods.
            if part == instance {
                let class = names::SUPER;
                return Err(cx.raise(Error::NoAttribute { class, name }));
            }
            return Ok((member, part));
        }
        return convert(cx, member, instance, of);
    }
    // What the built-in base of an exception has, past all classes, when the
    // search after `of` gets to one: not after a class without it.
    if exception::is_instance(cx.heap, instance)?
        && !exception::base_of(cx.heap, of)?.is_null()
        && let Some(value) = exception::attribute(cx, instance, name)?
    {
        return Ok((value, Value::NULL));
    }
    match object_member(name, instance) {
        Some(found) => Ok(found),
        None => {
            let class = names::SUPER;
            Err(cx.raise(Error::NoAttribute { class, name }))
        }
    }
}

/// The class of an instance of a class of the program, not of `object`.
fn class_of_instance(cx: &Context<'_, '_>, value: Value) -> Result<Option<Value>, Fault> {
    if !class::is_instance(cx.heap, value)? {
        return Ok(None);
    }
    let class = class::of(cx.heap, value)?;
    Ok((class != object::OBJECT_TYPE).then_some(class))
}

/// The getter, setter or deleter of a property.
pub(crate) fn property_part(heap: &Heap<'_>, property: Value, at: usize) -> Result<Value, Fault> {
    heap.values(property)?.get(at).ok_or(Fault::Corrupt)
}

/// Stores into the dictionary of a class or an instance, or deletes with a
/// `NULL` value.
fn store_in(
    cx: &mut Context<'_, '_>,
    object: Value,
    dict: Value,
    name: Value,
    value: Value,
) -> Result<Stored, Fault> {
    // The store or delete looks the name up twice, and the look-up is charged
    // by what it reads, also for a part of a rebuild and a missing name.
    class::get_charged(cx, dict, name)?;
    class::get_charged(cx, dict, name)?;
    if value.is_null() {
        let cost = dict::delete_cost(cx.heap, dict, name)?;
        cx.charge(cost);
        if !dict::delete(cx.heap, dict, name)? {
            return missing(cx, object, name);
        }
        return Ok(Stored::Done);
    }
    let cost = dict::store_cost(cx.heap, dict, name)?;
    cx.charge(cost);
    Ok(match dict::set_step(cx.heap, dict, name, value)? {
        true => Stored::Done,
        false => Stored::More,
    })
}

/// A store to a class of the program or a delete.
pub(crate) fn store_class(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
    value: Value,
) -> Result<Stored, Fault> {
    let namespace = class::namespace(cx.heap, class)?;
    store_in(cx, class, namespace, name, value)
}

/// A store to an instance that has a dictionary, or a delete, as
/// `mp_obj_instance_store_attr`: a property, a descriptor, `__setattr__` or
/// `__delattr__`, else the dictionary.
pub(crate) fn store_instance(
    cx: &mut Context<'_, '_>,
    instance: Value,
    members: Value,
    name: Value,
    value: Value,
) -> Result<Stored, Fault> {
    let deleting = value.is_null();
    let class = class::of(cx.heap, instance)?;
    if let Some(member) = class::lookup(cx, class, name)? {
        if kind_of(cx.heap, member)? == Some(Kind::Property) {
            let function = property_part(cx.heap, member, if deleting { 2 } else { 1 })?;
            if function == Value::NONE {
                return missing(cx, instance, name);
            }
            let rest = [value];
            let rest = rest.get(usize::from(deleting)..).ok_or(Fault::Corrupt)?;
            return Ok(Stored::Call(Invoke::new(function, instance, rest)?));
        }
        let special = if deleting {
            names::__DELETE__
        } else {
            names::__SET__
        };
        if let Some((function, receiver)) = method(cx, member, special)? {
            let both = [instance, value];
            let rest = both.get(..if deleting { 1 } else { 2 });
            let rest = rest.ok_or(Fault::Corrupt)?;
            return Ok(Stored::Call(Invoke::new(function, receiver, rest)?));
        }
    }
    // Of the classes only: an attribute of the instance does not take over its
    // stores, as in CPython.
    let special = if deleting {
        names::__DELATTR__
    } else {
        names::__SETATTR__
    };
    if let Some(member) = class::lookup(cx, class, special)? {
        let (function, receiver) = convert(cx, member, instance, class)?;
        let both = [name, value];
        let rest = both.get(..if deleting { 1 } else { 2 });
        let rest = rest.ok_or(Fault::Corrupt)?;
        return Ok(Stored::Call(Invoke::new(function, receiver, rest)?));
    }
    store_in(cx, instance, members, name, value)
}

/// Whether a value is a `super` object.
pub(crate) fn is_super(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(kind_of(heap, value)? == Some(Kind::Super))
}

/// The class and the object of a `super` object.
pub(crate) fn super_parts(heap: &Heap<'_>, value: Value) -> Result<(Value, Value), Fault> {
    let values = heap.values(value)?;
    values.get(0).zip(values.get(1)).ok_or(Fault::Corrupt)
}

/// A block of one of the kinds of this module.
pub(crate) fn alloc(heap: &mut Heap<'_>, kind: Kind, items: &[Value]) -> Result<Value, Fault> {
    let block = heap.alloc(kind, items.len())?;
    let mut values = heap.values_mut(block)?;
    for (at, &item) in items.iter().enumerate() {
        if !values.set(at, item) {
            return Err(Fault::Corrupt);
        }
    }
    Ok(block)
}

/// `property(fget, fset, fdel, doc)`. The text of `doc` is not kept, as in
/// MicroPython.
fn property(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let mut parts = [Value::NONE; 3];
    for (part, &argument) in parts.iter_mut().zip(args) {
        *part = argument;
    }
    alloc(cx.heap, Kind::Property, &parts)
}

/// A copy of a property with another function at `at`.
fn with_part(cx: &mut Context<'_, '_>, args: &[Value], at: usize) -> Result<Value, Fault> {
    let &[property, function] = args else {
        return Err(Fault::Corrupt);
    };
    let mut parts = [Value::NONE; 3];
    for (n, part) in parts.iter_mut().enumerate() {
        *part = property_part(cx.heap, property, n)?;
    }
    *parts.get_mut(at).ok_or(Fault::Corrupt)? = function;
    alloc(cx.heap, Kind::Property, &parts)
}

fn getter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    with_part(cx, args, 0)
}

fn setter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    with_part(cx, args, 1)
}

fn deleter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    with_part(cx, args, 2)
}

fn staticmethod(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    alloc(cx.heap, Kind::StaticMethod, args)
}

fn classmethod(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    alloc(cx.heap, Kind::ClassMethod, args)
}

/// `super(class, object)`. The object is an instance of the class, or a class
/// that inherits from it.
fn super_call(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[of, instance] = args else {
        return Err(Fault::Corrupt);
    };
    let class = match class::is_class(cx.heap, instance)? {
        true => instance,
        false => ops::type_value(cx, instance)?,
    };
    if !class::is_subclass(cx, class, of)? {
        return Err(cx.raise(Error::BadType));
    }
    alloc(cx.heap, Kind::Super, args)
}

/// One part of `object.__setattr__(instance, name, value)`, or of
/// `__delattr__` with a `NULL` value: into the dictionary of the instance,
/// past its `__setattr__` and its properties.
pub(crate) fn object_store(
    cx: &mut Context<'_, '_>,
    instance: Value,
    name: Value,
    value: Value,
) -> Result<Stored, Fault> {
    let members = match class::is_instance(cx.heap, instance)? {
        true => class::members(cx.heap, instance)?,
        false => Value::NULL,
    };
    if members.is_null() {
        return Err(cx.raise(Error::UserType));
    }
    let name = class::attribute_name(cx, name)?;
    if value.is_null() && class::get_charged(cx, members, name)?.is_none() {
        return Err(cx.raise(Error::NoSuchAttribute));
    }
    store_in(cx, instance, members, name, value)
}

const fn builtin(
    name: Value,
    owner: Value,
    min: u16,
    max: u16,
    function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
) -> Builtin {
    Builtin {
        name,
        owner,
        min,
        max,
        function,
    }
}

pub(crate) static PROPERTY: Builtin = builtin(names::PROPERTY, Value::NULL, 0, 4, property);
pub(crate) static GETTER: Builtin = builtin(names::GETTER, object::PROPERTY_TYPE, 2, 2, getter);
pub(crate) static SETTER: Builtin = builtin(names::SETTER, object::PROPERTY_TYPE, 2, 2, setter);
pub(crate) static DELETER: Builtin = builtin(names::DELETER, object::PROPERTY_TYPE, 2, 2, deleter);
pub(crate) static STATICMETHOD: Builtin =
    builtin(names::STATICMETHOD, Value::NULL, 1, 1, staticmethod);
pub(crate) static CLASSMETHOD: Builtin =
    builtin(names::CLASSMETHOD, Value::NULL, 1, 1, classmethod);
pub(crate) static SUPER: Builtin = builtin(names::SUPER, Value::NULL, 2, 2, super_call);
