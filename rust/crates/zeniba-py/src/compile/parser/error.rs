//! Why a source has no tree, with MicroPython's class and text.

use core::fmt;

use crate::{Value, object};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ParseError {
    InvalidSyntax,
    UnexpectedIndent,
    /// `unindent doesn't match any outer indent level`.
    Unindent,
    MalformedFString,
    /// More than [`MAX_INDENT`](crate::compile::lexer::MAX_INDENT) levels.
    IndentTooDeep,
    /// More than [`MAX_BRACKETS`](crate::compile::lexer::MAX_BRACKETS) open.
    BracketsTooDeep,
    /// `async` or `await`, which this VM does not have.
    Async,
    /// The nesting is beyond [`MAX_DEPTH`](super::MAX_DEPTH).
    TooDeep,
    NameTooLong,
    /// A `str` or a name that is not UTF-8, such as `'\ud800'`.
    NotUtf8,
    /// `\N{...}`.
    UnicodeName,
    /// A literal with a `.` or an exponent that is no number.
    Number,
    /// A complex literal, such as `1j`. This VM has no `complex`.
    Complex,
    /// `const()` of something that is no constant.
    NotConstant,
    /// An integer literal beyond [`MAX_DIGITS`](crate::int::MAX_DIGITS).
    IntegerTooLarge,
    /// An integer literal that is no number, with its base.
    Integer(u8),
}

const ERRORS: [ParseError; 15] = [
    ParseError::InvalidSyntax,
    ParseError::UnexpectedIndent,
    ParseError::Unindent,
    ParseError::MalformedFString,
    ParseError::IndentTooDeep,
    ParseError::BracketsTooDeep,
    ParseError::Async,
    ParseError::TooDeep,
    ParseError::NameTooLong,
    ParseError::NotUtf8,
    ParseError::UnicodeName,
    ParseError::Number,
    ParseError::Complex,
    ParseError::NotConstant,
    ParseError::IntegerTooLarge,
];

impl ParseError {
    /// The exception class that MicroPython raises for it.
    pub fn class(self) -> Value {
        match self {
            Self::UnexpectedIndent | Self::Unindent | Self::IndentTooDeep => {
                object::INDENTATION_ERROR
            }
            Self::TooDeep | Self::NameTooLong => object::RUNTIME_ERROR,
            Self::UnicodeName => object::NOT_IMPLEMENTED_ERROR,
            _ => object::SYNTAX_ERROR,
        }
    }

    /// The number that the parser's block keeps.
    pub(super) fn code(self) -> u32 {
        match self {
            Self::Integer(base) => ERRORS.len() as u32 + u32::from(base),
            _ => ERRORS.iter().position(|&e| e == self).unwrap_or(0) as u32,
        }
    }

    pub(super) fn from_code(code: u32) -> Option<Self> {
        match ERRORS.get(code as usize) {
            Some(&error) => Some(error),
            None => u8::try_from(code - ERRORS.len() as u32)
                .ok()
                .map(Self::Integer),
        }
    }
}

/// The message of the exception.
impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let text = match self {
            Self::InvalidSyntax | Self::NotUtf8 => "invalid syntax",
            Self::UnexpectedIndent => "unexpected indent",
            Self::Unindent => "unindent doesn't match any outer indent level",
            Self::MalformedFString => "malformed f-string",
            Self::IndentTooDeep => "too many levels of indentation",
            Self::BracketsTooDeep => "too many nested parentheses",
            Self::Async => "async and await are not supported",
            Self::TooDeep => "maximum recursion depth exceeded",
            Self::NameTooLong => "name too long",
            Self::UnicodeName => "unicode name escapes",
            Self::Number => "invalid syntax for number",
            Self::Complex => "complex values not supported",
            Self::NotConstant => "not a constant",
            Self::IntegerTooLarge => "integer too large",
            Self::Integer(base) => {
                return write!(f, "invalid syntax for integer with base {base}");
            }
        };
        f.write_str(text)
    }
}
