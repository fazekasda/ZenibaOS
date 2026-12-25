//! The errors that end a program, as data.
//!
//! Part c of RS11 makes Python exceptions of them, with MicroPython's types and
//! texts. Until then a failed program keeps its error here.

use crate::Value;
use crate::loader::LoadError;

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

/// Why a program failed. Values in it are names, type names or keys.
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
    NotImplemented(Later),
}

impl Error {
    /// The value that the error holds, which a collection keeps.
    pub(crate) fn value(self) -> Value {
        match self {
            Self::NameNotDefined(value) | Self::Key(value) => value,
            _ => Value::NULL,
        }
    }
}
