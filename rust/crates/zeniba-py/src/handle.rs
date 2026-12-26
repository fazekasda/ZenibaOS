//! Handles: Python objects that stand for a system object of the host, and the
//! types that they have.
//!
//! A handle is a block with three words: the number that the host gave, the
//! value of its type and the kind of the type. The number has its own
//! generation, so the host tells a stale one from a new one; 0 means closed.
//! The arena holds nothing else of the object, so no Rust reference to it
//! lives there. A handle that dies in a collection is closed by the host.
//!
//! The type is a member of a module of `#[py_module]`. The methods of a type
//! and `close`, `with` and `repr`, which every handle has, are found from the
//! value in the block without a search.

use core::any::Any;
use core::marker::PhantomData;

use crate::bind::{Arg, Done, Function, Py, Ret, own};
use crate::heap::{Heap, Kind};
use crate::object::{self, Builtin, Type};
use crate::ops::types::EMPTY_SLOTS;
use crate::{Class, Context, Error, Fault, Value, module, names};

const NUMBER: usize = 0;
const KIND: usize = 2;
const WORDS: usize = 3;

/// The methods per type that a value has room for, less than 256.
pub(crate) const MAX_METHODS: usize = 255;

/// A type of handles, as `#[py_class]` writes it.
pub struct PyType {
    name: Value,
    /// Tells the types apart for the host and the wrappers. No two types of
    /// the modules of a VM have the same.
    kind: u16,
    methods: &'static [(Value, &'static Function)],
    /// Attributes that are read by a function of the handle.
    getters: &'static [(Value, &'static Function)],
}

/// The names that every handle has, which a type cannot use for its own.
const fn reserved(name: Value) -> bool {
    name.bits() == names::CLOSE.bits()
        || name.bits() == names::__ENTER__.bits()
        || name.bits() == names::__EXIT__.bits()
        || name.bits() == names::__CLASS__.bits()
}

#[allow(
    clippy::indexing_slicing,
    clippy::panic,
    reason = "evaluated by the compiler for a static table, which rejects both"
)]
const fn check(table: &[(Value, &Function)]) {
    assert!(table.len() <= MAX_METHODS, "too many methods");
    let mut at = 0;
    while at < table.len() {
        assert!(
            matches!(table[at].0.class(), Class::Name(_)),
            "a method has a name"
        );
        assert!(!reserved(table[at].0), "every handle has this name already");
        assert!(
            at == 0 || table[at - 1].0.bits() < table[at].0.bits(),
            "the names are not ordered, or one is there twice"
        );
        at += 1;
    }
}

impl PyType {
    /// For constants only: the tables in the order that [`ordered`] gives.
    pub const fn new(
        name: Value,
        kind: u16,
        methods: &'static [(Value, &'static Function)],
        getters: &'static [(Value, &'static Function)],
    ) -> Self {
        check(methods);
        check(getters);
        Self {
            name,
            kind,
            methods,
            getters,
        }
    }

    pub const fn name(&self) -> Value {
        self.name
    }

    pub const fn kind(&self) -> u16 {
        self.kind
    }

    pub(crate) fn method_at(&self, at: usize) -> Option<&'static Function> {
        self.methods.get(at).map(|m| m.1)
    }

    fn find(
        table: &[(Value, &'static Function)],
        name: Value,
    ) -> Option<(usize, &'static Function)> {
        let at = table
            .binary_search_by_key(&name.bits(), |entry| entry.0.bits())
            .ok()?;
        Some((at, table.get(at)?.1))
    }
}

/// The methods or getters in the order that [`PyType::new`] wants. For
/// constants only.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
pub const fn ordered<const N: usize>(
    mut table: [(Value, &'static Function); N],
) -> [(Value, &'static Function); N] {
    let mut n = 1;
    while n < N {
        let mut at = n;
        while at > 0 && table[at].0.bits() < table[at - 1].0.bits() {
            table.swap(at, at - 1);
            at -= 1;
        }
        n += 1;
    }
    table
}

/// The words of a handle block.
struct Block {
    number: u32,
    class: Value,
    kind: u16,
}

fn parts(heap: &Heap<'_>, value: Value) -> Result<Option<Block>, Fault> {
    if !value.is_reference() || heap.kind(value)? != Kind::Handle {
        return Ok(None);
    }
    let &[number, class, kind, ..] = heap.payload(value)? else {
        return Err(Fault::Corrupt);
    };
    Ok(Some(Block {
        number,
        class: Value::from_bits(class),
        kind: u16::try_from(kind).map_err(|_| Fault::Corrupt)?,
    }))
}

fn block(cx: &mut Context<'_, '_>, value: Value) -> Result<Block, Fault> {
    match parts(cx.heap, value)? {
        Some(block) => Ok(block),
        None => Err(cx.raise(Error::WrongArgumentType)),
    }
}

/// Whether a value is a handle.
pub(crate) fn is(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Handle)
}

/// The kind and number of a dead handle that the host has not closed yet.
pub(crate) fn dead(payload: &[u32]) -> Option<(u16, u32)> {
    let number = *payload.get(NUMBER)?;
    let kind = u16::try_from(*payload.get(KIND)?).ok()?;
    (number != 0).then_some((kind, number))
}

/// The attribute `name` of a handle: its value and what it is bound to.
pub(crate) fn attribute(
    cx: &mut Context<'_, '_>,
    handle: Value,
    name: Value,
) -> Result<(Value, Value), Fault> {
    let block = block(cx, handle)?;
    if name == names::__CLASS__ {
        return Ok((block.class, Value::NULL));
    }
    if let Some(builtin) = shared(name) {
        return Ok((builtin, handle));
    }
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    if let Some((at, _)) = PyType::find(class.methods, name) {
        return Ok((module::method(block.class, at)?, handle));
    }
    if let Some((_, getter)) = PyType::find(class.getters, name) {
        let value = getter.invoke(cx, &[handle], &[])?;
        return Ok((value, Value::NULL));
    }
    Err(cx.raise(Error::NoAttribute {
        class: class.name,
        name,
    }))
}

/// The attribute `name` of a type of handles, unbound.
pub(crate) fn type_attribute(
    cx: &mut Context<'_, '_>,
    value: Value,
    class: &'static PyType,
    name: Value,
) -> Result<Value, Fault> {
    if name == names::__NAME__ {
        return Ok(class.name);
    }
    if let Some(builtin) = shared(name) {
        return Ok(builtin);
    }
    if let Some((at, _)) = PyType::find(class.methods, name) {
        return module::method(value, at);
    }
    Err(cx.raise(Error::TypeNoAttribute {
        class: class.name,
        name,
    }))
}

/// The methods that every handle has.
fn shared(name: Value) -> Option<Value> {
    match name {
        names::CLOSE => Some(object::HANDLE_CLOSE),
        names::__ENTER__ => Some(object::HANDLE_ENTER),
        names::__EXIT__ => Some(object::HANDLE_EXIT),
        _ => None,
    }
}

/// `close()`: the host hears of it once. It allocates nothing.
fn close(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[handle, ..] = args else {
        return Err(Fault::Corrupt);
    };
    let found = block(cx, handle)?;
    if found.number != 0 {
        *cx.heap
            .raw_mut(handle)?
            .get_mut(NUMBER)
            .ok_or(Fault::Corrupt)? = 0;
        cx.host.close_handle(found.kind, found.number);
    }
    Ok(Value::NONE)
}

fn enter(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[handle] = args else {
        return Err(Fault::Corrupt);
    };
    block(cx, handle)?;
    Ok(handle)
}

pub(crate) static CLOSE: Builtin = Builtin {
    name: names::CLOSE,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: close,
};

pub(crate) static ENTER: Builtin = Builtin {
    name: names::__ENTER__,
    owner: Value::NULL,
    min: 1,
    max: 1,
    function: enter,
};

/// `__exit__(type, value, traceback)`, which closes and lets the exception go
/// on.
pub(crate) static EXIT: Builtin = Builtin {
    name: names::__EXIT__,
    owner: Value::NULL,
    min: 4,
    max: 4,
    function: close,
};

/// `<name>`, the parts of `repr` of a handle.
fn shown(cx: &Context<'_, '_>, value: Value) -> Result<[&'static [u8]; 3], Fault> {
    let block = parts(cx.heap, value)?.ok_or(Fault::Corrupt)?;
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    let Class::Name(id) = class.name.class() else {
        return Err(Fault::Corrupt);
    };
    let name = names::static_text(id).ok_or(Fault::Corrupt)?;
    Ok([b"<", name, b">"])
}

fn print(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    for part in shown(cx, value)? {
        cx.host.write(part);
    }
    Ok(())
}

/// `repr(handle)` as a new `str`.
pub(crate) fn repr(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    let parts = shown(cx, value)?;
    module::joined(cx, parts)
}

/// The type of every handle for the operators. Its own name and `__class__` come
/// from the block, so it has no object of its own.
pub(crate) static HANDLE: Type = Type {
    name: names::OBJECT,
    print: Some(print),
    ..EMPTY_SLOTS
};

/// The Rust type that `#[py_class]` gives a type of handles.
pub trait PyClass {
    const KIND: u16;
}

/// An argument that is a handle of the type `T`: its number, which is not 0.
pub struct Handle<T> {
    number: u32,
    class: PhantomData<T>,
}

impl<T> Clone for Handle<T> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<T> Copy for Handle<T> {}

impl<T> Handle<T> {
    /// The number that the host gave. The host may still say that it is
    /// stale, such as for an object whose other side is gone.
    pub fn number(self) -> u32 {
        self.number
    }
}

/// `TypeError` for anything else than a handle of `T`, `OSError` for a closed
/// one.
impl<T: PyClass> Arg for Handle<T> {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let block = block(cx, value)?;
        if block.kind != T::KIND {
            return Err(cx.raise(Error::WrongArgumentType));
        }
        if block.number == 0 {
            return Err(cx.raise(Error::Raised(object::OS_ERROR)));
        }
        Ok(Self {
            number: block.number,
            class: PhantomData,
        })
    }
}

/// A new handle of type `T` that stands for nothing yet: the memory is taken
/// before the host opens the object. It is the result of the function.
pub struct NewHandle<T> {
    value: Value,
    class: PhantomData<T>,
}

impl<T> Ret for NewHandle<T> {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        Ok(self.value)
    }
}
impl<T> Done for NewHandle<T> {}

/// Where the number of an opened object goes.
pub struct Opening<'p, T> {
    words: &'p mut [u32],
    value: NewHandle<T>,
}

impl<T> Opening<'_, T> {
    /// Gives the handle the number of what the host opened, which is not 0.
    pub fn opened(self, number: u32) -> NewHandle<T> {
        if let Some(word) = self.words.get_mut(NUMBER) {
            *word = number;
        }
        self.value
    }
}

impl<'p> Py<'p, '_, '_> {
    /// A handle for an object that the host is about to open. `RuntimeError`
    /// if no module of this VM has the type.
    pub fn new_handle<T: PyClass>(&mut self) -> Result<NewHandle<T>, Fault> {
        let cx = &mut self.cx;
        let Some(class) = module::type_of_kind(cx.modules, T::KIND)? else {
            return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
        };
        let value = cx.heap.alloc(Kind::Handle, WORDS)?;
        let words = cx.heap.raw_mut(value)?;
        let words = words.get_mut(..WORDS).ok_or(Fault::Corrupt)?;
        words.copy_from_slice(&[0, class.bits(), u32::from(T::KIND)]);
        Ok(NewHandle {
            value,
            class: PhantomData,
        })
    }

    /// The owner's host and the place for the number of the object that it
    /// opens. A handle that gets no number is not closed.
    pub fn commit_opening<H: Any, T>(
        self,
        handle: NewHandle<T>,
    ) -> Result<(&'p mut H, Opening<'p, T>), Fault> {
        let cx = self.cx;
        own::<H>(cx)?;
        let words = cx.heap.raw_mut(handle.value)?;
        let host = cx.host.as_any().downcast_mut().ok_or(Fault::Corrupt)?;
        Ok((
            host,
            Opening {
                words,
                value: handle,
            },
        ))
    }
}
