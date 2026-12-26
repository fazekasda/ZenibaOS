//! The state of a lexer, as a plain value and as the block that keeps it, and
//! the two buffers it writes.

use super::token::TokenKind;
use super::{Char, Cursor, EOF};
use crate::heap::{Heap, Kind};
use crate::{Fault, Value};

/// The smallest buffer.
const FIRST_BUFFER: usize = 32;

/// What the next step does.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Phase {
    Begin,
    Space,
    Comment,
    Name,
    Number,
    StringStart,
    StringBody,
    /// The expression of a replacement field of an f-string.
    Argument,
}

const PHASES: [Phase; 8] = [
    Phase::Begin,
    Phase::Space,
    Phase::Comment,
    Phase::Name,
    Phase::Number,
    Phase::StringStart,
    Phase::StringBody,
    Phase::Argument,
];

/// Why white space is skipped.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Purpose {
    /// To the next token.
    Token,
    /// To the next line that is not blank, to see its indentation.
    Indent,
    /// To a string that follows a string.
    Adjacent,
}

const PURPOSES: [Purpose; 3] = [Purpose::Token, Purpose::Indent, Purpose::Adjacent];

/// The values of the block of a lexer.
pub(super) const FIELDS: usize = 30;

#[derive(Clone, Copy)]
pub(super) struct State {
    pub source: Value,
    /// Text that is read before the rest of the source, or `NULL`.
    pub inject: Value,
    pub indents: Value,
    /// The text of a token that is no range of a block, or `NULL`.
    pub buffer: Value,
    /// The `.format(...)` of the f-strings of the token, or `NULL`.
    pub arguments: Value,
    pub arguments_len: u32,
    /// The block of which the text is a range, `NULL` if it is in `buffer`.
    pub text_in: Value,
    pub text_start: u32,
    pub text_len: u32,
    pub cursor: Cursor,
    pub line: u32,
    pub column: u32,
    /// INDENT tokens to give, or DEDENT tokens if negative.
    pub dents: i32,
    /// Levels of indentation above the first.
    pub depth: u32,
    pub brackets: i32,
    pub phase: Phase,
    pub purpose: Purpose,
    pub kind: TokenKind,
    pub token_line: u32,
    pub token_column: u32,
    /// The string being read.
    pub quote: u8,
    pub triple: bool,
    pub closing: u8,
    pub raw: bool,
    pub format: bool,
    /// Open brackets in the argument of an f-string, and where it starts.
    pub argument_depth: i32,
    pub argument_start: u32,
    /// The number has a base, such as `0x`.
    pub based: bool,
    /// No token is complete yet.
    pub first: bool,
    /// Characters left in this call. Not kept.
    pub budget: u32,
}

impl State {
    pub fn new(source: Value, indents: Value) -> Self {
        Self {
            source,
            inject: Value::NULL,
            indents,
            buffer: Value::NULL,
            arguments: Value::NULL,
            arguments_len: 0,
            text_in: Value::NULL,
            text_start: 0,
            text_len: 0,
            cursor: Cursor {
                inject: 0,
                source: 0,
                last: EOF,
            },
            line: 1,
            column: 1,
            dents: 0,
            depth: 0,
            brackets: 0,
            phase: Phase::Begin,
            purpose: Purpose::Token,
            kind: TokenKind::End,
            token_line: 1,
            token_column: 1,
            quote: 0,
            triple: false,
            closing: 0,
            raw: false,
            format: false,
            argument_depth: 0,
            argument_start: 0,
            based: false,
            first: true,
            budget: 0,
        }
    }

    pub fn save(&self, heap: &mut Heap<'_>, block: Value) -> Result<(), Fault> {
        // All numbers are far below 2^30: a source fits an arena of 8 MB.
        fn number(n: u32) -> Value {
            Value::int(n.min(Value::INT_MAX as u32) as i32).unwrap_or(Value::NULL)
        }
        fn signed(n: i32) -> Value {
            Value::int(n.clamp(Value::INT_MIN, Value::INT_MAX)).unwrap_or(Value::NULL)
        }
        let fields: [Value; FIELDS] = [
            self.source,
            self.inject,
            self.indents,
            self.buffer,
            self.arguments,
            number(self.arguments_len),
            self.text_in,
            number(self.text_start),
            number(self.text_len),
            number(self.cursor.inject),
            number(self.cursor.source),
            number(self.cursor.last.into()),
            number(self.line),
            number(self.column),
            signed(self.dents),
            number(self.depth),
            signed(self.brackets),
            number(self.phase as u32),
            number(self.purpose as u32),
            number(self.kind as u32),
            number(self.token_line),
            number(self.token_column),
            number(self.quote.into()),
            number(self.triple.into()),
            number(self.closing.into()),
            number(self.raw.into()),
            number(self.format.into()),
            signed(self.argument_depth),
            number(self.argument_start),
            number(u32::from(self.based) | u32::from(self.first) << 1),
        ];
        let mut values = heap.values_mut(block)?;
        for (index, value) in fields.into_iter().enumerate() {
            if !values.set(index, value) {
                return Err(Fault::Corrupt);
            }
        }
        Ok(())
    }

    pub fn load(heap: &Heap<'_>, block: Value) -> Result<Self, Fault> {
        let values = heap.values(block)?;
        if values.len() != FIELDS {
            return Err(Fault::Corrupt);
        }
        let value = |index: usize| values.get(index).ok_or(Fault::Corrupt);
        let signed = |index: usize| value(index)?.as_int().ok_or(Fault::Corrupt);
        let number = |index: usize| u32::try_from(signed(index)?).map_err(|_| Fault::Corrupt);
        let byte = |index: usize| u8::try_from(number(index)?).map_err(|_| Fault::Corrupt);
        let flag = |index: usize| Ok::<_, Fault>(number(index)? != 0);
        let flags = number(29)?;
        Ok(Self {
            source: value(0)?,
            inject: value(1)?,
            indents: value(2)?,
            buffer: value(3)?,
            arguments: value(4)?,
            arguments_len: number(5)?,
            text_in: value(6)?,
            text_start: number(7)?,
            text_len: number(8)?,
            cursor: Cursor {
                inject: number(9)?,
                source: number(10)?,
                last: byte(11)?,
            },
            line: number(12)?,
            column: number(13)?,
            dents: signed(14)?,
            depth: number(15)?,
            brackets: signed(16)?,
            phase: *PHASES.get(number(17)? as usize).ok_or(Fault::Corrupt)?,
            purpose: *PURPOSES.get(number(18)? as usize).ok_or(Fault::Corrupt)?,
            kind: TokenKind::from_number(number(19)?).ok_or(Fault::Corrupt)?,
            token_line: number(20)?,
            token_column: number(21)?,
            quote: byte(22)?,
            triple: flag(23)?,
            closing: byte(24)?,
            raw: flag(25)?,
            format: flag(26)?,
            argument_depth: signed(27)?,
            argument_start: number(28)?,
            based: flags & 1 != 0,
            first: flags & 2 != 0,
            budget: 0,
        })
    }

    pub fn clear_text(&mut self) {
        self.text_in = Value::NULL;
        self.text_start = 0;
        self.text_len = 0;
    }

    /// Adds a character of the source to the text. The text stays a range of
    /// its block as long as the characters follow each other there.
    pub fn push(&mut self, heap: &mut Heap<'_>, c: Char) -> Result<(), Fault> {
        if let Some((block, index)) = c.at {
            if self.text_len == 0 {
                self.text_in = block;
                self.text_start = index;
                self.text_len = 1;
                return Ok(());
            }
            if self.text_in == block && self.text_start + self.text_len == index {
                self.text_len += 1;
                return Ok(());
            }
        }
        self.push_byte(heap, c.byte)
    }

    /// Adds a byte that is not the next one of the range.
    pub fn push_byte(&mut self, heap: &mut Heap<'_>, byte: u8) -> Result<(), Fault> {
        self.own_text(heap, 1)?;
        put(heap, self.buffer, self.text_len, byte)?;
        self.text_len += 1;
        Ok(())
    }

    /// Moves the text into the buffer and makes room for `more` bytes.
    pub fn own_text(&mut self, heap: &mut Heap<'_>, more: u32) -> Result<(), Fault> {
        let len = self.text_len;
        let kept = if self.text_in == Value::NULL { len } else { 0 };
        let need = len.checked_add(more).ok_or(Fault::NoSpace)?;
        self.buffer = self.grow(heap, self.buffer, kept, need)?;
        if self.text_in != Value::NULL {
            if len > 0 {
                heap.copy_bytes(
                    self.text_in,
                    self.text_start as usize,
                    self.buffer,
                    0,
                    len as usize,
                )?;
                self.charge(len);
            }
            self.text_in = Value::NULL;
            self.text_start = 0;
        }
        Ok(())
    }

    /// Makes room for `more` bytes of arguments.
    pub fn reserve_arguments(&mut self, heap: &mut Heap<'_>, more: u32) -> Result<(), Fault> {
        let need = self.arguments_len.checked_add(more).ok_or(Fault::NoSpace)?;
        self.arguments = self.grow(heap, self.arguments, self.arguments_len, need)?;
        Ok(())
    }

    pub fn push_argument(&mut self, heap: &mut Heap<'_>, byte: u8) -> Result<(), Fault> {
        self.reserve_arguments(heap, 1)?;
        put(heap, self.arguments, self.arguments_len, byte)?;
        self.arguments_len += 1;
        Ok(())
    }

    /// The last byte of the arguments.
    pub fn last_argument(&self, heap: &Heap<'_>) -> Result<Option<u8>, Fault> {
        let Some(index) = self.arguments_len.checked_sub(1) else {
            return Ok(None);
        };
        Ok(heap.bytes(self.arguments)?.get(index as usize).copied())
    }

    /// A copy of bytes costs less than reading them one by one.
    pub fn charge(&mut self, bytes: u32) {
        self.budget = self.budget.saturating_sub(bytes / 2);
    }

    /// A buffer of at least `need` bytes that starts with the `used` bytes of
    /// `old`. It is `old` if that is large enough.
    fn grow(
        &mut self,
        heap: &mut Heap<'_>,
        old: Value,
        used: u32,
        need: u32,
    ) -> Result<Value, Fault> {
        let have = if old == Value::NULL {
            0
        } else {
            heap.bytes(old)?.len()
        };
        if need as usize <= have {
            return Ok(old);
        }
        let size = (need as usize)
            .max(have.saturating_mul(2))
            .max(FIRST_BUFFER);
        // Only the parts that were written are read, so it stays unzeroed.
        let new = heap.alloc_bytes_uninit(Kind::Bytes, size)?;
        if used > 0 {
            heap.copy_bytes(old, 0, new, 0, used as usize)?;
            self.charge(used);
        }
        Ok(new)
    }
}

fn put(heap: &mut Heap<'_>, block: Value, index: u32, byte: u8) -> Result<(), Fault> {
    *heap
        .bytes_mut(block)?
        .get_mut(index as usize)
        .ok_or(Fault::Corrupt)? = byte;
    Ok(())
}
