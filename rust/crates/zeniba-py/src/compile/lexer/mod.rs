//! The lexer: the tokens of MicroPython (`py/lexer.c`) from a source in a
//! `str` or `bytes` block.
//!
//! All its state is in one block, which [`new_lexer`] makes. So the parser
//! keeps that one [`Value`] and nothing else, and a collection may run between
//! two calls. [`next_token`] does one character or a few at a time and stops
//! when its fuel is used up, also in the middle of a long string or comment.
//! After [`Fault::NoSpace`] the block holds the state before the step that
//! failed, so the same call can be repeated.
//!
//! The text of a token is a range of the source where it is the same bytes.
//! Else it is in a buffer of the lexer. Both are valid until the next call:
//! the parser copies what it keeps, with [`copy_text`].
//!
//! An error is a token too. The parser stops at it.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/lexer.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

mod state;
mod string;
#[cfg(test)]
mod tests;
mod token;

pub use token::TokenKind;

use crate::heap::{Heap, Kind};
use crate::names::static_text;
use crate::string::alloc_text;
use crate::{Class, Fault, Value};
use state::{Phase, Purpose, State};

/// The levels of indentation, as in CPython. MicroPython has no limit.
pub const MAX_INDENT: usize = 100;
/// The brackets that can be open at once, as in CPython. MicroPython's lexer
/// only counts them.
pub const MAX_BRACKETS: i32 = 200;
/// The characters that cost 1 fuel.
const CHARS_PER_FUEL: u32 = 32;
const TAB_SIZE: u32 = 8;
/// The end of the source. A zero byte in it becomes 1, which no token takes.
const EOF: u8 = 0;

/// One token. See [`text`] for what it says.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Token {
    pub kind: TokenKind,
    /// From 1. Tokens of the arguments of an f-string have the line and column
    /// behind the string.
    pub line: u32,
    /// From 1, in bytes, with tabs to every 8th column.
    pub column: u32,
    /// The block that holds the text, `NULL` if there is none.
    pub block: Value,
    pub start: u32,
    pub end: u32,
}

/// The text of a name, number, `str` or `bytes` token: a number without its
/// underscores, a string with its escapes done. A `str` is not checked for
/// UTF-8. Valid until the next call of [`next_token`].
pub fn text<'a>(heap: &'a Heap<'_>, token: &Token) -> Result<&'a [u8], Fault> {
    if token.block == Value::NULL {
        return Ok(&[]);
    }
    heap.bytes(token.block)?
        .get(token.start as usize..token.end as usize)
        .ok_or(Fault::Corrupt)
}

/// The text of a token in a new `str` or `bytes` block of its own, for a
/// constant or for [`int::parse`](crate::int::parse).
pub fn copy_text(heap: &mut Heap<'_>, token: &Token, kind: Kind) -> Result<Value, Fault> {
    let len = text(heap, token)?.len();
    let copy = heap.alloc_bytes_uninit(kind, len)?;
    if len > 0 {
        heap.copy_bytes(token.block, token.start as usize, copy, 0, len)?;
    }
    Ok(copy)
}

/// A lexer of the source in a `str` or `bytes` block, or of a `str` that is a
/// static name, such as the text of `eval("x")`, which is copied into a block.
pub fn new_lexer(heap: &mut Heap<'_>, source: Value) -> Result<Value, Fault> {
    let source = match source.class() {
        Class::Name(number) => {
            let text = static_text(number).ok_or(Fault::Corrupt)?;
            alloc_text(heap, Kind::Str, text)?
        }
        _ => source,
    };
    if !matches!(heap.kind(source)?, Kind::Str | Kind::Bytes) {
        return Err(Fault::Corrupt);
    }
    // The first level of indentation, 0, is there from the start.
    let indents = heap.alloc(Kind::Raw, MAX_INDENT + 1)?;
    let lexer = heap.alloc(Kind::Values, state::FIELDS)?;
    State::new(source, indents).save(heap, lexer)?;
    Ok(lexer)
}

/// The next token, or `None` if the fuel is used up first. It does at least
/// one piece of work, also with no fuel. After the last token it gives
/// [`TokenKind::End`] again and again.
pub fn next_token(
    heap: &mut Heap<'_>,
    lexer: Value,
    fuel: &mut u32,
) -> Result<Option<Token>, Fault> {
    let mut state = State::load(heap, lexer)?;
    let budget = (*fuel).max(1).saturating_mul(CHARS_PER_FUEL);
    state.budget = budget;
    let token = loop {
        let before = state;
        match state.step(heap) {
            Ok(token) => {
                state.budget = state.budget.saturating_sub(1);
                if token.is_some() || state.budget == 0 {
                    break token;
                }
            }
            Err(fault) => {
                before.save(heap, lexer)?;
                return Err(fault);
            }
        }
    };
    state.save(heap, lexer)?;
    let used = budget - state.budget;
    *fuel = fuel.saturating_sub(used.div_ceil(CHARS_PER_FUEL));
    Ok(token)
}

/// A character and where it lies, if the block has the same byte there.
#[derive(Clone, Copy)]
struct Char {
    byte: u8,
    at: Option<(Value, u32)>,
}

/// Where the reading has got. First comes what is left of the injected text,
/// then the source.
#[derive(Clone, Copy)]
struct Cursor {
    inject: u32,
    source: u32,
    /// The last character read, to end a source with a newline.
    last: u8,
}

fn is_space(c: u8) -> bool {
    matches!(c, 9..=13 | b' ')
}

fn is_head(c: u8) -> bool {
    // Any byte of a longer UTF-8 character may be part of a name.
    c.is_ascii_alphabetic() || c == b'_' || c >= 0x80
}

impl State {
    /// The next character after `cursor`, which it moves. CR and CR LF are a
    /// newline, and a source that does not end with one gets one.
    fn read(&self, heap: &Heap<'_>, cursor: &mut Cursor) -> Result<Char, Fault> {
        if self.inject != Value::NULL
            && let Some(&byte) = heap.bytes(self.inject)?.get(cursor.inject as usize)
        {
            let at = Some((self.inject, cursor.inject));
            cursor.inject += 1;
            cursor.last = byte;
            return Ok(Char { byte, at });
        }
        let source = heap.bytes(self.source)?;
        let index = cursor.source;
        let Some(&raw) = source.get(index as usize) else {
            let byte = match cursor.last {
                EOF | b'\n' => EOF,
                _ => b'\n',
            };
            cursor.last = byte;
            return Ok(Char { byte, at: None });
        };
        cursor.source += 1;
        let byte = match raw {
            b'\r' => {
                if source.get(cursor.source as usize) == Some(&b'\n') {
                    cursor.source += 1;
                }
                b'\n'
            }
            0 => 1,
            _ => raw,
        };
        cursor.last = byte;
        let at = (byte == raw).then_some((self.source, index));
        Ok(Char { byte, at })
    }

    /// The character `ahead` places after the current one.
    fn peek(&self, heap: &Heap<'_>, ahead: usize) -> Result<u8, Fault> {
        let mut cursor = self.cursor;
        for _ in 0..ahead {
            self.read(heap, &mut cursor)?;
        }
        Ok(self.read(heap, &mut cursor)?.byte)
    }

    /// Takes the current character. The line and column stay behind the
    /// f-string while its arguments are read again, so that they are counted
    /// once. MicroPython counts their newlines twice.
    fn bump(&mut self, heap: &Heap<'_>) -> Result<Char, Fault> {
        let injected = self.inject != Value::NULL
            && (self.cursor.inject as usize) < heap.bytes(self.inject)?.len();
        let mut cursor = self.cursor;
        let c = self.read(heap, &mut cursor)?;
        self.cursor = cursor;
        if !injected {
            match c.byte {
                b'\n' => {
                    self.line = self.line.saturating_add(1);
                    self.column = 1;
                }
                b'\t' => {
                    self.column = (self.column - 1 + TAB_SIZE) / TAB_SIZE * TAB_SIZE + 1;
                }
                _ => self.column = self.column.saturating_add(1),
            }
        }
        Ok(c)
    }

    /// One piece of work: at most a few characters. It gives the token that
    /// it completes. What it allocates it allocates before it changes anything
    /// that the state before the step still needs.
    fn step(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        match self.phase {
            Phase::Begin => {
                self.clear_text();
                self.phase = Phase::Space;
                self.purpose = Purpose::Token;
                Ok(None)
            }
            Phase::Space => self.space(heap),
            Phase::Comment => {
                if matches!(self.peek(heap, 0)?, EOF | b'\n') {
                    self.phase = Phase::Space;
                } else {
                    self.bump(heap)?;
                }
                Ok(None)
            }
            Phase::Name => self.name(heap),
            Phase::Number => self.number(heap),
            Phase::StringStart => self.string_start(heap),
            Phase::StringBody => self.string_body(heap),
            Phase::Argument => self.argument(heap),
        }
    }

    /// White space, comments and line joining.
    fn space(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let c = self.peek(heap, 0)?;
        match c {
            EOF => return self.space_ended(heap, false),
            b'\n' => {
                if self.purpose != Purpose::Indent && self.brackets == 0 {
                    return self.space_ended(heap, true);
                }
                self.bump(heap)?;
            }
            b'#' => {
                self.bump(heap)?;
                self.phase = Phase::Comment;
            }
            b'\\' if self.peek(heap, 1)? == b'\n' => {
                self.bump(heap)?;
                self.bump(heap)?;
            }
            _ if is_space(c) => {
                self.bump(heap)?;
            }
            _ => return self.space_ended(heap, false),
        }
        Ok(None)
    }

    fn space_ended(&mut self, heap: &mut Heap<'_>, newline: bool) -> Result<Option<Token>, Fault> {
        match self.purpose {
            Purpose::Token => self.start(heap, newline),
            Purpose::Indent => self.indent(heap),
            Purpose::Adjacent => {
                if self.at_string(heap)? {
                    self.phase = Phase::StringStart;
                    Ok(None)
                } else {
                    self.strings_ended(heap)
                }
            }
        }
    }

    /// The first character of a token.
    fn start(&mut self, heap: &mut Heap<'_>, newline: bool) -> Result<Option<Token>, Fault> {
        self.token_line = self.line;
        self.token_column = self.column;
        let c = self.peek(heap, 0)?;
        if self.dents < 0 {
            self.dents += 1;
            self.kind = TokenKind::Dedent;
        } else if self.dents > 0 {
            self.dents -= 1;
            self.kind = TokenKind::Indent;
        } else if newline {
            self.phase = Phase::Space;
            self.purpose = Purpose::Indent;
            return Ok(None);
        } else if c == EOF {
            self.kind = TokenKind::End;
        } else if self.at_string(heap)? {
            // `End` says that no string of the token is read yet.
            self.kind = TokenKind::End;
            self.phase = Phase::StringStart;
            return Ok(None);
        } else if is_head(c) {
            self.kind = TokenKind::Name;
            self.phase = Phase::Name;
            return Ok(None);
        } else if c.is_ascii_digit() || (c == b'.' && self.peek(heap, 1)?.is_ascii_digit()) {
            self.kind = if c == b'.' {
                TokenKind::FloatOrImag
            } else {
                TokenKind::Integer
            };
            // A number with a base has no exponent.
            self.based = c == b'0' && matches!(self.peek(heap, 1)? | 0x20, b'b' | b'o' | b'x');
            let first = self.bump(heap)?;
            self.push(heap, first)?;
            self.phase = Phase::Number;
            return Ok(None);
        } else {
            self.operator(heap)?;
        }
        Ok(Some(self.finish()))
    }

    /// The indentation of the line after a newline.
    fn indent(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let spaces = self.column - 1;
        let level = |heap: &Heap<'_>, block, count: u32| -> Result<u32, Fault> {
            let index = (count as usize).checked_sub(1).ok_or(Fault::Corrupt)?;
            heap.payload(block)?
                .get(index)
                .copied()
                .ok_or(Fault::Corrupt)
        };
        // The stack of levels counts the levels above 0, which is at index 0.
        let mut depth = self.depth;
        let mut top = level(heap, self.indents, depth + 1)?;
        self.kind = TokenKind::Newline;
        if spaces > top {
            if depth as usize >= MAX_INDENT {
                self.kind = TokenKind::IndentTooDeep;
            } else {
                let slot = heap
                    .raw_mut(self.indents)?
                    .get_mut(depth as usize + 1)
                    .ok_or(Fault::Corrupt)?;
                *slot = spaces;
                depth += 1;
                self.dents += 1;
            }
        } else {
            while spaces < top {
                depth = depth.checked_sub(1).ok_or(Fault::Corrupt)?;
                self.dents -= 1;
                top = level(heap, self.indents, depth + 1)?;
            }
            if spaces != top {
                self.kind = TokenKind::DedentMismatch;
            }
        }
        self.depth = depth;
        Ok(Some(self.finish()))
    }

    fn operator(&mut self, heap: &Heap<'_>) -> Result<(), Fault> {
        let ahead = [
            self.peek(heap, 0)?,
            self.peek(heap, 1)?,
            self.peek(heap, 2)?,
        ];
        let found = token::OPERATORS
            .iter()
            .find(|(text, _)| ahead.starts_with(text));
        let (len, kind) = match found {
            Some(&(text, kind)) => (text.len(), kind),
            None => (1, TokenKind::Invalid),
        };
        for _ in 0..len {
            self.bump(heap)?;
        }
        self.kind = kind;
        match kind {
            TokenKind::DelParenOpen | TokenKind::DelBracketOpen | TokenKind::DelBraceOpen => {
                if self.brackets >= MAX_BRACKETS {
                    self.kind = TokenKind::BracketsTooDeep;
                } else {
                    self.brackets += 1;
                }
            }
            // It may go below 0. The parser refuses such a source.
            TokenKind::DelParenClose | TokenKind::DelBracketClose | TokenKind::DelBraceClose => {
                self.brackets = self.brackets.saturating_sub(1);
            }
            _ => {}
        }
        Ok(())
    }

    fn name(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let c = self.peek(heap, 0)?;
        if is_head(c) || c.is_ascii_digit() {
            let c = self.bump(heap)?;
            self.push(heap, c)?;
            return Ok(None);
        }
        let mut token = self.finish();
        // An indented first line stays `Indent`.
        if token.kind == TokenKind::Name {
            token.kind = token::keyword(text(heap, &token)?).unwrap_or(TokenKind::Name);
        }
        Ok(Some(token))
    }

    /// The characters of a number after the first one. Whether they are a
    /// number is for the reader of numbers to say.
    fn number(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let c = self.peek(heap, 0)?;
        if !self.based && matches!(c, b'e' | b'E') {
            self.kind = TokenKind::FloatOrImag;
            let e = self.bump(heap)?;
            match c {
                b'e' => self.push(heap, e)?,
                _ => self.push_byte(heap, b'e')?,
            }
            if matches!(self.peek(heap, 0)?, b'+' | b'-') {
                let sign = self.bump(heap)?;
                self.push(heap, sign)?;
            }
        } else if c.is_ascii_alphanumeric() || c == b'.' {
            if matches!(c, b'.' | b'j' | b'J') {
                self.kind = TokenKind::FloatOrImag;
            }
            let c = self.bump(heap)?;
            self.push(heap, c)?;
        } else if c == b'_' {
            self.bump(heap)?;
        } else {
            return Ok(Some(self.finish()));
        }
        Ok(None)
    }

    /// The token that is complete now.
    fn finish(&mut self) -> Token {
        if self.first {
            self.first = false;
            // An indented first line is for the parser to refuse.
            if self.token_column != 1 && self.kind != TokenKind::Newline {
                self.kind = TokenKind::Indent;
            }
        }
        self.phase = Phase::Begin;
        let (block, start) = match (self.text_len, self.text_in) {
            (0, _) => (Value::NULL, 0),
            (_, Value::NULL) => (self.buffer, 0),
            (_, block) => (block, self.text_start),
        };
        Token {
            kind: self.kind,
            line: self.token_line,
            column: self.token_column,
            block,
            start,
            end: start + self.text_len,
        }
    }
}
