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
    CantDelete,
    MultipleStar,
    /// More than 255 targets before or after a `*x`.
    TooManyTargets,
    /// `*x` where nothing is unpacked.
    StarOutside,
    StarAfterDoubleStar,
    StarAfterKeyword,
    TooManyArguments,
    KeywordNotName,
    PositionalAfterDoubleStar,
    PositionalAfterKeyword,
    ExpectedPair,
    ExpectedValue,
    NoSelf,
    NonDefaultAfterDefault,
    ArgumentReused,
    InvalidSyntax,
    YieldOutside,
    RedefinedGlobal,
    RedefinedNonlocal,
    NoNonlocal,
    NonlocalInModule,
    ReturnOutside,
    /// `@micropython.native`, `viper` and the assemblers are not there.
    InvalidDecorator,
    OutsideLoop,
    ImportStarInside,
    DefaultExceptNotLast,
}

const ERRORS: [CompileError; 34] = [
    CompileError::NotSupported,
    CompileError::TooDeep,
    CompileError::BytecodeOverflow,
    CompileError::TooManyClosedOver,
    CompileError::TooManyLocals,
    CompileError::TooMuchState,
    CompileError::NameTooLong,
    CompileError::CantAssign,
    CompileError::CantDelete,
    CompileError::MultipleStar,
    CompileError::TooManyTargets,
    CompileError::StarOutside,
    CompileError::StarAfterDoubleStar,
    CompileError::StarAfterKeyword,
    CompileError::TooManyArguments,
    CompileError::KeywordNotName,
    CompileError::PositionalAfterDoubleStar,
    CompileError::PositionalAfterKeyword,
    CompileError::ExpectedPair,
    CompileError::ExpectedValue,
    CompileError::NoSelf,
    CompileError::NonDefaultAfterDefault,
    CompileError::ArgumentReused,
    CompileError::InvalidSyntax,
    CompileError::YieldOutside,
    CompileError::RedefinedGlobal,
    CompileError::RedefinedNonlocal,
    CompileError::NoNonlocal,
    CompileError::NonlocalInModule,
    CompileError::ReturnOutside,
    CompileError::InvalidDecorator,
    CompileError::OutsideLoop,
    CompileError::ImportStarInside,
    CompileError::DefaultExceptNotLast,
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
            Self::CantDelete => "can't delete expression",
            Self::MultipleStar => "multiple *x in assignment",
            Self::TooManyTargets => "too many targets around *x",
            Self::StarOutside => "*x must be assignment target",
            Self::StarAfterDoubleStar => "* arg after **",
            Self::StarAfterKeyword => "* arg after kwarg",
            Self::TooManyArguments => "too many args",
            Self::KeywordNotName => "LHS of keyword arg must be an id",
            Self::PositionalAfterDoubleStar => "positional arg after **",
            Self::PositionalAfterKeyword => "positional arg after keyword arg",
            Self::ExpectedPair => "expecting key:value for dict",
            Self::ExpectedValue => "expecting just a value for set",
            Self::NoSelf => "super() can't find self",
            Self::NonDefaultAfterDefault => "non-default argument follows default argument",
            Self::ArgumentReused => "argument name reused",
            Self::InvalidSyntax => "invalid syntax",
            Self::YieldOutside => "'yield' outside function",
            Self::RedefinedGlobal => "identifier redefined as global",
            Self::RedefinedNonlocal => "identifier redefined as nonlocal",
            Self::NoNonlocal => "no binding for nonlocal found",
            Self::NonlocalInModule => "can't declare nonlocal in outer code",
            Self::ReturnOutside => "'return' outside function",
            Self::InvalidDecorator => "invalid micropython decorator",
            Self::OutsideLoop => "'break'/'continue' outside loop",
            Self::ImportStarInside => "import * not at module level",
            Self::DefaultExceptNotLast => "default 'except' must be last",
        })
    }
}

/// Why a piece of work did not end.
#[derive(Clone, Copy, Debug)]
pub(super) enum Stop {
    Fault(Fault),
    /// A dictionary is being rebuilt: the same piece has to run again.
    Again,
    /// A piece of a long search is done: the same call has to run again.
    More,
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
