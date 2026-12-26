//! The steps of the jobs behind the methods (`methods.rs`).
//!
//! A step allocates before it changes anything that Python can see. In a job
//! that has a frame, a step that adds to a list adds one item and ends. A job
//! that its instruction runs goes on. A long item is copied into its block by
//! the steps after it.

// The methods follow `py/objstr.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::Job;
use super::job::{CHUNK, bytes, copy, int, number, one_char, shared, spend};
use super::methods::{
    ALPHA, BACK, CHARS, DIGIT, LEFT, LOWER, RAISES, RIGHT, SPACE, UPPER, characters,
};
use super::walk::{Found, Place, Search, char_len, is_continuation};
use crate::heap::Kind;
use crate::string::{self, Text};
use crate::{Context, Error, Fault, Value, bytearray, list, names};

// Phases of `split` and `rsplit`.
const SPLIT_LEAD: u8 = 0;
const SPLIT_TOP: u8 = 1;
const SPLIT_WORD: u8 = 2;
const SPLIT_GAP: u8 = 3;
pub(super) const SPLIT_AT: u8 = 4;
pub(super) const SPLIT_BACK: u8 = 5;
const SPLIT_REVERSE: u8 = 6;
const SPLIT_DONE: u8 = 7;

/// The phase of `partition` that found nothing.
pub(super) const PARTITION_MISS: u8 = 1;
const PARTITION_FIRST: u8 = 2;
const PARTITION_LAST: u8 = 3;
const PARTITION_DONE: u8 = 4;

// Phases of `replace`.
const COUNTING: u8 = 0;
const NEXT: u8 = 2;
const GAP: u8 = 3;
const NEW: u8 = 4;
const TAIL: u8 = 5;

/// What an item of a list costs, in bytes of work: its block and its place.
const ITEM_COST: usize = 32;

/// The white space of `split` and `strip`.
fn is_space(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

/// The bytes from `at` on that a step looks at.
fn window(len: usize, at: usize, budget: usize) -> usize {
    len.saturating_sub(at).min(budget)
}

fn kind_of(cx: &Context<'_, '_>, value: Value) -> Result<Kind, Fault> {
    Ok(match string::text(cx.heap, value)? {
        Some(Text::Str(_)) => Kind::Str,
        _ => Kind::Bytes,
    })
}

fn empty(cx: &mut Context<'_, '_>, kind: Kind) -> Result<Value, Fault> {
    match kind {
        Kind::Str => Ok(names::EMPTY),
        _ => string::new_bytes(cx.heap, b""),
    }
}

impl Job {
    /// Copies on into the block of `v[4]`.
    pub(super) fn copy_piece(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<(), Fault> {
        let [source, .., out] = self.v;
        let [.., start, done] = self.n.map(|n| n as usize);
        let len = cx.heap.bytes(out)?.len();
        let count = window(len, done, *budget);
        copy(cx.heap, source, start + done, out, done, count)?;
        spend(budget, count.max(1));
        self.n[7] = number(done + count)?;
        if done + count >= len {
            self.v[4] = Value::NULL;
        }
        Ok(())
    }

    /// The bytes `from..to` of the text as a value. A long one still has to be
    /// filled: then the block to fill comes with it.
    fn piece(
        &self,
        cx: &mut Context<'_, '_>,
        from: usize,
        to: usize,
    ) -> Result<(Value, Option<Value>), Fault> {
        let text = self.v[0];
        let kind = kind_of(cx, text)?;
        let len = to.saturating_sub(from);
        if len == 0 {
            return Ok((self.nothing(cx, kind)?, None));
        }
        let all = bytes(cx.heap, text)?;
        if kind == Kind::Str && len <= 4 && char_len(all, from) >= len {
            return Ok((one_char(cx, text, from, len)?, None));
        }
        let block = cx.heap.alloc_bytes_uninit(kind, len)?;
        let value = self.own(cx, block)?;
        Ok((value, Some(block)))
    }

    /// A `bytes` block that the job made, as the value that it hands out.
    fn own(&self, cx: &mut Context<'_, '_>, block: Value) -> Result<Value, Fault> {
        match self.mutable {
            true => bytearray::own(cx.heap, block),
            false => Ok(block),
        }
    }

    /// An empty result of the given kind.
    fn nothing(&self, cx: &mut Context<'_, '_>, kind: Kind) -> Result<Value, Fault> {
        let value = empty(cx, kind)?;
        match kind {
            Kind::Str => Ok(value),
            _ => self.own(cx, value),
        }
    }

    /// Fills `value`, the bytes of the text from `from` on, in the next steps.
    fn fill_later(&mut self, value: Value, from: usize) -> Result<(), Fault> {
        self.v[4] = value;
        self.n[6] = number(from)?;
        self.n[7] = 0;
        Ok(())
    }

    /// Adds the piece `from..to` to the list `v[2]`. A framed job ends the step
    /// then, so that no item is added twice after `NoSpace`. One that its
    /// instruction runs goes on: the instruction makes a new list when it runs
    /// again.
    fn add(
        &mut self,
        cx: &mut Context<'_, '_>,
        from: usize,
        to: usize,
        budget: &mut usize,
    ) -> Result<(), Fault> {
        let (value, later) = self.piece(cx, from, to)?;
        let cost = list::growth_cost(cx.heap, self.v[2])?;
        list::append(cx.heap, self.v[2], value)?;
        cx.charge(cost);
        if let Some(block) = later {
            self.fill_later(block, from)?;
        }
        spend(budget, ITEM_COST);
        self.ended = self.framed;
        Ok(())
    }

    /// Goes through `start` and `end` arguments, `n[6]` and `n[7]`, to their
    /// places in bytes, `n[3]` and `n[4]`. Phases 0 to 3; `true` from phase 4.
    fn bounds(&mut self, cx: &Context<'_, '_>, budget: &mut usize) -> Result<bool, Fault> {
        let len = bytes(cx.heap, self.v[0])?.len();
        let arg = if self.phase < 2 { self.n[6] } else { self.n[7] };
        let target = if self.phase < 2 { 3 } else { 4 };
        let magnitude = (arg >> 2) as usize;
        let back = arg & 2 != 0;
        let place = if self.phase >= 4 {
            return Ok(true);
        } else if arg == 0 {
            if target == 3 { 0 } else { len }
        } else if self.n[5] & CHARS == 0 {
            if back {
                len.saturating_sub(magnitude)
            } else {
                magnitude.min(len)
            }
        } else if self.phase % 2 == 0 {
            let index = i32::try_from(magnitude).map_err(|_| Fault::Corrupt)?;
            self.start_walk(len, if back { -index } else { index })?;
            self.phase += 1;
            spend(budget, 1);
            return Ok(false);
        } else {
            match self.walk(cx, budget)? {
                Place::At(at) | Place::Beyond(at) => at,
                Place::More => return Ok(false),
            }
        };
        match self.n.get_mut(target) {
            Some(slot) => *slot = number(place)?,
            None => return Err(Fault::Corrupt),
        }
        self.phase = if target == 3 { 2 } else { 4 };
        spend(budget, 1);
        Ok(false)
    }

    /// The search of `n[0]` and `n[1]` for `needle`, from the start of the
    /// text, between `low` and `high`.
    fn search(
        &mut self,
        cx: &Context<'_, '_>,
        needle: Value,
        (low, high): (usize, usize),
        back: bool,
        budget: &mut usize,
    ) -> Result<Found, Fault> {
        let text = bytes(cx.heap, self.v[0])?;
        let needle = bytes(cx.heap, needle)?;
        let mut search = Search {
            at: self.n[0] as usize,
            matched: self.n[1] as usize,
        };
        let found = search.step(text, needle, (low, high), back, budget);
        self.n[0] = number(search.at)?;
        self.n[1] = number(search.matched)?;
        Ok(found)
    }

    /// Sets `n[0]` and `n[1]` for a search. `false` if the needle does not fit.
    fn start_search(
        &mut self,
        cx: &Context<'_, '_>,
        (low, high): (usize, usize),
        back: bool,
    ) -> Result<bool, Fault> {
        let len = bytes(cx.heap, self.v[1])?.len();
        let Some(search) = Search::new(low, high, len, back) else {
            return Ok(false);
        };
        self.n[0] = number(search.at)?;
        self.n[1] = 0;
        Ok(true)
    }

    /// `find` and its like. Phase 5 searches, and for a `str` phase 6 counts
    /// the characters in front of the place, `n[2]`, with `n[0]` and `n[1]`.
    pub(super) fn find(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        if self.phase < 5 && !self.bounds(cx, budget)? {
            return Ok(None);
        }
        let [at, count, place, start, end, flags, ..] = self.n;
        let bounds = (start as usize, end as usize);
        let back = flags & BACK != 0;
        let miss = |cx: &mut Context<'_, '_>| match flags & RAISES {
            0 => Ok(Value::int(-1)),
            _ => Err(cx.raise(Error::SubstringNotFound)),
        };
        match self.phase {
            4 => {
                if !self.start_search(cx, bounds, back)? {
                    return miss(cx);
                }
                self.phase = 5;
                spend(budget, 1);
            }
            5 => match self.search(cx, self.v[1], bounds, back, budget)? {
                Found::At(found) if flags & CHARS == 0 => {
                    return int(number(found)?).map(Some);
                }
                Found::At(found) => {
                    self.phase = 6;
                    self.n[0] = 0;
                    self.n[1] = 0;
                    self.n[2] = number(found)?;
                }
                Found::Nowhere => return miss(cx),
                Found::More => {}
            },
            _ => {
                let (at, place) = (at as usize, place as usize);
                let text = bytes(cx.heap, self.v[0])?;
                let size = window(place, at, *budget);
                if size == 0 {
                    return int(count).map(Some);
                }
                let piece = text.get(at..at + size).ok_or(Fault::Corrupt)?;
                self.n[1] = count + number(characters(piece))?;
                self.n[0] = number(at + size)?;
                spend(budget, size);
            }
        }
        Ok(None)
    }

    /// `count`. The number is `n[2]`. Phase 5 searches and phase 6 counts
    /// characters for an empty needle.
    pub(super) fn occurrences(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        if self.phase < 5 && !self.bounds(cx, budget)? {
            return Ok(None);
        }
        let [at, _, count, start, end, ..] = self.n;
        let (start, end) = (start as usize, end as usize);
        let needle = bytes(cx.heap, self.v[1])?.len();
        match self.phase {
            4 if needle == 0 => {
                if end < start {
                    return int(0).map(Some);
                }
                self.phase = 6;
                self.n[0] = number(start)?;
                self.n[2] = 1;
                spend(budget, 1);
            }
            4 => {
                if !self.start_search(cx, (start, end), false)? {
                    return int(0).map(Some);
                }
                self.n[2] = 0;
                self.phase = 5;
                spend(budget, 1);
            }
            5 => match self.search(cx, self.v[1], (start, end), false, budget)? {
                Found::At(found) => {
                    self.n[2] = count + 1;
                    if !self.start_search(cx, (found + needle, end), false)? {
                        return int(self.n[2]).map(Some);
                    }
                }
                Found::Nowhere => return int(count).map(Some),
                Found::More => {}
            },
            _ => {
                let at = at as usize;
                let size = window(end, at, *budget);
                if size == 0 {
                    return int(count).map(Some);
                }
                let text = bytes(cx.heap, self.v[0])?;
                let piece = text.get(at..at + size).ok_or(Fault::Corrupt)?;
                self.n[2] = count + number(characters(piece))?;
                self.n[0] = number(at + size)?;
                spend(budget, size);
            }
        }
        Ok(None)
    }

    /// `startswith` and `endswith`. Phase 5 is at the prefix `n[0]`, with
    /// `n[1]` bytes compared.
    pub(super) fn affix(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        if self.phase < 5 {
            if !self.bounds(cx, budget)? {
                return Ok(None);
            }
            self.phase = 5;
            self.n[0] = 0;
            self.n[1] = 0;
        }
        let [item, done, _, start, end, flags, ..] = self.n.map(|n| n as usize);
        let prefixes = self.v[1];
        let tuple = prefixes == Value::EMPTY_TUPLE
            || (prefixes.is_reference() && cx.heap.kind(prefixes)? == Kind::Tuple);
        let count = match tuple {
            true if prefixes == Value::EMPTY_TUPLE => 0,
            true => cx.heap.values(prefixes)?.len(),
            false => 1,
        };
        if item >= count {
            return Ok(Some(Value::FALSE));
        }
        let prefix = match tuple {
            true => cx.heap.values(prefixes)?.get(item).ok_or(Fault::Corrupt)?,
            false => prefixes,
        };
        // As `mp_obj_str_get_data`, which takes no `bytearray`.
        let wanted = match string::text(cx.heap, prefix)? {
            Some(Text::Str(text) | Text::Bytes(text)) => Some(text.len()),
            None => None,
        };
        let Some(wanted) = wanted else {
            let given = crate::ops::type_name(cx, prefix)?;
            return Err(cx.raise(Error::KeywordNotStr(given)));
        };
        let room = end.saturating_sub(start);
        let mut differs = wanted > room;
        if !differs {
            let from = match flags & BACK as usize {
                0 => start,
                _ => start + room - wanted,
            };
            let size = window(wanted, done, *budget);
            let text = bytes(cx.heap, self.v[0])?.get(from + done..from + done + size);
            let part = bytes(cx.heap, prefix)?.get(done..done + size);
            differs = text.ok_or(Fault::Corrupt)? != part.ok_or(Fault::Corrupt)?;
            if !differs {
                if done + size >= wanted {
                    return Ok(Some(Value::TRUE));
                }
                self.n[1] = number(done + size)?;
                spend(budget, size.max(1));
                return Ok(None);
            }
        }
        self.n[0] = number(item + 1)?;
        self.n[1] = 0;
        spend(budget, 16);
        Ok(None)
    }

    /// The `is...` tests: `n[0]` is the position and `n[2]` says that a letter
    /// was seen.
    pub(super) fn is_all(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [at, kind, seen, ..] = self.n;
        let at = at as usize;
        let text = bytes(cx.heap, self.v[0])?;
        let size = window(text.len(), at, *budget);
        if size == 0 {
            let cased = kind == UPPER || kind == LOWER;
            let holds = !text.is_empty() && (!cased || seen != 0);
            return Ok(Some(Value::bool(holds)));
        }
        let mut seen = seen;
        for &byte in text.get(at..at + size).ok_or(Fault::Corrupt)? {
            let holds = match kind {
                SPACE => is_space(byte),
                ALPHA => byte.is_ascii_alphabetic(),
                DIGIT => byte.is_ascii_digit(),
                // Only letters are asked for the case.
                _ if !byte.is_ascii_alphabetic() => true,
                UPPER => {
                    seen = 1;
                    byte.is_ascii_uppercase()
                }
                _ => {
                    seen = 1;
                    byte.is_ascii_lowercase()
                }
            };
            if !holds {
                return Ok(Some(Value::FALSE));
            }
        }
        self.n[0] = number(at + size)?;
        self.n[2] = seen;
        spend(budget, size);
        Ok(None)
    }

    /// `strip`. Phase 0 moves the left end, `n[0]`, and phase 1 the right one,
    /// `n[1]`, a character at a time. `n[2]`, `n[3]` and `n[4]` are the search
    /// for the character among those to cut.
    pub(super) fn strip(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [left, right, at, matched, searching, flags, ..] = self.n;
        let (left, right) = (left as usize, right as usize);
        let text = self.v[0];
        let len = bytes(cx.heap, text)?.len();
        let back = self.phase == 1;
        let ends = if back { RIGHT } else { LEFT };
        if flags & ends != 0 && left < right {
            let all = bytes(cx.heap, text)?;
            let (from, to) = if back {
                let mut from = right - 1;
                while flags & CHARS != 0
                    && from > left
                    && all.get(from).is_some_and(|&b| is_continuation(b))
                {
                    from -= 1;
                }
                (from, right)
            } else if flags & CHARS != 0 {
                (left, left + char_len(all, left))
            } else {
                (left, left + 1)
            };
            let unit = all.get(from..to).ok_or(Fault::Corrupt)?;
            let cut = if self.v[1] == Value::NONE {
                spend(budget, unit.len());
                Some(unit.len() == 1 && unit.first().is_some_and(|&b| is_space(b)))
            } else {
                let chars = bytes(cx.heap, self.v[1])?;
                let mut search = Search {
                    at: at as usize,
                    matched: matched as usize,
                };
                let fits = match searching {
                    0 => match Search::new(0, chars.len(), unit.len(), false) {
                        Some(new) => {
                            search = new;
                            true
                        }
                        None => false,
                    },
                    _ => true,
                };
                let found = if fits {
                    search.step(chars, unit, (0, chars.len()), false, budget)
                } else {
                    spend(budget, 1);
                    Found::Nowhere
                };
                self.n[2] = number(search.at)?;
                self.n[3] = number(search.matched)?;
                self.n[4] = u32::from(found == Found::More);
                match found {
                    Found::At(_) => Some(true),
                    Found::Nowhere => Some(false),
                    Found::More => None,
                }
            };
            match cut {
                Some(true) if back => self.n[1] = number(from)?,
                Some(true) => self.n[0] = number(to)?,
                Some(false) => self.end_strip(budget),
                None => {}
            }
            if !(back && cut == Some(false)) {
                return Ok(None);
            }
        } else if !back {
            self.end_strip(budget);
            return Ok(None);
        }
        // Both ends are where they stay.
        let (left, right) = (self.n[0] as usize, self.n[1] as usize);
        if left == 0 && right == len {
            return Ok(Some(text));
        }
        let kind = kind_of(cx, text)?;
        let count = right.saturating_sub(left);
        if count == 0 {
            return empty(cx, kind).map(Some);
        }
        self.filling(cx, kind, (text, left, count), count, Value::NULL)?;
        spend(budget, 1);
        Ok(None)
    }

    /// Goes on from the left end to the right one.
    fn end_strip(&mut self, budget: &mut usize) {
        if self.phase == 0 {
            self.phase = 1;
        }
        self.n[4] = 0;
        spend(budget, 1);
    }

    /// `upper` and `lower`: phase 1 writes `v[2]` from `n[0]` on.
    pub(super) fn case(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, _, out, ..] = self.v;
        let [at, upper, ..] = self.n;
        let at = at as usize;
        let len = bytes(cx.heap, source)?.len();
        if self.phase == 0 {
            let kind = kind_of(cx, source)?;
            self.v[2] = cx.heap.alloc_bytes_uninit(kind, len)?;
            self.phase = 1;
            spend(budget, 1);
            return Ok(None);
        }
        if at >= len {
            return shared(cx, out).map(Some);
        }
        let mut chunk = [0; CHUNK];
        let size = window(len, at, CHUNK);
        let piece = chunk.get_mut(..size).ok_or(Fault::Corrupt)?;
        let from = bytes(cx.heap, source)?.get(at..at + size);
        piece.copy_from_slice(from.ok_or(Fault::Corrupt)?);
        match upper {
            0 => piece.make_ascii_lowercase(),
            _ => piece.make_ascii_uppercase(),
        }
        let target = cx.heap.bytes_mut(out)?.get_mut(at..at + size);
        target.ok_or(Fault::Corrupt)?.copy_from_slice(piece);
        self.n[0] = number(at + size)?;
        spend(budget, size);
        Ok(None)
    }

    /// `center`. Phase 0 counts characters into `n[1]`, phase 1 writes the
    /// spaces and phase 2 the text. `n[2]` is the width.
    pub(super) fn center(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, _, out, ..] = self.v;
        let [at, chars, width, ..] = self.n.map(|n| n as usize);
        let text = bytes(cx.heap, source)?;
        let len = text.len();
        match self.phase {
            0 if at < len => {
                let size = window(len, at, *budget);
                let piece = text.get(at..at + size).ok_or(Fault::Corrupt)?;
                self.n[1] = number(chars + characters(piece))?;
                self.n[0] = number(at + size)?;
                spend(budget, size);
            }
            0 => {
                if chars >= width {
                    return Ok(Some(source));
                }
                let size = len.checked_add(width - chars).ok_or(Fault::NoSpace)?;
                let kind = kind_of(cx, source)?;
                self.v[2] = cx.heap.alloc_bytes_uninit(kind, size)?;
                self.phase = 1;
                self.n[0] = 0;
                spend(budget, 1);
            }
            1 => {
                let target = cx.heap.bytes_mut(out)?;
                let size = window(target.len(), at, *budget);
                if size == 0 {
                    self.phase = 2;
                    self.n[0] = 0;
                } else {
                    let piece = target.get_mut(at..at + size);
                    piece.ok_or(Fault::Corrupt)?.fill(b' ');
                    self.n[0] = number(at + size)?;
                    spend(budget, size);
                }
            }
            _ => {
                if at >= len {
                    return shared(cx, out).map(Some);
                }
                let left = (width - chars) / 2;
                let size = window(len, at, *budget);
                copy(cx.heap, source, at, out, left + at, size)?;
                self.n[0] = number(at + size)?;
                spend(budget, size);
            }
        }
        Ok(None)
    }

    /// `split` and `rsplit`. `n[0]` is where the next item starts, or ends for
    /// `rsplit`, `n[1]` and `n[2]` are where the search is, `n[3]` the splits
    /// that are left and `n[4]` the flags.
    pub(super) fn split(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [result, sep] = [self.v[2], self.v[1]];
        let [start, scan, matched, splits, ..] = self.n.map(|n| n as usize);
        let text = bytes(cx.heap, self.v[0])?;
        let len = text.len();
        match self.phase {
            SPLIT_LEAD | SPLIT_GAP => {
                let size = window(len, start, *budget);
                let piece = text.get(start..start + size).ok_or(Fault::Corrupt)?;
                let spaces = piece.iter().take_while(|&&b| is_space(b)).count();
                self.n[0] = number(start + spaces)?;
                if spaces < size || start + size >= len {
                    // A split is used once the white space behind it is past.
                    if self.phase == SPLIT_GAP && splits < super::methods::BEYOND as usize {
                        self.n[3] = number(splits.saturating_sub(1))?;
                    }
                    self.phase = SPLIT_TOP;
                }
                spend(budget, spaces + 1);
            }
            SPLIT_TOP => {
                if start >= len {
                    self.phase = SPLIT_DONE;
                } else if splits == 0 {
                    self.add(cx, start, len, budget)?;
                    self.phase = SPLIT_DONE;
                } else {
                    self.n[1] = number(start)?;
                    self.phase = SPLIT_WORD;
                    spend(budget, 1);
                }
            }
            SPLIT_WORD => {
                let size = window(len, scan, *budget);
                let piece = text.get(scan..scan + size).ok_or(Fault::Corrupt)?;
                let word = piece.iter().take_while(|&&b| !is_space(b)).count();
                let end = scan + word;
                if word < size || end >= len {
                    self.add(cx, start, end, budget)?;
                    self.n[0] = number(end)?;
                    self.phase = if end >= len { SPLIT_TOP } else { SPLIT_GAP };
                } else {
                    self.n[1] = number(end)?;
                    spend(budget, word);
                }
            }
            SPLIT_AT => {
                // `n[0]` is the start of the item, `n[1]` the next place to
                // compare and `n[2]` the bytes matched there.
                let needle = bytes(cx.heap, sep)?;
                let at = scan.max(start);
                let mut search = Search { at, matched };
                let found = if splits == 0 || at + needle.len() > len {
                    Found::Nowhere
                } else {
                    search.step(text, needle, (start, len), false, budget)
                };
                match found {
                    Found::At(found) => {
                        let after = found + needle.len();
                        self.add(cx, start, found, budget)?;
                        self.n[0] = number(after)?;
                        self.n[1] = number(after)?;
                        self.n[2] = 0;
                        if splits < super::methods::BEYOND as usize {
                            self.n[3] = number(splits - 1)?;
                        }
                    }
                    Found::Nowhere => {
                        self.add(cx, start, len, budget)?;
                        self.phase = SPLIT_DONE;
                    }
                    Found::More => {
                        self.n[1] = number(search.at)?;
                        self.n[2] = number(search.matched)?;
                    }
                }
            }
            SPLIT_BACK => {
                // `n[0]` is the end of the item. `n[2]` is `BEYOND` once the
                // separator does not fit in front of it.
                let needle = bytes(cx.heap, sep)?;
                let mut search = Search { at: scan, matched };
                let found = if splits == 0 || matched >= super::methods::BEYOND as usize {
                    Found::Nowhere
                } else {
                    search.step(text, needle, (0, start), true, budget)
                };
                match found {
                    Found::At(found) => {
                        let needle = needle.len();
                        self.add(cx, found + needle, start, budget)?;
                        self.n[0] = number(found)?;
                        match Search::new(0, found, needle, true) {
                            Some(next) => {
                                self.n[1] = number(next.at)?;
                                self.n[2] = 0;
                            }
                            None => self.n[2] = super::methods::BEYOND,
                        }
                        self.n[3] = number(splits - 1)?;
                    }
                    Found::Nowhere => {
                        self.add(cx, 0, start, budget)?;
                        self.phase = SPLIT_REVERSE;
                        self.n[5] = 0;
                    }
                    Found::More => {
                        self.n[1] = number(search.at)?;
                        self.n[2] = number(search.matched)?;
                    }
                }
            }
            SPLIT_REVERSE => {
                let count = list::len(cx.heap, result)?;
                let low = self.n[5] as usize;
                let high = count.checked_sub(low + 1).ok_or(Fault::Corrupt)?;
                if low >= high {
                    self.phase = SPLIT_DONE;
                } else {
                    let first = list::get(cx.heap, result, low)?.ok_or(Fault::Corrupt)?;
                    let last = list::get(cx.heap, result, high)?.ok_or(Fault::Corrupt)?;
                    list::set(cx.heap, result, low, last)?;
                    list::set(cx.heap, result, high, first)?;
                    self.n[5] = number(low + 1)?;
                    spend(budget, 16);
                }
            }
            _ => return Ok(Some(result)),
        }
        Ok(None)
    }

    /// `splitlines`: `n[0]` is the start of the line, `n[1]` how far it has
    /// been looked at and `n[3]` whether the ends are kept.
    pub(super) fn lines(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [start, scan, _, keep, ..] = self.n.map(|n| n as usize);
        let text = bytes(cx.heap, self.v[0])?;
        let len = text.len();
        if start >= len {
            return Ok(Some(self.v[2]));
        }
        let scan = scan.max(start);
        let size = window(len, scan, *budget);
        let piece = text.get(scan..scan + size).ok_or(Fault::Corrupt)?;
        let found = piece.iter().position(|&b| b == b'\n' || b == b'\r');
        let (end, ending) = match found {
            Some(at) => {
                let at = scan + at;
                let two = text.get(at) == Some(&b'\r') && text.get(at + 1) == Some(&b'\n');
                (at, if two { 2 } else { 1 })
            }
            None if scan + size >= len => (len, 0),
            None => {
                self.n[1] = number(scan + size)?;
                spend(budget, size);
                return Ok(None);
            }
        };
        let kept = if keep != 0 { end + ending } else { end };
        self.add(cx, start, kept, budget)?;
        self.n[0] = number(end + ending)?;
        self.n[1] = self.n[0];
        Ok(None)
    }

    /// `partition` and `rpartition`: phase 0 searches, `v[2]` is the tuple,
    /// `n[2]` the place found and `n[4]` the direction.
    pub(super) fn partition(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, sep, tuple, ..] = self.v;
        let [_, _, found, _, back, ..] = self.n.map(|n| n as usize);
        let len = bytes(cx.heap, source)?.len();
        match self.phase {
            0 => match self.search(cx, sep, (0, len), back != 0, budget)? {
                Found::At(at) => {
                    let made = cx.heap.alloc(Kind::Tuple, 3)?;
                    set(cx, made, [Value::NONE, sep, Value::NONE])?;
                    // A `bytearray` gives its separator as one too.
                    if self.mutable && !bytearray::is(cx.heap, sep)? {
                        let end = at + bytes(cx.heap, sep)?.len();
                        let (value, later) = self.piece(cx, at, end)?;
                        if !cx.heap.values_mut(made)?.set(1, value) {
                            return Err(Fault::Corrupt);
                        }
                        if let Some(block) = later {
                            self.fill_later(block, at)?;
                        }
                    }
                    self.v[2] = made;
                    self.n[2] = number(at)?;
                    self.phase = PARTITION_FIRST;
                }
                Found::Nowhere => self.phase = PARTITION_MISS,
                Found::More => {}
            },
            PARTITION_MISS => {
                let kind = kind_of(cx, source)?;
                let nothing = self.nothing(cx, kind)?;
                let items = match back {
                    0 => [source, nothing, nothing],
                    _ => [nothing, nothing, source],
                };
                let made = cx.heap.alloc(Kind::Tuple, 3)?;
                set(cx, made, items)?;
                return Ok(Some(made));
            }
            PARTITION_FIRST | PARTITION_LAST => {
                let (at, from, to) = match self.phase {
                    PARTITION_FIRST => (0, 0, found),
                    _ => (2, found + bytes(cx.heap, sep)?.len(), len),
                };
                let (value, later) = self.piece(cx, from, to)?;
                let kept = cx.heap.values_mut(tuple)?.set(at, value);
                if !kept {
                    return Err(Fault::Corrupt);
                }
                if let Some(block) = later {
                    self.fill_later(block, from)?;
                }
                self.phase += 1;
                spend(budget, ITEM_COST);
            }
            PARTITION_DONE => return Ok(Some(tuple)),
            _ => return Err(Fault::Corrupt),
        }
        spend(budget, 1);
        Ok(None)
    }

    /// `replace`. The first pass counts the places in `n[3]`, up to `n[2]`.
    /// The second writes `v[3]` at `n[5]`, where `n[4]` is what has been read
    /// of the text: up to the next place at `n[0]`, then the new text, of
    /// which `n[6]` bytes are written.
    /// `n[7]` says that a search is under way.
    pub(super) fn replace(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, old, new, out, _] = self.v;
        let [at, _, max, count, read, written, copied, searching] = self.n.map(|n| n as usize);
        let len = bytes(cx.heap, source)?.len();
        let old_len = bytes(cx.heap, old)?.len();
        let new_len = bytes(cx.heap, new)?.len();
        let kind = kind_of(cx, source)?;
        match self.phase {
            COUNTING => {
                if old_len == 0 {
                    // One more in front of or behind each character.
                    let size = window(len, at, *budget);
                    if size > 0 && count < max {
                        let text = bytes(cx.heap, source)?;
                        let piece = text.get(at..at + size).ok_or(Fault::Corrupt)?;
                        let units = match kind {
                            Kind::Str => characters(piece),
                            _ => size,
                        };
                        self.n[3] = number((count + units).min(max))?;
                        self.n[0] = number(at + size)?;
                        spend(budget, size);
                        return Ok(None);
                    }
                } else if count < max {
                    if searching == 0 && self.start_search(cx, (read, len), false)? {
                        self.n[7] = 1;
                    }
                    if self.n[7] != 0 {
                        match self.search(cx, old, (read, len), false, budget)? {
                            Found::At(found) => {
                                self.n[3] = number(count + 1)?;
                                self.n[4] = number(found + old_len)?;
                                self.n[7] = 0;
                                spend(budget, 1);
                                return Ok(None);
                            }
                            Found::Nowhere => {}
                            Found::More => return Ok(None),
                        }
                    }
                }
                let count = self.n[3] as usize;
                if count == 0 {
                    return Ok(Some(source));
                }
                let removed = count.checked_mul(old_len).ok_or(Fault::Corrupt)?;
                let added = count.checked_mul(new_len).ok_or(Fault::NoSpace)?;
                let size = len.checked_sub(removed).ok_or(Fault::Corrupt)?;
                let size = size.checked_add(added).ok_or(Fault::NoSpace)?;
                self.v[3] = cx.heap.alloc_bytes_uninit(kind, size)?;
                self.phase = if old_len == 0 { NEW } else { NEXT };
                self.n[0] = 0;
                self.n[1] = 0;
                self.n[4] = 0;
                self.n[5] = 0;
                self.n[6] = 0;
                self.n[7] = 0;
            }
            NEXT => {
                if count == 0 {
                    self.phase = TAIL;
                } else if old_len == 0 {
                    let text = bytes(cx.heap, source)?;
                    let unit = match kind {
                        Kind::Str => char_len(text, read),
                        _ => 1,
                    };
                    self.n[0] = number(read + unit)?;
                    self.phase = GAP;
                } else {
                    if searching == 0 {
                        if !self.start_search(cx, (read, len), false)? {
                            return Err(Fault::Corrupt);
                        }
                        self.n[7] = 1;
                    }
                    match self.search(cx, old, (read, len), false, budget)? {
                        Found::At(found) => {
                            self.n[0] = number(found)?;
                            self.n[7] = 0;
                            self.phase = GAP;
                        }
                        Found::Nowhere => return Err(Fault::Corrupt),
                        Found::More => return Ok(None),
                    }
                }
            }
            GAP => {
                let size = window(at, read, *budget);
                copy(cx.heap, source, read, out, written, size)?;
                self.n[5] = number(written + size)?;
                if read + size >= at {
                    self.n[4] = number(at + old_len)?;
                    self.n[6] = 0;
                    self.phase = NEW;
                } else {
                    self.n[4] = number(read + size)?;
                }
                spend(budget, size);
            }
            NEW => {
                let size = window(new_len, copied, *budget);
                copy(cx.heap, new, copied, out, written, size)?;
                self.n[5] = number(written + size)?;
                if copied + size >= new_len {
                    self.n[3] = number(count.checked_sub(1).ok_or(Fault::Corrupt)?)?;
                    self.phase = NEXT;
                } else {
                    self.n[6] = number(copied + size)?;
                }
                spend(budget, size);
            }
            _ => {
                let size = window(len, read, *budget);
                if size == 0 {
                    return shared(cx, out).map(Some);
                }
                copy(cx.heap, source, read, out, written, size)?;
                self.n[4] = number(read + size)?;
                self.n[5] = number(written + size)?;
                spend(budget, size);
                return Ok(None);
            }
        }
        spend(budget, 1);
        Ok(None)
    }

    /// `hex`: `n[0]` is the position, `n[1]` whether there is a separator and
    /// `n[2]` the separator.
    pub(super) fn hex(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, _, out, ..] = self.v;
        let [at, separated, sep, ..] = self.n;
        let (at, stride) = (at as usize, 2 + separated as usize);
        let len = bytes(cx.heap, source)?.len();
        if self.phase == 0 {
            let size = len.checked_mul(stride).ok_or(Fault::NoSpace)?;
            let size = size - separated as usize;
            self.v[2] = cx.heap.alloc_bytes_uninit(Kind::Str, size)?;
            self.phase = 1;
            spend(budget, 1);
            return Ok(None);
        }
        if at >= len {
            return shared(cx, out).map(Some);
        }
        let size = window(len, at, CHUNK);
        let mut piece = [0; 3 * CHUNK];
        let text = bytes(cx.heap, source)?.get(at..at + size);
        let digit = |n: u8| n + if n < 10 { b'0' } else { b'a' - 10 };
        for (to, &byte) in piece.chunks_mut(stride).zip(text.ok_or(Fault::Corrupt)?) {
            let all = [digit(byte >> 4), digit(byte & 0xf), sep as u8];
            to.copy_from_slice(all.get(..stride).ok_or(Fault::Corrupt)?);
        }
        let start = at * stride;
        let target = cx.heap.bytes_mut(out)?;
        let made = (size * stride).min(target.len().saturating_sub(start));
        let target = target.get_mut(start..start + made);
        let made = piece.get(..made).ok_or(Fault::Corrupt)?;
        target.ok_or(Fault::Corrupt)?.copy_from_slice(made);
        self.n[0] = number(at + size)?;
        spend(budget, size);
        Ok(None)
    }

    /// `bytes.fromhex`: `n[0]` is read and `n[1]` written into `v[2]`.
    pub(super) fn unhex(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [source, _, out, ..] = self.v;
        let [at, written, ..] = self.n.map(|n| n as usize);
        let text = bytes(cx.heap, source)?;
        let Some(&first) = text.get(at) else {
            cx.heap.shrink_bytes(out, written)?;
            return Ok(Some(out));
        };
        if is_space(first) {
            self.n[0] = number(at + 1)?;
            spend(budget, 1);
            return Ok(None);
        }
        let digit = |byte: u8| char::from(byte).to_digit(16);
        let second = text.get(at + 1).copied();
        let pair = digit(first).zip(second.and_then(digit));
        let Some((high, low)) = pair else {
            return Err(cx.raise(Error::NonHexDigit));
        };
        let byte = u8::try_from(high << 4 | low).map_err(|_| Fault::Corrupt)?;
        *cx.heap
            .bytes_mut(out)?
            .get_mut(written)
            .ok_or(Fault::Corrupt)? = byte;
        self.n[0] = number(at + 2)?;
        self.n[1] = number(written + 1)?;
        spend(budget, 2);
        Ok(None)
    }
}

/// Sets the three items of a new tuple.
fn set(cx: &mut Context<'_, '_>, tuple: Value, items: [Value; 3]) -> Result<(), Fault> {
    let mut values = cx.heap.values_mut(tuple)?;
    for (at, item) in items.into_iter().enumerate() {
        if !values.set(at, item) {
            return Err(Fault::Corrupt);
        }
    }
    Ok(())
}
