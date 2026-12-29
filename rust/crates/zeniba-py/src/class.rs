//! Classes of the program and their instances (`py/objtype.c`).
//!
//! A class keeps its order, the list of classes that a look-up searches. It is
//! made once, because bases never change. See `DESIGN.md`.

// The order of the search, the check of special methods and the rules of
// `isinstance` follow `objtype.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtype.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

use crate::heap::{Heap, Kind};
use crate::object::{self, Builtin, Calls, Object, Stepped, TextFn, static_object};
use crate::string::{self, Text};
use crate::vm::{Native, Step};
use crate::{Context, Error, Fault, Later, Reply, Value, dict, module, names, ops};

// Values of a class block.
const NAME: usize = 0;
const BASES: usize = 1;
const DICT: usize = 2;
const ORDER: usize = 3;
/// Where the class was last put into an order that was being made, a small
/// number or `NULL`. It may be old: it counts only if the class is there, see
/// [`Order`].
const PLACE: usize = 4;
const CLASS_VALUES: usize = 5;
// Values of an instance block.
const CLASS: usize = 0;
const MEMBERS: usize = 1;
const INSTANCE_VALUES: usize = 2;

/// The most entries of an order. A look-up searches them all in one step.
pub(crate) const MAX_ORDER: usize = 64;
/// The price of one look into a dictionary or one name, in words: one unit of
/// fuel, so that also a single one costs.
const LOOK_WORDS: usize = 16;
/// The classes of a tuple that `isinstance` looks at in one step.
const MATCHES_PER_STEP: usize = 16;

/// The special methods that no operation calls yet. A class that defines one
/// is refused, so no program runs on with the default.
const NOT_YET: &[&[u8]] = &[
    b"__abs__",
    b"__add__",
    b"__and__",
    b"__bool__",
    b"__bytes__",
    b"__call__",
    b"__contains__",
    b"__delattr__",
    b"__delete__",
    b"__delitem__",
    b"__divmod__",
    b"__eq__",
    b"__float__",
    b"__floordiv__",
    b"__ge__",
    b"__get__",
    b"__getattr__",
    b"__getitem__",
    b"__gt__",
    b"__hash__",
    b"__iadd__",
    b"__iand__",
    b"__ifloordiv__",
    b"__ilshift__",
    b"__imatmul__",
    b"__imod__",
    b"__imul__",
    b"__int__",
    b"__invert__",
    b"__ior__",
    b"__ipow__",
    b"__irshift__",
    b"__isub__",
    b"__iter__",
    b"__itruediv__",
    b"__ixor__",
    b"__le__",
    b"__len__",
    b"__lshift__",
    b"__lt__",
    b"__matmul__",
    b"__mod__",
    b"__mul__",
    b"__ne__",
    b"__neg__",
    b"__next__",
    b"__or__",
    b"__pos__",
    b"__pow__",
    b"__radd__",
    b"__rand__",
    b"__repr__",
    b"__reversed__",
    b"__rfloordiv__",
    b"__rlshift__",
    b"__rmatmul__",
    b"__rmod__",
    b"__rmul__",
    b"__ror__",
    b"__rpow__",
    b"__rrshift__",
    b"__rshift__",
    b"__rsub__",
    b"__rtruediv__",
    b"__rxor__",
    b"__set__",
    b"__set_name__",
    b"__setattr__",
    b"__setitem__",
    b"__str__",
    b"__sub__",
    b"__truediv__",
    b"__xor__",
];

/// Fails for the name of a special method that does not work yet.
pub(crate) fn check_name(cx: &mut Context<'_, '_>, name: Value) -> Result<(), Fault> {
    let special = match string::text(cx.heap, name)? {
        Some(Text::Str(bytes)) => bytes.starts_with(b"__") && NOT_YET.contains(&bytes),
        _ => false,
    };
    match special {
        true => ops::not_yet(cx, Later::Rs13),
        false => Ok(()),
    }
}

pub(crate) fn is_class(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Class)
}

pub(crate) fn is_instance(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Instance)
}

fn field(heap: &Heap<'_>, block: Value, kind: Kind, at: usize) -> Result<Value, Fault> {
    if !block.is_reference() || heap.kind(block)? != kind {
        return Err(Fault::Corrupt);
    }
    heap.values(block)?.get(at).ok_or(Fault::Corrupt)
}

pub(crate) fn name(heap: &Heap<'_>, class: Value) -> Result<Value, Fault> {
    field(heap, class, Kind::Class, NAME)
}

/// The bases as they were given, which may be the empty tuple.
pub(crate) fn bases(heap: &Heap<'_>, class: Value) -> Result<Value, Fault> {
    field(heap, class, Kind::Class, BASES)
}

pub(crate) fn namespace(heap: &Heap<'_>, class: Value) -> Result<Value, Fault> {
    field(heap, class, Kind::Class, DICT)
}

/// The class of an instance.
pub(crate) fn of(heap: &Heap<'_>, instance: Value) -> Result<Value, Fault> {
    field(heap, instance, Kind::Instance, CLASS)
}

/// The dictionary of the attributes of an instance, `NULL` for an `object()`,
/// which takes none.
pub(crate) fn members(heap: &Heap<'_>, instance: Value) -> Result<Value, Fault> {
    field(heap, instance, Kind::Instance, MEMBERS)
}

fn set(heap: &mut Heap<'_>, block: Value, at: usize, value: Value) -> Result<(), Fault> {
    if heap.values_mut(block)?.set(at, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

/// A new instance of a class of the program, or of `object`.
pub(crate) fn new_instance(heap: &mut Heap<'_>, class: Value) -> Result<Value, Fault> {
    let members = match class == object::OBJECT_TYPE {
        true => Value::NULL,
        false => dict::new_dict(heap)?,
    };
    let instance = heap.alloc(Kind::Instance, INSTANCE_VALUES)?;
    set(heap, instance, CLASS, class)?;
    set(heap, instance, MEMBERS, members)?;
    Ok(instance)
}

/// The number of items of a tuple.
fn count(heap: &Heap<'_>, tuple: Value) -> Result<usize, Fault> {
    match tuple {
        Value::EMPTY_TUPLE => Ok(0),
        _ => Ok(heap.values(tuple)?.len()),
    }
}

fn item(heap: &Heap<'_>, tuple: Value, at: usize) -> Result<Value, Fault> {
    heap.values(tuple)?.get(at).ok_or(Fault::Corrupt)
}

/// A base that is not `object` has to be a class of the program.
fn check_base(cx: &mut Context<'_, '_>, base: Value) -> Result<(), Fault> {
    if base == object::OBJECT_TYPE || is_class(cx.heap, base)? {
        return Ok(());
    }
    if let Some(Object::Type(kind)) = static_object(base) {
        // A built-in base comes with a later part.
        let callable = kind.construct.is_some()
            || !kind.construct_stepped.is_null()
            || crate::exception::is_exception_type(base);
        return match callable {
            true => ops::not_yet(cx, Later::Rs13),
            false => Err(cx.raise(Error::BaseType(kind.name))),
        };
    }
    if let Some(class) = module::class(cx.modules, base) {
        return Err(cx.raise(Error::BaseType(class.name())));
    }
    Err(cx.raise(Error::BadType))
}

/// The order of a class that is being made. The first entry is left for the
/// class itself. A class is in it exactly if the position in its block is one
/// of the used entries and that entry is the class, so it takes one look to
/// know, wherever the classes lie in the arena.
pub(crate) struct Order {
    pub(crate) entries: [Value; MAX_ORDER],
    pub(crate) used: usize,
    /// The entries of the orders of the bases that were read.
    pub(crate) read: usize,
    /// The positions that were read from classes.
    pub(crate) looked: usize,
}

impl Order {
    pub(crate) fn new() -> Self {
        Self {
            entries: [Value::NULL; MAX_ORDER],
            used: 1,
            read: 0,
            looked: 0,
        }
    }

    fn has(&mut self, heap: &Heap<'_>, class: Value) -> Result<bool, Fault> {
        self.looked += 1;
        let place = field(heap, class, Kind::Class, PLACE)?.as_int();
        let entry = place
            .and_then(|place| usize::try_from(place).ok())
            .filter(|&place| place < self.used)
            .and_then(|place| self.entries.get(place));
        Ok(entry == Some(&class))
    }

    /// Adds the orders of the bases one after another, each class once, `false`
    /// if they do not fit. A base that is there already is skipped, as all of
    /// its order is there too. So each base whose order is read adds itself,
    /// and the entries and positions that are read come to at most 4,096
    /// together.
    pub(crate) fn merge(&mut self, heap: &mut Heap<'_>, bases: Value) -> Result<bool, Fault> {
        for at in 0..count(heap, bases)? {
            let base = item(heap, bases, at)?;
            if base == object::OBJECT_TYPE || self.has(heap, base)? {
                continue;
            }
            // A copy, as the positions are written while it is gone through.
            let mut inherited = [Value::NULL; MAX_ORDER];
            let order = heap.values(field(heap, base, Kind::Class, ORDER)?)?;
            let length = order.len();
            for (copy, entry) in inherited.iter_mut().zip(order.iter()) {
                *copy = entry;
            }
            for &entry in inherited.get(..length).ok_or(Fault::Corrupt)? {
                self.read += 1;
                if self.has(heap, entry)? {
                    continue;
                }
                let Some(next) = self.entries.get_mut(self.used) else {
                    return Ok(false);
                };
                *next = entry;
                let place = i32::try_from(self.used).ok().and_then(Value::int);
                set(heap, entry, PLACE, place.ok_or(Fault::Corrupt)?)?;
                self.used += 1;
            }
        }
        Ok(true)
    }
}

/// The class of `class name(bases)` with this namespace. `bases` is a tuple,
/// and `dict` a dictionary that nobody else changes.
pub(crate) fn new(
    cx: &mut Context<'_, '_>,
    name: Value,
    bases: Value,
    dict: Value,
) -> Result<Value, Fault> {
    let count_of_bases = count(cx.heap, bases)?;
    // More could only fit with a base named twice.
    if count_of_bases > MAX_ORDER {
        return Err(cx.raise(Error::Recursion));
    }
    // All are checked first, so that no error for a bad base comes after the
    // work of the order.
    cx.charge(count_of_bases.saturating_mul(LOOK_WORDS));
    for at in 0..count_of_bases {
        let base = item(cx.heap, bases, at)?;
        check_base(cx, base)?;
    }
    let mut order = Order::new();
    let fits = order.merge(cx.heap, bases);
    cx.charge(order.read + order.looked);
    if !fits? {
        return Err(cx.raise(Error::Recursion));
    }
    let names = dict::used(cx.heap, dict)?;
    cx.charge(names.saturating_mul(LOOK_WORDS));
    let mut from = 0;
    while let Some((next, key, _)) = dict::next_entry(cx.heap, dict, from)? {
        check_name(cx, key)?;
        from = next;
    }
    let class = cx.heap.alloc(Kind::Class, CLASS_VALUES)?;
    let used = order.used;
    let entries = cx.heap.alloc_filling(Kind::Tuple, used)?;
    *order.entries.first_mut().ok_or(Fault::Corrupt)? = class;
    let merged = order.entries.get(..used).ok_or(Fault::Corrupt)?;
    cx.heap.fill(entries, merged)?;
    set(cx.heap, class, NAME, name)?;
    set(cx.heap, class, BASES, bases)?;
    set(cx.heap, class, DICT, dict)?;
    set(cx.heap, class, ORDER, entries)?;
    Ok(class)
}

/// What the classes of the order of `class` have under `name`, the first one
/// that has it. `object` is not among them, as in MicroPython. It calls no
/// Python and takes at most [`MAX_ORDER`] look-ups.
pub(crate) fn lookup(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    if class == object::OBJECT_TYPE {
        return Ok(None);
    }
    let order = field(cx.heap, class, Kind::Class, ORDER)?;
    let entries = count(cx.heap, order)?;
    // The price of all of them, which is at most `MAX_ORDER`.
    cx.charge(entries.saturating_mul(LOOK_WORDS));
    for at in 0..entries {
        let entry = item(cx.heap, order, at)?;
        if let Some(found) = dict::get(cx.heap, namespace(cx.heap, entry)?, name)? {
            return Ok(Some(found));
        }
    }
    Ok(None)
}

/// A member of a class as an attribute of `instance`, `NULL` for the class
/// itself: what it is and what it is bound to. A function of Python takes the
/// instance, every other value is as it is (`mp_convert_member_lookup`).
pub(crate) fn bind(
    heap: &Heap<'_>,
    member: Value,
    instance: Value,
) -> Result<(Value, Value), Fault> {
    let function =
        member.is_reference() && matches!(heap.kind(member)?, Kind::Function | Kind::Closure);
    Ok((member, if function { instance } else { Value::NULL }))
}

/// Whether the class `class` is `of` or inherits from it. An `of` that is no
/// class matches nothing.
pub(crate) fn is_subclass(
    cx: &mut Context<'_, '_>,
    class: Value,
    of: Value,
) -> Result<bool, Fault> {
    if of == object::OBJECT_TYPE || class == of {
        return Ok(true);
    }
    if is_class(cx.heap, class)? {
        let order = field(cx.heap, class, Kind::Class, ORDER)?;
        let entries = count(cx.heap, order)?;
        cx.charge(entries);
        for at in 0..entries {
            if item(cx.heap, order, at)? == of {
                return Ok(true);
            }
        }
        return Ok(false);
    }
    // The types of the VM: only those of exceptions have a base.
    Ok(crate::exception::is_subclass(class, of))
}

/// Whether a value is a class: of the program, or a type of the VM.
fn is_type(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(is_class(cx.heap, value)?
        || matches!(static_object(value), Some(Object::Type(_)))
        || module::class(cx.modules, value).is_some())
}

/// `type(name, bases, dict)`. The dictionary is copied, so a later change of it
/// does not reach the class.
fn from_parts(cx: &mut Context<'_, '_>, parts: [Value; 3]) -> Result<Value, Fault> {
    let [name, bases, dict] = parts;
    if !matches!(string::text(cx.heap, name)?, Some(Text::Str(_))) {
        let given = ops::type_name(cx, name)?;
        return Err(cx.raise(Error::NotStr(given)));
    }
    let tuple = bases == Value::EMPTY_TUPLE
        || (bases.is_reference() && cx.heap.kind(bases)? == Kind::Tuple);
    let mapping = dict.is_reference() && cx.heap.kind(dict)? == Kind::Dict;
    if !(tuple && mapping) {
        return Err(cx.raise(Error::BadType));
    }
    let cost = dict::used(cx.heap, dict)?;
    cx.charge(cost);
    let copy = dict::copy(cx.heap, dict)?;
    new(cx, name, bases, copy)
}

fn type_call(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    match *args {
        [value] => ops::type_value(cx, value),
        [name, bases, dict] => from_parts(cx, [name, bases, dict]),
        _ => Err(cx.raise(Error::TypeArguments)),
    }
}

/// `classinfo` of `isinstance` and `issubclass`: a class or a tuple of them.
/// What a tuple has that is no class matches nothing.
fn is_any_of(cx: &mut Context<'_, '_>, class: Value, classes: Value) -> Result<Reply, Fault> {
    if is_type(cx, classes)? {
        return Ok(Reply::Value(Value::bool(is_subclass(cx, class, classes)?)));
    }
    let tuple = classes == Value::EMPTY_TUPLE
        || (classes.is_reference() && cx.heap.kind(classes)? == Kind::Tuple);
    if !tuple {
        return Err(cx.raise(Error::NotClassInfo));
    }
    if count(cx.heap, classes)? > MATCHES_PER_STEP {
        return Ok(Reply::Frame(object::ANY_CLASS, class, classes));
    }
    let found = any_from(cx, class, classes, 0)?;
    Ok(Reply::Value(Value::bool(found)))
}

/// Whether `class` is a subclass of one of the classes of the tuple in the
/// `MATCHES_PER_STEP` places from `from`.
fn any_from(
    cx: &mut Context<'_, '_>,
    class: Value,
    classes: Value,
    from: usize,
) -> Result<bool, Fault> {
    let end = count(cx.heap, classes)?.min(from.saturating_add(MATCHES_PER_STEP));
    cx.charge(end.saturating_sub(from).saturating_mul(LOOK_WORDS));
    for at in from..end {
        let of = item(cx.heap, classes, at)?;
        if is_subclass(cx, class, of)? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `isinstance` and `issubclass` with a long tuple. Slots: the class, the
/// tuple and the position.
pub(crate) static ANY_CLASS: Stepped = Stepped {
    name: names::ISINSTANCE,
    owner: Value::NULL,
    min: 0,
    max: 0,
    slots: 3,
    step: any_class,
    catch: None,
    calls: Calls::NEVER,
};

fn any_class(frame: &mut Native<'_, '_>) -> Result<Step, Fault> {
    if frame.step()? == 0 {
        frame.push(Value::int(0).ok_or(Fault::Corrupt)?)?;
        return Ok(Step::More(1));
    }
    let (class, classes) = (frame.slot(0)?, frame.slot(1)?);
    let from = frame
        .slot(2)?
        .as_int()
        .and_then(|n| usize::try_from(n).ok());
    let from = from.ok_or(Fault::Corrupt)?;
    let mut cx = frame.context();
    if any_from(&mut cx, class, classes, from)? {
        return Ok(Step::Done(Value::TRUE));
    }
    let next = from.saturating_add(MATCHES_PER_STEP);
    if next >= count(cx.heap, classes)? {
        return Ok(Step::Done(Value::FALSE));
    }
    let next = i32::try_from(next).ok().and_then(Value::int);
    frame.set_slot(2, next.ok_or(Fault::Corrupt)?)?;
    Ok(Step::More(1))
}

fn isinstance(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[value, classes] = args else {
        return Err(Fault::Corrupt);
    };
    let class = ops::type_value(cx, value)?;
    is_any_of(cx, class, classes)
}

fn issubclass(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let &[class, classes] = args else {
        return Err(Fault::Corrupt);
    };
    if !is_type(cx, class)? {
        return Err(cx.raise(Error::NotClass));
    }
    is_any_of(cx, class, classes)
}

fn object_call(cx: &mut Context<'_, '_>, _args: &[Value]) -> Result<Value, Fault> {
    new_instance(cx.heap, object::OBJECT_TYPE)
}

fn object_init(_cx: &mut Context<'_, '_>, _args: &[Value]) -> Result<Value, Fault> {
    Ok(Value::NONE)
}

fn object_new(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[class] = args else {
        return Err(Fault::Corrupt);
    };
    if !is_class(cx.heap, class)? {
        return Err(cx.raise(Error::UserType));
    }
    new_instance(cx.heap, class)
}

const fn function(
    name: Value,
    min: u16,
    max: u16,
    function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
) -> Builtin {
    Builtin {
        name,
        owner: Value::NULL,
        min,
        max,
        function,
    }
}

pub(crate) static TYPE_CALL: Builtin = function(names::TYPE, 1, 3, type_call);
pub(crate) static ISINSTANCE: TextFn = TextFn {
    name: names::ISINSTANCE,
    owner: Value::NULL,
    min: 2,
    max: 2,
    function: isinstance,
};
pub(crate) static ISSUBCLASS: TextFn = TextFn {
    name: names::ISSUBCLASS,
    owner: Value::NULL,
    min: 2,
    max: 2,
    function: issubclass,
};
pub(crate) static OBJECT: Builtin = function(names::OBJECT, 0, 0, object_call);
pub(crate) static OBJECT_INIT: Builtin = function(names::__INIT__, 1, 1, object_init);
pub(crate) static OBJECT_NEW: Builtin = function(names::__NEW__, 1, 1, object_new);

/// A name as the program gives it to `getattr` and the like. A `str` with the
/// text of a static name becomes that name, which the tables of the built-in
/// types compare.
fn attribute_name(cx: &mut Context<'_, '_>, name: Value) -> Result<Value, Fault> {
    let Some(Text::Str(bytes)) = string::text(cx.heap, name)? else {
        let given = ops::type_name(cx, name)?;
        return Err(cx.raise(Error::NotStr(given)));
    };
    cx.charge(bytes.len() / 4);
    let Some(Text::Str(bytes)) = string::text(cx.heap, name)? else {
        return Err(Fault::Corrupt);
    };
    Ok(names::find_static(bytes).unwrap_or(name))
}

/// The attribute as a value, `None` if the object does not have it.
fn find(cx: &mut Context<'_, '_>, object: Value, name: Value) -> Result<Option<Value>, Fault> {
    let name = attribute_name(cx, name)?;
    match ops::attribute(cx, object, name) {
        Ok((value, receiver)) if receiver.is_null() => Ok(Some(value)),
        Ok((method, receiver)) => ops::bind(cx.heap, method, receiver).map(Some),
        Err(Fault::Raise)
            if matches!(
                cx.error,
                Some(Error::NoAttribute { .. } | Error::TypeNoAttribute { .. })
            ) =>
        {
            *cx.error = None;
            Ok(None)
        }
        Err(fault) => Err(fault),
    }
}

fn getattr(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let (&[object, name], default) = (args.get(..2).ok_or(Fault::Corrupt)?, args.get(2)) else {
        return Err(Fault::Corrupt);
    };
    match (find(cx, object, name)?, default) {
        (Some(value), _) => Ok(value),
        (None, Some(&default)) => Ok(default),
        (None, None) => {
            let name = attribute_name(cx, name)?;
            // Fails again, with the text of the load.
            ops::attribute(cx, object, name).map(|found| found.0)
        }
    }
}

fn hasattr(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[object, name] = args else {
        return Err(Fault::Corrupt);
    };
    Ok(Value::bool(find(cx, object, name)?.is_some()))
}

/// Stores, or deletes with a `NULL` value. A dictionary that grows does it in
/// parts, which all happen here.
fn store(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: Value,
    value: Value,
) -> Result<Value, Fault> {
    let name = attribute_name(cx, name)?;
    while ops::set_attribute(cx, object, name, value)? == Reply::More {}
    Ok(Value::NONE)
}

fn setattr(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[object, name, value] = args else {
        return Err(Fault::Corrupt);
    };
    store(cx, object, name, value)
}

fn delattr(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[object, name] = args else {
        return Err(Fault::Corrupt);
    };
    store(cx, object, name, Value::NULL)
}

pub(crate) static GETATTR: Builtin = function(names::GETATTR, 2, 3, getattr);
pub(crate) static HASATTR: Builtin = function(names::HASATTR, 2, 2, hasattr);
pub(crate) static SETATTR: Builtin = function(names::SETATTR, 3, 3, setattr);
pub(crate) static DELATTR: Builtin = function(names::DELATTR, 2, 2, delattr);
