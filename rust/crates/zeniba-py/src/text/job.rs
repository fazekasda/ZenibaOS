//! One operation on a text, with all its state in a few values and numbers, so
//! that it can stop after [`TEXT_STEP`] bytes of work and go on later. See
//! "Text and bytes" in `DESIGN.md`.

use super::methods::BEYOND;
use super::walk::{Found, Place, Search, char_len, is_continuation, walk};
use crate::exception::text::escape;
use crate::heap::{Heap, Kind};
use crate::names::{self, static_text};
use crate::object;
use crate::ops;
use crate::string::{self, Hasher, buffer};
use crate::{Class, Context, Error, Fault, Reply, Value, bytearray, memoryview};

// What `errors` does follows `str_from_invalid`, and the choice of the quote
// follows `mp_str_print_quoted` and `uni_print_quoted`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstrunicode.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

/// The bytes that one step copies, compares or scans.
pub(crate) const TEXT_STEP: usize = 16 * 1024;
/// The values that [`Job::save`] writes.
pub(crate) const SLOTS: usize = 14;
/// The bytes of a chunk that a step looks at through a copy on the stack.
pub(crate) const CHUNK: usize = 64;

/// What a job does. The values are `v` and the numbers are `n`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Op {
    /// Writes `v[2]`: `n[3]` bytes that repeat the `n[2]` bytes of `v[0]` from
    /// `n[1]` on, then `v[1]` if it is there. `n[0]` are written.
    Fill,
    /// Writes zeros into `v[2]`.
    Zero,
    /// Checks that `v[0]` is in the encoding `n[1]` and then copies it into a
    /// block of the kind that `n[3]` says. `v[1]` is what to do else.
    Decode,
    /// Orders `v[0]` and `v[1]` for the operator `n[1]`.
    Compare,
    /// Whether `v[1]` is in `v[0]`.
    Contains,
    /// The character of the `str` `v[0]` at an index.
    Index,
    /// A slice of the `str` `v[0]`.
    Slice,
    /// The characters of the `str` `v[0]`.
    Count,
    /// The hash of `v[0]`.
    Hash,
    /// What `repr` writes for `v[0]`.
    Repr,
    // The methods (`methods.rs`).
    Find,
    Occurrences,
    Affix,
    Is,
    Strip,
    Case,
    Center,
    Split,
    Lines,
    Partition,
    Replace,
    Hex,
    Unhex,
    /// Puts the bytes of `v[1]` in place of `n[0]..n[1]` of the `bytearray`
    /// `v[0]` (`bytearray.rs`).
    Splice,
}

const OPS: [Op; 24] = [
    Op::Fill,
    Op::Zero,
    Op::Decode,
    Op::Compare,
    Op::Contains,
    Op::Index,
    Op::Slice,
    Op::Count,
    Op::Hash,
    Op::Repr,
    Op::Find,
    Op::Occurrences,
    Op::Affix,
    Op::Is,
    Op::Strip,
    Op::Case,
    Op::Center,
    Op::Split,
    Op::Lines,
    Op::Partition,
    Op::Replace,
    Op::Hex,
    Op::Unhex,
    Op::Splice,
];

/// Added to the tag of a job whose `bytes` become a `bytearray`.
const MUTABLE: u32 = 256;

/// `n[1]` of [`Op::Decode`].
pub(crate) const UTF_8: u32 = 0;
pub(crate) const ASCII: u32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Job {
    pub(crate) op: Op,
    pub(crate) phase: u8,
    /// `v[4]` is a block that a piece of `v[0]` is being copied into, from
    /// `n[6]` on, with `n[7]` bytes written. `NULL` without one.
    pub(crate) v: [Value; 5],
    pub(crate) n: [u32; 8],
    /// The job was saved in a frame, so a step that runs out of memory runs
    /// again from the slots. Not saved itself.
    pub(super) framed: bool,
    /// The job works for a `bytearray`, so the `bytes` that it makes are
    /// handed out as one.
    pub(crate) mutable: bool,
    /// Set by a step after which the job has to be saved.
    pub(super) ended: bool,
}

/// Whether the job in `slots` reads and writes no value that a call could
/// change, so one may start between two of its steps. It looks at the operands:
/// `v[0]`, `v[1]` and the new text of `replace`. A block that the job builds
/// has no other owner yet. A `str` and `bytes` cannot change. A tuple is the
/// prefixes of `startswith`, which reads only a `str` or `bytes` in it and
/// refuses anything else. A `memoryview` counts as what it is a view of, and a
/// shared buffer as one that can change. Every other block counts as one that
/// can change.
pub(crate) fn operands_are_fixed(heap: &Heap<'_>, slots: &[Value; SLOTS]) -> Result<bool, Fault> {
    let job = Job::load(slots)?;
    let new = match job.op {
        Op::Replace => job.v[2],
        _ => Value::NULL,
    };
    for mut value in [job.v[0], job.v[1], new] {
        if memoryview::is(heap, value)? {
            let Some(owner) = memoryview::owner(heap, value)? else {
                return Ok(false);
            };
            value = owner;
        }
        if value.is_reference()
            && !matches!(heap.kind(value)?, Kind::Str | Kind::Bytes | Kind::Tuple)
        {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The bytes of a value that has them.
pub(super) fn bytes<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    buffer(heap, value)?.ok_or(Fault::Corrupt)
}

pub(super) fn int(n: u32) -> Result<Value, Fault> {
    let n = i32::try_from(n).ok().and_then(Value::int);
    n.ok_or(Fault::Corrupt)
}

/// A number for `n`. A text is far shorter than it can hold.
pub(crate) fn number(n: usize) -> Result<u32, Fault> {
    u32::try_from(n).map_err(|_| Fault::Corrupt)
}

/// Takes `n` bytes of work from a budget.
pub(crate) fn spend(budget: &mut usize, n: usize) {
    *budget = budget.saturating_sub(n);
}

/// Copies bytes of `from`, which may be a static name, into a block.
pub(crate) fn copy(
    heap: &mut Heap<'_>,
    from: Value,
    at: usize,
    to: Value,
    to_at: usize,
    count: usize,
) -> Result<(), Fault> {
    if from.is_reference() {
        let from = match bytearray::is(heap, from)? {
            // Without data there is nothing to copy.
            true if count == 0 => return Ok(()),
            true => bytearray::data(heap, from)?,
            false if memoryview::is(heap, from)? => {
                let start = memoryview::start(heap, from)?;
                let owner = memoryview::owner(heap, from)?.ok_or(Fault::Corrupt)?;
                // A view is of no view, so this goes one level deep.
                return copy(heap, owner, start + at, to, to_at, count);
            }
            false => from,
        };
        return heap.copy_bytes(from, at, to, to_at, count);
    }
    let Class::Name(id) = from.class() else {
        return Err(Fault::Corrupt);
    };
    let text = static_text(id).and_then(|text| text.get(at..at + count));
    let target = heap.bytes_mut(to)?.get_mut(to_at..to_at + count);
    target
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(text.ok_or(Fault::Corrupt)?);
    Ok(())
}

/// The `str` that a result is: the shared one for no and one character.
pub(crate) fn shared(cx: &mut Context<'_, '_>, text: Value) -> Result<Value, Fault> {
    if cx.heap.kind(text)? != Kind::Str {
        return Ok(text);
    }
    let all = cx.heap.bytes(text)?;
    if all.len() > 4 || (!all.is_empty() && char_len(all, 0) != all.len()) {
        return Ok(text);
    }
    one_char(cx, text, 0, all.len())
}

/// The shared `str` of the `len` bytes of `text` at `at`, at most one
/// character.
pub(crate) fn one_char(
    cx: &mut Context<'_, '_>,
    text: Value,
    at: usize,
    len: usize,
) -> Result<Value, Fault> {
    let mut char = [0; 4];
    let source = bytes(cx.heap, text)?.get(at..at + len);
    let target = char.get_mut(..len).ok_or(Fault::Corrupt)?;
    target.copy_from_slice(source.ok_or(Fault::Corrupt)?);
    intern(cx, target)
}

/// The shared `str` of a short text.
pub(crate) fn intern(cx: &mut Context<'_, '_>, text: &[u8]) -> Result<Value, Fault> {
    if text.is_empty() {
        return Ok(names::EMPTY);
    }
    cx.names.intern(cx.heap, text)?.map_err(|_| Fault::Corrupt)
}

/// How many bytes of a chunk are whole characters of UTF-8, or `None` for a
/// chunk that is none. `last` says that the text ends with the chunk.
pub(crate) fn valid_utf8(chunk: &[u8], last: bool) -> Option<usize> {
    match core::str::from_utf8(chunk) {
        Ok(_) => Some(chunk.len()),
        // Cut in the middle of a character, which the next chunk has whole.
        Err(e) if !last && e.error_len().is_none() && e.valid_up_to() > 0 => Some(e.valid_up_to()),
        Err(_) => None,
    }
}

/// What `errors="ignore"` and `"replace"` do with the next bytes: how many
/// they take and whether those are kept.
fn lossy(text: &[u8], at: usize, encoding: u32) -> (usize, bool) {
    let Some(&first) = text.get(at) else {
        return (1, false);
    };
    if first < 0x80 {
        return (1, true);
    }
    if encoding != UTF_8 || !(0xc0..0xf8).contains(&first) {
        return (1, false);
    }
    let need = usize::from((0xe5u8 >> ((first >> 3) & 6)) & 3);
    let got = text
        .iter()
        .skip(at + 1)
        .take(need)
        .take_while(|&&b| is_continuation(b))
        .count();
    let len = 1 + got;
    let whole = text.get(at..at + len).unwrap_or_default();
    (len, got == need && core::str::from_utf8(whole).is_ok())
}

/// Whether the argument `errors`, which is only looked at for a text that is
/// wrong, says to replace. `ignore` leaves out, everything else raises.
fn error_handler(cx: &mut Context<'_, '_>, errors: Value) -> Result<bool, Fault> {
    if !errors.is_null() && errors != Value::NONE {
        let Some(string::Text::Str(name)) = string::text(cx.heap, errors)? else {
            let given = ops::type_name(cx, errors)?;
            return Err(cx.raise(Error::KeywordNotStr(given)));
        };
        match name {
            b"replace" => return Ok(true),
            b"ignore" => return Ok(false),
            _ => {}
        }
    }
    Err(cx.raise(Error::Raised(object::UNICODE_ERROR)))
}

/// U+FFFD, which `errors="replace"` writes.
const REPLACEMENT: &[u8] = "\u{fffd}".as_bytes();

impl Job {
    pub(crate) fn new(op: Op, a: Value, b: Value) -> Self {
        Self {
            op,
            phase: 0,
            v: [a, b, Value::NULL, Value::NULL, Value::NULL],
            n: [0; 8],
            framed: false,
            mutable: false,
            ended: false,
        }
    }

    pub(crate) fn save(&self) -> Result<[Value; SLOTS], Fault> {
        let [a, b, c, d, e] = self.v;
        let [n0, n1, n2, n3, n4, n5, n6, n7] = self.n;
        let mutable = if self.mutable { MUTABLE } else { 0 };
        let tag = mutable + self.op as u32 * 8 + u32::from(self.phase);
        Ok([
            int(tag)?,
            a,
            b,
            c,
            d,
            e,
            int(n0)?,
            int(n1)?,
            int(n2)?,
            int(n3)?,
            int(n4)?,
            int(n5)?,
            int(n6)?,
            int(n7)?,
        ])
    }

    pub(crate) fn load(slots: &[Value; SLOTS]) -> Result<Self, Fault> {
        let [tag, a, b, c, d, e, rest @ ..] = *slots;
        let read = |value: Value| {
            let n = value.as_int().and_then(|n| u32::try_from(n).ok());
            n.ok_or(Fault::Corrupt)
        };
        let tag = read(tag)?;
        let mut n = [0; 8];
        for (to, from) in n.iter_mut().zip(rest) {
            *to = read(from)?;
        }
        Ok(Self {
            op: *OPS
                .get((tag % MUTABLE / 8) as usize)
                .ok_or(Fault::Corrupt)?,
            mutable: tag >= MUTABLE,
            phase: (tag % 8) as u8,
            v: [a, b, c, d, e],
            framed: true,
            ended: false,
            n,
        })
    }

    /// Does about [`TEXT_STEP`] bytes of work and returns the value once it is
    /// there. The job is not saved after a fault, so the step runs again.
    pub(crate) fn run_step(&mut self, cx: &mut Context<'_, '_>) -> Result<Option<Value>, Fault> {
        let mut budget = TEXT_STEP;
        let mut done = None;
        while done.is_none() && budget > 0 && !self.ended {
            if self.v[4].is_null() {
                done = self.advance(cx, &mut budget)?;
            } else {
                self.copy_piece(cx, &mut budget)?;
            }
        }
        cx.charge((TEXT_STEP - budget) / 4);
        match done {
            // A block that the job made: it has no other owner.
            Some(value) if self.mutable => bytearray::own(cx.heap, value).map(Some),
            done => Ok(done),
        }
    }

    /// Runs the first step here. A job that is not done then needs a frame.
    pub(crate) fn begin(mut self, cx: &mut Context<'_, '_>) -> Result<Reply, Fault> {
        self.mutable |= bytearray::is(cx.heap, self.v[0])?;
        Ok(match self.run_step(cx)? {
            Some(value) => Reply::Value(value),
            None => Reply::Text(self),
        })
    }

    /// Goes on. It takes at least 1 from the budget when it is not done.
    fn advance(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        match self.op {
            Op::Fill => self.fill(cx, budget),
            Op::Zero => self.zero(cx, budget),
            Op::Decode => self.decode(cx, budget),
            Op::Compare => self.compare(cx, budget),
            Op::Contains => self.contains(cx, budget),
            Op::Index => self.index(cx, budget),
            Op::Slice => self.slice(cx, budget),
            Op::Count => self.count(cx, budget),
            Op::Hash => self.hash(cx, budget),
            Op::Repr => self.repr(cx, budget),
            Op::Find => self.find(cx, budget),
            Op::Occurrences => self.occurrences(cx, budget),
            Op::Affix => self.affix(cx, budget),
            Op::Is => self.is_all(cx, budget),
            Op::Strip => self.strip(cx, budget),
            Op::Case => self.case(cx, budget),
            Op::Center => self.center(cx, budget),
            Op::Split => self.split(cx, budget),
            Op::Lines => self.lines(cx, budget),
            Op::Partition => self.partition(cx, budget),
            Op::Replace => self.replace(cx, budget),
            Op::Hex => self.hex(cx, budget),
            Op::Unhex => self.unhex(cx, budget),
            Op::Splice => self.splice(cx, budget),
        }
    }

    /// Goes on as a [`Op::Fill`] of a new block.
    pub(crate) fn filling(
        &mut self,
        cx: &mut Context<'_, '_>,
        kind: Kind,
        from: (Value, usize, usize),
        repeated: usize,
        then: Value,
    ) -> Result<(), Fault> {
        let (source, start, window) = from;
        let tail = match then.is_null() {
            true => 0,
            false => bytes(cx.heap, then)?.len(),
        };
        let len = repeated.checked_add(tail).ok_or(Fault::NoSpace)?;
        let out = cx.heap.alloc_bytes_uninit(kind, len)?;
        self.op = Op::Fill;
        self.phase = 0;
        self.v = [source, then, out, Value::NULL, Value::NULL];
        self.n = [
            0,
            number(start)?,
            number(window)?,
            number(repeated)?,
            0,
            0,
            0,
            0,
        ];
        Ok(())
    }

    fn fill(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, then, out, ..] = self.v;
        let [done, start, window, repeated, ..] = self.n.map(|n| n as usize);
        let len = cx.heap.bytes(out)?.len();
        if done >= len {
            return shared(cx, out).map(Some);
        }
        let count;
        if done >= repeated {
            count = (len - done).min(*budget);
            copy(cx.heap, then, done - repeated, out, done, count)?;
        } else {
            let offset = done.checked_rem(window).ok_or(Fault::Corrupt)?;
            let left = (repeated - done).min(*budget);
            if done < window {
                count = left.min(window - offset);
                memoryview::copy(cx, source, start + offset, out, done, count)?;
            } else {
                // What is written repeats already, so the pieces can grow.
                count = left.min(done - offset);
                cx.heap.copy_bytes(out, offset, out, done, count)?;
            }
        }
        spend(budget, count.max(1));
        self.n[0] = number(done + count)?;
        Ok(None)
    }

    fn zero(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let out = self.v[2];
        let done = self.n[0] as usize;
        let target = cx.heap.bytes_mut(out)?;
        let count = target.len().saturating_sub(done).min(*budget);
        if count == 0 {
            return Ok(Some(out));
        }
        let piece = target.get_mut(done..done + count);
        piece.ok_or(Fault::Corrupt)?.fill(0);
        spend(budget, count);
        self.n[0] = number(done + count)?;
        Ok(None)
    }

    fn decode(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, errors, out, ..] = self.v;
        let [at, encoding, written, kind, replace, ..] = self.n.map(|n| n as usize);
        let kind = if kind == 0 { Kind::Str } else { Kind::Bytes };
        let text = bytes(cx.heap, source)?;
        let len = text.len();
        if self.phase == 0 {
            if at >= len {
                self.filling(cx, kind, (source, 0, len), len, Value::NULL)?;
                return Ok(None);
            }
            let end = len.min(at + CHUNK);
            let chunk = text.get(at..end).ok_or(Fault::Corrupt)?;
            let valid = match encoding as u32 {
                ASCII => chunk.is_ascii().then_some(chunk.len()),
                _ => valid_utf8(chunk, end == len),
            };
            match valid {
                Some(valid) => {
                    self.n[0] = number(at + valid)?;
                    spend(budget, valid);
                }
                None => {
                    // Only now is the argument looked at, as in MicroPython.
                    let replace = error_handler(cx, errors)?;
                    self.phase = 1;
                    self.n[0] = 0;
                    self.n[4] = u32::from(replace);
                    spend(budget, 1);
                }
            }
            return Ok(None);
        }
        // Phase 1 measures and phase 2 writes.
        if at >= len {
            if self.phase == 2 {
                return shared(cx, out).map(Some);
            }
            self.v[2] = cx.heap.alloc_bytes_uninit(kind, written)?;
            self.phase = 2;
            self.n[0] = 0;
            self.n[2] = 0;
            spend(budget, 1);
            return Ok(None);
        }
        let (taken, keep) = lossy(text, at, encoding as u32);
        let count = match keep {
            true => taken,
            false if replace != 0 => REPLACEMENT.len(),
            false => 0,
        };
        if self.phase == 2 {
            if keep {
                copy(cx.heap, source, at, out, written, count)?;
            } else if count != 0 {
                let target = cx.heap.bytes_mut(out)?.get_mut(written..written + count);
                target.ok_or(Fault::Corrupt)?.copy_from_slice(REPLACEMENT);
            }
        }
        self.n[0] = number(at + taken)?;
        self.n[2] = number(written + count)?;
        spend(budget, taken);
        Ok(None)
    }

    fn compare(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let at = self.n[0] as usize;
        let op = self.n[1];
        let a = bytes(cx.heap, self.v[0])?;
        let b = bytes(cx.heap, self.v[1])?;
        let count = a.len().min(b.len()).saturating_sub(at).min(*budget);
        let equality = op == super::EQUAL || op == super::NOT_EQUAL;
        let order = if (equality && a.len() != b.len()) || count == 0 {
            a.len().cmp(&b.len())
        } else {
            let (x, y) = (a.get(at..at + count), b.get(at..at + count));
            let order = x.ok_or(Fault::Corrupt)?.cmp(y.ok_or(Fault::Corrupt)?);
            if order.is_eq() {
                spend(budget, count);
                self.n[0] = number(at + count)?;
                return Ok(None);
            }
            order
        };
        let result = match op {
            super::LESS => order.is_lt(),
            super::MORE => order.is_gt(),
            super::EQUAL => order.is_eq(),
            super::LESS_EQUAL => order.is_le(),
            super::MORE_EQUAL => order.is_ge(),
            _ => order.is_ne(),
        };
        Ok(Some(Value::bool(result)))
    }

    fn contains(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let text = bytes(cx.heap, self.v[0])?;
        let needle = bytes(cx.heap, self.v[1])?;
        let mut search = Search {
            at: self.n[0] as usize,
            matched: self.n[1] as usize,
        };
        if needle.len() > text.len() {
            return Ok(Some(Value::FALSE));
        }
        let found = search.step(text, needle, (0, text.len()), false, budget);
        self.n[0] = number(search.at)?;
        self.n[1] = number(search.matched)?;
        Ok(match found {
            Found::At(_) => Some(Value::TRUE),
            Found::Nowhere => Some(Value::FALSE),
            Found::More => None,
        })
    }

    /// Walks on in the text `v[0]`, with the position in `n[0]`, the
    /// characters left in `n[1]` and the direction in `n[2]`.
    pub(super) fn walk(
        &mut self,
        cx: &Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Place, Fault> {
        let text = bytes(cx.heap, self.v[0])?;
        let (mut pos, mut left) = (self.n[0] as usize, self.n[1] as usize);
        let place = walk(text, &mut pos, &mut left, self.n[2] != 0, budget);
        self.n[0] = number(pos)?;
        self.n[1] = number(left)?;
        Ok(place)
    }

    /// Sets the numbers for a walk to the character at `index`.
    pub(crate) fn start_walk(&mut self, len: usize, index: i32) -> Result<(), Fault> {
        let back = index < 0;
        self.n[0] = if back { number(len)? } else { 0 };
        // More than any text has, and small enough for a slot.
        self.n[1] = index.unsigned_abs().min(BEYOND);
        self.n[2] = u32::from(back);
        Ok(())
    }

    fn index(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        match self.walk(cx, budget)? {
            Place::At(at) => {
                let len = char_len(bytes(cx.heap, self.v[0])?, at);
                one_char(cx, self.v[0], at, len).map(Some)
            }
            Place::Beyond(_) => Err(cx.raise(Error::StringIndexRange)),
            Place::More => Ok(None),
        }
    }

    /// Phase 0 walks to the start and phase 1 to the end, which `n[4]` and
    /// `n[5]` keep: the index, and whether it is there and negative.
    fn slice(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let text = self.v[0];
        let len = bytes(cx.heap, text)?.len();
        let place = match self.walk(cx, budget)? {
            Place::At(at) | Place::Beyond(at) => at,
            Place::More => return Ok(None),
        };
        if self.phase == 0 {
            self.n[3] = number(place)?;
            self.phase = 1;
            if self.n[5] & 1 == 0 {
                // No end: the walk that is at it already.
                self.n[0] = number(len)?;
                self.n[1] = 0;
                self.n[2] = 1;
            } else {
                let magnitude = i32::try_from(self.n[4]).map_err(|_| Fault::Corrupt)?;
                let index = if self.n[5] & 2 != 0 {
                    -magnitude
                } else {
                    magnitude
                };
                self.start_walk(len, index)?;
            }
            spend(budget, 1);
            return Ok(None);
        }
        let start = self.n[3] as usize;
        let count = place.saturating_sub(start);
        if count == 0 {
            return Ok(Some(names::EMPTY));
        }
        self.filling(cx, Kind::Str, (text, start, count), count, Value::NULL)?;
        spend(budget, 1);
        Ok(None)
    }

    /// `n[2]` says that `ord` raises with the count.
    fn count(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let at = self.n[0] as usize;
        let text = bytes(cx.heap, self.v[0])?;
        let count = text.len().saturating_sub(at).min(*budget);
        if count == 0 {
            if self.n[2] != 0 {
                return Err(cx.raise(Error::OrdLength(self.n[1])));
            }
            return int(self.n[1]).map(Some);
        }
        let piece = text.get(at..at + count).ok_or(Fault::Corrupt)?;
        let chars = piece.iter().filter(|&&b| !is_continuation(b)).count();
        spend(budget, count);
        self.n[0] = number(at + count)?;
        self.n[1] += number(chars)?;
        Ok(None)
    }

    /// The state of the hash is in `n[1]` and `n[2]`, the low half first.
    fn hash(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let at = self.n[0] as usize;
        let text = bytes(cx.heap, self.v[0])?;
        let mut hasher = match at {
            0 => Hasher::default(),
            _ => Hasher::resume(self.n[1] | self.n[2] << 16),
        };
        let count = text.len().saturating_sub(at).min(*budget);
        if count == 0 {
            return int(hasher.finish()).map(Some);
        }
        hasher.update(text.get(at..at + count).ok_or(Fault::Corrupt)?);
        spend(budget, count);
        let state = hasher.state();
        self.n = [
            number(at + count)?,
            state & 0xffff,
            state >> 16,
            0,
            0,
            0,
            0,
            0,
        ];
        Ok(None)
    }

    /// Phase 0 looks for quotes (`n[3]`), phase 1 measures (`n[1]`) and phase 2
    /// writes (`n[2]`). `n[0]` is the position in the text.
    fn repr(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, _, out, ..] = self.v;
        let [at, len, written, quotes, ..] = self.n.map(|n| n as usize);
        let array = bytearray::is(cx.heap, source)?;
        let is_bytes =
            array || matches!(string::text(cx.heap, source)?, Some(string::Text::Bytes(_)));
        let (before, after): (&[u8], &[u8]) = match (array, is_bytes) {
            (true, _) => (b"bytearray(b", b")"),
            (false, true) => (b"b", b""),
            (false, false) => (b"", b""),
        };
        let prefix = before.len();
        // The other quote if the text has single quotes only.
        let quote = if quotes == 1 { b'"' } else { b'\'' };
        let text = bytes(cx.heap, source)?;
        if at < text.len() {
            let end = text.len().min(at + CHUNK);
            let chunk = text.get(at..end).ok_or(Fault::Corrupt)?;
            // At most 4 bytes come out of each that goes in.
            let mut piece = [0; 4 * CHUNK];
            let mut made = 0;
            let mut found = quotes;
            for &byte in chunk {
                match self.phase {
                    0 => found |= usize::from(byte == b'\'') | usize::from(byte == b'"') << 1,
                    _ => {
                        let (escaped, count) = escape(byte, quote, is_bytes);
                        let target = piece.get_mut(made..made + count);
                        let source = escaped.get(..count).ok_or(Fault::Corrupt)?;
                        target.ok_or(Fault::Corrupt)?.copy_from_slice(source);
                        made += count;
                    }
                }
            }
            if self.phase == 2 {
                let target = cx.heap.bytes_mut(out)?.get_mut(written..written + made);
                let source = piece.get(..made).ok_or(Fault::Corrupt)?;
                target.ok_or(Fault::Corrupt)?.copy_from_slice(source);
                self.n[2] = number(written + made)?;
            }
            self.n[0] = number(end)?;
            self.n[1] = number(if self.phase == 1 { len + made } else { len })?;
            self.n[3] = number(found)?;
            spend(budget, end - at);
            return Ok(None);
        }
        match self.phase {
            0 => self.phase = 1,
            1 => {
                let around = prefix + 2 + after.len();
                let size = len.checked_add(around).ok_or(Fault::NoSpace)?;
                let out = cx.heap.alloc_bytes_uninit(Kind::Str, size)?;
                let target = cx.heap.bytes_mut(out)?;
                let start = target.get_mut(..prefix).ok_or(Fault::Corrupt)?;
                start.copy_from_slice(before);
                *target.get_mut(prefix).ok_or(Fault::Corrupt)? = quote;
                let end = size - after.len();
                *target.get_mut(end - 1).ok_or(Fault::Corrupt)? = quote;
                let tail = target.get_mut(end..).ok_or(Fault::Corrupt)?;
                tail.copy_from_slice(after);
                self.v[2] = out;
                self.phase = 2;
                self.n[2] = number(prefix + 1)?;
            }
            _ => return Ok(Some(out)),
        }
        self.n[0] = 0;
        spend(budget, 1);
        Ok(None)
    }
}
