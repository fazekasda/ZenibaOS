//! The errors that end a program, as data.
//!
//! Part c of RS11 makes Python exceptions of them, with MicroPython's types and
//! texts. Until then a failed program keeps its error here.

use crate::loader::LoadError;
use crate::{BinaryOp, UnaryOp, Value};

/// A part of the plan that a program needs and that does not exist yet.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Later {
    /// Exceptions, handlers and `with`.
    Rs11c,
    /// Generators and native frames.
    Rs11d,
    /// Text, bytes, large integers and floats.
    Rs12,
    /// Containers, classes and built-in functions.
    Rs13,
    /// Modules.
    Rs32,
}

/// Why a program failed. Values in it are names, type names or keys. The text
/// is MicroPython's in its normal level of detail.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    MemoryError,
    /// The image is broken. Python sees it as a `ValueError`.
    Load(LoadError),
    /// `RuntimeError: maximum recursion depth exceeded`.
    Recursion,
    /// `NameError: name 'x' isn't defined`.
    NameNotDefined(Value),
    /// `NameError: local variable referenced before assignment`.
    LocalUnbound,
    /// `KeyError: key`.
    Key(Value),
    /// `ZeroDivisionError: divide by zero`.
    ZeroDivision,
    /// `ValueError: negative shift count`.
    NegativeShift,
    /// `TypeError: unsupported type for __neg__: 'str'`.
    UnsupportedUnary {
        op: UnaryOp,
        operand: Value,
    },
    /// `TypeError: unsupported types for __add__: 'int', 'str'`.
    UnsupportedBinary {
        op: BinaryOp,
        left: Value,
        right: Value,
    },
    /// `TypeError: 'int' object isn't iterable`.
    NotIterable(Value),
    /// `TypeError: 'int' object isn't subscriptable`.
    NotSubscriptable(Value),
    /// `TypeError: 'tuple' object doesn't support item assignment`.
    NoItemAssignment(Value),
    /// `TypeError: 'tuple' object doesn't support item deletion`.
    NoItemDeletion(Value),
    /// `TypeError: object of type 'int' has no len()`.
    NoLen(Value),
    /// `TypeError: list indices must be integers, not str`.
    IndexType {
        class: Value,
        given: Value,
    },
    /// `IndexError: list index out of range`.
    IndexRange(Value),
    /// `TypeError: unsupported type for __hash__: 'list'`.
    Unhashable(Value),
    /// `AttributeError: 'int' object has no attribute 'x'`.
    NoAttribute {
        class: Value,
        name: Value,
    },
    /// `AttributeError: type object 'int' has no attribute 'x'`.
    TypeNoAttribute {
        class: Value,
        name: Value,
    },
    /// `ValueError: need more than n values to unpack`.
    TooFewValues(u32),
    /// `ValueError: too many values to unpack (expected n)`.
    TooManyValues(u32),
    /// `TypeError`: the class of `super()` is not a class.
    SuperNotClass,
    /// `TypeError: 'int' object isn't callable`.
    NotCallable(Value),
    /// `TypeError: function takes 1 positional arguments but 2 were given`.
    ArgumentCount {
        expected: u32,
        given: u32,
    },
    /// `TypeError: function missing 1 required positional arguments`, of a
    /// built-in function.
    ArgumentsMissing(u32),
    /// `TypeError: function expected at most 2 arguments, got 3`.
    ArgumentsExcess {
        max: u32,
        given: u32,
    },
    /// `TypeError: function doesn't take keyword arguments`.
    NoKeywords,
    /// `TypeError: function got multiple values for argument 'x'`.
    MultipleValues(Value),
    /// `TypeError: unexpected keyword argument 'x'`.
    UnexpectedKeyword(Value),
    /// `TypeError: function missing required positional argument #0`.
    MissingPositional(u32),
    /// `TypeError: function missing required keyword argument 'x'`.
    MissingKeyword(Value),
    /// `TypeError: function missing keyword-only argument`.
    MissingKeywordOnly,
    /// `TypeError: can't convert 'int' object to str implicitly`, for the key
    /// of a keyword argument.
    KeywordNotStr(Value),
    /// `TypeError: extra keyword arguments given`, of `print`.
    ExtraKeywords,
    /// `TypeError: argument has wrong type`, of a method called with the wrong
    /// first argument.
    WrongArgumentType,
    NotImplemented(Later),
}

impl Error {
    /// The values that the error holds, which a collection keeps.
    pub(crate) fn values(self) -> [Value; 2] {
        match self {
            Self::NameNotDefined(value)
            | Self::Key(value)
            | Self::MultipleValues(value)
            | Self::UnexpectedKeyword(value)
            | Self::MissingKeyword(value) => [value, Value::NULL],
            Self::NoAttribute { name, .. } | Self::TypeNoAttribute { name, .. } => {
                [name, Value::NULL]
            }
            // Type names are static.
            _ => [Value::NULL; 2],
        }
    }
}
