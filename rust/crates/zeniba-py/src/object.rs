//! The static objects: built-in types and functions. They are immediates that
//! index [`OBJECTS`], so they need no memory and no collection.

use crate::builtins;
use crate::exception::types as exceptions;
use crate::number_builtins;
use crate::ops::types;
use crate::text_builtins;
use crate::vm::{Native, Step, number_stepped, stepped, text_stepped};
use crate::{BinaryOp, Class, Context, Fault, Item, Later, Reply, UnaryOp, Value};

/// A unary operator, `bool` or `len` on a value of the type.
pub type UnaryFn = fn(&mut Context<'_, '_>, UnaryOp, Value) -> Result<Reply, Fault>;
/// The left operand is of the type. `BinaryOp::In` asks whether it contains the
/// right one.
pub type BinaryFn = fn(&mut Context<'_, '_>, BinaryOp, Value, Value) -> Result<Reply, Fault>;
/// The object, the index and what to do there.
pub type ItemFn = fn(&mut Context<'_, '_>, Value, Value, Item) -> Result<Reply, Fault>;
/// The item at a position and the position of the next one. Positions start at 0
/// and fit a small integer.
pub type IterateFn = fn(&mut Context<'_, '_>, Value, u32) -> Result<Option<(Value, u32)>, Fault>;
/// An attribute by its name.
pub type AttributeFn = fn(&mut Context<'_, '_>, Value, Value) -> Result<Option<Value>, Fault>;
/// Writes the value as `print` does.
pub type PrintFn = fn(&mut Context<'_, '_>, Value) -> Result<(), Fault>;
/// The hash of a key that Rust cannot hash by itself.
pub type HashFn = fn(&mut Context<'_, '_>, Value) -> Result<u32, Fault>;
/// The object, the name of an attribute and what to store, `NULL` to delete it.
pub type SetAttributeFn = fn(&mut Context<'_, '_>, Value, Value, Value) -> Result<Reply, Fault>;

/// What a type does. An operation that a type has no slot for, or whose slot
/// answers [`Reply::Unsupported`], raises the error that MicroPython raises.
pub struct Type {
    pub name: Value,
    /// The object that stands for the type.
    pub object: Value,
    /// Methods: a name and a static function, which gets the object first.
    pub members: &'static [(Value, Value)],
    pub unary: Option<UnaryFn>,
    pub binary: Option<BinaryFn>,
    pub item: Option<ItemFn>,
    pub iterate: Option<IterateFn>,
    /// Attributes that are no member.
    pub attribute: Option<AttributeFn>,
    pub set_attribute: Option<SetAttributeFn>,
    /// Attributes that MicroPython has and that the named task adds. They
    /// answer `NotImplemented`, so that `try` and `hasattr` do not take them
    /// for missing.
    pub later: Option<(Later, &'static [Value])>,
    pub print: Option<PrintFn>,
    pub hash: Option<HashFn>,
    /// Calling the type.
    pub construct: Option<&'static Builtin>,
    /// The object of a [`Stepped`] that calling the type runs, else `NULL`.
    pub construct_stepped: Value,
    /// The class that this one inherits from, `NULL` without one. Only the
    /// exception types have one now.
    pub base: Value,
}

/// A built-in function that is short for any input and needs no Python.
pub struct Builtin {
    pub name: Value,
    /// The type object of a method, whose first argument has to be of that
    /// type, else `NULL`.
    pub owner: Value,
    /// The fewest and the most arguments, which the caller checks.
    pub min: u16,
    pub max: u16,
    /// It allocates before it changes anything that Python can see.
    pub function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
}

/// A built-in function on text that is short or goes on as a job (`text`).
pub struct TextFn {
    pub name: Value,
    /// As [`Builtin::owner`].
    pub owner: Value,
    pub min: u16,
    pub max: u16,
    /// It answers [`Reply::Value`] or [`Reply::Text`], and allocates before it
    /// changes anything that Python can see.
    pub(crate) function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>,
}

/// A built-in operation that runs in a frame of its own, step by step.
pub struct Stepped {
    pub name: Value,
    /// As [`Builtin::owner`].
    pub(crate) owner: Value,
    pub(crate) min: u16,
    pub(crate) max: u16,
    /// The slots of its frame: the arguments first, then what it keeps.
    pub(crate) slots: u16,
    pub(crate) step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
    /// For an exception of the given class that passes through: the value that
    /// the operation ends with instead, `None` to let it pass.
    pub(crate) catch: Option<CatchFn>,
}

pub(crate) type CatchFn = fn(&mut Native<'_, '_>, Value) -> Result<Option<Value>, Fault>;

/// A static object.
pub enum Object {
    Type(&'static Type),
    Function(&'static Builtin),
    Stepped(&'static Stepped),
    Text(&'static TextFn),
}

macro_rules! objects {
    ($($(#[$only:meta])* $name:ident = $object:expr,)*) => {
        #[allow(non_camel_case_types, clippy::upper_case_acronyms, reason = "named like the constants")]
        enum Id {
            $($(#[$only])* $name,)*
        }

        /// Every static object at its number.
        pub static OBJECTS: &[Object] = &[$($(#[$only])* $object,)*];

        $($(#[$only])* pub const $name: Value = object_value(Id::$name as u32);)*
    };
}

const fn object_value(id: u32) -> Value {
    match Value::static_object(id) {
        Some(value) => value,
        None => Value::NULL,
    }
}

objects! {
    NONE_TYPE = Object::Type(&types::NONE),
    ELLIPSIS_TYPE = Object::Type(&types::ELLIPSIS),
    TYPE_TYPE = Object::Type(&types::TYPE),
    BOOL_TYPE = Object::Type(&types::BOOL),
    INT_TYPE = Object::Type(&types::INT),
    STR_TYPE = Object::Type(&types::STR),
    BYTES_TYPE = Object::Type(&types::BYTES),
    TUPLE_TYPE = Object::Type(&types::TUPLE),
    LIST_TYPE = Object::Type(&types::LIST),
    DICT_TYPE = Object::Type(&types::DICT),
    SET_TYPE = Object::Type(&types::SET),
    SLICE_TYPE = Object::Type(&types::SLICE),
    FUNCTION_TYPE = Object::Type(&types::FUNCTION),
    CLOSURE_TYPE = Object::Type(&types::CLOSURE),
    BOUND_METHOD_TYPE = Object::Type(&types::BOUND_METHOD),
    ITERATOR_TYPE = Object::Type(&types::ITERATOR),
    GENERATOR_TYPE = Object::Type(&types::GENERATOR),
    LIST_APPEND = Object::Function(&types::LIST_APPEND),
    PRINT = Object::Function(&builtins::PRINT_FUNCTION),
    LEN = Object::Text(&text_builtins::LEN),
    LIST_NEW = Object::Stepped(&stepped::LIST_NEW),
    SUM = Object::Stepped(&stepped::SUM),
    ANY = Object::Stepped(&stepped::ANY),
    ALL = Object::Stepped(&stepped::ALL),
    NEXT = Object::Stepped(&stepped::NEXT),
    GENERATOR_SEND = Object::Stepped(&stepped::SEND),
    GENERATOR_THROW = Object::Stepped(&stepped::THROW),
    GENERATOR_CLOSE = Object::Stepped(&stepped::CLOSE),
    INTERRUPT = Object::Stepped(&stepped::INTERRUPT),
    BASE_EXCEPTION = Object::Type(&exceptions::BASE_EXCEPTION),
    SYSTEM_EXIT = Object::Type(&exceptions::SYSTEM_EXIT),
    KEYBOARD_INTERRUPT = Object::Type(&exceptions::KEYBOARD_INTERRUPT),
    GENERATOR_EXIT = Object::Type(&exceptions::GENERATOR_EXIT),
    EXCEPTION = Object::Type(&exceptions::EXCEPTION),
    STOP_ASYNC_ITERATION = Object::Type(&exceptions::STOP_ASYNC_ITERATION),
    STOP_ITERATION = Object::Type(&exceptions::STOP_ITERATION),
    ARITHMETIC_ERROR = Object::Type(&exceptions::ARITHMETIC_ERROR),
    OVERFLOW_ERROR = Object::Type(&exceptions::OVERFLOW_ERROR),
    ZERO_DIVISION_ERROR = Object::Type(&exceptions::ZERO_DIVISION_ERROR),
    ASSERTION_ERROR = Object::Type(&exceptions::ASSERTION_ERROR),
    ATTRIBUTE_ERROR = Object::Type(&exceptions::ATTRIBUTE_ERROR),
    EOF_ERROR = Object::Type(&exceptions::EOF_ERROR),
    IMPORT_ERROR = Object::Type(&exceptions::IMPORT_ERROR),
    LOOKUP_ERROR = Object::Type(&exceptions::LOOKUP_ERROR),
    INDEX_ERROR = Object::Type(&exceptions::INDEX_ERROR),
    KEY_ERROR = Object::Type(&exceptions::KEY_ERROR),
    MEMORY_ERROR = Object::Type(&exceptions::MEMORY_ERROR),
    NAME_ERROR = Object::Type(&exceptions::NAME_ERROR),
    OS_ERROR = Object::Type(&exceptions::OS_ERROR),
    RUNTIME_ERROR = Object::Type(&exceptions::RUNTIME_ERROR),
    NOT_IMPLEMENTED_ERROR = Object::Type(&exceptions::NOT_IMPLEMENTED_ERROR),
    SYNTAX_ERROR = Object::Type(&exceptions::SYNTAX_ERROR),
    INDENTATION_ERROR = Object::Type(&exceptions::INDENTATION_ERROR),
    TYPE_ERROR = Object::Type(&exceptions::TYPE_ERROR),
    VALUE_ERROR = Object::Type(&exceptions::VALUE_ERROR),
    UNICODE_ERROR = Object::Type(&exceptions::UNICODE_ERROR),
    FLOAT_TYPE = Object::Type(&types::FLOAT),
    LONG_JOB = Object::Stepped(&stepped::LONG_JOB),
    ABS = Object::Function(&number_builtins::ABS),
    HASH = Object::Text(&text_builtins::HASH),
    INT_FROM_BYTES = Object::Function(&number_builtins::FROM_BYTES),
    INT_TO_BYTES = Object::Function(&number_builtins::TO_BYTES),
    INT_NEW = Object::Stepped(&number_stepped::INT),
    STR_NEW = Object::Stepped(&number_stepped::STR),
    REPR = Object::Stepped(&number_stepped::REPR),
    HEX = Object::Stepped(&number_stepped::HEX),
    OCT = Object::Stepped(&number_stepped::OCT),
    BIN = Object::Stepped(&number_stepped::BIN),
    DIVMOD = Object::Stepped(&number_stepped::DIVMOD),
    POW = Object::Stepped(&number_stepped::POW),
    ROUND = Object::Stepped(&number_stepped::ROUND),
    LONG_PRINT = Object::Stepped(&number_stepped::PRINT),
    TEXT_JOB = Object::Stepped(&text_stepped::TEXT_JOB),
    BYTES_NEW = Object::Stepped(&text_stepped::BYTES),
    STR_ENCODE = Object::Text(&text_builtins::ENCODE),
    BYTES_DECODE = Object::Text(&text_builtins::DECODE),
    ORD = Object::Text(&text_builtins::ORD),
    CHR = Object::Function(&text_builtins::CHR),
    // Last, so that it moves no other number.
    #[cfg(test)]
    WAIT = Object::Stepped(&stepped::WAIT),
}

/// The static object that a value is.
pub fn static_object(value: Value) -> Option<&'static Object> {
    match value.class() {
        Class::Object(id) => OBJECTS.get(id as usize),
        _ => None,
    }
}
