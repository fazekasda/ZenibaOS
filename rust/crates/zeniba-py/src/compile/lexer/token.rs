//! The kinds of tokens, the keywords and the operators of `py/lexer.h` and
//! `py/lexer.c`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/lexer.h, MIT.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/lexer.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

macro_rules! kinds {
    ($($(#[$doc:meta])* $name:ident,)*) => {
        /// The kind of a token, in MicroPython's order, so that the operators
        /// of one group follow each other.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        #[repr(u8)]
        pub enum TokenKind {
            $($(#[$doc])* $name,)*
        }

        impl TokenKind {
            const ALL: &[Self] = &[$(Self::$name,)*];

            /// The kind with this number, as `kind as u32` gives it.
            pub fn from_number(number: u32) -> Option<Self> {
                Self::ALL.get(number as usize).copied()
            }
        }
    };
}

kinds! {
    End,
    /// A character or escape that is no part of Python.
    Invalid,
    /// A line is indented less than the one before, but like none of the
    /// lines above it.
    DedentMismatch,
    /// A string without its end.
    LonelyStringOpen,
    MalformedFString,
    /// More than [`MAX_INDENT`](super::MAX_INDENT) levels of indentation.
    IndentTooDeep,
    /// More than [`MAX_BRACKETS`](super::MAX_BRACKETS) open brackets.
    BracketsTooDeep,
    /// `\N{...}`, which MicroPython refuses with `NotImplementedError`.
    UnicodeName,
    Newline,
    Indent,
    Dedent,
    Name,
    Integer,
    /// A number with a point, an exponent or `j`.
    FloatOrImag,
    String,
    Bytes,
    Ellipsis,
    KwFalse,
    KwNone,
    KwTrue,
    KwAnd,
    KwAs,
    KwAssert,
    KwAsync,
    KwAwait,
    KwBreak,
    KwClass,
    KwContinue,
    KwDef,
    KwDel,
    KwElif,
    KwElse,
    KwExcept,
    KwFinally,
    KwFor,
    KwFrom,
    KwGlobal,
    KwIf,
    KwImport,
    KwIn,
    KwIs,
    KwLambda,
    KwNonlocal,
    KwNot,
    KwOr,
    KwPass,
    KwRaise,
    KwReturn,
    KwTry,
    KwWhile,
    KwWith,
    KwYield,
    OpAssign,
    OpTilde,
    // The order of these six is that of the binary operators.
    OpLess,
    OpMore,
    OpDblEqual,
    OpLessEqual,
    OpMoreEqual,
    OpNotEqual,
    // The order of these thirteen is that of the binary operators.
    OpPipe,
    OpCaret,
    OpAmpersand,
    OpDblLess,
    OpDblMore,
    OpPlus,
    OpMinus,
    OpStar,
    OpAt,
    OpDblSlash,
    OpSlash,
    OpPercent,
    OpDblStar,
    // The order of these thirteen is that of the binary operators.
    DelPipeEqual,
    DelCaretEqual,
    DelAmpersandEqual,
    DelDblLessEqual,
    DelDblMoreEqual,
    DelPlusEqual,
    DelMinusEqual,
    DelStarEqual,
    DelAtEqual,
    DelDblSlashEqual,
    DelSlashEqual,
    DelPercentEqual,
    DelDblStarEqual,
    DelParenOpen,
    DelParenClose,
    DelBracketOpen,
    DelBracketClose,
    DelBraceOpen,
    DelBraceClose,
    DelComma,
    DelColon,
    DelPeriod,
    DelSemicolon,
    DelEqual,
    DelMinusMore,
}

/// The longest keyword.
const KEYWORD_LEN: usize = 9;

/// The keyword that a name is, if it is one. `__debug__` is `True`, as at
/// optimisation level 0.
pub(super) fn keyword(name: &[u8]) -> Option<TokenKind> {
    use TokenKind::*;
    if name.len() > KEYWORD_LEN {
        return None;
    }
    Some(match name {
        b"False" => KwFalse,
        b"None" => KwNone,
        b"True" | b"__debug__" => KwTrue,
        b"and" => KwAnd,
        b"as" => KwAs,
        b"assert" => KwAssert,
        b"async" => KwAsync,
        b"await" => KwAwait,
        b"break" => KwBreak,
        b"class" => KwClass,
        b"continue" => KwContinue,
        b"def" => KwDef,
        b"del" => KwDel,
        b"elif" => KwElif,
        b"else" => KwElse,
        b"except" => KwExcept,
        b"finally" => KwFinally,
        b"for" => KwFor,
        b"from" => KwFrom,
        b"global" => KwGlobal,
        b"if" => KwIf,
        b"import" => KwImport,
        b"in" => KwIn,
        b"is" => KwIs,
        b"lambda" => KwLambda,
        b"nonlocal" => KwNonlocal,
        b"not" => KwNot,
        b"or" => KwOr,
        b"pass" => KwPass,
        b"raise" => KwRaise,
        b"return" => KwReturn,
        b"try" => KwTry,
        b"while" => KwWhile,
        b"with" => KwWith,
        b"yield" => KwYield,
        _ => return None,
    })
}

/// The delimiters and operators, the longer ones first.
pub(super) const OPERATORS: &[(&[u8], TokenKind)] = {
    use TokenKind::*;
    &[
        (b"**=", DelDblStarEqual),
        (b"//=", DelDblSlashEqual),
        (b"<<=", DelDblLessEqual),
        (b">>=", DelDblMoreEqual),
        (b"...", Ellipsis),
        (b":=", OpAssign),
        (b"<=", OpLessEqual),
        (b"<<", OpDblLess),
        (b">=", OpMoreEqual),
        (b">>", OpDblMore),
        (b"*=", DelStarEqual),
        (b"**", OpDblStar),
        (b"+=", DelPlusEqual),
        (b"-=", DelMinusEqual),
        (b"->", DelMinusMore),
        (b"&=", DelAmpersandEqual),
        (b"|=", DelPipeEqual),
        (b"/=", DelSlashEqual),
        (b"//", OpDblSlash),
        (b"%=", DelPercentEqual),
        (b"^=", DelCaretEqual),
        (b"@=", DelAtEqual),
        (b"==", OpDblEqual),
        (b"!=", OpNotEqual),
        (b"(", DelParenOpen),
        (b")", DelParenClose),
        (b"[", DelBracketOpen),
        (b"]", DelBracketClose),
        (b"{", DelBraceOpen),
        (b"}", DelBraceClose),
        (b",", DelComma),
        (b";", DelSemicolon),
        (b"~", OpTilde),
        (b":", DelColon),
        (b"<", OpLess),
        (b">", OpMore),
        (b"*", OpStar),
        (b"+", OpPlus),
        (b"-", OpMinus),
        (b"&", OpAmpersand),
        (b"|", OpPipe),
        (b"/", OpSlash),
        (b"%", OpPercent),
        (b"^", OpCaret),
        (b"@", OpAt),
        (b"=", DelEqual),
        (b".", DelPeriod),
    ]
};
