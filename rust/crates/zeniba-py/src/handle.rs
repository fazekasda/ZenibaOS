//! Handles: Python objects that stand for a system object of the host, and the
//! types that they have.
//!
//! A handle is a block with four words: the number that the host gave, which
//! takes two, the value of its type and the kind of the type. The number is as
//! wide as a key of `zeniba-core`, with its own generation, so the host tells a
//! stale one from a new one; 0 means closed.
//! The arena holds nothing else of the object, so no Rust reference to it
//! lives there. A handle that dies in a collection is closed by the host.
//!
//! The type is a member of a module of `#[py_module]`. The methods of a type
//! and `close`, `with` and `repr`, which every handle has, are found from the
//! value in the block without a search.
//!
//! A type with a `__next__` that waits makes its handles iterators: a loop and
//! `next` call it, and its `None` ends them. The word of the kind has a bit for
//! that, so this is known from the heap alone.

use core::any::Any;
use core::marker::PhantomData;
use core::num::NonZeroU64;

use crate::bind::{self, MAX_PARAMS};
use crate::bind::{Arg, Call, Done, Function, Kept, Lend, NewBytes, Param, Py, Ret, own};
use crate::heap::{Heap, Kind};
use crate::memoryview;
use crate::object::{self, Type};
use crate::ops;
use crate::ops::types::EMPTY_SLOTS;
use crate::{Class, Context, Error, Fault, Later, Value, module, names};

/// The low and the high word of the number.
const NUMBER: usize = 0;
const CLASS: usize = 2;
const KIND: usize = 3;
const WORDS: usize = 4;
/// The words, and behind them the value that a module attaches.
const SIZE: usize = WORDS + 1;
/// In the word of the kind: the handle is an iterator.
const ITERATOR: u32 = 1 << 16;

/// The methods per type that a value has room for. The four method numbers
/// behind them are those of `close`, `__enter__`, `__exit__` and `__iter__`.
pub(crate) const MAX_METHODS: usize = 251;

/// A type of handles, as `#[py_class]` writes it.
pub struct PyType {
    name: Value,
    /// Tells the types apart for the host and the wrappers. No two types of
    /// the modules of a VM have the same.
    kind: u16,
    methods: &'static [(Value, &'static Function)],
    /// Attributes that are read by a function of the handle.
    getters: &'static [(Value, &'static Function)],
    /// `close`, `__enter__`, `__exit__` and, for an iterator, `__iter__`,
    /// which check the kind of this type.
    shared: [Function; 4],
    /// The `__next__` that waits, of a type whose handles are iterators.
    next: Option<&'static Function>,
    /// The type for the operators and in errors.
    slots: Type,
}

/// The names that every handle has, which a type cannot use for its own.
const fn reserved(name: Value) -> bool {
    name.bits() == names::CLOSE.bits()
        || name.bits() == names::__ENTER__.bits()
        || name.bits() == names::__EXIT__.bits()
        || name.bits() == names::__ITER__.bits()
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
    /// For constants only: the tables in the order that [`ordered`] gives. A
    /// name is in one of the two only.
    #[allow(
        clippy::indexing_slicing,
        clippy::panic,
        reason = "evaluated by the compiler for a static table, which rejects both"
    )]
    pub const fn new<T: PyClass>(
        name: Value,
        methods: &'static [(Value, &'static Function)],
        getters: &'static [(Value, &'static Function)],
    ) -> Self {
        check(methods);
        check(getters);
        let mut at = 0;
        while at < getters.len() {
            let mut other = 0;
            while other < methods.len() {
                assert!(
                    getters[at].0.bits() != methods[other].0.bits(),
                    "a getter and a method have one name"
                );
                other += 1;
            }
            at += 1;
        }
        let mut next = None;
        let mut at = 0;
        while at < methods.len() {
            if methods[at].0.bits() == names::__NEXT__.bits() {
                assert!(
                    matches!(methods[at].1.call, Call::Waits { .. }),
                    "`__next__` is a function that waits"
                );
                // A loop gives the handle and nothing else, and the VM
                // looks at the first argument only.
                let function = methods[at].1;
                assert!(
                    function.params.len() == 1
                        && function.params[0].required
                        && !function.keywords
                        && !function.rest,
                    "`__next__` takes the handle alone: no rest, no keywords, no default"
                );
                next = Some(methods[at].1);
            }
            at += 1;
        }
        Self {
            name,
            next,
            kind: T::KIND,
            methods,
            getters,
            shared: [
                Function::new(SELF, false, false, close_of::<T>),
                Function::new(SELF, false, false, enter_of::<T>),
                Function::new(EXIT_PARAMS, false, false, exit_of::<T>),
                // `__iter__` gives the handle, as `__enter__` does.
                Function::new(SELF, false, false, enter_of::<T>),
            ],
            slots: Type {
                name,
                print: Some(print),
                // A loop asks for this, and goes the way of `__next__`.
                iterate: match next {
                    Some(_) => Some(walk),
                    None => None,
                },
                ..EMPTY_SLOTS
            },
        }
    }

    pub(crate) const fn slots(&self) -> &Type {
        &self.slots
    }

    pub const fn name(&self) -> Value {
        self.name
    }

    pub const fn kind(&self) -> u16 {
        self.kind
    }

    pub(crate) fn method_at(&'static self, at: usize) -> Option<&'static Function> {
        match at.checked_sub(MAX_METHODS) {
            Some(shared) => self.shared.get(shared),
            None => self.methods.get(at).map(|m| m.1),
        }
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
    /// 0 when closed.
    number: u64,
    class: Value,
    kind: u16,
}

fn words(number: u64) -> [u32; 2] {
    let [a, b, c, d, e, f, g, h] = number.to_le_bytes();
    [
        u32::from_le_bytes([a, b, c, d]),
        u32::from_le_bytes([e, f, g, h]),
    ]
}

fn number_of(payload: &[u32]) -> Option<u64> {
    let &[low, high] = payload.get(NUMBER..NUMBER + 2)? else {
        return None;
    };
    Some(u64::from(high) << 32 | u64::from(low))
}

fn parts(heap: &Heap<'_>, value: Value) -> Result<Option<Block>, Fault> {
    if !value.is_reference() || heap.kind(value)? != Kind::Handle {
        return Ok(None);
    }
    let payload = heap.payload(value)?;
    let (Some(number), Some(&class), Some(&kind)) =
        (number_of(payload), payload.get(CLASS), payload.get(KIND))
    else {
        return Err(Fault::Corrupt);
    };
    Ok(Some(Block {
        number,
        class: Value::from_bits(class),
        kind: u16::try_from(kind & !ITERATOR).map_err(|_| Fault::Corrupt)?,
    }))
}

/// Whether a value is a handle that is an iterator.
pub(crate) fn is_iterator(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    if !is(heap, value)? {
        return Ok(false);
    }
    let kind = heap.payload(value)?.get(KIND).ok_or(Fault::Corrupt)?;
    Ok(kind & ITERATOR != 0)
}

/// What the next item of a handle is asked with: the method `__next__` of its
/// type, as a value, and the function of it.
pub(crate) fn next_of(
    cx: &Context<'_, '_>,
    handle: Value,
) -> Result<(Value, &'static Function), Fault> {
    let block = parts(cx.heap, handle)?.ok_or(Fault::Corrupt)?;
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    let (at, function) = PyType::find(class.methods, names::__NEXT__).ok_or(Fault::Corrupt)?;
    Ok((module::method(block.class, at)?, function))
}

/// Whether `function` is the `__next__` of the type of `value`.
pub(crate) fn is_next(
    cx: &Context<'_, '_>,
    value: Value,
    function: &'static Function,
) -> Result<bool, Fault> {
    let Some(block) = parts(cx.heap, value)? else {
        return Ok(false);
    };
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    Ok(class.next.is_some_and(|next| core::ptr::eq(next, function)))
}

/// The slot of a walk without a frame, which only a frame can do.
fn walk(cx: &mut Context<'_, '_>, _: Value, _: u32) -> Result<Option<(Value, u32)>, Fault> {
    ops::not_yet(cx, Later::Rs13)
}

fn block(cx: &mut Context<'_, '_>, value: Value) -> Result<Block, Fault> {
    match parts(cx.heap, value)? {
        Some(block) => Ok(block),
        None => Err(cx.raise(Error::WrongArgumentType)),
    }
}

/// A handle of the kind `kind`, else `TypeError`.
fn of_kind(cx: &mut Context<'_, '_>, value: Value, kind: u16) -> Result<Block, Fault> {
    let block = block(cx, value)?;
    if block.kind != kind {
        return Err(cx.raise(Error::WrongArgumentType));
    }
    Ok(block)
}

fn set_number(heap: &mut Heap<'_>, handle: Value, number: u64) -> Result<(), Fault> {
    let target = heap.raw_mut(handle)?.get_mut(NUMBER..NUMBER + 2);
    target
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(&words(number));
    Ok(())
}

/// The type of a handle: the value that stands for it.
pub(crate) fn class_value(heap: &Heap<'_>, value: Value) -> Result<Option<Value>, Fault> {
    Ok(parts(heap, value)?.map(|block| block.class))
}

/// The type of a handle for the operators and errors.
pub(crate) fn type_of(cx: &Context<'_, '_>, value: Value) -> Result<&'static Type, Fault> {
    let block = parts(cx.heap, value)?.ok_or(Fault::Corrupt)?;
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    Ok(class.slots())
}

/// Whether a value is a handle.
pub(crate) fn is(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Handle)
}

/// The number of a handle, 0 once it is closed. `None` for any other value.
pub(crate) fn number(heap: &Heap<'_>, value: Value) -> Result<Option<u64>, Fault> {
    Ok(parts(heap, value)?.map(|block| block.number))
}

/// The kind and number of a dead handle that the host has not closed yet.
pub(crate) fn dead(payload: &[u32]) -> Option<(u16, NonZeroU64)> {
    let number = NonZeroU64::new(number_of(payload)?)?;
    let kind = u16::try_from(*payload.get(KIND)? & !ITERATOR).ok()?;
    Some((kind, number))
}

/// The kind and number of a handle block that is open.
pub(crate) fn open(heap: &Heap<'_>, value: Value) -> Result<Option<(u16, NonZeroU64)>, Fault> {
    let block = parts(heap, value)?.ok_or(Fault::Corrupt)?;
    Ok(NonZeroU64::new(block.number).map(|number| (block.kind, number)))
}

/// A handle block without a type, for tests of what reads shared buffers.
#[cfg(test)]
pub(crate) fn for_tests(heap: &mut Heap<'_>, kind: u16, number: u64) -> Result<Value, Fault> {
    let value = heap.alloc(Kind::Handle, SIZE)?;
    set_number(heap, value, number)?;
    let target = heap.raw_mut(value)?.get_mut(KIND);
    *target.ok_or(Fault::Corrupt)? = u32::from(kind);
    Ok(value)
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
    let class = module::class(cx.modules, block.class).ok_or(Fault::Corrupt)?;
    if let Some(at) = shared(class, name) {
        return Ok((module::method(block.class, at)?, handle));
    }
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
    if let Some(at) = shared(class, name) {
        return module::method(value, at);
    }
    if let Some((at, _)) = PyType::find(class.methods, name) {
        return module::method(value, at);
    }
    Err(cx.raise(Error::TypeNoAttribute {
        class: class.name,
        name,
    }))
}

/// The method number of a name that every handle of the type has.
fn shared(class: &PyType, name: Value) -> Option<usize> {
    let at = match name {
        names::CLOSE => 0,
        names::__ENTER__ => 1,
        names::__EXIT__ => 2,
        // An iterator gives itself, as `__enter__` does.
        names::__ITER__ if class.next.is_some() => 3,
        _ => return None,
    };
    Some(MAX_METHODS + at)
}

const SELF: &[Param] = &[Param {
    name: "self",
    required: true,
}];

/// `__exit__(type, value, traceback)`.
const EXIT_PARAMS: &[Param] = &[
    Param {
        name: "self",
        required: true,
    },
    Param {
        name: "type",
        required: true,
    },
    Param {
        name: "value",
        required: true,
    },
    Param {
        name: "traceback",
        required: true,
    },
];

/// `close()`: the host hears of it once. It allocates nothing.
fn close(cx: &mut Context<'_, '_>, handle: Value, kind: u16) -> Result<Value, Fault> {
    let found = of_kind(cx, handle, kind)?;
    if let Some(number) = NonZeroU64::new(found.number) {
        set_number(cx.heap, handle, 0)?;
        cx.host.close_handle(found.kind, number);
    }
    Ok(Value::NONE)
}

fn close_of<T: PyClass>(
    cx: &mut Context<'_, '_>,
    args: &[Value; MAX_PARAMS],
    _: &[Value],
) -> Result<Value, Fault> {
    let [handle, ..] = *args;
    close(cx, handle, T::KIND)
}

fn enter_of<T: PyClass>(
    cx: &mut Context<'_, '_>,
    args: &[Value; MAX_PARAMS],
    _: &[Value],
) -> Result<Value, Fault> {
    let [handle, ..] = *args;
    of_kind(cx, handle, T::KIND)?;
    Ok(handle)
}

/// Closes and lets the exception go on.
fn exit_of<T: PyClass>(
    cx: &mut Context<'_, '_>,
    args: &[Value; MAX_PARAMS],
    _: &[Value],
) -> Result<Value, Fault> {
    let [handle, ..] = *args;
    close(cx, handle, T::KIND)
}

/// `<name>`, the parts of `repr` of a handle.
pub(crate) fn shown(cx: &Context<'_, '_>, value: Value) -> Result<[&'static [u8]; 3], Fault> {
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

/// The Rust type that `#[py_class]` gives a type of handles.
pub trait PyClass {
    const KIND: u16;
    /// The Python name of the type and of its module.
    const NAME: &'static str;
    const MODULE: &'static str;
}

/// For the code of `#[py_class]` on a `use`: whether the names that it gives
/// are those of the class.
pub const fn same_text(a: &str, b: &str) -> bool {
    let (mut a, mut b) = (a.as_bytes(), b.as_bytes());
    while let ([x, rest_a @ ..], [y, rest_b @ ..]) = (a, b) {
        if *x != *y {
            return false;
        }
        (a, b) = (rest_a, rest_b);
    }
    a.is_empty() && b.is_empty()
}

/// An argument that is a handle of the type `T`.
pub struct Handle<T> {
    value: Value,
    number: NonZeroU64,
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
    pub fn number(self) -> NonZeroU64 {
        self.number
    }
}

/// `TypeError` for anything else than a handle of `T`, `OSError` for a closed
/// one.
impl<T: PyClass> Arg for Handle<T> {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let block = of_kind(cx, value, T::KIND)?;
        let Some(number) = NonZeroU64::new(block.number) else {
            return Err(cx.raise(Error::Raised(object::OS_ERROR)));
        };
        Ok(Self {
            value,
            number,
            class: PhantomData,
        })
    }
}

/// Kept over a wait: the handle stays alive, and the finish function gets it
/// only if it is still open.
impl<T: PyClass> Kept for Handle<T> {
    fn value(&self) -> Value {
        self.value
    }
    fn take_kept(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        Self::take(cx, value)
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

impl<T> NewHandle<T> {
    /// The handle as a value, to go into another one.
    pub fn made(&self) -> Value {
        self.value
    }
}

/// Kept over a wait, for a function that opens its object when it is over.
impl<T: PyClass> Kept for NewHandle<T> {
    fn value(&self) -> Value {
        self.value
    }
    fn take_kept(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        of_kind(cx, value, T::KIND)?;
        Ok(Self {
            value,
            class: PhantomData,
        })
    }
}

/// A handle whose object can have a view: [`Handle`] and [`NewHandle`].
pub trait Viewed {
    #[doc(hidden)]
    fn block(&self) -> Value;
}

impl<T> Viewed for Handle<T> {
    fn block(&self) -> Value {
        self.value
    }
}

impl<T> Viewed for NewHandle<T> {
    fn block(&self) -> Value {
        self.value
    }
}

impl<'p> Py<'p, '_, '_> {
    /// A `memoryview` of the `len` bytes of the shared buffer of a handle,
    /// which the view keeps alive. For a new handle, make it before the host
    /// opens the buffer.
    pub fn shared_view(&mut self, handle: &impl Viewed, len: usize) -> Result<Value, Fault> {
        memoryview::new_shared(self.cx.heap, handle.block(), len)
    }

    /// The kind of a handle and its number, `None` for the number of a closed
    /// one. `None` for another value.
    pub fn handle_parts(&self, value: Value) -> Result<Option<(u16, Option<NonZeroU64>)>, Fault> {
        let block = parts(self.cx.heap, value)?;
        Ok(block.map(|block| (block.kind, NonZeroU64::new(block.number))))
    }

    /// Gives an open handle another number, which the host from then on knows
    /// the object by. For a host that keeps the state of an object in its
    /// number.
    pub fn renumber<T: PyClass>(
        &mut self,
        handle: &Handle<T>,
        number: NonZeroU64,
    ) -> Result<(), Fault> {
        set_number(self.cx.heap, handle.value, number.get())
    }

    /// Opens a new handle, made with [`Py::new_handle`], for an object that
    /// the host has already. It cannot fail, so it comes after everything that
    /// a value needs has been made.
    pub fn open_new<T>(&mut self, handle: &NewHandle<T>, number: NonZeroU64) -> Result<(), Fault> {
        set_number(self.cx.heap, handle.value, number.get())
    }

    /// As [`Py::commit_open`], for two handles that one object of the host
    /// makes.
    pub fn commit_open_two<H: Any, A, B>(
        self,
        first: NewHandle<A>,
        second: NewHandle<B>,
        open: impl FnOnce(&mut H) -> Result<(NonZeroU64, NonZeroU64), Error>,
    ) -> Result<(NewHandle<A>, NewHandle<B>), Fault> {
        let cx = self.cx;
        own::<H>(cx)?;
        let host = bind::part::<H>(cx.host)
            .downcast_mut()
            .ok_or(Fault::Corrupt)?;
        match open(host) {
            Ok((one, two)) => {
                set_number(cx.heap, first.value, one.get())?;
                set_number(cx.heap, second.value, two.get())?;
                Ok((first, second))
            }
            Err(error) => Err(cx.raise(error)),
        }
    }

    /// A handle for an object that the host is about to open. `RuntimeError`
    /// if no module of this VM has the type.
    pub fn new_handle<T: PyClass>(&mut self) -> Result<NewHandle<T>, Fault> {
        let cx = &mut self.cx;
        let Some(class) = module::type_of_kind(cx.modules, T::KIND)? else {
            return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
        };
        let of_class = module::class(cx.modules, class).ok_or(Fault::Corrupt)?;
        let iterator = match of_class.next {
            Some(_) => ITERATOR,
            None => 0,
        };
        let value = cx.heap.alloc(Kind::Handle, SIZE)?;
        let target = cx.heap.raw_mut(value)?.get_mut(CLASS..WORDS);
        target
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(&[class.bits(), u32::from(T::KIND) | iterator]);
        Ok(NewHandle {
            value,
            class: PhantomData,
        })
    }

    /// Lets a new handle hold `value`, which the collector keeps as long as
    /// the handle.
    pub fn attach<T>(&mut self, handle: &NewHandle<T>, value: Value) -> Result<(), Fault> {
        let mut values = self.cx.heap.values_mut(handle.value)?;
        match values.set(0, value) {
            true => Ok(()),
            false => Err(Fault::Corrupt),
        }
    }

    /// What was attached to the handle, if anything.
    pub fn attached<T: PyClass>(&self, handle: &Handle<T>) -> Result<Option<Value>, Fault> {
        let value = self.cx.heap.values(handle.value)?.get(0);
        Ok(value.filter(|value| !value.is_null()))
    }

    /// A tuple of a new handle and new `bytes`, such as for `accept`, made
    /// before the host opens the handle.
    pub fn new_pair<T>(&mut self, handle: &NewHandle<T>, bytes: &NewBytes) -> Result<Value, Fault> {
        let items = [handle.value, bytes.value()];
        let tuple = self.cx.heap.alloc_filling(Kind::Tuple, items.len())?;
        self.cx.heap.fill(tuple, &items)?;
        Ok(tuple)
    }

    /// Lets the owner's host open the object of a new handle: `open` gets the
    /// host and the arguments from the arena, as [`Py::commit_with`] gives
    /// them, and returns the number. An error of `open` is raised, and the
    /// handle is then not closed.
    pub fn commit_open<H: Any, T, L: Lend>(
        self,
        handle: NewHandle<T>,
        args: L,
        open: impl FnOnce(&mut H, L::Out<'_>) -> Result<NonZeroU64, Error>,
    ) -> Result<NewHandle<T>, Fault> {
        let cx = self.cx;
        own::<H>(cx)?;
        let lent = args.lend(cx.heap)?;
        let host = bind::part::<H>(cx.host)
            .downcast_mut()
            .ok_or(Fault::Corrupt)?;
        match open(host, lent) {
            Ok(number) => {
                set_number(cx.heap, handle.value, number.get())?;
                Ok(handle)
            }
            Err(error) => Err(cx.raise(error)),
        }
    }

    /// As [`Py::commit_open`], where the host also writes into new `bytes`,
    /// such as the name of a peer.
    pub fn commit_open_filling<H: Any, T>(
        self,
        handle: NewHandle<T>,
        bytes: &NewBytes,
        open: impl FnOnce(&mut H, &mut [u8]) -> Result<NonZeroU64, Error>,
    ) -> Result<(), Fault> {
        let cx = self.cx;
        own::<H>(cx)?;
        let target = cx.heap.bytes_mut(bytes.value())?;
        let host = bind::part::<H>(cx.host)
            .downcast_mut()
            .ok_or(Fault::Corrupt)?;
        match open(host, target) {
            Ok(number) => set_number(cx.heap, handle.value, number.get()),
            Err(error) => Err(cx.raise(error)),
        }
    }
}
