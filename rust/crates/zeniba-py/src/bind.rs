//! Functions of built-in modules: how their arguments are bound and converted,
//! and how their results become values.
//!
//! `#[py_fn]` of `zeniba-macros` writes a [`Function`] for each function, with
//! a wrapper that calls [`Arg`] for each argument and [`Ret`] for the result.
//! The conversions are here and not in the wrapper, so each is in the image
//! once.
//!
//! A step that runs out of memory runs again after a collection. A function
//! must therefore take its memory before it changes anything outside the VM.
//! The two forms of a function enforce this:
//!
//! - A function without [`Py`] has no way to the host. It may take `&str` and
//!   `&[u8]` that lie in the arena, and returns a value of its own.
//! - A function with [`Py`] may make values as it goes, but reaches the host
//!   to change something only through [`Py::commit`] and its like, which consume
//!   the `Py`, so nothing is allocated afterwards. Its result is one of the
//!   [`Done`] types. It may ask the host through [`Py::ask`] at any time.
//!
//! A function is short: at most 5 ms.

use core::any::Any;

use crate::class;
use crate::heap::{Heap, Kind};
use crate::int;
use crate::names::{self, find_static};
use crate::object;
use crate::string::{self, Text, alloc_text, new_bytes, str_bytes};
use crate::{Context, Error, Fault, Host, Value, bytearray, float, memoryview, ops, seq};

/// The most parameters of a function, without a rest.
pub const MAX_PARAMS: usize = 12;

/// The wrapper of a function: it gets the arguments in the order of the
/// parameters, `NULL` for one that was not given, and then the further ones.
pub type Wrapper = fn(&mut Context<'_, '_>, &[Value; MAX_PARAMS], &[Value]) -> Result<Value, Fault>;

/// What a function returns that can raise.
pub type PyResult<T> = Result<T, Error>;

/// A function of a built-in module.
pub struct Function {
    pub params: &'static [Param],
    /// The parameters can be given by name.
    pub keywords: bool,
    /// It takes any number of further positional arguments.
    pub rest: bool,
    /// Takes the arguments and calls the function.
    pub call: Call,
}

/// The wrapper of the first part of a function that waits.
pub type StartWrapper =
    fn(&mut Context<'_, '_>, &[Value; MAX_PARAMS], &[Value]) -> Result<Started, Fault>;

/// What a function does with its arguments.
pub enum Call {
    /// It gives its value at once.
    Now(Wrapper),
    /// It starts an operation of the host, the process waits, and `finish`
    /// makes the value from the outcome and what was kept.
    Waits {
        start: StartWrapper,
        finish: Wrapper,
    },
}

pub struct Param {
    pub name: &'static str,
    pub required: bool,
}

impl Function {
    /// For constants only: more than [`MAX_PARAMS`] parameters do not compile,
    /// nor does an optional one before a required one, which no stub can say.
    pub const fn new(params: &'static [Param], keywords: bool, rest: bool, call: Wrapper) -> Self {
        Self::of(params, keywords, rest, Call::Now(call))
    }

    /// A function that waits, as [`Function::new`].
    pub const fn waiting(
        params: &'static [Param],
        keywords: bool,
        rest: bool,
        start: StartWrapper,
        finish: Wrapper,
    ) -> Self {
        Self::of(params, keywords, rest, Call::Waits { start, finish })
    }

    #[allow(
        clippy::indexing_slicing,
        clippy::panic,
        reason = "evaluated by the compiler for a static table, which rejects both"
    )]
    const fn of(params: &'static [Param], keywords: bool, rest: bool, call: Call) -> Self {
        assert!(params.len() <= MAX_PARAMS, "too many parameters");
        let mut at = 1;
        while at < params.len() {
            assert!(
                params[at - 1].required || !params[at].required,
                "a required parameter follows an optional one"
            );
            at += 1;
        }
        Self {
            params,
            keywords,
            rest,
            call,
        }
    }

    /// Binds the arguments as the VM holds them, the keywords as pairs of a
    /// name and a value, and calls the function. Not for one that waits.
    ///
    /// The errors are those of MicroPython's built-ins and do not name the
    /// function: with `keywords` those of `mp_arg_parse_all` in
    /// `py/argcheck.c`, else those of a function of fixed arguments.
    pub fn invoke(
        &self,
        cx: &mut Context<'_, '_>,
        positional: &[Value],
        keywords: &[Value],
    ) -> Result<Value, Fault> {
        let Call::Now(call) = self.call else {
            return Err(Fault::Corrupt);
        };
        let (bound, rest) = self.bind(cx, positional, keywords)?;
        call(cx, &bound, rest)
    }

    /// Whether this function waits, so that it needs [`Function::start`].
    pub fn waits(&self) -> bool {
        matches!(self.call, Call::Waits { .. })
    }

    /// Binds the arguments and runs the first part of a function that waits.
    pub(crate) fn start(
        &self,
        cx: &mut Context<'_, '_>,
        positional: &[Value],
        keywords: &[Value],
    ) -> Result<Started, Fault> {
        let Call::Waits { start, .. } = self.call else {
            return Err(Fault::Corrupt);
        };
        let (bound, rest) = self.bind(cx, positional, keywords)?;
        start(cx, &bound, rest)
    }

    /// Runs the second part with the outcome and what was kept.
    pub(crate) fn finish(&self, cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
        let Call::Waits { finish, .. } = self.call else {
            return Err(Fault::Corrupt);
        };
        let mut bound = [Value::NULL; MAX_PARAMS];
        let target = bound.get_mut(..args.len()).ok_or(Fault::Corrupt)?;
        target.copy_from_slice(args);
        finish(cx, &bound, &[])
    }

    /// The arguments in the order of the parameters, and the further ones.
    fn bind<'v>(
        &self,
        cx: &mut Context<'_, '_>,
        positional: &'v [Value],
        keywords: &[Value],
    ) -> Result<([Value; MAX_PARAMS], &'v [Value]), Fault> {
        let mut bound = [Value::NULL; MAX_PARAMS];
        let params = self.params.len();
        let rest = positional.get(params..).unwrap_or_default();
        for (target, &value) in bound.iter_mut().take(params).zip(positional) {
            *target = value;
        }
        if self.keywords {
            self.bind_keywords(cx, &mut bound, positional.len(), keywords)?;
        } else {
            let required = self.params.iter().filter(|p| p.required).count();
            if !keywords.is_empty() {
                return Err(cx.raise(Error::NoKeywords));
            }
            if positional.len() < required || (!self.rest && !rest.is_empty()) {
                return Err(self.wrong_count(cx, positional.len()));
            }
        }
        Ok((bound, rest))
    }

    /// Takes the keywords for the parameters behind the `given` positional
    /// arguments, and checks in the order of `mp_arg_parse_all`.
    fn bind_keywords(
        &self,
        cx: &mut Context<'_, '_>,
        bound: &mut [Value; MAX_PARAMS],
        given: usize,
        keywords: &[Value],
    ) -> Result<(), Fault> {
        let mut found = 0;
        for (param, target) in self.params.iter().zip(bound).skip(given) {
            for &[key, value] in keywords.as_chunks::<2>().0 {
                if str_bytes(cx.heap, key)? == param.name.as_bytes() {
                    *target = value;
                    found += 1;
                    break;
                }
            }
            if target.is_null() && param.required {
                let name = match find_static(param.name.as_bytes()) {
                    Some(name) => name,
                    None => cx
                        .names
                        .intern(cx.heap, param.name.as_bytes())?
                        .map_err(|_| Fault::Corrupt)?,
                };
                return Err(cx.raise(Error::ArgumentRequired(name)));
            }
        }
        if !self.rest && given > self.params.len() {
            return Err(cx.raise(Error::ExtraPositional));
        }
        // A name that is unknown, given twice or taken by position is left.
        if found < keywords.len() / 2 {
            return Err(cx.raise(Error::ExtraKeywords));
        }
        Ok(())
    }

    /// The error for a number of positional arguments that does not fit, in
    /// the words that the VM uses for its own built-ins.
    fn wrong_count(&self, cx: &mut Context<'_, '_>, given: usize) -> Fault {
        let max = self.params.len();
        let min = self.params.iter().filter(|p| p.required).count();
        let number = |n: usize| u32::try_from(n).unwrap_or(u32::MAX);
        cx.raise(if min == max && !self.rest {
            Error::ArgumentCount {
                expected: number(min),
                given: number(given),
            }
        } else if given < min {
            Error::ArgumentsMissing(number(min - given))
        } else {
            Error::ArgumentsExcess {
                max: number(max),
                given: number(given),
            }
        })
    }
}

/// A type that an argument is converted to.
pub trait Arg: Sized {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault>;
}

fn type_name(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    ops::type_name(cx, value)
}

/// An `int` or a `bool`, as `mp_obj_get_int`. A `float` is not one.
fn integer(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    let number = ops::as_number(class::native_part(cx.heap, value)?);
    if int::is_int(cx.heap, number)? {
        return Ok(number);
    }
    let name = type_name(cx, value)?;
    Err(cx.raise(Error::CannotConvertInt(name)))
}

impl Arg for Value {
    fn take(_: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        Ok(value)
    }
}

impl Arg for bool {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        ops::truth(cx, value)
    }
}

impl Arg for i32 {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let number = integer(cx, value)?;
        match int::to_word(cx.heap, number)? {
            Some(n) => Ok(n),
            None => Err(cx.raise(Error::IntOverflow)),
        }
    }
}

impl Arg for u32 {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let number = integer(cx, value)?;
        match int::to_u32(cx.heap, number)? {
            Some(n) => Ok(n),
            None if int::compare(cx.heap, number, Value::int(0).ok_or(Fault::Corrupt)?)?
                .is_lt() =>
            {
                Err(cx.raise(Error::NegativeUnsigned))
            }
            None => Err(cx.raise(Error::IntOverflow)),
        }
    }
}

impl Arg for i64 {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let number = integer(cx, value)?;
        match int::to_i64(cx.heap, number)? {
            Some(n) => Ok(n),
            None => Err(cx.raise(Error::IntOverflow)),
        }
    }
}

impl Arg for f32 {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        match float::operand(cx.heap, value)? {
            Some(x) => Ok(x),
            None => {
                let name = type_name(cx, value)?;
                Err(cx.raise(Error::CannotConvertFloat(name)))
            }
        }
    }
}

/// `None`, or the value converted.
impl<T: Arg> Arg for Option<T> {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        match value {
            Value::NONE => Ok(None),
            _ => T::take(cx, value).map(Some),
        }
    }
}

/// An argument that is a `str`, or `bytes` with the text of one, as
/// `mp_obj_str_get_data`. The wrapper borrows it from the arena for a
/// parameter of type `&str`; a function with [`Py`] asks [`Py::str`].
#[derive(Clone, Copy)]
pub struct Str(Value);

impl Arg for Str {
    /// Pays for the whole text, which the function may go through.
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let len = match string::text(cx.heap, value)? {
            Some(Text::Str(bytes)) => bytes.len(),
            Some(Text::Bytes(bytes)) => {
                if core::str::from_utf8(bytes).is_err() {
                    return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
                }
                bytes.len()
            }
            None => {
                let name = type_name(cx, value)?;
                return Err(cx.raise(Error::NotStr(name)));
            }
        };
        cx.charge(len / 4);
        Ok(Self(value))
    }
}

/// A `str` of which a function takes only the start, with [`Py::start_of`]:
/// taking it costs the same however long it is.
#[derive(Clone, Copy)]
pub struct Head(Value);

impl Arg for Head {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        if string::text(cx.heap, value)?.is_none() {
            let name = type_name(cx, value)?;
            return Err(cx.raise(Error::NotStr(name)));
        }
        Ok(Self(value))
    }
}

impl Str {
    pub fn get<'h>(self, heap: &'h Heap<'_>) -> Result<&'h str, Fault> {
        let bytes = string::buffer(heap, self.0)?.ok_or(Fault::Corrupt)?;
        core::str::from_utf8(bytes).map_err(|_| Fault::Corrupt)
    }
}

/// An argument with a buffer: `bytes`, `bytearray`, `str` or a `memoryview` of
/// one of them. A view of a shared buffer, and one whose `bytearray` has become
/// too short for it, raise as they do elsewhere. The wrapper
/// borrows it from the arena for a parameter of type `&[u8]`; a function with
/// [`Py`] asks [`Py::bytes`].
#[derive(Clone, Copy)]
pub struct Buffer(Value);

impl Arg for Buffer {
    /// Pays for the whole buffer, which the function may go through.
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        memoryview::refuse_unreadable(cx, value)?;
        match string::buffer(cx.heap, value)?.map(<[u8]>::len) {
            Some(len) => {
                cx.charge(len / 4);
                Ok(Self(value))
            }
            None => Err(cx.raise(Error::BufferRequired)),
        }
    }
}

/// An argument with a buffer of which a function takes only the start, with
/// [`Py::front_of`]: taking it costs the same however long it is.
#[derive(Clone, Copy)]
pub struct Front(Value);

impl Arg for Front {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        memoryview::refuse_unreadable(cx, value)?;
        match string::buffer(cx.heap, value)? {
            Some(_) => Ok(Self(value)),
            None => Err(cx.raise(Error::BufferRequired)),
        }
    }
}

/// A `str` has a buffer.
impl From<Str> for Buffer {
    fn from(text: Str) -> Self {
        Self(text.0)
    }
}

impl Buffer {
    pub fn get<'h>(self, heap: &'h Heap<'_>) -> Result<&'h [u8], Fault> {
        string::buffer(heap, self.0)?.ok_or(Fault::Corrupt)
    }
}

/// An argument with a buffer that may be written: a `bytearray` or a
/// `memoryview` of one, never `bytes` or `str`.
#[derive(Clone, Copy)]
pub struct Writable(Value);

impl Arg for Writable {
    /// Pays for the whole buffer, which the function may write.
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        let len = if bytearray::is(cx.heap, value)? {
            bytearray::len(cx.heap, value)?
        } else if memoryview::is(cx.heap, value)? && memoryview::writable(cx.heap, value)?.is_some()
        {
            memoryview::refuse_unreadable(cx, value)?;
            memoryview::len(cx.heap, value)?
        } else {
            return Err(cx.raise(Error::BufferRequired));
        };
        cx.charge(len / 4);
        Ok(Self(value))
    }
}

/// A length or a count of bytes as a result, which needs no memory, so a
/// function with [`Py`] can return it.
pub struct Count(pub usize);

/// A count beyond the small integers, which only a host that is wrong can
/// give, becomes the largest of them: an error after a commit would hide that
/// something was done.
impl Ret for Count {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        let largest = Value::INT_MAX;
        small(i32::try_from(self.0).map_or(largest, |n| n.min(largest)))
    }
}
impl Done for Count {}

/// For `#[py_enum]`: an argument that is one of a few names, given as text or
/// as number.
pub fn take_choice(
    cx: &mut Context<'_, '_>,
    value: Value,
    choices: &[(&str, i32)],
) -> Result<usize, Fault> {
    let found = match string::text(cx.heap, value)? {
        Some(Text::Str(text)) => choices.iter().position(|c| c.0.as_bytes() == text),
        _ => {
            let n = i32::take(cx, value)?;
            choices.iter().position(|c| c.1 == n)
        }
    };
    match found {
        Some(at) => Ok(at),
        None => Err(cx.raise(Error::Raised(object::VALUE_ERROR))),
    }
}

/// The values that a function keeps while it waits, at most.
pub const MAX_KEPT: usize = 3;

/// What the first part of a function that waits gives: the number that the host
/// gave to the operation, and what the second part gets. The kept values are in
/// slots of the frame, so no collection takes their blocks.
pub struct Waits<K> {
    operation: u32,
    kept: K,
}

impl<K: Keep> Waits<K> {
    /// Waits for `operation`, which the host has started and whose result
    /// `Vm::deliver` gives. `kept` is `()` or a tuple of up to three values.
    /// The host delivers a result also for an operation that a closed handle
    /// ends.
    pub fn new(operation: u32, kept: K) -> Self {
        Self { operation, kept }
    }
}

/// [`Waits`] for the VM.
pub struct Started {
    pub(crate) operation: u32,
    pub(crate) kept: [Value; MAX_KEPT],
    pub(crate) count: usize,
}

/// A tuple of kept values.
pub trait Keep {
    fn values(self) -> ([Value; MAX_KEPT], usize);
}

impl Keep for () {
    fn values(self) -> ([Value; MAX_KEPT], usize) {
        ([Value::NULL; MAX_KEPT], 0)
    }
}

impl<A: Kept> Keep for (A,) {
    fn values(self) -> ([Value; MAX_KEPT], usize) {
        ([self.0.value(), Value::NULL, Value::NULL], 1)
    }
}

impl<A: Kept, B: Kept> Keep for (A, B) {
    fn values(self) -> ([Value; MAX_KEPT], usize) {
        ([self.0.value(), self.1.value(), Value::NULL], 2)
    }
}

impl<A: Kept, B: Kept, C: Kept> Keep for (A, B, C) {
    fn values(self) -> ([Value; MAX_KEPT], usize) {
        ([self.0.value(), self.1.value(), self.2.value()], 3)
    }
}

/// What a first part may return, with `K` the types that its second part
/// takes.
pub trait Start<K> {
    fn started(self, cx: &mut Context<'_, '_>) -> Result<Started, Fault>;
}

impl<K: Keep> Start<K> for Waits<K> {
    fn started(self, _: &mut Context<'_, '_>) -> Result<Started, Fault> {
        let (kept, count) = self.kept.values();
        Ok(Started {
            operation: self.operation,
            kept,
            count,
        })
    }
}

impl<K: Keep> Start<K> for Result<Waits<K>, Fault> {
    fn started(self, cx: &mut Context<'_, '_>) -> Result<Started, Fault> {
        self?.started(cx)
    }
}

impl<K: Keep> Start<K> for Result<Waits<K>, Error> {
    fn started(self, cx: &mut Context<'_, '_>) -> Result<Started, Fault> {
        match self {
            Ok(waits) => waits.started(cx),
            Err(error) => Err(cx.raise(error)),
        }
    }
}

/// An argument that can be called: a function, a method or a type that makes
/// values.
#[derive(Clone, Copy)]
pub struct Callable(Value);

impl Arg for Callable {
    fn take(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        ops::callee(cx, value)?;
        Ok(Self(value))
    }
}

/// A type whose values a function can keep while it waits: the value stays in
/// a slot of the frame, so no collection takes its block.
pub trait Kept: Sized {
    fn value(&self) -> Value;
    /// What the finish function gets, checked again: Python code may have run
    /// meanwhile.
    fn take_kept(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault>;
}

macro_rules! kept_arguments {
    ($($type:ident),*) => {$(
        impl Kept for $type {
            fn value(&self) -> Value {
                self.0
            }
            fn take_kept(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
                Self::take(cx, value)
            }
        }
    )*};
}
kept_arguments!(Str, Buffer, Writable, Callable);

impl Kept for Value {
    fn value(&self) -> Value {
        *self
    }
    fn take_kept(_: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        Ok(value)
    }
}

impl Kept for NewBytes {
    fn value(&self) -> Value {
        self.0
    }
    fn take_kept(_: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        Ok(Self(value))
    }
}

/// A type that a function may return.
pub trait Ret {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault>;
}

/// A result that needs no memory, or a value that was made already. A function
/// with [`Py`] returns one of these, so that it cannot fail for lack of memory
/// after it has changed something.
pub trait Done: Ret {}

/// For the wrapper of a function with [`Py`]: its result is one of these.
pub fn done<T: Done>(result: T) -> T {
    result
}

fn small(n: i32) -> Result<Value, Fault> {
    Value::int(n).ok_or(Fault::Corrupt)
}

macro_rules! small_results {
    ($($type:ty),*) => {$(
        impl Ret for $type {
            fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
                small(i32::from(self))
            }
        }
        impl Done for $type {}
    )*};
}
small_results!(u8, u16, i16);

impl Ret for () {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        Ok(Value::NONE)
    }
}
impl Done for () {}

impl Ret for bool {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        Ok(Value::bool(self))
    }
}
impl Done for bool {}

impl Ret for Value {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        match self.is_null() {
            true => Err(Fault::Corrupt),
            false => Ok(self),
        }
    }
}
impl Done for Value {}

impl Ret for i32 {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        int::from_i32(cx.heap, self)
    }
}

impl Ret for u32 {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        int::from_u32(cx.heap, self)
    }
}

impl Ret for i64 {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        int::from_i64(cx.heap, self)
    }
}

impl Ret for f32 {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        float::new(cx.heap, self)
    }
}

impl Ret for &'static str {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        match find_static(self.as_bytes()) {
            Some(name) => Ok(name),
            None => {
                cx.charge(self.len() / 4);
                alloc_text(cx.heap, Kind::Str, self.as_bytes())
            }
        }
    }
}

impl Ret for &'static [u8] {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        cx.charge(self.len() / 4);
        new_bytes(cx.heap, self)
    }
}

impl<T: Ret> Ret for Option<T> {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        match self {
            Some(value) => value.into_value(cx),
            None => Ok(Value::NONE),
        }
    }
}
impl<T: Done> Done for Option<T> {}

/// An error is raised as its exception.
impl<T: Ret> Ret for Result<T, Error> {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        match self {
            Ok(value) => value.into_value(cx),
            Err(error) => Err(cx.raise(error)),
        }
    }
}
impl<T: Done> Done for Result<T, Error> {}

impl<T: Ret> Ret for Result<T, Fault> {
    fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
        self?.into_value(cx)
    }
}
impl<T: Done> Done for Result<T, Fault> {}

fn tuple(cx: &mut Context<'_, '_>, items: &[Value]) -> Result<Value, Fault> {
    let tuple = cx.heap.alloc_filling(Kind::Tuple, items.len())?;
    cx.heap.fill(tuple, items)?;
    Ok(tuple)
}

macro_rules! tuple_results {
    ($($type:ident $n:tt),*) => {
        impl<$($type: Ret),*> Ret for ($($type,)*) {
            fn into_value(self, cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
                // Nothing is collected before the tuple holds them.
                let items = [$(self.$n.into_value(cx)?),*];
                tuple(cx, &items)
            }
        }
    };
}
tuple_results!(A 0);
tuple_results!(A 0, B 1);
tuple_results!(A 0, B 1, C 2);
tuple_results!(A 0, B 1, C 2, D 3);

/// What a function that changes something gets as first parameter. It reads
/// the arguments, makes values and, at the end, gives the host.
pub struct Py<'p, 'a, 'm> {
    pub(crate) cx: &'p mut Context<'a, 'm>,
}

impl<'p, 'a, 'm> Py<'p, 'a, 'm> {
    /// For the wrapper.
    pub fn new(cx: &'p mut Context<'a, 'm>) -> Self {
        Self { cx }
    }

    /// `value` as a [`Head`], or `None` if it is no `str` or `bytes`.
    pub fn as_head(&self, value: Value) -> Result<Option<Head>, Fault> {
        Ok(string::text(self.cx.heap, value)?.map(|_| Head(value)))
    }

    /// The text of an argument that is `longest` bytes at most, `None` for a
    /// longer one, of which nothing is read: it is measured before `bytes` are
    /// asked whether they are a text, and `UnicodeError` if they are not.
    pub fn short_str(&mut self, text: Head, longest: usize) -> Result<Option<&str>, Fault> {
        let (Some(Text::Str(all)) | Some(Text::Bytes(all))) = string::text(self.cx.heap, text.0)?
        else {
            return Err(Fault::Corrupt);
        };
        if all.len() > longest {
            return Ok(None);
        }
        if core::str::from_utf8(all).is_err() {
            return Err(self.raise(Error::Raised(object::UNICODE_ERROR)));
        }
        Str(text.0).get(self.cx.heap).map(Some)
    }

    /// A tuple of the items that `value` has now, of which there are `N` at
    /// most. `TypeError` unless it is a `list` or `tuple`.
    pub fn tuple_of<const N: usize>(&mut self, value: Value) -> Result<Value, Fault> {
        let mut items = [Value::NONE; N];
        let length = self.sequence(value)?.min(N);
        let items = items.get_mut(..length).ok_or(Fault::Corrupt)?;
        for (at, item) in items.iter_mut().enumerate() {
            *item = self.item(value, at)?;
        }
        if items.is_empty() {
            return Ok(Value::EMPTY_TUPLE);
        }
        let tuple = self.cx.heap.alloc_filling(Kind::Tuple, items.len())?;
        self.cx.heap.fill(tuple, items)?;
        Ok(tuple)
    }

    /// The text of an argument. While it is borrowed, nothing can be made.
    pub fn str(&self, text: Str) -> Result<&str, Fault> {
        text.get(self.cx.heap)
    }

    /// Copies the start of the text to `into`, as far as it fits there and is
    /// UTF-8, and gives that.
    pub fn start_of<'t>(&mut self, text: Head, into: &'t mut [u8]) -> Result<&'t str, Fault> {
        let (Some(Text::Str(all)) | Some(Text::Bytes(all))) = string::text(self.cx.heap, text.0)?
        else {
            return Err(Fault::Corrupt);
        };
        let len = all.len().min(into.len());
        let to = into.get_mut(..len).ok_or(Fault::Corrupt)?;
        to.copy_from_slice(all.get(..len).ok_or(Fault::Corrupt)?);
        self.cx.charge(len / 4);
        let len = match core::str::from_utf8(to) {
            Ok(_) => len,
            Err(error) => error.valid_up_to(),
        };
        let start = to.get(..len).ok_or(Fault::Corrupt)?;
        core::str::from_utf8(start).map_err(|_| Fault::Corrupt)
    }

    /// The bytes of an argument. While they are borrowed, nothing can be made.
    pub fn bytes(&self, buffer: Buffer) -> Result<&[u8], Fault> {
        buffer.get(self.cx.heap)
    }

    /// Copies the start of `data` into `into`, as much as fits, and says how
    /// much that is.
    pub fn front_of(&mut self, data: Front, into: &mut [u8]) -> Result<usize, Fault> {
        let all = string::buffer(self.cx.heap, data.0)?.ok_or(Fault::Corrupt)?;
        let len = all.len().min(into.len());
        let to = into.get_mut(..len).ok_or(Fault::Corrupt)?;
        to.copy_from_slice(all.get(..len).ok_or(Fault::Corrupt)?);
        self.cx.charge(len / 4);
        Ok(len)
    }

    /// Pays for work on `words` words.
    pub fn charge(&mut self, words: usize) {
        self.cx.charge(words);
    }

    /// Keeps the error for the VM, which gets the returned fault.
    #[must_use]
    pub fn raise(&mut self, error: Error) -> Fault {
        self.cx.raise(error)
    }

    /// The value of a result.
    pub fn value(&mut self, result: impl Ret) -> Result<Value, Fault> {
        result.into_value(self.cx)
    }

    /// A new `str` with a copy of `text`, which is not in the arena.
    pub fn new_str(&mut self, text: &str) -> Result<Value, Fault> {
        self.cx.charge(text.len() / 4);
        alloc_text(self.cx.heap, Kind::Str, text.as_bytes())
    }

    /// New `bytes` with a copy of `bytes`, which are not in the arena.
    pub fn new_bytes(&mut self, bytes: &[u8]) -> Result<Value, Fault> {
        self.cx.charge(bytes.len() / 4);
        new_bytes(self.cx.heap, bytes)
    }

    /// Puts `from` into new bytes, which become as long as it is. `from` is
    /// not longer than they were made.
    pub fn fill(&mut self, bytes: &NewBytes, from: &[u8]) -> Result<Value, Fault> {
        self.cx.charge(from.len() / 4);
        let to = self.cx.heap.bytes_mut(bytes.0)?;
        to.get_mut(..from.len())
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(from);
        self.cx.heap.shrink_bytes(bytes.0, from.len())?;
        Ok(bytes.0)
    }

    /// New `bytes` of length `len`, all zero, to be filled. Only these can be
    /// written to.
    pub fn zeroed_bytes(&mut self, len: usize) -> Result<NewBytes, Fault> {
        self.cx.charge(len / 4);
        let bytes = self.cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
        self.cx.heap.bytes_mut(bytes)?.fill(0);
        Ok(NewBytes(bytes))
    }

    /// Copies a whole argument into `to`, from byte `at` on.
    pub fn copy(&mut self, to: &NewBytes, at: usize, from: Buffer) -> Result<(), Fault> {
        let len = self.bytes(from)?.len();
        self.cx.charge(len / 4);
        // Through a small piece: both lie in the arena.
        let mut piece = [0; 32];
        let mut done = 0;
        while done < len {
            let now = piece.len().min(len - done);
            let source = from.get(self.cx.heap)?.get(done..done + now);
            piece
                .get_mut(..now)
                .ok_or(Fault::Corrupt)?
                .copy_from_slice(source.ok_or(Fault::Corrupt)?);
            let start = at.checked_add(done).ok_or(Fault::Corrupt)?;
            let end = start.checked_add(now).ok_or(Fault::Corrupt)?;
            let target = self.cx.heap.bytes_mut(to.0)?;
            let target = target.get_mut(start..end).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(piece.get(..now).ok_or(Fault::Corrupt)?);
            done += now;
        }
        Ok(())
    }

    /// The host, to ask it something. A shared reference changes nothing, so
    /// memory may be taken afterwards and the step may run again. What the
    /// host offers through `&self` must not change anything.
    #[must_use]
    pub fn ask(&self) -> &dyn Host {
        &*self.cx.host
    }

    /// As [`Py::ask`], with the owner's own type of host. `RuntimeError` for
    /// another host.
    pub fn ask_as<T: Any>(&mut self) -> Result<&T, Fault> {
        shown::<T>(self.cx)
    }

    /// The owner's host, to change something. No value can be made
    /// afterwards. `RuntimeError` for a host of another type.
    pub fn commit<T: Any>(self) -> Result<&'p mut T, Fault> {
        own::<T>(self.cx)?.downcast_mut().ok_or(Fault::Corrupt)
    }

    /// The owner's host and arguments from the arena, to hand them over: a
    /// [`Str`], a [`Buffer`] or a tuple of them.
    pub fn commit_with<T: Any, L: Lend>(self, args: L) -> Result<(&'p mut T, L::Out<'p>), Fault> {
        let cx = self.cx;
        own::<T>(cx)?;
        let lent = args.lend(cx.heap)?;
        let host = part::<T>(cx.host).downcast_mut();
        Ok((host.ok_or(Fault::Corrupt)?, lent))
    }

    /// Keeps a function for the host to call later. `keep` gets the host, the
    /// number of the function, which [`Vm::callback`](crate::Vm::callback)
    /// takes, and arguments from the arena, as [`Py::commit_with`] gives them.
    /// It returns the number of a function that the new one replaces, which is
    /// then forgotten. An error of `keep` is raised, and the new function is
    /// then not kept. The VM holds at most
    /// [`CALLBACKS`](crate::callback::CALLBACKS) functions: `RuntimeError`
    /// beyond, also for a replacement.
    pub fn commit_callback<H: Any, L: Lend>(
        self,
        function: Callable,
        args: L,
        keep: impl FnOnce(&mut H, u32, L::Out<'_>) -> Result<Option<u32>, Error>,
    ) -> Result<(), Fault> {
        let cx = self.cx;
        own::<H>(cx)?;
        let Some(number) = cx.callbacks.keep(function.0) else {
            return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
        };
        let lent = match args.lend(cx.heap) {
            Ok(lent) => lent,
            Err(fault) => {
                cx.callbacks.release(number);
                return Err(fault);
            }
        };
        let host = part::<H>(cx.host).downcast_mut().ok_or(Fault::Corrupt)?;
        match keep(host, number, lent) {
            Ok(old) => {
                // A host may still hold a number of an earlier VM, which this
                // one can give to the new function.
                let old = old.filter(|old| *old != number);
                if let Some(old) = old {
                    cx.callbacks.release(old);
                }
                Ok(())
            }
            Err(error) => {
                cx.callbacks.release(number);
                Err(cx.raise(error))
            }
        }
    }

    /// The length of a `list` or `tuple`, `TypeError` for anything else.
    pub fn sequence(&mut self, value: Value) -> Result<usize, Fault> {
        match seq::items(self.cx.heap, value)? {
            Some((_, length)) => Ok(length),
            None => Err(self.cx.raise(Error::WrongArgumentType)),
        }
    }

    /// The item at `at` of a `list` or `tuple`.
    pub fn item(&mut self, value: Value, at: usize) -> Result<Value, Fault> {
        let item = match seq::items(self.cx.heap, value)? {
            Some((block, length)) if at < length => self.cx.heap.values(block)?.get(at),
            _ => None,
        };
        item.ok_or_else(|| self.cx.raise(Error::Raised(object::INDEX_ERROR)))
    }

    /// Forgets a kept function, if the number is still that of one.
    pub fn commit_release<T: Any>(self, number: u32) -> Result<&'p mut T, Fault> {
        let cx = self.cx;
        own::<T>(cx)?;
        cx.callbacks.release(number);
        let host = part::<T>(cx.host).downcast_mut();
        host.ok_or(Fault::Corrupt)
    }

    /// The host and the bytes of a buffer for it to write into, such as for
    /// `readinto`.
    pub fn commit_into<T: Any>(self, buffer: Writable) -> Result<(&'p mut T, &'p mut [u8]), Fault> {
        let cx = self.cx;
        own::<T>(cx)?;
        let target = memoryview::writable_contents(cx.heap, buffer.0)?;
        let host = part::<T>(cx.host).downcast_mut();
        Ok((host.ok_or(Fault::Corrupt)?, target))
    }

    /// As [`Py::ask_as`] with arguments from the arena, such as a path to ask
    /// about. Both are borrowed, so nothing can be made while they are held.
    pub fn ask_with<T: Any, L: Lend>(&mut self, args: L) -> Result<(&T, L::Out<'_>), Fault> {
        shown::<T>(self.cx)?;
        let lent = args.lend(self.cx.heap)?;
        let host = find::<T>(&*self.cx.host).ok_or(Fault::Corrupt)?;
        Ok((host, lent))
    }

    /// The host and new bytes for it to write into: the memory is taken first,
    /// so what is read is not lost.
    pub fn commit_filling<T: Any>(
        self,
        bytes: &NewBytes,
    ) -> Result<(&'p mut T, &'p mut [u8]), Fault> {
        let cx = self.cx;
        own::<T>(cx)?;
        let target = cx.heap.bytes_mut(bytes.0)?;
        let host = part::<T>(cx.host).downcast_mut();
        Ok((host.ok_or(Fault::Corrupt)?, target))
    }
}

/// A new `bytearray` with a copy of `bytes`, for a host of a test.
pub fn new_bytearray(heap: &mut Heap<'_>, bytes: &[u8]) -> Result<Value, Fault> {
    let block = heap.alloc_bytes_uninit(Kind::Bytes, bytes.len())?;
    heap.bytes_mut(block)?.copy_from_slice(bytes);
    bytearray::wrap(heap, block)
}

/// Arguments that are borrowed from the arena together.
pub trait Lend {
    type Out<'h>;
    fn lend<'h>(self, heap: &'h Heap<'_>) -> Result<Self::Out<'h>, Fault>;
}

impl Lend for () {
    type Out<'h> = ();
    fn lend(self, _: &Heap<'_>) -> Result<(), Fault> {
        Ok(())
    }
}

impl Lend for Str {
    type Out<'h> = &'h str;
    fn lend<'h>(self, heap: &'h Heap<'_>) -> Result<&'h str, Fault> {
        self.get(heap)
    }
}

impl Lend for Buffer {
    type Out<'h> = &'h [u8];
    fn lend<'h>(self, heap: &'h Heap<'_>) -> Result<&'h [u8], Fault> {
        self.get(heap)
    }
}

macro_rules! lend_tuples {
    ($($type:ident $n:tt),*) => {
        impl<$($type: Lend),*> Lend for ($($type,)*) {
            type Out<'h> = ($($type::Out<'h>,)*);
            fn lend<'h>(self, heap: &'h Heap<'_>) -> Result<Self::Out<'h>, Fault> {
                Ok(($(self.$n.lend(heap)?,)*))
            }
        }
    };
}
lend_tuples!(A 0, B 1);
lend_tuples!(A 0, B 1, C 2);

/// What of the host is of type `T`: itself or its module state.
pub(crate) fn part<T: Any>(host: &mut dyn Host) -> &mut dyn Any {
    match host.module_state_ref().is_some_and(|state| state.is::<T>()) {
        true => match host.module_state() {
            Some(state) => state,
            // It was there a line ago.
            None => {
                let nothing: &mut [u8; 0] = &mut [];
                nothing
            }
        },
        false => host.as_any(),
    }
}

/// What of the host is of type `T`, to ask only.
fn find<T: Any>(host: &dyn Host) -> Option<&T> {
    let state = host.module_state_ref();
    let state = state.and_then(|state| state.downcast_ref::<T>());
    state.or_else(|| host.as_any_ref().downcast_ref())
}

/// As [`own`], to ask only.
fn shown<'p, T: Any>(cx: &'p mut Context<'_, '_>) -> Result<&'p T, Fault> {
    if find::<T>(&*cx.host).is_none() {
        return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
    }
    find(&*cx.host).ok_or(Fault::Corrupt)
}

/// The host or its module state, if it is of type `T`.
pub(crate) fn own<'p, T: Any>(cx: &'p mut Context<'_, '_>) -> Result<&'p mut dyn Any, Fault> {
    let state = cx
        .host
        .module_state_ref()
        .is_some_and(|state| state.is::<T>());
    if !state && !cx.host.as_any_ref().is::<T>() {
        return Err(cx.raise(Error::Raised(object::RUNTIME_ERROR)));
    }
    Ok(part::<T>(cx.host))
}

/// `bytes` that a function has just made and may still write to.
pub struct NewBytes(Value);

impl Ret for NewBytes {
    fn into_value(self, _: &mut Context<'_, '_>) -> Result<Value, Fault> {
        Ok(self.0)
    }
}
impl Done for NewBytes {}

/// The static name of a module or member, for the code of `#[py_module]`. A
/// name that is not in the list does not compile.
pub const fn name(text: &str) -> Value {
    names::required(text)
}

/// The value of an integer constant of `#[py_module]`. One that needs memory
/// does not compile.
#[allow(
    clippy::panic,
    reason = "evaluated by the compiler for a static table, which rejects it"
)]
pub const fn small_constant(n: i32) -> Value {
    match Value::int(n) {
        Some(value) => value,
        None => panic!("a constant of a module is a small integer"),
    }
}
