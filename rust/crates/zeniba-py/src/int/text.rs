//! Integers from and to text, as `mp_parse_num_integer` (`py/parsenum.c`,
//! `py/parsenumbase.c`) and `mpz_as_str_inpl` (`py/mpz.c`).
//!
//! A short text and a number of at most 64 bits are converted at once. Else
//! the conversion is a job like [`Job`](super::Job): it allocates when it
//! starts, a step allocates nothing, and the caller keeps its new state, with
//! `save`, before it does anything that can fail.

// The reading of a text follows these two files.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parsenum.c, MIT.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parsenumbase.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::convert::text;
use super::{
    Budget, CHUNK, Failure, IntError, Num, alloc, finish, from_parts, magnitude_bits, trimmed,
    write,
};
use crate::heap::{Heap, Kind};
use crate::string::alloc_text;
use crate::{Fault, Value};

/// The longest text that [`parse`] reads in one piece.
const SHORT_TEXT: usize = 64;
/// Digits of a text of [`SHORT_TEXT`] bytes: at most 6 bits for each byte.
const SHORT_DIGITS: usize = SHORT_TEXT * 6 / 32 + 2;
/// Bytes of text that are read through the stack at a time.
const PIECE: usize = 64;
/// The slots that hold the state of a [`Parse`].
pub const PARSE_SLOTS: usize = 8;
/// The slots that hold the state of a [`ToStr`].
pub const TO_STR_SLOTS: usize = 12;
/// The largest power of 10 in a digit of a number.
const GROUP_OF_NINE: u64 = 1_000_000_000;

/// How a conversion began.
#[derive(Clone, Copy, Debug)]
pub enum Begun<J> {
    Done(Value),
    Job(J),
}

fn number(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn read_number(value: Value) -> Result<usize, Fault> {
    value
        .as_int()
        .and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Part {
    Prefix,
    Digits,
    Done,
}

const PARTS: [Part; 3] = [Part::Prefix, Part::Digits, Part::Done];

// Bits of the flags of a parse.
const NEG: usize = 1;
const ANY: usize = 2;
const UNDERSCORE: usize = 4;
const STRICT: usize = 8;

/// A text under way to a number.
#[derive(Clone, Copy, Debug)]
pub struct Parse {
    /// The `str` or `bytes` that holds the text, and where it lies in it.
    source: Value,
    at: usize,
    end: usize,
    part: Part,
    /// 0 to take it from the prefix. 1 after a leading 0 without one.
    base: usize,
    flags: usize,
    /// Digits of the number so far.
    len: usize,
    /// The block of the digits, and in the end the result.
    block: Value,
}

/// `isspace` of MicroPython, which knows ASCII only.
fn is_space(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t'..=b'\r')
}

/// `digits = digits * factor + more`.
fn multiply_add(digits: &mut [u32], len: &mut usize, factor: u32, more: u32) -> Result<(), Fault> {
    let mut carry = u64::from(more);
    for digit in digits.get_mut(..*len).ok_or(Fault::Corrupt)? {
        let total = u64::from(*digit) * u64::from(factor) + carry;
        *digit = total as u32;
        carry = total >> 32;
    }
    if carry != 0 {
        *digits.get_mut(*len).ok_or(Fault::Corrupt)? = carry as u32;
        *len += 1;
    }
    Ok(())
}

impl Parse {
    fn new(source: Value, at: usize, end: usize, base: u32, strict: bool) -> Result<Self, Failure> {
        if base == 1 || base > 36 {
            return Err(IntError::Base.into());
        }
        Ok(Self {
            source,
            at,
            end,
            part: Part::Prefix,
            base: base as usize,
            flags: if strict { STRICT } else { 0 },
            len: 0,
            block: Value::NULL,
        })
    }

    fn has(&self, flag: usize) -> bool {
        self.flags & flag != 0
    }

    fn syntax(&self) -> Failure {
        let base = if self.base == 1 { 0 } else { self.base };
        IntError::Syntax(base as u8).into()
    }

    /// Reads the next part of the text, of which `piece` is the start and all
    /// that is left, if that is shorter than a piece. Returns the work done.
    fn feed(&mut self, piece: &[u8], digits: &mut [u32]) -> Result<usize, Failure> {
        let mut work = piece.len().max(1);
        let strict = self.has(STRICT);
        match self.part {
            Part::Prefix => {
                let sign = match piece.first() {
                    Some(b'-') => {
                        self.flags |= NEG;
                        1
                    }
                    Some(b'+') if !strict => 1,
                    _ => 0,
                };
                let mut prefix = 0;
                if !strict {
                    match piece.get(sign..) {
                        Some(&[b'0', letter, ..]) => match (letter | 0x20, self.base) {
                            (b'x', 0 | 16) => (self.base, prefix) = (16, 2),
                            (b'o', 0 | 8) => (self.base, prefix) = (8, 2),
                            (b'b', 0 | 2) => (self.base, prefix) = (2, 2),
                            // A leading 0 allows only zeros.
                            (_, 0) => self.base = 1,
                            _ => {}
                        },
                        _ if self.base == 0 => self.base = 10,
                        _ => {}
                    }
                }
                self.at += sign + prefix;
                self.part = Part::Digits;
            }
            Part::Digits => {
                let base = self.base as u32;
                let (mut factor, mut more) = (1_u32, 0);
                let mut count = 0;
                for &byte in piece {
                    let digit = match byte {
                        b'0'..=b'9' => u32::from(byte - b'0'),
                        b'_' if !strict => {
                            self.flags |= ANY | UNDERSCORE;
                            count += 1;
                            continue;
                        }
                        _ => match byte | 0x20 {
                            letter @ b'a'..=b'z' => u32::from(letter - b'a') + 10,
                            _ => break,
                        },
                    };
                    if digit >= base {
                        break;
                    }
                    if let Some(next) = factor.checked_mul(base) {
                        factor = next;
                    } else {
                        multiply_add(digits, &mut self.len, factor, more)?;
                        work += self.len;
                        (factor, more) = (base, 0);
                    }
                    // `more` stays below `factor`.
                    more = more * base + digit;
                    self.flags |= ANY;
                    count += 1;
                }
                multiply_add(digits, &mut self.len, factor, more)?;
                work += self.len;
                self.at += count;
                // [`Self::begin`] has taken the white space off the end, so
                // nothing may follow the digits.
                if self.at >= self.end {
                    self.check(digits)?;
                    self.part = Part::Done;
                } else if count < piece.len() {
                    return Err(self.syntax());
                }
            }
            Part::Done => {}
        }
        Ok(work)
    }

    /// At the end of the text.
    fn check(&self, digits: &[u32]) -> Result<(), Failure> {
        let large = self.len > 1
            || digits
                .first()
                .is_some_and(|&d| self.len == 1 && d > Value::INT_MAX.cast_unsigned());
        // MicroPython reads a number beyond the small ones a second time,
        // with `mpz_set_from_str`, which does not know `_`.
        if !self.has(ANY) || (large && self.has(UNDERSCORE)) {
            return Err(self.syntax());
        }
        Ok(())
    }

    /// The next piece of the text, and its length.
    fn piece(&self, heap: &Heap<'_>) -> Result<([u8; PIECE], usize), Fault> {
        let count = self.end.saturating_sub(self.at).min(PIECE);
        let mut piece = [0; PIECE];
        let from = text(heap, self.source)?.get(self.at..self.at + count);
        piece
            .get_mut(..count)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(from.ok_or(Fault::Corrupt)?);
        Ok((piece, count))
    }

    /// Reads about `budget` bytes and digits, at least a piece, adds what it
    /// did to `budget`, and returns the number once it is there.
    pub fn step(
        &mut self,
        heap: &mut Heap<'_>,
        budget: &mut Budget,
    ) -> Result<Option<Value>, Failure> {
        while self.part != Part::Done {
            let (piece, count) = self.piece(heap)?;
            let piece = piece.get(..count).ok_or(Fault::Corrupt)?;
            let work = self.feed(piece, heap.raw_mut(self.block)?)?;
            if self.part == Part::Done {
                self.block = finish(heap, self.block, self.len, self.has(NEG))?;
            }
            budget.spend(work);
            if budget.is_spent() && self.part != Part::Done {
                return Ok(None);
            }
        }
        Ok(Some(self.block))
    }

    /// The number of a short text.
    fn at_once(mut self, heap: &mut Heap<'_>) -> Result<Value, Failure> {
        let mut digits = [0; SHORT_DIGITS];
        while self.part != Part::Done {
            let (piece, count) = self.piece(heap)?;
            let piece = piece.get(..count).ok_or(Fault::Corrupt)?;
            self.feed(piece, &mut digits)?;
        }
        let neg = self.has(NEG);
        let used = digits.get(..self.len).ok_or(Fault::Corrupt)?;
        Ok(match *used {
            [] => from_parts(heap, 0, neg)?,
            [low] => from_parts(heap, u64::from(low), neg)?,
            [low, high] => from_parts(heap, u64::from(low) | (u64::from(high) << 32), neg)?,
            _ => {
                let block = alloc(heap, used.len())?;
                write(heap, block, 0, used)?;
                finish(heap, block, used.len(), neg)?
            }
        })
    }

    /// Leaves out the white space in front and behind, which needs no memory
    /// for the number.
    fn trim(&mut self, heap: &Heap<'_>) -> Result<(), Fault> {
        let bytes = text(heap, self.source)?.get(self.at..self.end);
        let bytes = bytes.ok_or(Fault::Corrupt)?;
        let front = bytes.iter().take_while(|&&b| is_space(b)).count();
        let rest = bytes.get(front..).ok_or(Fault::Corrupt)?;
        let back = rest.iter().rev().take_while(|&&b| is_space(b)).count();
        self.at += front;
        self.end -= back;
        Ok(())
    }

    fn begin(mut self, heap: &mut Heap<'_>) -> Result<Begun<Self>, Failure> {
        if !self.has(STRICT) {
            self.trim(heap)?;
        }
        let len = self.end.saturating_sub(self.at);
        if len <= SHORT_TEXT {
            return Ok(Begun::Done(self.at_once(heap)?));
        }
        // At most 6 bits for each byte. The text lies in the arena, so this
        // cannot overflow.
        let digits = len / 32 * 6 + 8;
        self.block = alloc(heap, digits)?;
        Ok(Begun::Job(self))
    }

    pub fn save(&self) -> Result<[Value; PARSE_SLOTS], Fault> {
        Ok([
            self.source,
            number(self.at)?,
            number(self.end)?,
            number(self.part as usize)?,
            number(self.base)?,
            number(self.flags)?,
            number(self.len)?,
            self.block,
        ])
    }

    /// The parse of the slots that [`Self::save`] gave.
    pub fn load(slots: &[Value; PARSE_SLOTS]) -> Result<Self, Fault> {
        let [source, at, end, part, base, flags, len, block] = *slots;
        Ok(Self {
            source,
            at: read_number(at)?,
            end: read_number(end)?,
            part: *PARTS.get(read_number(part)?).ok_or(Fault::Corrupt)?,
            base: read_number(base)?,
            flags: read_number(flags)?,
            len: read_number(len)?,
            block,
        })
    }
}

/// `int(source, base)` of a `str` or `bytes`, with `base` 0 or 2 to 36.
pub fn parse(heap: &mut Heap<'_>, source: Value, base: u32) -> Result<Begun<Parse>, Failure> {
    let end = text(heap, source)?.len();
    Parse::new(source, 0, end, base, false)?.begin(heap)
}

/// A decimal number of digits with at most a `-`, in a part of a `str` or
/// `bytes`: the integer constants of an image.
pub(crate) fn parse_constant(
    heap: &mut Heap<'_>,
    source: Value,
    at: usize,
    end: usize,
) -> Result<Begun<Parse>, Failure> {
    Parse::new(source, at, end, 10, true)?.begin(heap)
}

/// How an integer is written.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Style {
    /// 2, 8, 10 or 16.
    pub base: u8,
    /// Capital letters for the digits and the prefix.
    pub upper: bool,
    /// `0b`, `0o` or `0x` in front, but none for base 10.
    pub prefix: bool,
    /// A separator between groups of 3 digits for base 10 and of 4 else.
    pub group: Option<u8>,
    /// Write the `-` of a number below 0. Without it only the magnitude is
    /// written.
    pub sign: bool,
}

impl Style {
    /// As `str` and `repr`.
    pub const DECIMAL: Self = Self {
        base: 10,
        upper: false,
        prefix: false,
        group: None,
        sign: true,
    };

    fn group_len(self) -> usize {
        match (self.group, self.base) {
            (None, _) => 0,
            (Some(_), 10) => 3,
            (Some(_), _) => 4,
        }
    }

    /// The bits of a digit of a base that is a power of two.
    fn digit_bits(self) -> Option<u32> {
        match self.base {
            2 => Some(1),
            8 => Some(3),
            16 => Some(4),
            _ => None,
        }
    }

    /// Room for the sign, the prefix and `count` digits.
    fn room(self, count: usize) -> usize {
        let group = self.group_len();
        3 + count + count.checked_div(group).unwrap_or(0)
    }

    /// The place of digit `at`, counted from the right, in a buffer of `room`
    /// bytes. The digits end at the end of the buffer.
    fn place(self, room: usize, at: usize) -> Option<usize> {
        let separators = at.checked_div(self.group_len()).unwrap_or(0);
        room.checked_sub(1 + at + separators)
    }

    fn put(self, out: &mut [u8], at: usize, digit: u32) -> Result<(), Fault> {
        let symbols = if self.upper {
            b"0123456789ABCDEF"
        } else {
            b"0123456789abcdef"
        };
        let symbol = *symbols.get(digit as usize).ok_or(Fault::Corrupt)?;
        let place = self.place(out.len(), at).ok_or(Fault::Corrupt)?;
        *out.get_mut(place).ok_or(Fault::Corrupt)? = symbol;
        let group = self.group_len();
        if let Some(separator) = self.group
            && group != 0
            && at != 0
            && at.is_multiple_of(group)
        {
            // Between this digit and the one to its right.
            *out.get_mut(place + 1).ok_or(Fault::Corrupt)? = separator;
        }
        Ok(())
    }

    /// Writes the sign and prefix at the start, behind which the `count`
    /// digits at the end have to move. Returns where they are and where they
    /// go.
    fn header(self, out: &mut [u8], count: usize, neg: bool) -> Result<(usize, usize), Fault> {
        let last = count.checked_sub(1).ok_or(Fault::Corrupt)?;
        let start = self.place(out.len(), last).ok_or(Fault::Corrupt)?;
        let mut header = [0; 3];
        let mut len = 0;
        let mut add = |byte: u8| {
            if let Some(place) = header.get_mut(len) {
                *place = byte;
                len += 1;
            }
        };
        if neg && self.sign {
            add(b'-');
        }
        let letter = match self.base {
            2 => Some(b'b'),
            8 => Some(b'o'),
            16 => Some(b'x'),
            _ => None,
        };
        if let Some(letter) = letter
            && self.prefix
        {
            add(b'0');
            add(if self.upper {
                letter.to_ascii_uppercase()
            } else {
                letter
            });
        }
        if len > start {
            return Err(Fault::Corrupt);
        }
        out.get_mut(..len)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(header.get(..len).ok_or(Fault::Corrupt)?);
        Ok((start, len))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Way {
    /// Copy the magnitude, which the divisions then use up.
    Copy,
    /// Take the digits of a base 2, 8 or 16 from the bits.
    Bits,
    /// Divide by 10^9, which gives the next nine digits.
    Divide,
    /// Move the digits down to the sign and prefix.
    Move,
    Done,
}

const WAYS: [Way; 5] = [Way::Copy, Way::Bits, Way::Divide, Way::Move, Way::Done];
/// The bytes of digits that move at a time.
const MOVE: usize = 4096;

/// A number under way to text.
#[derive(Clone, Copy, Debug)]
pub struct ToStr {
    value: Value,
    /// A copy of the magnitude for the divisions.
    work: Value,
    /// The `str`, of which the digits fill the end, and in the end the result.
    out: Value,
    way: Way,
    style: Style,
    /// Digits of `work`, and how many of them are still to divide, during the
    /// copy how many are there. During the move where the digits go to and how
    /// many bytes of them have.
    len: usize,
    left: usize,
    rest: u32,
    /// Digits of the text so far, during the move where they are.
    count: usize,
}

impl ToStr {
    /// Writes about `budget` digits, at least a few, adds what it did to
    /// `budget`, and returns the `str` once it is complete.
    pub fn step(
        &mut self,
        heap: &mut Heap<'_>,
        budget: &mut Budget,
    ) -> Result<Option<Value>, Fault> {
        loop {
            let before = self.way;
            let work = match self.way {
                Way::Copy => self.copy_piece(heap)?,
                Way::Bits => self.bits(heap)?,
                Way::Divide => self.divide(heap)?,
                Way::Move => self.move_piece(heap)?,
                Way::Done => return Ok(Some(self.out)),
            };
            budget.spend(work);
            // The move does not share a step with what made the digits.
            let moves = self.way == Way::Move && before != Way::Move;
            if (budget.is_spent() || moves) && self.way != Way::Done {
                return Ok(None);
            }
        }
    }

    /// Copies the next digits of the magnitude. Returns the words touched.
    fn copy_piece(&mut self, heap: &mut Heap<'_>) -> Result<usize, Fault> {
        let n = Num::of(heap, self.value)?;
        let count = CHUNK.min(self.len.saturating_sub(self.left));
        let mut digits = [0; CHUNK];
        let part = digits.get_mut(..count).ok_or(Fault::Corrupt)?;
        n.read(heap, self.left, part)?;
        write(heap, self.work, self.left, part)?;
        self.left += count;
        if self.left == self.len {
            self.way = Way::Divide;
        }
        Ok(2 * count)
    }

    fn bits(&mut self, heap: &mut Heap<'_>) -> Result<usize, Fault> {
        let n = Num::of(heap, self.value)?;
        let width = self.style.digit_bits().ok_or(Fault::Corrupt)?;
        let total = (magnitude_bits(heap, &n)?).div_ceil(width) as usize;
        let end = total.min(self.count + CHUNK);
        for at in self.count..end {
            // An arena has at most 2^26 bits.
            let bit = at as u32 * width;
            let mut pair = [0; 2];
            n.read(heap, (bit / 32) as usize, &mut pair)?;
            let [low, high] = pair;
            let window = u64::from(low) | (u64::from(high) << 32);
            let digit = (window >> (bit % 32)) as u32 & (u32::from(self.style.base) - 1);
            self.style.put(heap.bytes_mut(self.out)?, at, digit)?;
        }
        // Two words of the magnitude are read for each digit.
        let work = 3 * end.checked_sub(self.count).ok_or(Fault::Corrupt)?;
        self.count = end;
        if end == total {
            self.complete(heap, n.neg)?;
        }
        Ok(work)
    }

    fn divide(&mut self, heap: &mut Heap<'_>) -> Result<usize, Fault> {
        let count = CHUNK.min(self.left);
        let at = self.left - count;
        let mut digits = [0; CHUNK];
        let part = digits.get_mut(..count).ok_or(Fault::Corrupt)?;
        part.copy_from_slice(
            heap.payload(self.work)?
                .get(at..self.left)
                .ok_or(Fault::Corrupt)?,
        );
        let mut rest = u64::from(self.rest);
        for digit in part.iter_mut().rev() {
            let current = (rest << 32) | u64::from(*digit);
            *digit = (current / GROUP_OF_NINE) as u32;
            rest = current % GROUP_OF_NINE;
        }
        write(heap, self.work, at, part)?;
        self.rest = rest as u32;
        self.left = at;
        if at != 0 {
            return Ok(count);
        }
        self.len = trimmed(heap, self.work, self.len)?;
        let out = heap.bytes_mut(self.out)?;
        let mut group = self.rest;
        for place in 0..9 {
            // The highest group ends at its highest digit.
            if self.len == 0 && group == 0 && place != 0 {
                break;
            }
            self.style.put(out, self.count, group % 10)?;
            group /= 10;
            self.count += 1;
        }
        self.rest = 0;
        self.left = self.len;
        if self.len == 0 {
            let neg = Num::of(heap, self.value)?.neg;
            self.complete(heap, neg)?;
        }
        Ok(count + 9)
    }

    fn complete(&mut self, heap: &mut Heap<'_>, neg: bool) -> Result<(), Fault> {
        let (start, len) = self
            .style
            .header(heap.bytes_mut(self.out)?, self.count, neg)?;
        (self.count, self.len, self.left) = (start, len, 0);
        self.way = Way::Move;
        self.work = Value::NULL;
        Ok(())
    }

    /// Moves the next digits, towards the start. Returns the words touched.
    fn move_piece(&mut self, heap: &mut Heap<'_>) -> Result<usize, Fault> {
        let out = heap.bytes_mut(self.out)?;
        let digits = out.len().checked_sub(self.count).ok_or(Fault::Corrupt)?;
        let moved = digits.saturating_sub(self.left).min(MOVE);
        let from = self.count + self.left;
        if self.count != self.len {
            out.copy_within(from..from + moved, self.len + self.left);
        }
        self.left += moved;
        if self.left == digits {
            heap.shrink_bytes(self.out, self.len + digits)?;
            self.way = Way::Done;
        }
        Ok(moved / 2)
    }

    pub fn save(&self) -> Result<[Value; TO_STR_SLOTS], Fault> {
        let style = self.style;
        let flags = usize::from(style.upper)
            | (usize::from(style.prefix) << 1)
            | (usize::from(style.sign) << 2);
        let group = style.group.map_or(0, |g| usize::from(g) + 1);
        Ok([
            self.value,
            self.work,
            self.out,
            number(self.way as usize)?,
            number(usize::from(style.base))?,
            number(flags)?,
            number(group)?,
            number(self.len)?,
            number(self.left)?,
            number((self.rest & 0xffff) as usize)?,
            number((self.rest >> 16) as usize)?,
            number(self.count)?,
        ])
    }

    /// The job of the slots that [`Self::save`] gave.
    pub fn load(slots: &[Value; TO_STR_SLOTS]) -> Result<Self, Fault> {
        let [
            value,
            work,
            out,
            way,
            base,
            flags,
            group,
            len,
            left,
            low,
            high,
            count,
        ] = *slots;
        let flags = read_number(flags)?;
        Ok(Self {
            value,
            work,
            out,
            way: *WAYS.get(read_number(way)?).ok_or(Fault::Corrupt)?,
            style: Style {
                base: read_number(base)? as u8,
                upper: flags & 1 != 0,
                prefix: flags & 2 != 0,
                sign: flags & 4 != 0,
                group: read_number(group)?.checked_sub(1).map(|g| g as u8),
            },
            len: read_number(len)?,
            left: read_number(left)?,
            rest: (read_number(low)? as u32) | ((read_number(high)? as u32) << 16),
            count: read_number(count)?,
        })
    }
}

/// The text of an integer in a new `str`: `str`, `repr`, `hex`, `bin`, `oct`
/// and the integer types of `%` and `format`, before padding.
pub fn to_str(heap: &mut Heap<'_>, value: Value, style: Style) -> Result<Begun<ToStr>, Fault> {
    if style.base != 10 && style.digit_bits().is_none() {
        return Err(Fault::Corrupt);
    }
    let n = Num::of(heap, value)?;
    if n.len <= 2 {
        return Ok(Begun::Done(short_text(heap, &n, style)?));
    }
    let bits = magnitude_bits(heap, &n)?;
    let (way, count) = match style.digit_bits() {
        Some(width) => (Way::Bits, bits.div_ceil(width) as usize),
        // log10 2 is a little below 0.30103.
        None => (Way::Copy, (u64::from(bits) * 30103 / 100_000) as usize + 2),
    };
    // The job fills it, in pieces.
    let work = if way == Way::Copy {
        alloc(heap, n.len)?
    } else {
        Value::NULL
    };
    let out = heap.alloc_bytes_uninit(Kind::Str, style.room(count))?;
    Ok(Begun::Job(ToStr {
        value: n.value,
        work,
        out,
        way,
        style,
        len: n.len,
        left: 0,
        rest: 0,
        count: 0,
    }))
}

/// A number of at most 64 bits.
fn short_text(heap: &mut Heap<'_>, n: &Num, style: Style) -> Result<Value, Fault> {
    let mut digits = [0; 2];
    n.read(heap, 0, &mut digits)?;
    let [low, high] = digits;
    let mut rest = u64::from(low) | (u64::from(high) << 32);
    // 64 binary digits, 15 separators, a sign and a prefix.
    let mut buffer = [0; 96];
    let out = buffer.get_mut(..style.room(64)).ok_or(Fault::Corrupt)?;
    let base = u64::from(style.base);
    let mut count = 0;
    loop {
        style.put(out, count, (rest % base) as u32)?;
        rest /= base;
        count += 1;
        if rest == 0 {
            break;
        }
    }
    let (start, len) = style.header(out, count, n.neg)?;
    let digits = out.len() - start;
    out.copy_within(start.., len);
    let len = len + digits;
    alloc_text(heap, Kind::Str, out.get(..len).ok_or(Fault::Corrupt)?)
}

/// The digits of the longest integer that [`short_decimal`] writes.
pub(crate) const PRINT_DIGITS: usize = 32;
/// Room for its text: at most 309 digits, written 9 at a time, and a `-`.
pub(crate) const PRINT_TEXT: usize = 320;

/// Whether a value is an integer that is too long for [`short_decimal`].
pub(crate) fn is_long(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference()
        && heap.kind(value)? == Kind::BigInt
        && heap.payload(value)?.len() > PRINT_DIGITS)
}

/// The decimal text of an integer of at most [`PRINT_DIGITS`], in `buffer`,
/// without memory of the arena: for `print` and the report of an exception,
/// which allocate nothing. `None` for a longer one.
pub(crate) fn short_decimal<'a>(
    heap: &Heap<'_>,
    value: Value,
    buffer: &'a mut [u8; PRINT_TEXT],
) -> Result<Option<&'a [u8]>, Fault> {
    let n = Num::of(heap, value)?;
    let mut digits = [0; PRINT_DIGITS];
    let Some(digits) = digits.get_mut(..n.len) else {
        return Ok(None);
    };
    for (at, digit) in digits.iter_mut().enumerate() {
        *digit = n.digit(heap, at)?;
    }
    let mut len = digits.len();
    let mut start = PRINT_TEXT;
    loop {
        let mut rest = 0;
        for digit in digits.iter_mut().take(len).rev() {
            let part = (rest << 32) | u64::from(*digit);
            *digit = (part / GROUP_OF_NINE) as u32;
            rest = part % GROUP_OF_NINE;
        }
        while len > 0 && digits.get(len - 1) == Some(&0) {
            len -= 1;
        }
        // Each group but the highest has its zeros.
        for _ in 0..9 {
            start = start.checked_sub(1).ok_or(Fault::Corrupt)?;
            *buffer.get_mut(start).ok_or(Fault::Corrupt)? = b'0' + (rest % 10) as u8;
            rest /= 10;
            if len == 0 && rest == 0 {
                break;
            }
        }
        if len == 0 {
            break;
        }
    }
    if n.neg {
        start = start.checked_sub(1).ok_or(Fault::Corrupt)?;
        *buffer.get_mut(start).ok_or(Fault::Corrupt)? = b'-';
    }
    Ok(buffer.get(start..))
}
