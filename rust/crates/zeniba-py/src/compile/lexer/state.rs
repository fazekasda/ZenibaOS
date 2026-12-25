//! The state of a lexer, as a plain value and as the block that keeps it, and
//! the buffer it writes.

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
}

const PHASES: [Phase; 7] = [
    Phase::Begin,
    Phase::Space,
    Phase::Comment,
    Phase::Name,
    Phase::Number,
    Phase::StringStart,
    Phase::StringBody,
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
pub(super) const FIELDS: usize = 23;

#[derive(Clone, Copy)]
pub(super) struct State {
    pub source: Value,
    pub indents: Value,
    /// The text of a token that is no range of a block, or `NULL`.
    pub buffer: Value,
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
            indents,
            buffer: Value::NULL,
            text_in: Value::NULL,
            text_start: 0,
            text_len: 0,
            cursor: Cursor {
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
            self.indents,
            self.buffer,
            self.text_in,
            number(self.text_start),
            number(self.text_len),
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
        let flags = number(22)?;
        Ok(Self {
            source: value(0)?,
            indents: value(1)?,
            buffer: value(2)?,
            text_in: value(3)?,
            text_start: number(4)?,
            text_len: number(5)?,
            cursor: Cursor {
                source: number(6)?,
                last: byte(7)?,
            },
            line: number(8)?,
            column: number(9)?,
            dents: signed(10)?,
            depth: number(11)?,
            brackets: signed(12)?,
            phase: *PHASES.get(number(13)? as usize).ok_or(Fault::Corrupt)?,
            purpose: *PURPOSES.get(number(14)? as usize).ok_or(Fault::Corrupt)?,
            kind: TokenKind::from_number(number(15)?).ok_or(Fault::Corrupt)?,
            token_line: number(16)?,
            token_column: number(17)?,
            quote: byte(18)?,
            triple: flag(19)?,
            closing: byte(20)?,
            raw: flag(21)?,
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
