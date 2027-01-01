//! The one place that decides what an operation on a type does. Each function
//! finds the type of its operand and asks that type's table in [`types`]. A new
//! type is a table there and a line in [`type_of`].
//!
//! Every function allocates before it changes anything that Python can see, so
//! the dispatch loop can run an instruction again after [`Fault::NoSpace`].

mod int;
pub(crate) mod number;
pub(crate) mod types;

use crate::attribute::{self, Loaded, Stored, one_or_none};
use crate::bind::Function;
use crate::class::KeyRule;
use crate::dict_methods::view;
use crate::exception;
use crate::handle;
use crate::heap::{Heap, Kind};
use crate::int::Job;
use crate::module::Resolved;
use crate::object::{Builtin, Object, Stepped, TextFn, Type, static_object};
use crate::seq_builtins::{self, adapter};
use crate::text;
use crate::vm::fill::Fill;
use crate::vm::special;
use crate::{
    Class, Constant, Context, Error, Fault, Later, Value, bytearray, class, dict, memoryview,
    module, names, number_builtins, object, seq, set_methods, string,
};

/// A unary operator. The first four have their numbers in the bytecode.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UnaryOp {
    Positive,
    Negative,
    Invert,
    Not,
    Bool,
    Len,
    Abs,
}

impl UnaryOp {
    pub fn from_code(code: u32) -> Option<Self> {
        [Self::Positive, Self::Negative, Self::Invert, Self::Not]
            .get(code as usize)
            .copied()
    }
}

macro_rules! binary_ops {
    ($($name:ident,)*) => {
        /// A binary operator with its number in the bytecode (`py/runtime0.h`).
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum BinaryOp {
            $($name,)*
        }

        const BINARY: &[BinaryOp] = &[$(BinaryOp::$name,)*];
    };
}

binary_ops! {
    Less, More, Equal, LessEqual, MoreEqual, NotEqual, In, Is, ExceptionMatch,
    InplaceOr, InplaceXor, InplaceAnd, InplaceLshift, InplaceRshift, InplaceAdd,
    InplaceSubtract, InplaceMultiply, InplaceMatMultiply, InplaceFloorDivide,
    InplaceTrueDivide, InplaceModulo, InplacePower,
    Or, Xor, And, Lshift, Rshift, Add, Subtract, Multiply, MatMultiply,
    FloorDivide, TrueDivide, Modulo, Power,
}

/// The distance from an in-place operator to the plain one.
const PLAIN: usize = BinaryOp::Or as usize - BinaryOp::InplaceOr as usize;

impl BinaryOp {
    pub fn from_code(code: u32) -> Option<Self> {
        BINARY.get(code as usize).copied()
    }

    /// The number of [`Self::from_code`].
    pub(crate) fn code(self) -> u8 {
        let at = BINARY.iter().position(|&op| op == self);
        at.and_then(|at| u8::try_from(at).ok()).unwrap_or(u8::MAX)
    }

    pub fn is_inplace(self) -> bool {
        (Self::InplaceOr as usize..Self::Or as usize).contains(&(self as usize))
    }

    /// `+` for `+=`, any other operator for itself.
    pub fn plain(self) -> Self {
        match self.is_inplace() {
            true => BINARY.get(self as usize + PLAIN).copied().unwrap_or(self),
            false => self,
        }
    }

    pub fn is_ordering(self) -> bool {
        matches!(
            self,
            Self::Less | Self::More | Self::LessEqual | Self::MoreEqual
        )
    }
}

/// What a frame does with a dictionary and a key that is a tuple.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Access {
    Load,
    Contains,
    /// The value, or the one given if there is none.
    Find,
    Store,
    Delete,
    /// The value, which goes. Without one the value given, a `KeyError` if
    /// that is `NULL`.
    Pop,
    /// The value, after storing the one given if there was none.
    SetDefault,
    /// Removes the key if it is there, else stores it with the value given.
    Toggle,
}

impl Access {
    const ALL: [Self; 8] = [
        Self::Load,
        Self::Contains,
        Self::Find,
        Self::Store,
        Self::Delete,
        Self::Pop,
        Self::SetDefault,
        Self::Toggle,
    ];

    pub(crate) fn from_value(value: Value) -> Result<Self, Fault> {
        let n = value.as_int().and_then(|n| usize::try_from(n).ok());
        let found = n.and_then(|n| Self::ALL.get(n).copied());
        found.ok_or(Fault::Corrupt)
    }
}

/// A dictionary access that a frame makes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Keyed {
    pub access: Access,
    pub dict: Value,
    pub key: Value,
    pub value: Value,
}

impl Keyed {
    pub(crate) fn new(access: Access, dict: Value, key: Value, value: Value) -> Self {
        Self {
            access,
            dict,
            key,
            value,
        }
    }

    /// The arguments of the frame.
    pub(crate) fn slots(self) -> Result<[Value; 4], Fault> {
        let access = Value::int(self.access as i32).ok_or(Fault::Corrupt)?;
        Ok([self.dict, self.key, self.value, access])
    }
}

/// What to do at an index of an object.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Item {
    Load,
    Store(Value),
    Delete,
}

/// What a slot of a type answers.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reply {
    Value(Value),
    /// The operation has done a part of its work and runs again.
    More,
    /// The result takes a job that a frame has to run.
    Long(Job),
    /// As [`Self::Long`], for a text.
    Text(text::Job),
    /// `pattern % argument`, which a frame runs.
    Format(Value, Value),
    /// `array += source`, which a frame runs.
    Extend(Value, Value),
    /// Items that a frame moves.
    Seq(seq::Job),
    /// The stepped operation of the first value on the other two.
    Frame(Value, Value, Value),
    /// A dictionary access that a frame makes, for a key that is a tuple.
    Keyed(Keyed),
    /// Items that a frame puts into a table.
    Fill(Fill),
    /// The type does not do this.
    Unsupported,
}

/// How an operator ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    Value(Value),
    /// A job that is under way. A frame runs it, and its result is the value.
    Long(Job),
    Text(text::Job),
    /// As [`Reply::Format`].
    Format(Value, Value),
    /// As [`Reply::Extend`].
    Extend(Value, Value),
    Seq(seq::Job),
    /// As [`Reply::Frame`].
    Frame(Value, Value, Value),
    /// A frame that calls the methods of the operands, with the code of the
    /// operator (`special::ARITHMETIC`).
    Arithmetic(i32, Value, Value),
    Keyed(Keyed),
    /// As [`Reply::Fill`].
    Fill(Fill),
}

/// What an operator that has been decided on gives.
fn outcome(reply: Reply) -> Option<Outcome> {
    match reply {
        Reply::Value(value) => Some(Outcome::Value(value)),
        Reply::Long(job) => Some(Outcome::Long(job)),
        Reply::Text(job) => Some(Outcome::Text(job)),
        Reply::Format(pattern, argument) => Some(Outcome::Format(pattern, argument)),
        Reply::Extend(array, source) => Some(Outcome::Extend(array, source)),
        Reply::Seq(job) => Some(Outcome::Seq(job)),
        Reply::Frame(operation, a, b) => Some(Outcome::Frame(operation, a, b)),
        Reply::Keyed(keyed) => Some(Outcome::Keyed(keyed)),
        Reply::Fill(fill) => Some(Outcome::Fill(fill)),
        Reply::More | Reply::Unsupported => None,
    }
}

/// An operator, or what a built-in function asks for that is not in the
/// bytecode.
#[derive(Clone, Copy, Debug)]
pub(crate) enum Operation {
    /// `left op right`.
    Binary(BinaryOp),
    /// `divmod(left, right)`.
    DivMod,
    /// `pow(left, right, third)`.
    PowMod,
    /// `left[right]`.
    Item,
    /// `tuple(left)` of a list.
    Tuple,
    /// The `repr` of left, written to the `bytearray` right, or to the host
    /// if it is `NULL`.
    Show,
    /// The `str` of left, written as [`Operation::Show`] writes: of an
    /// instance with a `__str__`, or of an exception whose text takes more than
    /// a step.
    ShowStr,
    /// Calls the function left, with right unless it is `NULL`.
    Invoke,
    /// Whether left is true, which a method of its class may say.
    Truth,
    /// The hash of the tuple left.
    Hash,
    /// [`table`] with the dictionary left, the key right and the value third.
    Table(Access),
    /// `tuple(left)` of any iterable.
    Collect,
    /// Removes the item of the list left at the position right.
    Cut,
}

/// The type of a value.
pub fn type_of(cx: &Context<'_, '_>, value: Value) -> Result<&'static Type, Fault> {
    Ok(match value.class() {
        Class::Int(_) => &types::INT,
        Class::Constant(Constant::None) => &types::NONE,
        Class::Constant(Constant::False | Constant::True) => &types::BOOL,
        Class::Constant(Constant::Ellipsis | Constant::NotImplemented) => &types::ELLIPSIS,
        Class::Constant(Constant::EmptyTuple) => &types::TUPLE,
        Class::Constant(Constant::Marker) => return Err(Fault::Corrupt),
        Class::Name(_) => &types::STR,
        Class::Object(_) | Class::Module(_) => {
            match module::resolve(cx.modules, value).ok_or(Fault::Corrupt)? {
                Resolved::Object(Object::Type(_)) | Resolved::Class(_) => &types::TYPE,
                Resolved::Object(_) => &types::FUNCTION,
                Resolved::Module => &module::MODULE,
                Resolved::Function(_) => &module::MODULE_FUNCTION,
            }
        }
        Class::Ref(_) => match cx.heap.kind(value)? {
            Kind::Str => &types::STR,
            Kind::Bytes => &types::BYTES,
            Kind::ByteArray => &types::BYTEARRAY,
            Kind::MemoryView => &types::MEMORYVIEW,
            Kind::Tuple => &types::TUPLE,
            Kind::List => &types::LIST,
            Kind::Dict => &types::DICT,
            Kind::View => &types::DICT_VIEW,
            Kind::Set => &types::SET,
            Kind::FrozenSet => &types::FROZENSET,
            Kind::Slice => &types::SLICE,
            Kind::Iterator => &types::ITERATOR,
            Kind::Range => &types::RANGE,
            Kind::Adapter => adapter::type_of(cx.heap, value)?,
            Kind::BoundMethod => &types::BOUND_METHOD,
            Kind::Function => &types::FUNCTION,
            Kind::Closure => &types::CLOSURE,
            Kind::Generator => &types::GENERATOR,
            Kind::Exception => return exception_type(cx, value),
            Kind::BigInt => &types::BIGINT,
            Kind::Float => &types::FLOAT,
            Kind::Handle => handle::type_of(cx, value)?,
            Kind::Class => &types::TYPE,
            Kind::Instance => &types::INSTANCE,
            Kind::Property => &types::PROPERTY,
            Kind::StaticMethod => &types::STATICMETHOD,
            Kind::ClassMethod => &types::CLASSMETHOD,
            Kind::Super => &types::SUPER,
            Kind::CodeObject => &types::CODE,
            Kind::Module => &module::FILE_MODULE,
            _ => return Err(Fault::Corrupt),
        },
        Class::Null | Class::Invalid => return Err(Fault::Corrupt),
    })
}

/// The value that stands for the type of a value, which `type` and
/// `isinstance` give and take.
pub(crate) fn type_value(cx: &Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    if class::is_instance(cx.heap, value)? {
        return class::of(cx.heap, value);
    }
    match handle::class_value(cx.heap, value)? {
        Some(class) => Ok(class),
        None => Ok(type_of(cx, value)?.object),
    }
}

/// The type of an exception is that of its class.
fn exception_type(cx: &Context<'_, '_>, value: Value) -> Result<&'static Type, Fault> {
    let class = exception::class_of(cx.heap, value)?;
    match static_object(class) {
        Some(Object::Type(class)) => Ok(class),
        _ if class::is_class(cx.heap, class)? => Ok(&types::INSTANCE),
        _ => Err(Fault::Corrupt),
    }
}

/// The name of the type of a value, for an error.
pub(crate) fn type_name(cx: &Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    if class::is_instance(cx.heap, value)? {
        let class = class::of(cx.heap, value)?;
        if class != object::OBJECT_TYPE {
            return class::name(cx.heap, class);
        }
    }
    Ok(type_of(cx, value)?.name)
}

pub(crate) fn not_yet<T>(cx: &mut Context<'_, '_>, part: Later) -> Result<T, Fault> {
    Err(cx.raise(Error::NotImplemented(part)))
}

fn unary_slot(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Reply, Fault> {
    let value = class::native_part(cx.heap, value)?;
    match type_of(cx, value)?.unary {
        Some(slot) => slot(cx, op, value),
        None => Ok(Reply::Unsupported),
    }
}

/// Whether a value counts as true.
pub fn truth(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    // Nothing of a `bytes` base says whether an instance of it is true, so it
    // is, even when empty.
    if base_without_truth(cx.heap, value)? {
        return Ok(true);
    }
    let value = class::native_part(cx.heap, value)?;
    match value {
        Value::FALSE | Value::NONE => return Ok(false),
        Value::TRUE => return Ok(true),
        _ => {}
    }
    class::refuse(cx, value, &[names::__BOOL__, names::__LEN__])?;
    if let Reply::Value(truth) = unary_slot(cx, UnaryOp::Bool, value)? {
        return Ok(truth == Value::TRUE);
    }
    Ok(match unary_slot(cx, UnaryOp::Len, value)? {
        Reply::Value(len) => len.as_int() != Some(0),
        _ => true,
    })
}

/// Whether a value is an instance whose built-in base has no truth of its own
/// in MicroPython: `bytes` and the iterators that a built-in makes.
pub(crate) fn base_without_truth(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    let part = class::native_part(heap, value)?;
    if part == value {
        return Ok(false);
    }
    Ok(
        matches!(string::text(heap, part)?, Some(string::Text::Bytes(_)))
            || part.is_reference() && heap.kind(part)? == Kind::Adapter,
    )
}

/// `len(value)`.
pub fn length(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    class::refuse(cx, value, &[names::__LEN__])?;
    match unary_slot(cx, UnaryOp::Len, value)? {
        Reply::Value(len) => Ok(len),
        _ => {
            let name = type_name(cx, value)?;
            Err(cx.raise(Error::NoLen(name)))
        }
    }
}

pub fn unary(cx: &mut Context<'_, '_>, op: UnaryOp, value: Value) -> Result<Value, Fault> {
    if op == UnaryOp::Not {
        return Ok(Value::bool(!truth(cx, value)?));
    }
    let value = as_number(class::native_part(cx.heap, value)?);
    match unary_slot(cx, op, value)? {
        Reply::Value(result) => Ok(result),
        _ => {
            let operand = type_name(cx, value)?;
            Err(cx.raise(Error::UnsupportedUnary { op, operand }))
        }
    }
}

/// An operand of `op` as the built-in types take it. `in` walks its container,
/// which every built-in base can.
fn with_base(cx: &mut Context<'_, '_>, op: BinaryOp, value: Value) -> Result<Value, Fault> {
    match op {
        BinaryOp::In => class::native_part(cx.heap, value),
        _ => class::operand_part(cx.heap, value),
    }
}

/// `False` and `True` as the integers that they are in arithmetic.
pub(crate) fn as_number(value: Value) -> Value {
    let int = |n| Value::int(n).unwrap_or(value);
    match value {
        Value::FALSE => int(0),
        Value::TRUE => int(1),
        _ => value,
    }
}

fn binary_slot(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    match type_of(cx, left)?.binary {
        Some(slot) => slot(cx, op, left, right),
        None => Ok(Reply::Unsupported),
    }
}

/// As `mp_binary_op` of `py/runtime.c`.
pub fn binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Outcome, Fault> {
    let value = |value| Ok(Outcome::Value(value));
    if op == BinaryOp::Is {
        return value(Value::bool(left == right));
    }
    if let Some(frame) = class::comparison(cx, op, left, right)? {
        return Ok(Outcome::Frame(frame, left, right));
    }
    // An error names the right operand as it was given, as MicroPython does,
    // which never takes its base.
    let given = right;
    // An arithmetic operator on an instance: a method, or the built-in types
    // with the operands that the order settles on.
    let (op, left, right, settled) = match special::arithmetic(cx, op, left, right)? {
        Some(special::Order::Frame(code, a, b)) => return Ok(Outcome::Arithmetic(code, a, b)),
        Some(special::Order::Builtin(op, a, b)) => (op, a, b, true),
        None => (op, left, right, false),
    };
    // What the class of the container says comes before its built-in base,
    // but a base with items of its own also answers `in` itself, whatever
    // `__iter__` and `__getitem__` say.
    if op == BinaryOp::In
        && (class::has(cx, right, names::__CONTAINS__)?
            || walks_by_method(cx, right)? && !has_items(cx, right)?)
    {
        return contains(cx, right, left);
    }
    // An instance of a class with a built-in base counts as one of it, on either
    // side. What `except` matches is the value itself, and so is the argument of
    // a format, which may have its own `__str__`.
    let (left, right) = match op {
        BinaryOp::ExceptionMatch => (left, right),
        _ if settled => (left, right),
        _ => {
            // The container may ask this item how it compares and hashes,
            // so its class has to be there.
            let own = op == BinaryOp::In && asks_item(cx, right, left)?;
            let left = match own {
                true => left,
                false => with_base(cx, op, left)?,
            };
            let format = op.plain() == BinaryOp::Modulo && string::text(cx.heap, left)?.is_some();
            let right = match format {
                true => right,
                false => with_base(cx, op, right)?,
            };
            (left, right)
        }
    };
    match op {
        BinaryOp::Equal | BinaryOp::NotEqual => {
            // A `bytearray` or a `memoryview` is equal to anything with the
            // same bytes, from either side.
            let pair = match is_window(cx, left)? {
                true => Some((left, right)),
                false => is_window(cx, right)?.then_some((right, left)),
            };
            if let Some((array, other)) = pair {
                let reply = binary_slot(cx, op, array, other)?;
                return outcome(reply).ok_or(Fault::Corrupt);
            }
            // Two texts can take steps, which `equal` cannot.
            if both_texts(cx, left, right)? {
                let reply = text::compare(cx, op, left, right)?;
                return outcome(reply).ok_or(Fault::Corrupt);
            }
            let negate = op == BinaryOp::NotEqual;
            return Ok(match equality(cx, left, right)? {
                Some(equal) => Outcome::Value(Value::bool(equal != negate)),
                None => {
                    let walk = if negate {
                        object::NOT_EQUAL
                    } else {
                        object::EQUAL
                    };
                    Outcome::Frame(walk, left, right)
                }
            });
        }
        BinaryOp::ExceptionMatch => return exception_match(cx, left, right),
        BinaryOp::In => return contains(cx, right, left),
        _ => {}
    }
    let left = as_number(left);
    let right = match left.as_int() {
        Some(_) => as_number(right),
        None => right,
    };
    // As `mp_obj_int_binary_op_extra_cases`: `3 * "a"` is `"a" * 3`.
    let (left, right) = match op.plain() == BinaryOp::Multiply
        && crate::int::is_int(cx.heap, left)?
        && is_sequence(cx, right)?
    {
        true => (right, left),
        false => (left, right),
    };
    // RS13: a class with `__add__` or `__radd__` comes in here, by the slot of
    // its type.
    let mut reply = binary_slot(cx, op, left, right)?;
    let plain = op.plain();
    if reply == Reply::Unsupported {
        reply = binary_slot(cx, plain, left, right)?;
    }
    match outcome(reply) {
        Some(outcome) => Ok(outcome),
        None => {
            // For a small integer and a float MicroPython names the operator
            // as it stands, also in place (`mp_binary_op`).
            let as_given = left.as_int().is_some() && crate::float::is_float(cx.heap, given)?;
            let op = if as_given { op } else { plain };
            let right = match !settled && class::is_instance(cx.heap, given)? {
                true => given,
                false => right,
            };
            let (left, right) = (type_name(cx, left)?, type_name(cx, right)?);
            Err(cx.raise(Error::UnsupportedBinary { op, left, right }))
        }
    }
}

/// Any [`Operation`]. `third` is the modulus of [`Operation::PowMod`].
pub(crate) fn operate(
    cx: &mut Context<'_, '_>,
    operation: Operation,
    left: Value,
    right: Value,
    third: Value,
) -> Result<Outcome, Fault> {
    let reply = match operation {
        Operation::Binary(op) => return binary(cx, op, left, right),
        Operation::PowMod => {
            let left = class::operand_part(cx.heap, left)?;
            let right = class::operand_part(cx.heap, right)?;
            let third = class::operand_part(cx.heap, third)?;
            number::pow_mod(cx, left, right, third)?
        }
        // The `__getitem__` of a class gets a frame, the one that calls a
        // function with one argument.
        Operation::Item => match class::special(cx, left, names::__GETITEM__)? {
            Some((function, receiver)) => {
                let function = match receiver.is_null() {
                    true => function,
                    false => bind(cx.heap, function, receiver)?,
                };
                Reply::Frame(object::TEXT_CALL, function, right)
            }
            None => item(cx, left, right, Item::Load)?,
        },
        Operation::Tuple => seq_builtins::tuple_of(cx, left)?,
        Operation::Show => Reply::Frame(object::WRITE, left, right),
        Operation::ShowStr => Reply::Frame(object::WRITE_STR, left, right),
        Operation::Invoke => Reply::Frame(object::TEXT_CALL, left, right),
        Operation::Truth => match special::truth(cx, left)? {
            Some(_) => Reply::Frame(object::TRUTH_OF, left, Value::NULL),
            None => Reply::Value(Value::bool(truth(cx, left)?)),
        },
        // The hash of a `frozenset` is made of the hashes that it stores.
        Operation::Hash if set_methods::is_set(cx.heap, left)? => {
            Reply::Value(number_builtins::hash(cx, left)?)
        }
        Operation::Hash if class::is_instance(cx.heap, left)? => {
            Reply::Frame(object::KEY_HASH, left, Value::NULL)
        }
        Operation::Hash if needs_frame(cx, left)? => {
            Reply::Frame(object::TUPLE_HASH, left, Value::NULL)
        }
        Operation::Hash => {
            let hash = dict::direct_hash(cx.heap, left)?.ok_or(Fault::Corrupt)?;
            Reply::Value(Value::int(hash.cast_signed()).ok_or(Fault::Corrupt)?)
        }
        Operation::Table(access) => table(cx, Keyed::new(access, left, right, third))?,
        Operation::Collect => Reply::Frame(object::TUPLE_FROM, left, Value::NULL),
        Operation::Cut => {
            let at = right.as_int().and_then(|at| usize::try_from(at).ok());
            let at = at.ok_or(Fault::Corrupt)?;
            // The program can change a list, so no position is taken on trust.
            if at >= crate::list::len(cx.heap, left)? {
                return Err(cx.raise(Error::IndexRange(names::LIST)));
            }
            let none = seq::New::Items(Value::EMPTY_TUPLE);
            seq::splice(cx, left, at, at + 1, none, Value::NONE)?
        }
        Operation::DivMod if class::has(cx, left, names::__DIVMOD__)? => {
            return Ok(Outcome::Arithmetic(special::DIVMOD, left, right));
        }
        Operation::DivMod => {
            let left = as_number(class::operand_part(cx.heap, left)?);
            let right = as_number(class::operand_part(cx.heap, right)?);
            match number::divmod(cx, left, right)? {
                Some(reply) => reply,
                None => {
                    let (left, right) = (type_name(cx, left)?, type_name(cx, right)?);
                    return Err(cx.raise(Error::UnsupportedDivmod { left, right }));
                }
            }
        }
    };
    outcome(reply).ok_or(Fault::Corrupt)
}

fn both_texts(cx: &Context<'_, '_>, left: Value, right: Value) -> Result<bool, Fault> {
    let kind = |value| {
        Ok::<_, Fault>(string::text(cx.heap, value)?.map(|t| matches!(t, string::Text::Str(_))))
    };
    Ok(matches!((kind(left)?, kind(right)?), (Some(a), Some(b)) if a == b))
}

fn is_sequence(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    let object = type_of(cx, value)?.object;
    Ok([
        object::STR_TYPE,
        object::BYTES_TYPE,
        object::TUPLE_TYPE,
        object::LIST_TYPE,
    ]
    .contains(&object))
}

/// `except right:`. A marker of a pending jump is no exception.
fn exception_match(cx: &mut Context<'_, '_>, left: Value, right: Value) -> Result<Outcome, Fault> {
    if exception::is_long_match(cx.heap, right)? {
        return Ok(Outcome::Frame(object::ANY_MATCH, left, right));
    }
    match exception::matches(cx, left, right)? {
        Ok(found) => Ok(Outcome::Value(Value::bool(found))),
        Err(item) => Err(exception::refused(cx, left, item)?),
    }
}

/// Whether a value is an instance of a class with a built-in base that answers
/// `in` itself. The built-in iterators have no such answer.
fn has_items(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    let part = class::native_part(cx.heap, value)?;
    Ok(part != value
        && matches!(
            type_name(cx, part)?,
            names::LIST
                | names::TUPLE
                | names::STR
                | names::BYTES
                | names::BYTEARRAY
                | names::DICT
                | names::SET
                | names::FROZENSET
                | names::RANGE
        ))
}

/// Whether `item in container` asks the class of the item. A list or a `range`
/// asks `__eq__`, a table and its views ask `__hash__` too, a string neither.
fn asks_item(cx: &mut Context<'_, '_>, container: Value, item: Value) -> Result<bool, Fault> {
    if !class::is_instance(cx.heap, item)? {
        return Ok(false);
    }
    let part = class::native_part(cx.heap, container)?;
    Ok(match type_name(cx, part)? {
        names::STR | names::BYTES | names::BYTEARRAY => false,
        names::LIST | names::TUPLE | names::RANGE => class::has(cx, item, names::__EQ__)?,
        _ => class::has(cx, item, names::__EQ__)? || class::has(cx, item, names::__HASH__)?,
    })
}

/// `item in container`.
fn contains(cx: &mut Context<'_, '_>, container: Value, item: Value) -> Result<Outcome, Fault> {
    if let Some(found) = outcome(binary_slot(cx, BinaryOp::In, container, item)?) {
        return Ok(found);
    }
    if class::has(cx, container, names::__CONTAINS__)? {
        let frame = object::CONTAINS_METHOD;
        return Ok(Outcome::Frame(frame, container, item));
    }
    if walks_by_method(cx, container)? {
        return Ok(Outcome::Frame(object::CONTAINS, container, item));
    }
    match type_of(cx, container)?.iterate {
        // As MicroPython, which walks the iterator.
        Some(_) => Ok(Outcome::Frame(object::CONTAINS, container, item)),
        None => {
            let name = type_name(cx, container)?;
            Err(cx.raise(Error::NotIterable(name)))
        }
    }
}

/// What a value is for the purpose of `==`.
enum Operand {
    Number(i32),
    /// A large integer and its digits. No small one is equal to it.
    BigInt(usize),
    Float(f32),
    Str,
    Bytes,
    /// A container and its length.
    Container(Kind, usize),
    BoundMethod,
    /// Equal to itself only.
    Identity,
}

fn operand(cx: &Context<'_, '_>, value: Value) -> Result<Operand, Fault> {
    if let Some(n) = as_number(value).as_int() {
        return Ok(Operand::Number(n));
    }
    Ok(match value.class() {
        Class::Name(_) => Operand::Str,
        Class::Constant(Constant::EmptyTuple) => Operand::Container(Kind::Tuple, 0),
        Class::Ref(_) => match cx.heap.kind(value)? {
            Kind::BigInt => Operand::BigInt(cx.heap.payload(value)?.len()),
            Kind::Float => Operand::Float(crate::float::get(cx.heap, value)?),
            Kind::Str => Operand::Str,
            Kind::Bytes => Operand::Bytes,
            Kind::Tuple => Operand::Container(Kind::Tuple, cx.heap.values(value)?.len()),
            Kind::List => Operand::Container(Kind::List, crate::list::len(cx.heap, value)?),
            Kind::Dict => Operand::Container(Kind::Dict, dict::len(cx.heap, value)?),
            // A `set` and a `frozenset` compare as one type.
            Kind::Set | Kind::FrozenSet => {
                Operand::Container(Kind::Set, types::set_len(cx, value)?)
            }
            Kind::BoundMethod => Operand::BoundMethod,
            _ => Operand::Identity,
        },
        _ => Operand::Identity,
    })
}

/// Whether two values are equal, `None` if it takes a frame to say: for two
/// containers of the same type and the same length, which is not 0.
//
pub fn equality(
    cx: &mut Context<'_, '_>,
    left: Value,
    right: Value,
) -> Result<Option<bool>, Fault> {
    if class::has(cx, left, names::__EQ__)? || class::has(cx, right, names::__EQ__)? {
        return Ok(None);
    }
    // A NaN is not equal to itself, so a float is compared by its number, also
    // that of an instance.
    if left == right && !crate::float::is_float(cx.heap, class::native_part(cx.heap, left)?)? {
        return Ok(Some(true));
    }
    let (left, right) = (
        class::native_part(cx.heap, left)?,
        class::native_part(cx.heap, right)?,
    );
    if is_window(cx, left)? || is_window(cx, right)? {
        memoryview::refuse_compare(cx, left, right)?;
        let (a, b) = (
            string::buffer(cx.heap, left)?,
            string::buffer(cx.heap, right)?,
        );
        let cost = a.map_or(0, <[u8]>::len).min(b.map_or(0, <[u8]>::len));
        cx.charge(cost / 4);
        let (a, b) = (
            string::buffer(cx.heap, left)?,
            string::buffer(cx.heap, right)?,
        );
        return Ok(Some(a.is_some() && a == b));
    }
    Ok(Some(match (operand(cx, left)?, operand(cx, right)?) {
        (Operand::Number(a), Operand::Number(b)) => a == b,
        (Operand::BigInt(n), Operand::BigInt(m)) => {
            cx.charge(n.min(m));
            crate::int::eq(cx.heap, left, right)?
        }
        (Operand::Float(x), Operand::Float(y)) => x == y,
        (Operand::Float(x), Operand::Number(n)) | (Operand::Number(n), Operand::Float(x)) => {
            x == n as f32
        }
        (Operand::Float(x), Operand::BigInt(n)) => {
            cx.charge(n);
            x == crate::int::to_f32(cx.heap, right)?
        }
        (Operand::BigInt(n), Operand::Float(x)) => {
            cx.charge(n);
            x == crate::int::to_f32(cx.heap, left)?
        }
        (Operand::Str, Operand::Str) | (Operand::Bytes, Operand::Bytes) => {
            let (a, b) = texts(cx, left, right)?;
            a == b
        }
        (Operand::Container(a, n), Operand::Container(b, m)) if a == b => match (n, m) {
            (0, 0) => true,
            _ if n != m => false,
            _ => return Ok(None),
        },
        (Operand::BoundMethod, Operand::BoundMethod) => {
            let (a, b) = (cx.heap.values(left)?, cx.heap.values(right)?);
            a.get(0) == b.get(0) && a.get(1) == b.get(1)
        }
        _ => false,
    }))
}

/// The bytes of two `str` or `bytes` values, paid for.
fn texts<'a>(
    cx: &'a mut Context<'_, '_>,
    left: Value,
    right: Value,
) -> Result<(&'a [u8], &'a [u8]), Fault> {
    let cost = types::text_of(cx, left)?
        .len()
        .min(types::text_of(cx, right)?.len());
    cx.charge(cost / 4);
    Ok((types::text_of(cx, left)?, types::text_of(cx, right)?))
}

/// Loads, stores or deletes `object[index]`.
pub fn item(
    cx: &mut Context<'_, '_>,
    object: Value,
    index: Value,
    action: Item,
) -> Result<Reply, Fault> {
    class::refuse(
        cx,
        object,
        &[match action {
            Item::Load => names::__GETITEM__,
            Item::Store(_) => names::__SETITEM__,
            Item::Delete => names::__DELITEM__,
        }],
    )?;
    let object = class::native_part(cx.heap, object)?;
    let reply = match type_of(cx, object)?.item {
        Some(slot) => slot(cx, object, index, action)?,
        None => Reply::Unsupported,
    };
    if reply != Reply::Unsupported {
        return Ok(reply);
    }
    let name = type_name(cx, object)?;
    Err(cx.raise(match action {
        Item::Load => Error::NotSubscriptable(name),
        Item::Store(_) => Error::NoItemAssignment(name),
        Item::Delete => Error::NoItemDeletion(name),
    }))
}

/// The one way into a dictionary or set for a key that a program gives: a
/// subscript, `in`, a method or a frame. A key that only a frame can hash and compare
/// gets [`Reply::Keyed`]; any other is dealt with at once.
pub(crate) fn table(cx: &mut Context<'_, '_>, keyed: Keyed) -> Result<Reply, Fault> {
    let Keyed {
        access,
        dict,
        key,
        value,
    } = keyed;
    // MicroPython calls no `__hash__` to look in a table that never had an
    // entry.
    let adds = matches!(access, Access::Store | Access::SetDefault | Access::Toggle);
    let unasked = !adds
        && dict::never_filled(cx.heap, dict)?
        && class::is_instance(cx.heap, key)?
        && matches!(class::key_rule(cx, key)?, KeyRule::Method);
    if !unasked && takes_frame(cx, dict, key)? {
        return Ok(Reply::Keyed(keyed));
    }
    let found = dict::get(cx.heap, dict, key)?;
    Ok(Reply::Value(match (access, found) {
        (Access::Load | Access::Find | Access::SetDefault, Some(found)) => found,
        (Access::Contains, found) => Value::bool(found.is_some()),
        (Access::Find, None) => value,
        (Access::Pop, None) if !value.is_null() => value,
        (Access::Load | Access::Delete | Access::Pop, None) => {
            return Err(cx.raise(Error::Key(key)));
        }
        (Access::Delete | Access::Pop | Access::Toggle, Some(found)) => {
            let cost = dict::delete_cost(cx.heap, dict, key)?;
            cx.charge(cost);
            dict::delete(cx.heap, dict, key)?;
            match access {
                Access::Pop => found,
                _ => Value::NONE,
            }
        }
        (Access::Store, _) | (Access::SetDefault | Access::Toggle, None) => {
            let cost = dict::set_cost(cx.heap, dict, key)?;
            cx.charge(cost);
            dict::set(cx.heap, dict, key, value)?;
            match access {
                Access::SetDefault => value,
                _ => Value::NONE,
            }
        }
    }))
}

/// Whether only a frame can look `key` up in `dict`: for the key itself, or
/// because a stored key with its hash may say with `__eq__` that it is equal.
pub(crate) fn takes_frame(
    cx: &mut Context<'_, '_>,
    dict: Value,
    key: Value,
) -> Result<bool, Fault> {
    if check_key(cx, key)? {
        return Ok(true);
    }
    // A text is hashed here and again by the look-up that follows.
    if let Some(string::Text::Str(bytes) | string::Text::Bytes(bytes)) = string::text(cx.heap, key)?
    {
        let both = bytes.len() / 2;
        cx.charge(both);
    }
    dict::asks(cx.heap, dict, key)
}

/// Fails for a value that no dictionary or set can hold. `true` for a key that
/// [`needs_frame`].
pub(crate) fn check_key(cx: &mut Context<'_, '_>, key: Value) -> Result<bool, Fault> {
    // A class says how its instances hash and compare, which takes a frame.
    if class::is_instance(cx.heap, key)? {
        match class::key_rule(cx, key)? {
            KeyRule::Method => return Ok(true),
            KeyRule::Part(part) => {
                check_key(cx, part)?;
                return Ok(true);
            }
            KeyRule::Identity => {}
            KeyRule::Unhashable => {
                let name = type_name(cx, key)?;
                return Err(cx.raise(Error::Unhashable(name)));
            }
        }
    }
    if key.is_reference() {
        if needs_frame(cx, key)? {
            return Ok(true);
        }
        let kind = cx.heap.kind(key)?;
        // A search compares the digits of large integers.
        if kind == Kind::BigInt {
            let size = cx.heap.payload(key)?.len();
            cx.charge(size);
        }
        let view = kind == Kind::View && view::which(cx.heap, key)? != view::VALUES;
        if view
            || matches!(
                kind,
                Kind::List
                    | Kind::Dict
                    | Kind::Set
                    | Kind::Slice
                    | Kind::Range
                    | Kind::ByteArray
                    | Kind::MemoryView
            )
        {
            let name = type_name(cx, key)?;
            return Err(cx.raise(Error::Unhashable(name)));
        }
    }
    if let Some(string::Text::Str(bytes) | string::Text::Bytes(bytes)) = string::text(cx.heap, key)?
    {
        // The check and the search that follows each hash all of it.
        let len = bytes.len();
        cx.charge(len / 2);
    }
    match dict::direct_hash(cx.heap, key)? {
        Some(_) => Ok(false),
        None => not_yet(cx, Later::Rs13),
    }
}

/// An iterator over a value, which an iterator is itself.
pub(crate) fn get_iter(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    if let Some(walk) = instance_iterator(cx, value)? {
        return Ok(walk);
    }
    let original = value;
    let value = class::native_part(cx.heap, value)?;
    if is_iterator(cx.heap, value)? {
        return Ok(value);
    }
    check_iterable(cx, original)?;
    let iterator = cx.heap.alloc(Kind::Iterator, 2)?;
    let start = Value::int(0).ok_or(Fault::Corrupt)?;
    let mut values = cx.heap.values_mut(iterator)?;
    match values.set(0, value) && values.set(1, start) {
        true => Ok(iterator),
        false => Err(Fault::Corrupt),
    }
}

/// Whether only a frame can look this key up: a tuple or a `frozenset`, which
/// compare what they hold, and an instance whose class or built-in base says
/// how it compares.
pub(crate) fn needs_frame(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if class::is_instance(cx.heap, value)? {
        return Ok(!matches!(class::key_rule(cx, value)?, KeyRule::Identity));
    }
    Ok(value.is_reference() && matches!(cx.heap.kind(value)?, Kind::Tuple | Kind::FrozenSet))
}

/// Whether `value` can be a key that [`needs_frame`], found without a look
/// through a class.
pub(crate) fn may_need_frame(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(class::is_instance(heap, value)?
        || value.is_reference() && matches!(heap.kind(value)?, Kind::Tuple | Kind::FrozenSet))
}

/// Whether a value is an iterator already.
pub(crate) fn is_iterator(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference()
        && matches!(
            heap.kind(value)?,
            Kind::Iterator | Kind::Generator | Kind::Adapter
        )
        || handle::is_iterator(heap, value)?)
}

/// Whether an instance has `__next__`, itself or by its class, or a
/// `__getattr__` that may give it.
pub(crate) fn has_next(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(attribute::method(cx, value, names::__NEXT__)?.is_some() || has_getattr(cx, value)?)
}

/// Whether an instance has a `__getattr__`, by its class or on itself.
pub(crate) fn has_getattr(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(class::has(cx, value, names::__GETATTR__)?
        || attribute::method(cx, value, names::__GETATTR__)?.is_some())
}

/// The `__getattr__` of an instance and what it is called with: its own before
/// the one of its classes.
pub(crate) fn getattr_of(
    cx: &mut Context<'_, '_>,
    value: Value,
) -> Result<Option<(Value, Value)>, Fault> {
    match attribute::method(cx, value, names::__GETATTR__)? {
        Some(found) => Ok(Some(found)),
        None => class::special(cx, value, names::__GETATTR__),
    }
}

/// Whether the class of an instance says how to walk it, as
/// `mp_obj_instance_getiter` and the `__getitem__` of `mp_getiter` do.
pub(crate) fn walks_by_method(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if class::has(cx, value, names::__ITER__)? {
        return Ok(true);
    }
    // A built-in base with an iterator of its own comes before `__getitem__`.
    let part = class::native_part(cx.heap, value)?;
    if part != value && type_of(cx, part)?.iterate.is_some() {
        return Ok(false);
    }
    Ok(attribute::method(cx, value, names::__GETITEM__)?.is_some() || has_getattr(cx, value)?)
}

/// The iterator of such an instance. Its methods are called when the first item
/// is asked for.
pub(crate) fn instance_iterator(
    cx: &mut Context<'_, '_>,
    value: Value,
) -> Result<Option<Value>, Fault> {
    if class::has(cx, value, names::__ITER__)? {
        return adapter::new(cx.heap, adapter::ITER, value, Value::NONE).map(Some);
    }
    if !walks_by_method(cx, value)? {
        return Ok(None);
    }
    // The method is taken now, as `mp_getiter` does, and kept for the walk.
    let first = Value::int(0).ok_or(Fault::Corrupt)?;
    let (which, function, receiver) = match attribute::method(cx, value, names::__GETITEM__)? {
        Some((function, receiver)) => (adapter::GETITEM, function, receiver),
        // Only a call says what `__getattr__` gives, so the walk makes it
        // before its first item.
        None => {
            let found = getattr_of(cx, value)?;
            let (function, receiver) = found.ok_or(Fault::Corrupt)?;
            (adapter::GETATTR_ITEM, function, receiver)
        }
    };
    let function = match receiver.is_null() {
        true => function,
        false => bind(cx.heap, function, receiver)?,
    };
    adapter::new(cx.heap, which, function, first).map(Some)
}

/// Fails for a value that cannot be iterated.
pub fn check_iterable(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    if walks_by_method(cx, value)? {
        return Ok(());
    }
    let part = class::native_part(cx.heap, value)?;
    match type_of(cx, part)?.iterate {
        Some(_) => Ok(()),
        None => {
            let name = type_name(cx, value)?;
            Err(cx.raise(Error::NotIterable(name)))
        }
    }
}

/// The item of `container` at a position, and the next position. A `NULL` item
/// is none yet: the walk has passed over deleted entries of a dictionary, and
/// is asked again from the next position, in a later step.
pub fn next(
    cx: &mut Context<'_, '_>,
    container: Value,
    position: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let container = class::native_part(cx.heap, container)?;
    // A walk that `check_iterable` took in an earlier step finds no slot when a
    // call from outside has taken the method away since.
    let Some(slot) = type_of(cx, container)?.iterate else {
        let name = type_name(cx, container)?;
        return Err(cx.raise(Error::NotIterable(name)));
    };
    slot(cx, container, position)
}

/// The attribute of a value: what it is, and the object that a method is to be
/// called with, `NULL` for none. An attribute that only a call of Python gives,
/// a property or `__getattr__`, is [`NotImplemented`](Error) here: the VM loads
/// those with [`load`].
pub fn attribute(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: Value,
) -> Result<(Value, Value), Fault> {
    match load(cx, object, name)? {
        Loaded::Found(value, receiver) => Ok((value, receiver)),
        Loaded::Call(_) => not_yet(cx, Later::Rs13),
    }
}

/// As [`attribute`], and also the call that gives an attribute, which the
/// caller has to make.
pub(crate) fn load(cx: &mut Context<'_, '_>, object: Value, name: Value) -> Result<Loaded, Fault> {
    if class::is_instance(cx.heap, object)? && name != crate::names::__CLASS__ {
        return attribute::of_instance(cx, object, name);
    }
    if object.is_reference()
        && cx.heap.kind(object)? == Kind::Module
        && name != crate::names::__CLASS__
    {
        return module::file_attribute(cx, object, name);
    }
    if attribute::is_super(cx.heap, object)? {
        let (of, instance) = attribute::super_parts(cx.heap, object)?;
        let (value, receiver) = attribute::of_super(cx, of, instance, name)?;
        return Ok(Loaded::Found(value, receiver));
    }
    let (value, receiver) = plain_attribute(cx, object, name)?;
    Ok(Loaded::Found(value, receiver))
}

/// The attributes that no call of Python takes part in.
fn plain_attribute(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: Value,
) -> Result<(Value, Value), Fault> {
    if handle::is(cx.heap, object)? {
        return handle::attribute(cx, object, name);
    }
    if let Some(class) = module::class(cx.modules, object) {
        let found = handle::type_attribute(cx, object, class, name)?;
        return Ok((found, Value::NULL));
    }
    if name == crate::names::__CLASS__ {
        return Ok((type_value(cx, object)?, Value::NULL));
    }
    if class::is_class(cx.heap, object)? {
        return attribute::of_class(cx, object, name);
    }
    let kind = type_of(cx, object)?;
    if kind.object == object::MEMORYVIEW_TYPE && name == crate::names::ITEMSIZE {
        // The only type of item is `B`.
        return Ok((Value::int(1).ok_or(Fault::Corrupt)?, Value::NULL));
    }
    // A class method, which gets the class also from a value of it.
    let is_int = kind.object == object::INT_TYPE || object == object::INT_TYPE;
    if is_int && name == crate::names::FROM_BYTES {
        return Ok((object::INT_FROM_BYTES, object::INT_TYPE));
    }
    // A class method too.
    let is_dict = kind.object == object::DICT_TYPE || object == object::DICT_TYPE;
    if is_dict && name == crate::names::FROMKEYS {
        return Ok((object::DICT_FROMKEYS, object::DICT_TYPE));
    }
    // Also a class method, of `bytes` and of `bytearray`.
    for class in [object::BYTES_TYPE, object::BYTEARRAY_TYPE] {
        if (kind.object == class || object == class) && name == crate::names::FROMHEX {
            return Ok((object::BYTES_FROMHEX, class));
        }
    }
    let member = |kind: &Type| kind.members.iter().find(|m| m.0 == name).map(|m| m.1);
    // An attribute of a type itself: its methods, not bound.
    if let Some(Object::Type(class)) = static_object(object) {
        if name == crate::names::__NAME__ {
            return Ok((class.name, Value::NULL));
        }
        if name == crate::names::__BASES__ {
            let base = match class.base {
                Value::NULL if object == object::OBJECT_TYPE => Value::NULL,
                Value::NULL => object::OBJECT_TYPE,
                base => base,
            };
            return Ok((one_or_none(cx, base)?, Value::NULL));
        }
        return match member(class) {
            Some(function) => Ok((function, Value::NULL)),
            None => {
                check_later(cx, class, name)?;
                let class = class.name;
                Err(cx.raise(Error::TypeNoAttribute { class, name }))
            }
        };
    }
    if let Some(function) = member(kind) {
        return Ok((function, object));
    }
    if let Some(slot) = kind.attribute
        && let Some(value) = slot(cx, object, name)?
    {
        return Ok((value, Value::NULL));
    }
    // A built-in function has none of the attributes of a Python function.
    let built_in = matches!(
        static_object(object),
        Some(Object::Function(_) | Object::Stepped(_) | Object::Text(_))
    );
    if !built_in {
        check_later(cx, kind, name)?;
    }
    let class = kind.name;
    Err(cx.raise(Error::NoAttribute { class, name }))
}

/// Fails for an attribute of a type that a later task adds.
fn check_later(cx: &mut Context<'_, '_>, kind: &Type, name: Value) -> Result<(), Fault> {
    match kind.later {
        Some((part, names)) if names.contains(&name) => not_yet(cx, part),
        _ => Ok(()),
    }
}

/// What compares by its bytes although it is no `str` or `bytes`.
fn is_window(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(bytearray::is(cx.heap, value)? || memoryview::is(cx.heap, value)?)
}

/// `object.name = value`, or `del object.name` for a `NULL` value. As
/// [`attribute`], a store that needs a call of Python is `NotImplemented` here.
pub fn set_attribute(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: Value,
    value: Value,
) -> Result<Reply, Fault> {
    match store(cx, object, name, value)? {
        Stored::Done => Ok(Reply::Value(Value::NONE)),
        Stored::More => Ok(Reply::More),
        Stored::Call(_) => not_yet(cx, Later::Rs13),
    }
}

/// As [`set_attribute`], and also the call that stores, which the caller has
/// to make.
pub(crate) fn store(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: Value,
    value: Value,
) -> Result<Stored, Fault> {
    if class::is_class(cx.heap, object)? {
        return attribute::store_class(cx, object, name, value);
    }
    if class::is_instance(cx.heap, object)? {
        let members = class::members(cx.heap, object)?;
        if !members.is_null() {
            return attribute::store_instance(cx, object, members, name, value);
        }
    }
    let kind = type_of(cx, object)?;
    let reply = match kind.set_attribute {
        Some(slot) => slot(cx, object, name, value)?,
        None => Reply::Unsupported,
    };
    if reply != Reply::Unsupported {
        return Ok(match reply {
            Reply::More => Stored::More,
            Reply::Value(_) => Stored::Done,
            _ => return Err(Fault::Corrupt),
        });
    }
    let class = type_name(cx, object)?;
    Err(cx.raise(Error::NoAttribute { class, name }))
}

/// What a call reaches in the end.
#[derive(Clone, Copy)]
pub enum Target {
    Builtin(&'static Builtin),
    /// A function of a built-in module.
    Module(&'static Function),
    /// A function block.
    Function(Value),
    /// An operation that takes steps, with the object that stands for it.
    Stepped(Value, &'static Stepped),
    /// A built-in that answers with a value or with a job on a text.
    Text(&'static TextFn),
    /// A class of exceptions, which the call makes an exception of.
    Exception(Value),
    /// A class of the program, which the call makes an instance of.
    Class(Value),
}

/// A value that is called, taken apart.
#[derive(Clone, Copy)]
pub struct Callee {
    pub target: Target,
    /// The closure that is being called, `NULL` without one.
    pub closure: Value,
    /// The bound method that is called, `NULL` for another value. It and the
    /// methods it binds give the receivers.
    pub bound: Value,
}

/// The most times that a method is bound over another one.
const MAX_BOUND: usize = 16;

/// What calling this value reaches: a built-in function, a function of Python
/// or the constructor of a type, through a bound method and a closure.
pub fn callee(cx: &mut Context<'_, '_>, called: Value) -> Result<Callee, Fault> {
    let mut value = called;
    let mut bound = Value::NULL;
    let mut closure = Value::NULL;
    // A method can be bound again, as a `classmethod` of a bound method is, and
    // the `__call__` of a class stands for its instance, as
    // `mp_obj_instance_call`.
    let mut depth = 0;
    loop {
        if value.is_reference() && cx.heap.kind(value)? == Kind::BoundMethod {
            if bound.is_null() {
                bound = value;
            }
            value = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
        } else if let Some((function, receiver)) = call_method(cx, value)? {
            // A method bound to a callable instance would need two chains.
            if !receiver.is_null() {
                if !bound.is_null() {
                    return not_yet(cx, Later::Rs13);
                }
                bound = bind(cx.heap, function, receiver)?;
            }
            value = function;
        } else {
            break;
        }
        if depth == MAX_BOUND {
            return Err(cx.raise(Error::Recursion));
        }
        depth += 1;
    }
    if value.is_reference() && cx.heap.kind(value)? == Kind::Closure {
        closure = value;
        value = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
    }
    let target = match value.class() {
        Class::Object(_) => match static_object(value).ok_or(Fault::Corrupt)? {
            Object::Function(builtin) => Target::Builtin(builtin),
            Object::Stepped(operation) => Target::Stepped(value, operation),
            Object::Text(function) => Target::Text(function),
            Object::Type(class) => match class.construct {
                Some(builtin) => Target::Builtin(builtin),
                None if !class.construct_stepped.is_null() => {
                    let object = class.construct_stepped;
                    match static_object(object) {
                        Some(Object::Stepped(operation)) => Target::Stepped(object, operation),
                        Some(Object::Text(function)) => Target::Text(function),
                        _ => return Err(Fault::Corrupt),
                    }
                }
                None if exception::is_exception_type(value) => Target::Exception(value),
                None => return Err(cx.raise(Error::CannotMake(class.name))),
            },
        },
        Class::Module(_) if !module::is_module(value) => {
            match module::resolve(cx.modules, value).ok_or(Fault::Corrupt)? {
                Resolved::Function(function) => Target::Module(function),
                Resolved::Class(class) => {
                    return Err(cx.raise(Error::CannotCreate(class.name())));
                }
                _ => return Err(Fault::Corrupt),
            }
        }
        Class::Ref(_) if cx.heap.kind(value)? == Kind::Function => Target::Function(value),
        Class::Ref(_) if cx.heap.kind(value)? == Kind::Class => Target::Class(value),
        _ => {
            let name = type_name(cx, value)?;
            return Err(cx.raise(Error::NotCallable(name)));
        }
    };
    Ok(Callee {
        target,
        closure,
        bound,
    })
}

/// Whether a value can be called, as `mp_obj_is_callable` says. Every type can.
pub(crate) fn callable(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    if class::is_instance(cx.heap, value)? {
        let class = class::of(cx.heap, value)?;
        return Ok(
            class != object::OBJECT_TYPE && class::lookup(cx, class, names::__CALL__)?.is_some()
        );
    }
    Ok(match value.class() {
        Class::Object(_) => matches!(
            static_object(value),
            Some(Object::Function(_) | Object::Stepped(_) | Object::Text(_) | Object::Type(_))
        ),
        Class::Module(_) if !module::is_module(value) => matches!(
            module::resolve(cx.modules, value),
            Some(Resolved::Function(_) | Resolved::Class(_))
        ),
        Class::Ref(_) => matches!(
            cx.heap.kind(value)?,
            Kind::Function | Kind::Closure | Kind::Class | Kind::BoundMethod
        ),
        _ => false,
    })
}

/// The function and receiver of the `__call__` of the class of an instance.
fn call_method(cx: &mut Context<'_, '_>, value: Value) -> Result<Option<(Value, Value)>, Fault> {
    if !class::is_instance(cx.heap, value)? {
        return Ok(None);
    }
    let class = class::of(cx.heap, value)?;
    if class == object::OBJECT_TYPE {
        return Ok(None);
    }
    match class::lookup(cx, class, names::__CALL__)? {
        Some(member) => attribute::convert(cx, member, value, class).map(Some),
        None => Ok(None),
    }
}

/// Whether a value is a function of Python that runs when it is called, as the
/// body of a class is.
pub(crate) fn is_class_body(cx: &mut Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    let mut value = value;
    if value.is_reference() && cx.heap.kind(value)? == Kind::Closure {
        value = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
    }
    if !value.is_reference() || cx.heap.kind(value)? != Kind::Function {
        return Ok(false);
    }
    let block = cx.heap.values(value)?.get(0).ok_or(Fault::Corrupt)?;
    let code = crate::code::read(cx.heap, block)?;
    Ok(code.prelude.scope_flags & crate::code::GENERATOR == 0)
}

/// A method bound to an object, as a value of its own.
pub(crate) fn bind(heap: &mut Heap<'_>, method: Value, object: Value) -> Result<Value, Fault> {
    let bound = heap.alloc(Kind::BoundMethod, 2)?;
    let mut values = heap.values_mut(bound)?;
    if values.set(0, method) && values.set(1, object) {
        Ok(bound)
    } else {
        Err(Fault::Corrupt)
    }
}

/// A method that was taken from its type, not from an object, checks what it
/// gets first, as `checked_fun_call` of `py/runtime.c`.
pub(crate) fn check_receiver(
    cx: &mut Context<'_, '_>,
    owner: Value,
    first: Option<Value>,
) -> Result<(), Fault> {
    match first {
        Some(first) if !owner.is_null() && type_of(cx, first)?.object != owner => {
            Err(cx.raise(Error::WrongArgumentType))
        }
        _ => Ok(()),
    }
}

#[cfg(test)]
mod big_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn operators_have_the_numbers_of_the_bytecode() {
        // `py/runtime0.h`: 9 comparisons, 13 in-place and 13 plain operators.
        assert_eq!(BINARY.len(), 35);
        assert_eq!(BinaryOp::from_code(0), Some(BinaryOp::Less));
        assert_eq!(BinaryOp::from_code(14), Some(BinaryOp::InplaceAdd));
        assert_eq!(BinaryOp::from_code(27), Some(BinaryOp::Add));
        assert_eq!(BinaryOp::from_code(34), Some(BinaryOp::Power));
        assert_eq!(BinaryOp::from_code(35), None);
        assert_eq!(BinaryOp::InplaceOr.plain(), BinaryOp::Or);
        assert_eq!(BinaryOp::InplacePower.plain(), BinaryOp::Power);
        assert_eq!(BinaryOp::In.plain(), BinaryOp::In);
        assert_eq!(UnaryOp::from_code(3), Some(UnaryOp::Not));
        assert_eq!(UnaryOp::from_code(4), None);
    }
}
