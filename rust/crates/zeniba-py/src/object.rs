//! The static objects: built-in types and functions. They are immediates that
//! index [`OBJECTS`], so they need no memory and no collection.

use crate::builtins;
use crate::ops::types;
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

/// A static object.
pub enum Object {
    Type(&'static Type),
    Function(&'static Builtin),
}

macro_rules! objects {
    ($($name:ident = $object:expr,)*) => {
        #[allow(non_camel_case_types, clippy::upper_case_acronyms, reason = "named like the constants")]
        enum Id {
            $($name,)*
        }

        /// Every static object at its number.
        pub static OBJECTS: &[Object] = &[$($object,)*];

        $(pub const $name: Value = object_value(Id::$name as u32);)*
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
    LIST_APPEND = Object::Function(&types::LIST_APPEND),
    PRINT = Object::Function(&builtins::PRINT_FUNCTION),
    LEN = Object::Function(&builtins::LEN_FUNCTION),
}

/// The static object that a value is.
pub fn static_object(value: Value) -> Option<&'static Object> {
    match value.class() {
        Class::Object(id) => OBJECTS.get(id as usize),
        _ => None,
    }
}
