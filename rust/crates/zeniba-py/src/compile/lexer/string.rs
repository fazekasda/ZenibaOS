//! `str` and `bytes` literals, adjacent ones joined, and f-strings.
//!
//! An f-string is rewritten as MicroPython does it. The string keeps its
//! `{...}` without the expressions, and `.format((expression),...)` is read
//! after the last of the adjacent strings, before the rest of the source.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/lexer.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::state::{Phase, Purpose, State};
use super::{Char, EOF, Token, TokenKind};
use crate::heap::{Heap, Kind};
use crate::{Fault, Value};

const FORMAT: &[u8] = b".format(";

fn is_quote(c: u8) -> bool {
    matches!(c, b'\'' | b'"')
}

/// What the letters before the quote say.
struct Prefix {
    len: usize,
    bytes: bool,
    raw: bool,
    format: bool,
}

fn prefix(first: u8, second: u8) -> Prefix {
    let (len, bytes, raw, format) = match (first, second) {
        (b'u', _) => (1, false, false, false),
        (b'b', b'r') => (2, true, true, false),
        (b'b', _) => (1, true, false, false),
        (b'r', b'b') => (2, true, true, false),
        (b'r', b'f') => (2, false, true, true),
        (b'r', _) => (1, false, true, false),
        (b'f', b'r') => (2, false, true, true),
        (b'f', _) => (1, false, false, true),
        _ => (0, false, false, false),
    };
    Prefix {
        len,
        bytes,
        raw,
        format,
    }
}

impl State {
    /// Whether a string starts here.
    pub(super) fn at_string(&self, heap: &Heap<'_>) -> Result<bool, Fault> {
        let first = self.peek(heap, 0)?;
        if is_quote(first) {
            return Ok(true);
        }
        if !matches!(first, b'r' | b'u' | b'b' | b'f') {
            return Ok(false);
        }
        let second = self.peek(heap, 1)?;
        if is_quote(second) {
            return Ok(true);
        }
        let pair = matches!(
            (first, second),
            (b'r', b'f') | (b'f', b'r') | (b'r', b'b') | (b'b', b'r')
        );
        Ok(pair && is_quote(self.peek(heap, 2)?))
    }

    /// The prefix and the opening quotes of one literal.
    pub(super) fn string_start(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let prefix = prefix(self.peek(heap, 0)?, self.peek(heap, 1)?);
        let kind = if prefix.bytes {
            TokenKind::Bytes
        } else {
            TokenKind::String
        };
        if self.kind == TokenKind::End {
            self.kind = kind;
        } else if self.kind != kind {
            // A `str` and a `bytes` are not joined, and an error ends it too.
            return self.strings_ended(heap);
        }
        for _ in 0..prefix.len {
            self.bump(heap)?;
        }
        self.quote = self.bump(heap)?.byte;
        self.triple = self.peek(heap, 0)? == self.quote && self.peek(heap, 1)? == self.quote;
        if self.triple {
            self.bump(heap)?;
            self.bump(heap)?;
        }
        self.closing = 0;
        self.raw = prefix.raw;
        self.format = prefix.format;
        if self.format && self.arguments_len == 0 {
            self.reserve_arguments(heap, FORMAT.len() as u32)?;
            for &byte in FORMAT {
                self.push_argument(heap, byte)?;
            }
        }
        self.phase = Phase::StringBody;
        Ok(None)
    }

    /// One character, escape or brace of a literal.
    pub(super) fn string_body(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let quotes = if self.triple { 3 } else { 1 };
        let c = self.peek(heap, 0)?;
        if c == EOF || (!self.triple && c == b'\n') || self.closing >= quotes {
            if self.closing < quotes {
                self.kind = TokenKind::LonelyStringOpen;
            }
            // The closing quotes are no part of the text.
            self.text_len = self.text_len.saturating_sub(self.closing.into());
            self.phase = Phase::Space;
            self.purpose = Purpose::Adjacent;
        } else if c == self.quote {
            self.closing += 1;
            let c = self.bump(heap)?;
            self.push(heap, c)?;
        } else {
            self.closing = 0;
            if self.format && c == b'{' {
                self.brace(heap)?;
            } else if c == b'\\' {
                return self.escape(heap);
            } else {
                let c = self.bump(heap)?;
                self.push(heap, c)?;
            }
        }
        Ok(None)
    }

    /// `{{` stays for `format`. A single `{` starts an argument.
    fn brace(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        let open = self.bump(heap)?;
        if self.peek(heap, 0)? == b'{' {
            self.push(heap, open)?;
            let second = self.bump(heap)?;
            return self.push(heap, second);
        }
        self.push_argument(heap, b'(')?;
        self.argument_start = self.arguments_len;
        self.argument_depth = 0;
        self.phase = Phase::Argument;
        Ok(())
    }

    /// The expression of `{...}`, up to the `}`, `:` or `!r`. Like MicroPython
    /// it counts `[` and `{` and does not know about quotes.
    pub(super) fn argument(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let c = self.peek(heap, 0)?;
        let ends = self.argument_depth == 0
            && match c {
                b':' | b'}' => true,
                // `!=` belongs to the expression.
                b'!' => {
                    matches!(self.peek(heap, 1)?, b'r' | b's')
                        && matches!(self.peek(heap, 2)?, b':' | b'}')
                }
                _ => false,
            };
        if c != EOF && !ends {
            match c {
                b'[' | b'{' => self.argument_depth = self.argument_depth.saturating_add(1),
                b']' | b'}' => self.argument_depth = self.argument_depth.saturating_sub(1),
                _ => {}
            }
            self.push_argument(heap, c)?;
            self.bump(heap)?;
            return Ok(None);
        }

        let debug = self.last_argument(heap)? == Some(b'=');
        let start = self.argument_start;
        let len = self.arguments_len.saturating_sub(start);
        // All room is made first, so that nothing below fails half way.
        self.own_text(heap, if debug { len + 1 } else { 1 })?;
        self.reserve_arguments(heap, 2)?;
        if debug {
            // `{a=}` writes `a=` in front of the value.
            if len > 0 {
                heap.copy_bytes(
                    self.arguments,
                    start as usize,
                    self.buffer,
                    self.text_len as usize,
                    len as usize,
                )?;
                self.text_len += len;
                self.charge(len);
            }
            self.arguments_len = self.arguments_len.saturating_sub(1);
        }
        if self.arguments_len == start {
            self.kind = TokenKind::MalformedFString;
        }
        self.push_argument(heap, b')')?;
        self.push_argument(heap, b',')?;
        // The `}`, `:` or `!` that follows is read as part of the string.
        self.push_byte(heap, b'{')?;
        self.phase = Phase::StringBody;
        Ok(None)
    }

    /// A backslash and what belongs to it.
    fn escape(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        let backslash = self.bump(heap)?;
        let mut c = self.peek(heap, 0)?;
        if c == EOF {
            self.push(heap, backslash)?;
            return Ok(None);
        }
        if self.raw {
            // The backslash stays, and keeps a quote from ending the string.
            self.push(heap, backslash)?;
            let next = self.bump(heap)?;
            self.push_value(heap, next, None)?;
            return Ok(None);
        }
        let value = match c {
            b'\n' => {
                self.bump(heap)?;
                return Ok(None);
            }
            b'\\' | b'\'' | b'"' => Some(u32::from(c)),
            b'a' => Some(7),
            b'b' => Some(8),
            b't' => Some(9),
            b'n' => Some(10),
            b'v' => Some(11),
            b'f' => Some(12),
            b'r' => Some(13),
            // `b'\u1234'` is `b'\\u1234'`.
            b'u' | b'U' if self.kind == TokenKind::Bytes => {
                self.push_byte(heap, b'\\')?;
                None
            }
            b'x' | b'u' | b'U' => {
                let digits = match c {
                    b'x' => 2,
                    b'u' => 4,
                    _ => 8,
                };
                let mut number: u32 = 0;
                for _ in 0..digits {
                    self.bump(heap)?;
                    c = self.peek(heap, 0)?;
                    let Some(digit) = char::from(c).to_digit(16) else {
                        self.kind = TokenKind::Invalid;
                        number = 0;
                        break;
                    };
                    number = number << 4 | digit;
                }
                Some(number)
            }
            b'N' => {
                self.kind = TokenKind::UnicodeName;
                self.bump(heap)?;
                return Ok(Some(self.finish()));
            }
            b'0'..=b'7' => {
                let mut number = u32::from(c - b'0');
                for _ in 0..2 {
                    let next = self.peek(heap, 1)?;
                    if !matches!(next, b'0'..=b'7') {
                        break;
                    }
                    self.bump(heap)?;
                    number = number * 8 + u32::from(next - b'0');
                }
                Some(number)
            }
            // An unknown escape stays as it is.
            _ => {
                self.push(heap, backslash)?;
                None
            }
        };
        let current = self.bump(heap)?;
        self.push_value(heap, current, value)?;
        Ok(None)
    }

    /// The character of an escape: the number it names, or else the byte of
    /// the source as it is. MicroPython encodes a byte of a longer UTF-8
    /// character there as a character of its own, which garbles it.
    fn push_value(
        &mut self,
        heap: &mut Heap<'_>,
        current: Char,
        value: Option<u32>,
    ) -> Result<(), Fault> {
        let string = match self.kind {
            TokenKind::String => true,
            TokenKind::Bytes => false,
            // As in MicroPython, an escape after an error makes it `Invalid`.
            _ => {
                self.kind = TokenKind::Invalid;
                return Ok(());
            }
        };
        match value {
            None => self.push(heap, current)?,
            Some(value) if string && value < 0x11_0000 => {
                // Surrogates are encoded as they are, as in MicroPython.
                let tail = |shift: u32| 0x80 | (value >> shift & 0x3f) as u8;
                let (bytes, len) = match value {
                    0..0x80 => ([value as u8, 0, 0, 0], 1),
                    0x80..0x800 => ([0xc0 | (value >> 6) as u8, tail(0), 0, 0], 2),
                    0x800..0x1_0000 => ([0xe0 | (value >> 12) as u8, tail(6), tail(0), 0], 3),
                    _ => ([0xf0 | (value >> 18) as u8, tail(12), tail(6), tail(0)], 4),
                };
                for &byte in bytes.iter().take(len) {
                    self.push_byte(heap, byte)?;
                }
            }
            Some(value) if !string && value < 0x100 => self.push_byte(heap, value as u8)?,
            Some(_) => self.kind = TokenKind::Invalid,
        }
        Ok(())
    }

    /// The last of the adjacent strings has ended. The arguments of the
    /// f-strings among them are read next.
    pub(super) fn strings_ended(&mut self, heap: &mut Heap<'_>) -> Result<Option<Token>, Fault> {
        if self.arguments_len > 0 {
            self.push_argument(heap, b')')?;
            let old = if self.inject == Value::NULL {
                0
            } else {
                heap.bytes(self.inject)?.len()
            };
            let rest = old.saturating_sub(self.cursor.inject as usize);
            let len = self.arguments_len as usize;
            let total = len.checked_add(rest).ok_or(Fault::NoSpace)?;
            let inject = heap.alloc_bytes_uninit(Kind::Bytes, total)?;
            heap.copy_bytes(self.arguments, 0, inject, 0, len)?;
            if rest > 0 {
                heap.copy_bytes(self.inject, self.cursor.inject as usize, inject, len, rest)?;
            }
            self.charge(u32::try_from(total).unwrap_or(u32::MAX));
            self.inject = inject;
            self.cursor.inject = 0;
            self.arguments_len = 0;
        }
        Ok(Some(self.finish()))
    }
}
