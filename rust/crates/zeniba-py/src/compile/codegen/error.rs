//! Why a tree has no code, with MicroPython's class and text.

use core::fmt;

use crate::{Fault, Value, object};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CompileError {
    /// A rule of the grammar that a later part of the compiler brings.
    NotSupported,
    /// The work stack, or functions or tuples in each other, are too deep.
    TooDeep,
    /// A jump is too far for its two bytes.
    BytecodeOverflow,
    /// More than 255 variables of a function are used by the ones inside it.
    TooManyClosedOver,
    /// The frame of a function is beyond the 65,535 slots of the prelude.
    TooManyLocals,
    /// More locals and stack than the head of a function can say.
    TooMuchState,
    /// The name of the source file is longer than a name may be.
    NameTooLong,
    CantAssign,
    RedefinedGlobal,
    RedefinedNonlocal,
    NoNonlocal,
    NonlocalInModule,
}

const ERRORS: [CompileError; 12] = [
    CompileError::NotSupported,
    CompileError::TooDeep,
    CompileError::BytecodeOverflow,
    CompileError::TooManyClosedOver,
    CompileError::TooManyLocals,
    CompileError::TooMuchState,
    CompileError::NameTooLong,
    CompileError::CantAssign,
    CompileError::RedefinedGlobal,
    CompileError::RedefinedNonlocal,
    CompileError::NoNonlocal,
    CompileError::NonlocalInModule,
];

impl CompileError {
    /// The exception class that is raised for it.
    pub fn class(self) -> Value {
        match self {
            Self::NotSupported => object::NOT_IMPLEMENTED_ERROR,
            Self::TooDeep
            | Self::BytecodeOverflow
            | Self::TooManyClosedOver
            | Self::TooManyLocals
            | Self::TooMuchState
            | Self::NameTooLong => object::RUNTIME_ERROR,
            _ => object::SYNTAX_ERROR,
        }
    }

    pub(super) fn code(self) -> usize {
        ERRORS.iter().position(|&e| e == self).unwrap_or(0)
    }

    pub(super) fn from_code(code: usize) -> Option<Self> {
        ERRORS.get(code).copied()
    }
}

/// The message of the exception.
impl fmt::Display for CompileError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::NotSupported => "not supported yet (RS15)",
            Self::TooDeep => "maximum recursion depth exceeded",
            Self::BytecodeOverflow => "bytecode overflow",
            Self::TooManyClosedOver => "too many closed-over variables",
            Self::TooManyLocals => "too many local variables",
            Self::TooMuchState => "function too large",
            Self::NameTooLong => "name too long",
            Self::CantAssign => "can't assign to expression",
            Self::RedefinedGlobal => "identifier redefined as global",
            Self::RedefinedNonlocal => "identifier redefined as nonlocal",
            Self::NoNonlocal => "no binding for nonlocal found",
            Self::NonlocalInModule => "can't declare nonlocal in outer code",
        })
    }
}

/// Why a piece of work did not end.
#[derive(Clone, Copy, Debug)]
pub(super) enum Stop {
    Fault(Fault),
    /// A dictionary is being rebuilt: the same piece has to run again.
    Again,
    Error(CompileError),
}

impl From<Fault> for Stop {
    fn from(fault: Fault) -> Self {
        Self::Fault(fault)
    }
}

impl From<CompileError> for Stop {
    fn from(error: CompileError) -> Self {
        Self::Error(error)
    }
}
