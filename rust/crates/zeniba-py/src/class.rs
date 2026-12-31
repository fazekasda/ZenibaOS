//! Classes of the program and their instances (`py/objtype.c`).
//!
//! A class keeps its order, the list of classes that a look-up searches. It is
//! made once, because bases never change. See `DESIGN.md`.

// The order of the search, the check of special methods and the rules of
// `isinstance` follow `objtype.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objtype.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

use crate::attribute;
use crate::exception;
use crate::heap::{Heap, Kind};
use crate::object::{self, Builtin, Calls, Object, Stepped, TextFn, static_object};
use crate::ops::BinaryOp;
use crate::string::{self, Text};
use crate::vm::special;
use crate::vm::{Native, Step};
use crate::{Context, Error, Fault, Later, Reply, Value, dict, float, int, module, names, ops};

// Values of a class block.
const NAME: usize = 0;
const BASES: usize = 1;
const DICT: usize = 2;
const ORDER: usize = 3;
/// Where the class was last put into an order that was being made, a small
/// number or `NULL`. It may be old: it counts only if the class is there, see
/// [`Order`].
const PLACE: usize = 4;
/// The built-in type that an instance is also one of, else `NULL`.
const NATIVE: usize = 5;
const CLASS_VALUES: usize = 6;
// Values of an instance block.
const CLASS: usize = 0;
const MEMBERS: usize = 1;
/// The value of the built-in base that the instance also is, `NULL` without
/// one and until its constructor has run.
const PART: usize = 2;
const INSTANCE_VALUES: usize = 3;

/// The most entries of an order. A look-up searches them all in one step.
pub(crate) const MAX_ORDER: usize = 64;
/// The price of one look into a dictionary or one name, in words: one unit of
/// fuel, so that also a single one costs.
const LOOK_WORDS: usize = 16;
/// The longest name of an attribute, in bytes.
const MAX_NAME: usize = 255;
/// The classes of a tuple that `isinstance` looks at in one step.
pub(crate) const MATCHES_PER_STEP: usize = 16;

/// The special methods that no operation calls yet. A class that defines one
/// is refused, so no program runs on with the default.
const NOT_YET: &[&[u8]] = &[
    b"__abs__",
    b"__add__",
    b"__and__",
    b"__bytes__",
    b"__divmod__",
    b"__float__",
    b"__floordiv__",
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
    b"__itruediv__",
    b"__ixor__",
    b"__lshift__",
    b"__matmul__",
    b"__mod__",
    b"__mul__",
    b"__neg__",
    b"__or__",
    b"__pos__",
    b"__pow__",
    b"__radd__",
    b"__rand__",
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

/// Whether a value is an instance of a class of the program, or of `object`.
/// One of a class with a built-in exception as a base is an exception block.
pub(crate) fn is_instance(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    if !value.is_reference() {
        return Ok(false);
    }
    Ok(match heap.kind(value)? {
        Kind::Instance => true,
        Kind::Exception => is_class(heap, exception::class_of(heap, value)?)?,
        _ => false,
    })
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
    match exception::is_instance(heap, instance)? {
        true => exception::class_of(heap, instance),
        false => field(heap, instance, Kind::Instance, CLASS),
    }
}

/// The built-in type that the instances of a class are also one of.
pub(crate) fn native(heap: &Heap<'_>, class: Value) -> Result<Value, Fault> {
    // A type of this VM, such as the class of `object()`, has none.
    if !class.is_reference() {
        return Ok(Value::NULL);
    }
    field(heap, class, Kind::Class, NATIVE)
}

/// What an operation on a value works with: for an instance of a class with a
/// built-in base the value of that base, else the value itself. As `subobj[0]`
/// of MicroPython, and never an instance.
pub(crate) fn native_part(heap: &Heap<'_>, value: Value) -> Result<Value, Fault> {
    if value.is_reference() && heap.kind(value)? == Kind::Instance {
        let part = field(heap, value, Kind::Instance, PART)?;
        if !part.is_null() {
            return Ok(part);
        }
    }
    Ok(value)
}

/// Keeps what the constructor of the built-in base made.
pub(crate) fn set_native_part(
    heap: &mut Heap<'_>,
    instance: Value,
    part: Value,
) -> Result<(), Fault> {
    if heap.kind(instance)? != Kind::Instance {
        return Err(Fault::Corrupt);
    }
    set(heap, instance, PART, native_part(heap, part)?)
}

/// The built-in base of the class of an instance that still needs its
/// constructor to run, `NULL` for no other value.
pub(crate) fn unmade_part(heap: &Heap<'_>, instance: Value) -> Result<Value, Fault> {
    if !(instance.is_reference() && heap.kind(instance)? == Kind::Instance)
        || !field(heap, instance, Kind::Instance, PART)?.is_null()
    {
        return Ok(Value::NULL);
    }
    match of(heap, instance)? {
        object::OBJECT_TYPE => Ok(Value::NULL),
        class => native(heap, class),
    }
}

/// The method `name` that a built-in type has.
pub(crate) fn native_member(kind: Value, name: Value) -> Option<Value> {
    let Some(Object::Type(kind)) = static_object(kind) else {
        return None;
    };
    kind.members.iter().find(|m| m.0 == name).map(|m| m.1)
}

/// The dictionary of the attributes of an instance, `NULL` for an `object()`,
/// which takes none.
pub(crate) fn members(heap: &Heap<'_>, instance: Value) -> Result<Value, Fault> {
    match exception::is_instance(heap, instance)? {
        true => exception::members(heap, instance),
        false => field(heap, instance, Kind::Instance, MEMBERS),
    }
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
    if class != object::OBJECT_TYPE && exception::is_exception_type(native(heap, class)?) {
        return exception::new_of_class(heap, class, members);
    }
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

/// A base that is not `object` has to be a class of the program or a type of
/// exceptions.
fn check_base(cx: &mut Context<'_, '_>, base: Value) -> Result<(), Fault> {
    if base == object::OBJECT_TYPE || is_class(cx.heap, base)? || exception::is_exception_type(base)
    {
        return Ok(());
    }
    if let Some(Object::Type(kind)) = static_object(base) {
        // Those whose instances no operation tells apart by their kind.
        let works = [
            object::BOOL_TYPE,
            object::BYTEARRAY_TYPE,
            object::BYTES_TYPE,
            object::DICT_TYPE,
            object::ENUMERATE_TYPE,
            object::FILTER_TYPE,
            object::FLOAT_TYPE,
            object::FROZENSET_TYPE,
            object::INT_TYPE,
            object::LIST_TYPE,
            object::MAP_TYPE,
            object::REVERSED_TYPE,
            object::SET_TYPE,
            object::STR_TYPE,
            object::TUPLE_TYPE,
            object::ZIP_TYPE,
        ];
        let callable = kind.construct.is_some() || !kind.construct_stepped.is_null();
        return match callable {
            true if works.contains(&base) => Ok(()),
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
    /// The built-in type among the entries, else `NULL`. There is at most one.
    pub(crate) native: Value,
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
            native: Value::NULL,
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

    /// Adds the orders of the bases one after another, each class once. A base
    /// that is there already is skipped, as all of its order is there too. So
    /// each base whose order is read adds itself, and the entries and positions
    /// that are read come to at most 4,096 together for an order that fits. One
    /// that is refused copies at most one order more.
    ///
    /// A built-in type that comes twice makes a conflict, as MicroPython counts
    /// each time.
    pub(crate) fn merge(&mut self, heap: &mut Heap<'_>, bases: Value) -> Result<Merged, Fault> {
        for at in 0..count(heap, bases)? {
            let base = item(heap, bases, at)?;
            if base == object::OBJECT_TYPE {
                continue;
            }
            if !base.is_reference() {
                let merged = self.add_native(base)?;
                if merged != Merged::Done {
                    return Ok(merged);
                }
                continue;
            }
            if self.has(heap, base)? {
                if !native(heap, base)?.is_null() {
                    return Ok(Merged::Conflict);
                }
                continue;
            }
            // A copy, as the positions are written while it is gone through.
            let mut inherited = [Value::NULL; MAX_ORDER];
            let order = heap.values(field(heap, base, Kind::Class, ORDER)?)?;
            let length = order.len();
            for (copy, entry) in inherited.iter_mut().zip(order.iter()) {
                *copy = entry;
            }
            // All of them, also when the order is refused part of the way.
            self.read += length;
            for &entry in inherited.get(..length).ok_or(Fault::Corrupt)? {
                if !entry.is_reference() {
                    let merged = self.add_native(entry)?;
                    if merged != Merged::Done {
                        return Ok(merged);
                    }
                    continue;
                }
                if self.has(heap, entry)? {
                    continue;
                }
                let Some(next) = self.entries.get_mut(self.used) else {
                    return Ok(Merged::Full);
                };
                *next = entry;
                let place = i32::try_from(self.used).ok().and_then(Value::int);
                set(heap, entry, PLACE, place.ok_or(Fault::Corrupt)?)?;
                self.used += 1;
            }
        }
        Ok(Merged::Done)
    }

    fn add_native(&mut self, kind: Value) -> Result<Merged, Fault> {
        if !self.native.is_null() {
            return Ok(Merged::Conflict);
        }
        let Some(next) = self.entries.get_mut(self.used) else {
            return Ok(Merged::Full);
        };
        *next = kind;
        self.native = kind;
        self.used += 1;
        Ok(Merged::Done)
    }
}

/// How an order is made.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Merged {
    Done,
    /// It has more than [`MAX_ORDER`] entries.
    Full,
    /// Two built-in types.
    Conflict,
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
    let merged = order.merge(cx.heap, bases);
    cx.charge(order.read + order.looked);
    match merged? {
        Merged::Done => {}
        Merged::Full => return Err(cx.raise(Error::Recursion)),
        Merged::Conflict => return Err(cx.raise(Error::LayoutConflict)),
    }
    let names = dict::used(cx.heap, dict)?;
    cx.charge(names.saturating_mul(LOOK_WORDS));
    let mut from = 0;
    while let Some((next, key, _)) = dict::next_entry(cx.heap, dict, from)? {
        check_name(cx, key)?;
        from = next;
    }
    make_new_static(cx, dict)?;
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
    set(cx.heap, class, NATIVE, order.native)?;
    Ok(class)
}

/// `__new__` in a new namespace is a static method, as MicroPython makes it.
/// One that is stored later is not.
fn make_new_static(cx: &mut Context<'_, '_>, dict: Value) -> Result<(), Fault> {
    let Some(new) = dict::get(cx.heap, dict, names::__NEW__)? else {
        return Ok(());
    };
    if !new.is_reference() || !matches!(cx.heap.kind(new)?, Kind::Function | Kind::Closure) {
        return Ok(());
    }
    let wrapper = attribute::alloc(cx.heap, Kind::StaticMethod, &[new])?;
    let cost = dict::set_cost(cx.heap, dict, names::__NEW__)?;
    cx.charge(cost);
    dict::set(cx.heap, dict, names::__NEW__, wrapper)
}

/// [`dict::get`] of a name in one dictionary, charged. What it reads in a run
/// of names with one hash, the dictionary counts.
pub(crate) fn get_charged(
    cx: &mut Context<'_, '_>,
    dict: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let hash = dict::direct_hash(cx.heap, name)?.ok_or(Fault::Corrupt)?;
    cx.charge(LOOK_WORDS);
    dict::get_hashed(cx.heap, dict, name, hash)
}

/// What one [`lookup`] in `class` is charged, `0` for a built-in type.
pub(crate) fn look_words(heap: &Heap<'_>, class: Value) -> Result<usize, Fault> {
    if !is_class(heap, class)? {
        return Ok(0);
    }
    let order = field(heap, class, Kind::Class, ORDER)?;
    Ok(count(heap, order)?.saturating_mul(LOOK_WORDS))
}

/// What the classes of the order of `class` have under `name`, the first one
/// that has it. `object` is not among them, as in MicroPython. It calls no
/// Python and takes at most [`MAX_ORDER`] look-ups.
pub(crate) fn lookup(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    search(cx, class, name, 0)
}

fn search(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
    from: usize,
) -> Result<Option<Value>, Fault> {
    // `object`, and every other type of this VM, has nothing to search.
    if !class.is_reference() {
        return Ok(None);
    }
    let order = field(cx.heap, class, Kind::Class, ORDER)?;
    let entries = count(cx.heap, order)?;
    // The price of all of them, which is at most `MAX_ORDER`.
    cx.charge(entries.saturating_mul(LOOK_WORDS));
    // Once, for a name from `getattr` can be long.
    let hash = dict::direct_hash(cx.heap, name)?.ok_or(Fault::Corrupt)?;
    let mut result = None;
    for at in from..entries {
        let entry = item(cx.heap, order, at)?;
        // The built-in type. Its `__init__` is found by `super` only, and its
        // attributes hide those of later classes.
        if !entry.is_reference() {
            if !exception::is_exception_type(entry) {
                if from > 0 && name == names::__INIT__ {
                    return Ok(Some(object::NATIVE_INIT));
                }
                // `fromkeys` is no member of `dict`, as it binds the type.
                let keys = entry == object::DICT_TYPE && name == names::FROMKEYS;
                let keys = keys.then_some(object::DICT_FROMKEYS);
                if let Some(member) = native_member(entry, name).or(keys) {
                    return Ok(Some(member));
                }
                if matches!(name, names::__STR__ | names::__REPR__) {
                    break;
                }
                continue;
            }
            if from > 0 && name == names::__INIT__ {
                return Ok(Some(object::EXCEPTION_INIT));
            }
            if exception::has_attribute(name) || matches!(name, names::__STR__ | names::__REPR__) {
                break;
            }
            continue;
        }
        let found = dict::get_hashed(cx.heap, namespace(cx.heap, entry)?, name, hash)?;
        if found.is_some() {
            result = found;
            break;
        }
    }
    Ok(result)
}

/// The function and receiver of the `__str__` or `__repr__` that writes an
/// instance, as `instance_print`: of the classes only. `str` falls back to
/// `__repr__`, but not past a built-in type, which writes itself.
pub(crate) fn text_method(
    cx: &mut Context<'_, '_>,
    value: Value,
    str_mode: bool,
) -> Result<Option<(Value, Value)>, Fault> {
    if !is_instance(cx.heap, value)? {
        return Ok(None);
    }
    let class = of(cx.heap, value)?;
    if class == object::OBJECT_TYPE {
        return Ok(None);
    }
    let mut found = match str_mode {
        true => lookup(cx, class, names::__STR__)?,
        false => lookup(cx, class, names::__REPR__)?,
    };
    if found.is_none() && str_mode && native(cx.heap, class)?.is_null() {
        found = lookup(cx, class, names::__REPR__)?;
    }
    match found {
        Some(member) => attribute::convert(cx, member, value, class).map(Some),
        None => Ok(None),
    }
}

/// The function and receiver of a special method of the class of an instance,
/// which is not looked for in the instance. `None` for any other value.
pub(crate) fn special(
    cx: &mut Context<'_, '_>,
    value: Value,
    name: Value,
) -> Result<Option<(Value, Value)>, Fault> {
    if !is_instance(cx.heap, value)? {
        return Ok(None);
    }
    let class = of(cx.heap, value)?;
    if class == object::OBJECT_TYPE {
        return Ok(None);
    }
    // What the built-in base has is no method of the program: the operations
    // work with the value of the base.
    match lookup(cx, class, name)? {
        Some(member)
            if native_member(native(cx.heap, class)?, name) != Some(member)
                && !base_comes_first(cx, class, name)? =>
        {
            attribute::convert(cx, member, value, class).map(Some)
        }
        _ => Ok(None),
    }
}

/// Whether the built-in base of `class` does what `name` says before any class
/// that comes after it in the order is asked, as the look at the slot of a type
/// in `mp_obj_class_lookup` does.
fn base_comes_first(cx: &mut Context<'_, '_>, class: Value, name: Value) -> Result<bool, Fault> {
    let base = native(cx.heap, class)?;
    if base.is_null() || !has_slot(base, name) {
        return Ok(false);
    }
    let order = field(cx.heap, class, Kind::Class, ORDER)?;
    let entries = count(cx.heap, order)?;
    cx.charge(entries.saturating_mul(LOOK_WORDS));
    let hash = dict::direct_hash(cx.heap, name)?.ok_or(Fault::Corrupt)?;
    for at in 0..entries {
        let entry = item(cx.heap, order, at)?;
        if !entry.is_reference() {
            return Ok(true);
        }
        if dict::get_hashed(cx.heap, namespace(cx.heap, entry)?, name, hash)?.is_some() {
            return Ok(false);
        }
    }
    Ok(false)
}

/// Whether the type has the slot of MicroPython that does what `name` says.
/// The iterators that the built-ins make have that of `__iter__` only, and
/// `bytes` has none for the operations of one operand.
fn has_slot(base: Value, name: Value) -> bool {
    let number = matches!(
        base,
        object::INT_TYPE | object::FLOAT_TYPE | object::BOOL_TYPE
    );
    let walker = matches!(
        base,
        object::ENUMERATE_TYPE
            | object::ZIP_TYPE
            | object::MAP_TYPE
            | object::FILTER_TYPE
            | object::REVERSED_TYPE
    );
    let text = matches!(
        base,
        object::STR_TYPE | object::BYTES_TYPE | object::BYTEARRAY_TYPE
    );
    let items = text
        || matches!(
            base,
            object::LIST_TYPE | object::TUPLE_TYPE | object::DICT_TYPE
        );
    let holds = items || matches!(base, object::SET_TYPE | object::FROZENSET_TYPE);
    match name {
        names::__BOOL__ | names::__LEN__ | names::__HASH__ => {
            (number || holds) && base != object::BYTES_TYPE
        }
        names::__EQ__
        | names::__NE__
        | names::__LT__
        | names::__LE__
        | names::__GT__
        | names::__GE__
        | names::__CONTAINS__ => number || holds,
        names::__GETITEM__ | names::__SETITEM__ | names::__DELITEM__ => items,
        names::__ITER__ => holds || walker,
        _ => false,
    }
}

/// The frame that compares two values when a class of either says how.
pub(crate) fn comparison(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Option<Value>, Fault> {
    let Some((frame, candidates)) = special::candidates(op) else {
        return Ok(None);
    };
    for &(swapped, name, turned) in candidates {
        let value = if swapped { right } else { left };
        if turned && native_part(cx.heap, value)? != value {
            continue;
        }
        if has(cx, value, name)? {
            return Ok(Some(frame));
        }
    }
    Ok(None)
}

/// Whether [`special`] has a method of this name.
pub(crate) fn has(cx: &mut Context<'_, '_>, value: Value, name: Value) -> Result<bool, Fault> {
    Ok(special(cx, value, name)?.is_some())
}

/// How an instance hashes and compares as a key of a `dict` or a `set`.
pub(crate) enum KeyRule {
    /// Its class has `__hash__`.
    Method,
    /// It hashes as the value of its built-in base.
    Part(Value),
    /// By identity.
    Identity,
    /// Its class has `__eq__` and nothing gives it a hash.
    Unhashable,
}

/// As `instance_unary_op` for `MP_UNARY_OP_HASH`.
pub(crate) fn key_rule(cx: &mut Context<'_, '_>, value: Value) -> Result<KeyRule, Fault> {
    if has(cx, value, names::__HASH__)? {
        return Ok(KeyRule::Method);
    }
    let part = native_part(cx.heap, value)?;
    let equality = has(cx, value, names::__EQ__)?;
    if part != value {
        // These types hash in MicroPython whatever the class compares with.
        let hashes = part == Value::EMPTY_TUPLE
            || int::is_int(cx.heap, ops::as_number(part))?
            || float::is_float(cx.heap, part)?
            || matches!(string::text(cx.heap, part)?, Some(string::Text::Str(_)))
            || (part.is_reference()
                && matches!(cx.heap.kind(part)?, Kind::Tuple | Kind::FrozenSet));
        // What no table takes is refused under the name of the base.
        let container = part.is_reference()
            && matches!(
                cx.heap.kind(part)?,
                Kind::List | Kind::Dict | Kind::Set | Kind::ByteArray
            );
        if hashes || container || !equality {
            return Ok(KeyRule::Part(part));
        }
        return Ok(KeyRule::Unhashable);
    }
    Ok(match equality {
        true => KeyRule::Unhashable,
        false => KeyRule::Identity,
    })
}

/// Refuses an instance whose class has one of these methods, for an operation
/// that does not call them.
pub(crate) fn refuse(cx: &mut Context<'_, '_>, value: Value, names: &[Value]) -> Result<(), Fault> {
    for &name in names {
        if has(cx, value, name)? {
            return ops::not_yet(cx, Later::Rs13);
        }
    }
    Ok(())
}

/// As [`lookup`], but without `class` itself, which is where `super` searches.
pub(crate) fn lookup_after(
    cx: &mut Context<'_, '_>,
    class: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    search(cx, class, name, 1)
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
        // A base of the built-in type, such as `Exception` of `ValueError`.
        return Ok(exception::is_subclass(native(cx.heap, class)?, of));
    }
    // The types of the VM: only those of exceptions have a base.
    Ok(exception::is_subclass(class, of))
}

/// Whether a value is a class: of the program, or a type of the VM.
fn is_type(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(is_class(cx.heap, value)?
        || matches!(static_object(value), Some(Object::Type(_)))
        || module::class(cx.modules, value).is_some())
}

/// `type(name, bases, dict)`. The dictionary is copied, so a later change of it
/// does not reach the class.
fn from_parts(cx: &mut Context<'_, '_>, parts: [Value; 3]) -> Result<Reply, Fault> {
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
    cx.charge(cost.saturating_mul(4));
    let copy = dict::copy(cx.heap, dict)?;
    let made = new(cx, name, bases, copy)?;
    Ok(Reply::Frame(object::SET_NAMES, made, Value::NULL))
}

fn type_call(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    match *args {
        [value] => ops::type_value(cx, value).map(Reply::Value),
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

pub(crate) static TYPE_CALL: TextFn = TextFn {
    name: names::TYPE,
    owner: Value::NULL,
    min: 1,
    max: 3,
    function: type_call,
};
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

/// `__init__` of a built-in exception type, which `super` leads to.
pub(crate) static EXCEPTION_INIT: Builtin = function(names::__INIT__, 1, u16::MAX, exception_init);

fn exception_init(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let (&instance, rest) = args.split_first().ok_or(Fault::Corrupt)?;
    if !exception::is_instance(cx.heap, instance)? {
        return Err(cx.raise(Error::WrongArgumentType));
    }
    let tuple = match rest.len() {
        0 => Value::EMPTY_TUPLE,
        len => {
            cx.charge(len);
            let tuple = cx.heap.alloc_filling(Kind::Tuple, len)?;
            cx.heap.fill(tuple, rest)?;
            tuple
        }
    };
    exception::init(cx.heap, instance, tuple)?;
    Ok(Value::NONE)
}

/// A name as the program gives it to `getattr` and the like. A `str` with the
/// text of a static name becomes that name, which the tables of the built-in
/// types compare.
pub(crate) fn attribute_name(cx: &mut Context<'_, '_>, name: Value) -> Result<Value, Fault> {
    let Some(Text::Str(bytes)) = string::text(cx.heap, name)? else {
        let given = ops::type_name(cx, name)?;
        return Err(cx.raise(Error::NotStr(given)));
    };
    // As `qstr_from_strn` of MicroPython, so a name is always short.
    if bytes.len() > MAX_NAME {
        return Err(cx.raise(Error::NameTooLong));
    }
    cx.charge(bytes.len() / 4);
    let Some(Text::Str(bytes)) = string::text(cx.heap, name)? else {
        return Err(Fault::Corrupt);
    };
    Ok(names::find_static(bytes).unwrap_or(name))
}
