//! Modules that are built in: static tables of names and values, and `import`
//! of them.
//!
//! A module object, or a function of a module, is an immediate of its own class
//! ([`Class::Module`]), so it needs no memory. Its index holds the number of
//! the module in the VM's list and the member. Every other member is made from
//! the table when it is read.

// `import`, the attributes and `repr` follow MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/builtinimport.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky
// Copyright (c) 2021 Jim Mussared
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/runtime.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objmodule.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use crate::attribute::{Invoke, Loaded};
use crate::bind::Function;
use crate::handle::PyType;
use crate::heap::{Heap, Kind};
use crate::list;
use crate::names::{self, find_static, required, static_text};
use crate::object::{self, Object, Type, static_object};
use crate::ops::types::EMPTY_SLOTS;
use crate::ops::{self, Reply};
use crate::string::{alloc_text, str_bytes};
use crate::{
    Class, Context, Error, Fault, Later, Value, dict, float, int, math, random, structs, system,
    time,
};

/// The 27 bits of an index are the number of the module, then the member (0 is
/// the module, `n` is member `n-1`), then a method of a type that is a member
/// (RS16 part c; 0 until then).
const METHOD_BITS: u32 = 8;
const MEMBER_BITS: u32 = 10;
const MEMBER_MASK: u32 = (1 << MEMBER_BITS) - 1;
const MAX_MODULES: usize = 1 << (27 - MEMBER_BITS - METHOD_BITS);
/// A name has at most this many bytes, which the loader checks.
const MAX_NAME: usize = 255;

/// What a name of a module holds.
#[derive(Clone, Copy)]
pub enum Member {
    /// An immediate: `None`, a `bool`, a small integer, a static name (a short
    /// `str`) or a static object such as a built-in type.
    Value(Value),
    /// A float, which is made each time it is read.
    Float(f32),
    /// A `str` that is no static name, made each time it is read.
    Str(&'static str),
    /// Made each time it is read.
    Bytes(&'static [u8]),
    /// A function. It is short and needs no Python.
    Function(&'static Function),
    /// A type of handles.
    Type(&'static PyType),
    /// A submodule. Its name is that of the module, a dot and the name of the
    /// member, and the [`ModuleList`] holds it too.
    Module(&'static Module),
    /// An `int`, made each time it is read.
    Int(i64),
    /// A tuple of immediates, made each time it is read.
    Tuple(&'static [Value]),
    /// A value of this process, at this place of its block (`system`). Only
    /// the VM's own modules have these.
    State(usize),
    /// A `str` that the owner of the VM says.
    Host(HostText),
}

/// What [`Member::Host`] asks the host for.
#[derive(Clone, Copy)]
pub enum HostText {
    /// `sys.platform`.
    Platform,
    /// `sys.implementation._machine`.
    Machine,
}

/// A built-in module. [`Module::new`] checks the table, so a table that
/// compiles is one that the look-up can search.
pub struct Module {
    name: Value,
    members: &'static [(Value, Member)],
}

impl Module {
    /// `members` in the order that [`ordered`] gives. For constants only: in a
    /// `static` or `const` a broken rule does not compile. At run time it would
    /// panic.
    #[allow(
        clippy::indexing_slicing,
        clippy::panic,
        reason = "evaluated by the compiler for a static table, which rejects both"
    )]
    pub const fn new(name: Value, members: &'static [(Value, Member)]) -> Self {
        assert!(
            matches!(name.class(), Class::Name(_)),
            "a module has a name"
        );
        assert!(members.len() < MEMBER_MASK as usize, "too many members");
        let mut at = 0;
        while at < members.len() {
            let (key, member) = members[at];
            assert!(matches!(key.class(), Class::Name(_)), "a key is a name");
            assert!(
                at == 0 || members[at - 1].0.bits() < key.bits(),
                "the members are not ordered, or a name is there twice"
            );
            if let Member::Value(value) = member {
                assert!(
                    !value.is_reference() && !value.is_null(),
                    "a value of a table is an immediate"
                );
            }
            if let Member::Module(inner) = member {
                assert!(
                    names::is_inner(inner.name, name, key),
                    "a submodule is named after its module and member"
                );
            }
            at += 1;
        }
        Self { name, members }
    }

    /// The static name of the module.
    pub const fn name(&self) -> Value {
        self.name
    }

    /// The function that is the member with this static name.
    pub fn function(&self, name: Value) -> Option<&'static Function> {
        match self.find(name)?.1 {
            Member::Function(function) => Some(function),
            _ => None,
        }
    }

    fn find(&self, name: Value) -> Option<(usize, Member)> {
        let at = self
            .members
            .binary_search_by_key(&name.bits(), |entry| entry.0.bits())
            .ok()?;
        Some((at, self.members.get(at)?.1))
    }
}

/// The members in the order that [`Module::new`] wants. For constants only.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
pub const fn ordered<const N: usize>(mut members: [(Value, Member); N]) -> [(Value, Member); N] {
    let mut n = 1;
    while n < N {
        let mut at = n;
        while at > 0 && members[at].0.bits() < members[at - 1].0.bits() {
            members.swap(at, at - 1);
            at -= 1;
        }
        n += 1;
    }
    members
}

/// The modules that the VM itself has.
const OWN: &[&Module] = &[
    &system::SYS,
    &system::IMPLEMENTATION,
    &system::GC,
    &system::MICROPYTHON,
    &math::MATH,
    &structs::STRUCT,
    &crate::vm::json::MODULE,
    &random::MODULE,
    &time::TIME_MODULE,
];
const _: ModuleList = ModuleList::checked(OWN);

/// The modules that an owner adds to a VM, checked as a whole.
pub struct ModuleList {
    modules: &'static [&'static Module],
}

impl ModuleList {
    #[allow(
        clippy::indexing_slicing,
        clippy::panic,
        reason = "evaluated by the compiler for a static list, which rejects both"
    )]
    /// As [`ModuleList::checked`], and no module may have the name of one of
    /// the VM.
    pub const fn new(modules: &'static [&'static Module]) -> Self {
        let mut at = 0;
        while at < modules.len() {
            let mut own = 0;
            while own < OWN.len() {
                assert!(
                    modules[at].name.bits() != OWN[own].name.bits(),
                    "a module of the VM has this name"
                );
                own += 1;
            }
            at += 1;
        }
        Self::checked(modules)
    }

    /// For constants only: a list that is too long, has a name twice or lacks
    /// a submodule of one of its modules does not compile. At run time it
    /// would panic.
    #[allow(
        clippy::indexing_slicing,
        clippy::panic,
        reason = "evaluated by the compiler for a static list, which rejects both"
    )]
    const fn checked(modules: &'static [&'static Module]) -> Self {
        assert!(modules.len() <= MAX_MODULES - OWN.len(), "too many modules");
        let mut at = 0;
        while at < modules.len() {
            let mut other = at + 1;
            while other < modules.len() {
                assert!(
                    modules[at].name.bits() != modules[other].name.bits(),
                    "two modules have one name"
                );
                other += 1;
            }
            let members = modules[at].members;
            let mut n = 0;
            while n < members.len() {
                if let Member::Module(inner) = members[n].1 {
                    assert!(listed(modules, inner.name), "a submodule is not listed");
                }
                if let Member::Type(class) = members[n].1 {
                    assert!(
                        types_of_kind(modules, class.kind()) == 1,
                        "two types have one kind"
                    );
                }
                n += 1;
            }
            at += 1;
        }
        Self { modules }
    }
}

#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const fn types_of_kind(modules: &[&Module], kind: u16) -> usize {
    let mut count = 0;
    let mut at = 0;
    while at < modules.len() {
        let members = modules[at].members;
        let mut n = 0;
        while n < members.len() {
            if let Member::Type(class) = members[n].1
                && class.kind() == kind
            {
                count += 1;
            }
            n += 1;
        }
        at += 1;
    }
    count
}

#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const fn listed(modules: &[&Module], name: Value) -> bool {
    let mut at = 0;
    while at < modules.len() {
        if modules[at].name.bits() == name.bits() {
            return true;
        }
        at += 1;
    }
    false
}

/// The modules of one VM: its own and then the ones of its owner.
#[derive(Clone, Copy)]
pub(crate) struct Modules {
    given: &'static [&'static Module],
    /// The block of [`system::new_state`], `NULL` before a program.
    state: Value,
}

impl Default for Modules {
    fn default() -> Self {
        Self {
            given: &[],
            state: Value::NULL,
        }
    }
}

impl Modules {
    /// Adds the modules of the owner.
    pub(crate) fn give(&mut self, list: &ModuleList) {
        self.given = list.modules;
    }

    pub(crate) fn state(self) -> Value {
        self.state
    }

    pub(crate) fn set_state(&mut self, state: Value) {
        self.state = state;
    }

    fn get(self, number: usize) -> Option<&'static Module> {
        let module = match OWN.get(number) {
            Some(module) => module,
            None => self.given.get(number.checked_sub(OWN.len())?)?,
        };
        Some(*module)
    }

    fn all(self) -> impl Iterator<Item = &'static Module> {
        OWN.iter().chain(self.given).copied()
    }

    /// The module with this name and its number. The lists are short and fixed.
    fn find(self, name: Value) -> Option<(usize, &'static Module)> {
        self.all().enumerate().find(|(_, m)| m.name == name)
    }
}

/// The value of member `slot` of module `number`, where slot 0 is the module.
fn immediate(number: usize, slot: usize) -> Result<Value, Fault> {
    let number = u32::try_from(number).map_err(|_| Fault::Corrupt)?;
    let slot = u32::try_from(slot).map_err(|_| Fault::Corrupt)?;
    if number as usize >= MAX_MODULES || slot > MEMBER_MASK {
        return Err(Fault::Corrupt);
    }
    Value::module((number << MEMBER_BITS | slot) << METHOD_BITS).ok_or(Fault::Corrupt)
}

/// The number of the module, the slot and the method of an immediate.
fn parts(value: Value) -> Option<(usize, usize, usize)> {
    match value.class() {
        Class::Module(index) => Some((
            (index >> (METHOD_BITS + MEMBER_BITS)) as usize,
            (index >> METHOD_BITS & MEMBER_MASK) as usize,
            (index & ((1 << METHOD_BITS) - 1)) as usize,
        )),
        _ => None,
    }
}

/// Whether a value is a module object.
pub(crate) fn is_module(value: Value) -> bool {
    matches!(parts(value), Some((_, 0, 0)))
}

fn module_of(modules: Modules, value: Value) -> Option<(usize, &'static Module)> {
    match parts(value)? {
        (number, 0, 0) => Some((number, modules.get(number)?)),
        _ => None,
    }
}

/// The member of a module that a value with a slot stands for.
fn member_of(modules: Modules, number: usize, slot: usize) -> Option<Member> {
    let members = modules.get(number)?.members;
    Some(members.get(slot.checked_sub(1)?)?.1)
}

/// The name of member `at` of the built-in module that `value` is.
pub(crate) fn member_name(modules: Modules, value: Value, at: usize) -> Option<Value> {
    let (_, module) = module_of(modules, value)?;
    Some(module.members.get(at)?.0)
}

/// What a value of the classes `Object` and `Module` stands for.
pub(crate) enum Resolved {
    /// A static object of the VM.
    Object(&'static Object),
    /// A module object.
    Module,
    /// A function of a module, or a method of a type of handles.
    Function(&'static Function),
    /// A type of handles.
    Class(&'static PyType),
}

/// The one place that says what such a value is, for the callables and the
/// types that code meets as values.
pub(crate) fn resolve(modules: Modules, value: Value) -> Option<Resolved> {
    match value.class() {
        Class::Object(_) => static_object(value).map(Resolved::Object),
        _ if is_module(value) => Some(Resolved::Module),
        _ => class(modules, value)
            .map(Resolved::Class)
            .or_else(|| function(modules, value).map(Resolved::Function)),
    }
}

/// The function that a value of a member or of a method stands for.
pub(crate) fn function(modules: Modules, value: Value) -> Option<&'static Function> {
    let (number, slot, method) = parts(value)?;
    match (member_of(modules, number, slot)?, method.checked_sub(1)) {
        (Member::Function(function), None) => Some(function),
        (Member::Type(class), Some(method)) => class.method_at(method),
        _ => None,
    }
}

/// The type of handles that a value stands for.
pub(crate) fn class(modules: Modules, value: Value) -> Option<&'static PyType> {
    match parts(value)? {
        (number, slot, 0) => match member_of(modules, number, slot)? {
            Member::Type(class) => Some(class),
            _ => None,
        },
        _ => None,
    }
}

/// The value of method `at` of the type that `class` is.
pub(crate) fn method(class: Value, at: usize) -> Result<Value, Fault> {
    let (number, slot, _) = parts(class).ok_or(Fault::Corrupt)?;
    let value = immediate(number, slot)?;
    let index = match value.class() {
        Class::Module(index) => index,
        _ => return Err(Fault::Corrupt),
    };
    let method = u32::try_from(at + 1).map_err(|_| Fault::Corrupt)?;
    Value::module(index | method).ok_or(Fault::Corrupt)
}

/// The value of the type of handles of this kind.
pub(crate) fn type_of_kind(modules: Modules, kind: u16) -> Result<Option<Value>, Fault> {
    for (number, module) in modules.all().enumerate() {
        for (at, &(_, member)) in module.members.iter().enumerate() {
            if matches!(member, Member::Type(class) if class.kind() == kind) {
                return immediate(number, at + 1).map(Some);
            }
        }
    }
    Ok(None)
}

/// The value of a member, which is made now if the table cannot hold it.
fn value_of(
    cx: &mut Context<'_, '_>,
    number: usize,
    at: usize,
    member: Member,
) -> Result<Value, Fault> {
    match member {
        Member::Value(value) => Ok(value),
        Member::Float(x) => float::new(cx.heap, x),
        Member::Str(text) => text_value(cx, text),
        Member::Host(which) => {
            let text = match which {
                HostText::Platform => cx.host.platform(),
                HostText::Machine => cx.host.machine(),
            };
            text_value(cx, text)
        }
        Member::Int(n) => int::from_i64(cx.heap, n),
        Member::Tuple(items) => {
            let tuple = cx.heap.alloc_filling(Kind::Tuple, items.len())?;
            cx.heap.fill(tuple, items)?;
            Ok(tuple)
        }
        Member::State(at) => system::get(cx.heap, cx.modules.state(), at),
        Member::Bytes(bytes) => {
            cx.charge(bytes.len() / 4);
            alloc_text(cx.heap, Kind::Bytes, bytes)
        }
        Member::Function(_) | Member::Type(_) => immediate(number, at + 1),
        Member::Module(module) => {
            let number = cx.modules.find(module.name).ok_or(Fault::Corrupt)?.0;
            immediate(number, 0)
        }
    }
}

fn text_value(cx: &mut Context<'_, '_>, text: &str) -> Result<Value, Fault> {
    match find_static(text.as_bytes()) {
        Some(name) => Ok(name),
        None => {
            cx.charge(text.len() / 4);
            alloc_text(cx.heap, Kind::Str, text.as_bytes())
        }
    }
}

/// `sys.path = value`, the one store that a built-in module takes
/// (`MICROPY_PY_SYS_ATTR_DELEGATION`).
fn set_attribute(
    cx: &mut Context<'_, '_>,
    module: Value,
    name: Value,
    value: Value,
) -> Result<Reply, Fault> {
    let sys = module_of(cx.modules, module).is_some_and(|(_, m)| m.name == system::SYS.name);
    if !sys || name != required("path") || value.is_null() {
        return Ok(Reply::Unsupported);
    }
    system::set(cx.heap, cx.modules.state(), system::PATH, value)?;
    Ok(Reply::Value(Value::NONE))
}

/// The attribute `name` of a module, `None` if there is none or the value is no
/// module. `__name__` is there for every module.
pub(crate) fn member(
    cx: &mut Context<'_, '_>,
    value: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let Some((number, module)) = module_of(cx.modules, value) else {
        return Ok(None);
    };
    if name == names::__NAME__ {
        return Ok(Some(module.name));
    }
    match module.find(name) {
        Some((at, member)) => value_of(cx, number, at, member).map(Some),
        None => Ok(None),
    }
}

/// The next name that `from module import *` stores, from position `from` of
/// the table on: the position behind it, the name and its value. `None` behind
/// the last one. Names that start with `_` are not public.
pub(crate) fn public(
    cx: &mut Context<'_, '_>,
    value: Value,
    from: usize,
) -> Result<Option<(usize, Value, Value)>, Fault> {
    // What a program has put into `sys.modules` has its names in a dictionary
    // of its own, which comes with the modules of files.
    let Some((number, module)) = module_of(cx.modules, value) else {
        return Err(cx.raise(Error::NotImplemented(Later::Rs32)));
    };
    for (at, &(name, member)) in module.members.iter().enumerate().skip(from) {
        let Class::Name(id) = name.class() else {
            return Err(Fault::Corrupt);
        };
        // `sys.path` is not in the table there, for it can be replaced.
        let hidden = matches!(member, Member::State(system::PATH));
        if !hidden && !static_text(id).ok_or(Fault::Corrupt)?.starts_with(b"_") {
            return Ok(Some((at + 1, name, value_of(cx, number, at, member)?)));
        }
    }
    Ok(None)
}

/// The modules that a file of the same name comes before, those that
/// MicroPython registers as extensible.
const EXTENSIBLE: &[&[u8]] = &[b"json", b"random", b"struct", b"time"];

/// The built-in module of this name, of those that a file comes before with
/// `behind_files` and of the others without.
pub(crate) fn built_in(
    modules: Modules,
    name: Value,
    behind_files: bool,
) -> Result<Option<Value>, Fault> {
    let extensible = EXTENSIBLE
        .iter()
        .any(|&text| find_static(text) == Some(name));
    if extensible != behind_files {
        return Ok(None);
    }
    modules
        .find(name)
        .map(|(number, _)| immediate(number, 0))
        .transpose()
}

/// The submodule `name` of a built-in module.
pub(crate) fn submodule(
    modules: Modules,
    outer: Value,
    name: Value,
) -> Result<Option<Value>, Fault> {
    let inner = module_of(modules, outer).and_then(|(_, module)| module.find(name));
    let Some((_, Member::Module(inner))) = inner else {
        return Ok(None);
    };
    let number = modules.find(inner.name).ok_or(Fault::Corrupt)?.0;
    immediate(number, 0).map(Some)
}

/// What `sys.modules` has under this name. With an empty `sys.path` only the
/// built-in modules count, as in MicroPython.
fn loaded(cx: &mut Context<'_, '_>, name: &[u8]) -> Result<Option<Value>, Fault> {
    let path = system::get(cx.heap, cx.modules.state(), system::PATH)?;
    let empty = path == Value::EMPTY_TUPLE
        || (path.is_reference()
            && cx.heap.kind(path)? == Kind::List
            && list::get(cx.heap, path, 0)?.is_none());
    if empty {
        return Ok(None);
    }
    let modules = system::get(cx.heap, cx.modules.state(), system::MODULES)?;
    if dict::used(cx.heap, modules)? == 0 {
        return Ok(None);
    }
    let name = match find_static(name) {
        Some(name) => name,
        None => cx
            .names
            .intern(cx.heap, name)?
            .map_err(|_| Fault::Corrupt)?,
    };
    dict::get(cx.heap, modules, name)
}

/// `import name` of what needs no file: the module, or with `leaf` unset the
/// first package of a dotted name, `None` when a file has to be looked for.
/// What a program has put into `sys.modules` comes before a built-in module.
/// The built-in modules `__main__` and those that a file comes before are the
/// caller's.
pub(crate) fn import(
    cx: &mut Context<'_, '_>,
    name: Value,
    leaf: bool,
) -> Result<Option<Value>, Fault> {
    let mut buffer = [0; MAX_NAME];
    let text = str_bytes(cx.heap, name)?;
    let len = text.len();
    buffer
        .get_mut(..len)
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(text);
    let text = buffer.get(..len).ok_or(Fault::Corrupt)?;
    cx.charge(len / 4);
    let files = cx.host.files().is_some();

    let (mut top, mut at) = (Value::NULL, Value::NULL);
    // The bytes of the name that have been found.
    let mut end = 0;
    for part in text.split(|&byte| byte == b'.') {
        end += part.len() + usize::from(!at.is_null());
        let prefix = text.get(..end).ok_or(Fault::Corrupt)?;
        // Each prefix is hashed and looked up.
        cx.charge(end / 4);
        let found = match loaded(cx, prefix)? {
            Some(value) => Some(value),
            None => match find_static(part) {
                Some(part) if at.is_null() => match built_in(cx.modules, part, false)? {
                    None if !files => built_in(cx.modules, part, true)?,
                    found => found,
                },
                Some(part) => submodule(cx.modules, at, part)?,
                None => None,
            },
        };
        let Some(found) = found else {
            // A package of a file may have it, and a file may give the first.
            if files {
                return Ok(None);
            }
            let missing = match end == len {
                true => name,
                false => cx
                    .names
                    .intern(cx.heap, prefix)?
                    .map_err(|_| Fault::Corrupt)?,
            };
            return Err(cx.raise(Error::NoModule(missing)));
        };
        if at.is_null() {
            top = found;
        }
        at = found;
    }
    Ok(Some(if leaf { at } else { top }))
}

/// The type of a module object.
pub(crate) static MODULE: Type = Type {
    name: names::MODULE,
    object: object::MODULE_TYPE,
    attribute: Some(member),
    set_attribute: Some(set_attribute),
    print: Some(print),
    ..EMPTY_SLOTS
};

/// The type of the module of a file and of `__main__`, a block with its
/// dictionary. `ops::load` reads its attributes.
pub(crate) static FILE_MODULE: Type = Type {
    name: names::MODULE,
    object: object::MODULE_TYPE,
    set_attribute: Some(set_file_attribute),
    ..EMPTY_SLOTS
};

/// A module object with these globals.
pub(crate) fn new_file_module(heap: &mut Heap<'_>, globals: Value) -> Result<Value, Fault> {
    let module = heap.alloc(Kind::Module, 1)?;
    match heap.values_mut(module)?.set(0, globals) {
        true => Ok(module),
        false => Err(Fault::Corrupt),
    }
}

/// The dictionary of a module object, `None` for another value.
pub(crate) fn globals_of(heap: &Heap<'_>, value: Value) -> Result<Option<Value>, Fault> {
    if !value.is_reference() || heap.kind(value)? != Kind::Module {
        return Ok(None);
    }
    heap.values(value)?.get(0).ok_or(Fault::Corrupt).map(Some)
}

/// `module.name`, as `module_attr`: the dictionary, then `__dict__`, then
/// what `__getattr__` of the module gives.
pub(crate) fn file_attribute(
    cx: &mut Context<'_, '_>,
    module: Value,
    name: Value,
) -> Result<Loaded, Fault> {
    let globals = globals_of(cx.heap, module)?.ok_or(Fault::Corrupt)?;
    if let Some(value) = dict::get(cx.heap, globals, name)? {
        return Ok(Loaded::Found(value, Value::NULL));
    }
    if name == names::__DICT__ {
        return Ok(Loaded::Found(globals, Value::NULL));
    }
    if name != names::__GETATTR__
        && let Some(getter) = dict::get(cx.heap, globals, names::__GETATTR__)?
    {
        return Ok(Loaded::Call(Invoke::new(getter, Value::NULL, &[name])?));
    }
    let class = ops::type_name(cx, module)?;
    Err(cx.raise(Error::NoAttribute { class, name }))
}

fn set_file_attribute(
    cx: &mut Context<'_, '_>,
    module: Value,
    name: Value,
    value: Value,
) -> Result<Reply, Fault> {
    let globals = globals_of(cx.heap, module)?.ok_or(Fault::Corrupt)?;
    if value.is_null() {
        cx.charge(dict::delete_cost(cx.heap, globals, name)?);
        return match dict::delete(cx.heap, globals, name)? {
            true => Ok(Reply::Value(Value::NONE)),
            false => Err(cx.raise(Error::Key(name))),
        };
    }
    cx.charge(dict::store_cost(cx.heap, globals, name)?);
    Ok(match dict::set_step(cx.heap, globals, name, value)? {
        true => Reply::Value(Value::NONE),
        false => Reply::More,
    })
}

/// The type of a function of a module: that of any function, without the
/// attributes of a function of Python.
pub(crate) static MODULE_FUNCTION: Type = Type {
    name: names::FUNCTION,
    object: object::FUNCTION_TYPE,
    ..EMPTY_SLOTS
};

/// The parts of `<module 'name'>`.
pub(crate) fn shown(cx: &Context<'_, '_>, value: Value) -> Result<[&'static [u8]; 3], Fault> {
    let (_, module) = module_of(cx.modules, value).ok_or(Fault::Corrupt)?;
    let Class::Name(id) = module.name.class() else {
        return Err(Fault::Corrupt);
    };
    let name = static_text(id).ok_or(Fault::Corrupt)?;
    Ok([b"<module '", name, b"'>"])
}

fn print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    for part in shown(cx, value)? {
        cx.host.write(part);
    }
    Ok(())
}

/// `repr(module)` as a new `str`.
pub(crate) fn repr(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    let parts = shown(cx, value)?;
    joined(cx, parts)
}

/// A new `str` of static parts.
pub(crate) fn joined(cx: &mut Context<'_, '_>, parts: [&[u8]; 3]) -> Result<Value, Fault> {
    let len = parts.iter().map(|part| part.len()).sum();
    let text = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
    let mut target = cx.heap.bytes_mut(text)?;
    for part in parts {
        let (now, rest) = target
            .split_at_mut_checked(part.len())
            .ok_or(Fault::Corrupt)?;
        now.copy_from_slice(part);
        target = rest;
    }
    Ok(text)
}
