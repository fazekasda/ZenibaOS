//! The arena: blocks, allocation and typed access to payloads.
//!
//! A block is two header words and a payload. The arena starts with the heads
//! of the free lists and a bitmap with one bit for each word, set where a block
//! starts. The bitmap is how a bad reference is noticed: a header alone cannot
//! tell, because payload words can look like one.
//!
//! Every access checks the reference. A bad one gives [`Fault::Corrupt`].

mod free;
mod gc;
mod kind;
#[cfg(test)]
mod tests;

pub use gc::Progress;
pub use kind::Kind;
use kind::Layout;

use core::ops::Range;

use crate::{Class, Fault, Value};

const _: () = assert!(cfg!(target_endian = "little"));

/// The words in front of each payload.
pub const HEADER_WORDS: u32 = 2;
/// The largest arena: a block's size has 21 bits.
pub const MAX_WORDS: usize = 1 << SIZE_BITS;
/// The smallest arena: less leaves no room to work after the tables.
pub const MIN_WORDS: usize = 1024;

const SIZE_BITS: u32 = 21;
const SIZE_MASK: u32 = (1 << SIZE_BITS) - 1;
const KIND_SHIFT: u32 = SIZE_BITS;
const KIND_MASK: u32 = 0x7f;
const MARK: u32 = 1 << 28;
const FLAG_SHIFT: u32 = 30;

/// Word 0 of a block: size, kind, colour and two flags.
#[derive(Clone, Copy)]
struct Header(u32);

impl Header {
    fn new(size: u32, kind: Kind) -> Self {
        Self((size & SIZE_MASK) | ((kind as u32) << KIND_SHIFT))
    }

    fn size(self) -> u32 {
        self.0 & SIZE_MASK
    }

    fn kind(self) -> Option<Kind> {
        Kind::from_code((self.0 >> KIND_SHIFT) & KIND_MASK)
    }

    fn flags(self) -> u8 {
        (self.0 >> FLAG_SHIFT) as u8
    }

    fn with_flags(self, flags: u8) -> Self {
        Self((self.0 & (u32::MAX >> 2)) | (u32::from(flags & 0b11) << FLAG_SHIFT))
    }
}

/// A block that a reference was checked to name.
#[derive(Clone, Copy)]
struct Block {
    offset: u32,
    size: u32,
    kind: Kind,
}

impl Block {
    fn payload(self) -> u32 {
        self.offset + HEADER_WORDS
    }

    fn end(self) -> u32 {
        self.offset + self.size
    }
}

/// Why a slice cannot be an arena.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ArenaError {
    TooSmall,
    TooLarge,
}

/// Figures about an arena, in words. Headers count as part of their blocks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Stats {
    pub used: u32,
    pub free: u32,
    pub largest_free: u32,
    pub collections: u32,
}

/// The values of a block, to read.
#[derive(Clone, Copy)]
pub struct Values<'a>(&'a [u32]);

impl<'a> Values<'a> {
    #[inline]
    pub fn len(self) -> usize {
        self.0.len()
    }

    #[inline]
    pub fn is_empty(self) -> bool {
        self.0.is_empty()
    }

    #[inline]
    pub fn get(self, index: usize) -> Option<Value> {
        self.0.get(index).map(|&word| Value::from_bits(word))
    }

    pub fn iter(self) -> impl Iterator<Item = Value> + 'a {
        self.0.iter().map(|&word| Value::from_bits(word))
    }
}

/// The values of a block, to read and change.
pub struct ValuesMut<'a>(&'a mut [u32]);

impl ValuesMut<'_> {
    #[inline]
    pub fn len(&self) -> usize {
        self.0.len()
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    #[inline]
    pub fn get(&self, index: usize) -> Option<Value> {
        self.0.get(index).map(|&word| Value::from_bits(word))
    }

    /// `false` if the index is out of range.
    #[inline]
    #[must_use]
    pub fn set(&mut self, index: usize, value: Value) -> bool {
        self.0
            .get_mut(index)
            .map(|word| *word = value.bits())
            .is_some()
    }
}

/// The heap of one VM, in memory that the caller owns.
pub struct Heap<'m> {
    words: &'m mut [u32],
    /// The offset of the first block, after the tables.
    first: u32,
    free_words: u32,
    lists: free::Lists,
    gc: gc::Gc,
    /// Words that steps have read or copied and not paid for yet.
    read: core::cell::Cell<usize>,
}

impl<'m> Heap<'m> {
    /// Makes an empty heap. What the slice held before does not matter.
    pub fn new(words: &'m mut [u32]) -> Result<Self, ArenaError> {
        if words.len() < MIN_WORDS {
            return Err(ArenaError::TooSmall);
        }
        if words.len() > MAX_WORDS {
            return Err(ArenaError::TooLarge);
        }
        let len = words.len() as u32;
        let first = free::HEAD_WORDS + len.div_ceil(u32::BITS);
        let mut heap = Self {
            words,
            first,
            free_words: len - first,
            lists: free::Lists::default(),
            gc: gc::Gc::default(),
            read: core::cell::Cell::new(0),
        };
        if let Some(tables) = heap.words.get_mut(..first as usize) {
            tables.fill(0);
        }
        // Cannot fail: the block lies inside a slice of checked length.
        heap.make_free(first, len - first)
            .map_err(|_| ArenaError::TooSmall)?;
        Ok(heap)
    }

    /// Counts words that a dictionary has read, past what every look-up has,
    /// or that other work has read or copied and does not charge itself.
    pub(crate) fn note_read(&self, words: usize) {
        self.read.set(self.read.get().saturating_add(words));
    }

    /// The words counted and not taken yet, for a task that ends by the work
    /// it has done.
    pub(crate) fn read_pending(&self) -> usize {
        self.read.get()
    }

    /// The words counted and not taken, in multiples of `unit`. The rest
    /// stays for later.
    pub(crate) fn take_read(&self, unit: usize) -> usize {
        let rest = self.read.get() % unit.max(1);
        self.read.replace(rest) - rest
    }

    /// A block with a zeroed payload, so values start as `NULL`. Zeroing takes
    /// time in proportion to the size: a large block of values is made with
    /// [`Self::alloc_filling`], a large raw one with [`Self::alloc_uninit`].
    /// `str` and `bytes` come from [`Self::alloc_bytes_uninit`].
    pub fn alloc(&mut self, kind: Kind, payload_words: usize) -> Result<Value, Fault> {
        if kind == Kind::Free || matches!(kind.layout(), Layout::Bytes | Layout::Filling) {
            return Err(Fault::Corrupt);
        }
        let block = self.reserve(kind, payload_words)?;
        self.words_mut(block.payload(), block.end())?.fill(0);
        reference(block.offset)
    }

    /// A raw block with unspecified contents, which may be left over from an
    /// earlier process. The caller writes all of it before Python can see it.
    pub fn alloc_uninit(&mut self, payload_words: usize) -> Result<Value, Fault> {
        self.alloc_raw_uninit(Kind::Raw, payload_words)
    }

    /// [`Self::alloc_uninit`] for another kind whose blocks are words without
    /// references, such as `BigInt`.
    pub(crate) fn alloc_raw_uninit(
        &mut self,
        kind: Kind,
        payload_words: usize,
    ) -> Result<Value, Fault> {
        if kind == Kind::Free || kind.layout() != Layout::Raw {
            return Err(Fault::Corrupt);
        }
        let block = self.reserve(kind, payload_words)?;
        reference(block.offset)
    }

    /// A `str` or `bytes` block of `len` bytes with unspecified contents. As
    /// with [`Self::alloc_uninit`], the caller writes all of them before Python
    /// can see them, in as many pieces as it likes.
    pub fn alloc_bytes_uninit(&mut self, kind: Kind, len: usize) -> Result<Value, Fault> {
        if kind.layout() != Layout::Bytes {
            return Err(Fault::Corrupt);
        }
        let words = len.div_ceil(4).checked_add(1).ok_or(Fault::NoSpace)?;
        let block = self.reserve(kind, words)?;
        // The bytes after the end are zero.
        self.set_word(block.end() - 1, 0)?;
        self.set_word(block.payload(), len as u32)?;
        reference(block.offset)
    }

    /// A `Values` or `Tuple` block of `len` values that [`Self::fill`] writes in
    /// pieces. The collector sees only the values written so far. The block
    /// gets its kind with the last value.
    pub fn alloc_filling(&mut self, kind: Kind, len: usize) -> Result<Value, Fault> {
        let flags = match kind {
            Kind::Values => 0,
            Kind::Tuple => 1,
            _ => return Err(Fault::Corrupt),
        };
        if len == 0 {
            return self.alloc(kind, 0);
        }
        let block = self.reserve(Kind::Filling, len)?;
        let header = Header::new(block.size, Kind::Filling).with_flags(flags);
        self.set_word(block.offset, header.0)?;
        self.set_word(block.end() - 1, 0)?;
        reference(block.offset)
    }

    /// Writes the next values of a block from [`Self::alloc_filling`]. `true`
    /// means that the block is complete. More values than it has room for are
    /// [`Fault::Corrupt`], and so is a call during a collection.
    pub fn fill(&mut self, block: Value, values: &[Value]) -> Result<bool, Fault> {
        self.check_idle()?;
        let block = self.block(block)?;
        if block.kind != Kind::Filling {
            return if values.is_empty() {
                Ok(true)
            } else {
                Err(Fault::Corrupt)
            };
        }
        let last = block.end() - 1;
        let done = self.word(last)? as usize;
        let room = (block.size - HEADER_WORDS) as usize;
        let total = done
            .checked_add(values.len())
            .filter(|&total| total <= room)
            .ok_or(Fault::Corrupt)?;
        let start = block.payload() + done as u32;
        let end = block.payload() + total as u32;
        for (word, value) in self.words_mut(start, end)?.iter_mut().zip(values) {
            *word = value.bits();
        }
        if total < room {
            self.set_word(last, total as u32)?;
            return Ok(false);
        }
        let kind = match Header(self.word(block.offset)?).flags() {
            0 => Kind::Values,
            _ => Kind::Tuple,
        };
        self.set_word(block.offset, Header::new(block.size, kind).0)?;
        Ok(true)
    }

    /// Frees a block that only the caller knows, such as the old storage of a
    /// list that grew. The next sweep merges it with its neighbours. A handle
    /// that is freed this way is not reported.
    pub fn free(&mut self, value: Value) -> Result<(), Fault> {
        self.check_idle()?;
        let block = self.block(value)?;
        self.make_free(block.offset, block.size)?;
        self.free_words += block.size;
        Ok(())
    }

    /// Gives back the end of a block, which keeps its place.
    pub fn shrink(&mut self, value: Value, payload_words: usize) -> Result<(), Fault> {
        self.check_idle()?;
        let block = self.block(value)?;
        let old = (block.size - HEADER_WORDS) as usize;
        if payload_words > old || matches!(block.kind.layout(), Layout::Bytes | Layout::Filling) {
            return Err(Fault::Corrupt);
        }
        self.cut(block, HEADER_WORDS + payload_words as u32)
    }

    /// Shortens a `str` or `bytes` block to `len` bytes.
    pub fn shrink_bytes(&mut self, value: Value, len: usize) -> Result<(), Fault> {
        self.check_idle()?;
        let block = self.block(value)?;
        let bytes = self.bytes_mut(value)?;
        // Before any arithmetic on `len`, which a huge one would overflow.
        if len > bytes.len() {
            return Err(Fault::Corrupt);
        }
        // The bytes after the new end, in its last word, become zero.
        let padded = len.next_multiple_of(4).min(bytes.len());
        bytes.get_mut(len..padded).ok_or(Fault::Corrupt)?.fill(0);
        self.set_word(block.payload(), len as u32)?;
        self.cut(block, HEADER_WORDS + 1 + len.div_ceil(4) as u32)
    }

    pub fn kind(&self, value: Value) -> Result<Kind, Fault> {
        Ok(self.block(value)?.kind)
    }

    /// The two flags of a block, whose meaning its kind gives.
    pub fn flags(&self, value: Value) -> Result<u8, Fault> {
        let block = self.block(value)?;
        Ok(Header(self.word(block.offset)?).flags())
    }

    pub fn set_flags(&mut self, value: Value, flags: u8) -> Result<(), Fault> {
        let block = self.block(value)?;
        if block.kind == Kind::Filling {
            return Err(Fault::Corrupt);
        }
        let header = Header(self.word(block.offset)?).with_flags(flags);
        self.set_word(block.offset, header.0)
    }

    /// The payload words of a block, also of one that is still being filled.
    pub(crate) fn payload_len(&self, value: Value) -> Result<usize, Fault> {
        Ok((self.block(value)?.size - HEADER_WORDS) as usize)
    }

    /// The whole payload as words. Not for a block that is still being filled.
    pub fn payload(&self, value: Value) -> Result<&[u32], Fault> {
        let block = self.block(value)?;
        if block.kind == Kind::Filling {
            return Err(Fault::Corrupt);
        }
        self.words_ref(block.payload(), block.end())
    }

    /// The words without references that may be changed freely: all of a raw
    /// block, or the words in front of the values.
    pub fn raw_mut(&mut self, value: Value) -> Result<&mut [u32], Fault> {
        let block = self.block(value)?;
        let end = match block.kind.layout() {
            Layout::Raw => block.end(),
            Layout::Values { prefix } => block.end().min(block.payload() + prefix),
            Layout::Bytes | Layout::Filling => return Err(Fault::Corrupt),
        };
        self.words_mut(block.payload(), end)
    }

    pub fn values(&self, value: Value) -> Result<Values<'_>, Fault> {
        let (start, end) = self.value_range(value)?;
        Ok(Values(self.words_ref(start, end)?))
    }

    /// The values of a block, to change. Not during a collection, which would
    /// miss a value stored in a block that it has scanned.
    pub fn values_mut(&mut self, value: Value) -> Result<ValuesMut<'_>, Fault> {
        self.check_idle()?;
        let (start, end) = self.value_range(value)?;
        Ok(ValuesMut(self.words_mut(start, end)?))
    }

    /// The bytes of a `str` or `bytes` block, with their exact length.
    pub fn bytes(&self, value: Value) -> Result<&[u8], Fault> {
        let (start, end, len) = self.byte_range(value)?;
        bytemuck::cast_slice::<u32, u8>(self.words_ref(start, end)?)
            .get(..len)
            .ok_or(Fault::Corrupt)
    }

    pub fn bytes_mut(&mut self, value: Value) -> Result<&mut [u8], Fault> {
        let (start, end, len) = self.byte_range(value)?;
        bytemuck::cast_slice_mut::<u32, u8>(self.words_mut(start, end)?)
            .get_mut(..len)
            .ok_or(Fault::Corrupt)
    }

    /// Copies `count` values from one block to another, or within one block,
    /// where the ranges may overlap. Indices count from the first value, after
    /// any raw words. Not during a collection.
    pub fn copy_values(
        &mut self,
        from: Value,
        from_index: usize,
        to: Value,
        to_index: usize,
        count: usize,
    ) -> Result<(), Fault> {
        self.check_idle()?;
        let (from_start, from_end) = self.value_range(from)?;
        let (to_start, to_end) = self.value_range(to)?;
        let source = part(
            from_start as usize,
            from_end - from_start,
            from_index,
            count,
        )?;
        let target = part(to_start as usize, to_end - to_start, to_index, count)?;
        // Both ranges lie inside blocks, so this cannot panic.
        self.words.copy_within(source, target.start);
        Ok(())
    }

    /// As [`Self::copy_values`], for the bytes of `str` and `bytes` blocks, but
    /// also allowed during a collection, since bytes hold no references.
    pub fn copy_bytes(
        &mut self,
        from: Value,
        from_index: usize,
        to: Value,
        to_index: usize,
        count: usize,
    ) -> Result<(), Fault> {
        let source = self.byte_part(from, from_index, count)?;
        let target = self.byte_part(to, to_index, count)?;
        bytemuck::cast_slice_mut::<u32, u8>(self.words).copy_within(source, target.start);
        Ok(())
    }

    /// Where a range of a block's bytes lies, counted in bytes of the arena.
    fn byte_part(&self, value: Value, index: usize, count: usize) -> Result<Range<usize>, Fault> {
        // Checks that the length in the block fits the block.
        let len = self.bytes(value)?.len();
        let (start, _, _) = self.byte_range(value)?;
        part(start as usize * 4, len as u32, index, count)
    }

    /// The used and the free words, which the heap counts as it goes.
    /// [`Heap::stats`] also looks for the largest block, which takes a walk.
    pub fn usage(&self) -> (u32, u32) {
        let capacity = self.words.len() as u32 - self.first;
        (capacity.saturating_sub(self.free_words), self.free_words)
    }

    pub fn stats(&self) -> Stats {
        let capacity = self.words.len() as u32 - self.first;
        Stats {
            used: capacity.saturating_sub(self.free_words),
            free: self.free_words,
            largest_free: self.largest_free(),
            collections: self.gc.collections,
        }
    }

    fn value_range(&self, value: Value) -> Result<(u32, u32), Fault> {
        let block = self.block(value)?;
        let Layout::Values { prefix } = block.kind.layout() else {
            return Err(Fault::Corrupt);
        };
        Ok((block.end().min(block.payload() + prefix), block.end()))
    }

    fn byte_range(&self, value: Value) -> Result<(u32, u32, usize), Fault> {
        let block = self.block(value)?;
        if block.kind.layout() != Layout::Bytes || block.size <= HEADER_WORDS {
            return Err(Fault::Corrupt);
        }
        let len = self.word(block.payload())? as usize;
        Ok((block.payload() + 1, block.end(), len))
    }

    /// Takes a block of the given kind. Its payload is not written.
    fn reserve(&mut self, kind: Kind, payload_words: usize) -> Result<Block, Fault> {
        self.check_idle()?;
        let size = u32::try_from(payload_words)
            .ok()
            .and_then(|words| words.checked_add(HEADER_WORDS))
            .filter(|&size| size <= SIZE_MASK)
            .ok_or(Fault::NoSpace)?;
        let (offset, found) = self.take(size)?;
        if found > size {
            self.make_free(offset + size, found - size)?;
        }
        self.set_word(offset, Header::new(size, kind).0)?;
        self.set_word(offset + 1, 0)?;
        self.free_words = self.free_words.saturating_sub(size);
        Ok(Block { offset, size, kind })
    }

    fn cut(&mut self, block: Block, size: u32) -> Result<(), Fault> {
        let rest = block.size.checked_sub(size).ok_or(Fault::Corrupt)?;
        if rest == 0 {
            return Ok(());
        }
        let header = self.word(block.offset)?;
        self.set_word(block.offset, (header & !SIZE_MASK) | size)?;
        self.make_free(block.offset + size, rest)?;
        self.free_words += rest;
        Ok(())
    }

    /// Checks that a value refers to a live block.
    fn block(&self, value: Value) -> Result<Block, Fault> {
        let Class::Ref(offset) = value.class() else {
            return Err(Fault::Corrupt);
        };
        if !self.is_start(offset) {
            return Err(Fault::Corrupt);
        }
        let header = Header(self.word(offset)?);
        let size = header.size();
        let kind = header.kind().ok_or(Fault::Corrupt)?;
        if kind == Kind::Free || size < HEADER_WORDS || size > self.words.len() as u32 - offset {
            return Err(Fault::Corrupt);
        }
        Ok(Block { offset, size, kind })
    }

    fn is_start(&self, offset: u32) -> bool {
        offset >= self.first
            && (offset as usize) < self.words.len()
            && self
                .word(free::HEAD_WORDS + offset / u32::BITS)
                .is_ok_and(|map| map & (1 << (offset % u32::BITS)) != 0)
    }

    fn set_start(&mut self, offset: u32, start: bool) -> Result<(), Fault> {
        let index = free::HEAD_WORDS + offset / u32::BITS;
        let bit = 1 << (offset % u32::BITS);
        let map = self.word(index)?;
        self.set_word(index, if start { map | bit } else { map & !bit })
    }

    #[inline]
    fn word(&self, index: u32) -> Result<u32, Fault> {
        self.words
            .get(index as usize)
            .copied()
            .ok_or(Fault::Corrupt)
    }

    #[inline]
    fn set_word(&mut self, index: u32, word: u32) -> Result<(), Fault> {
        *self.words.get_mut(index as usize).ok_or(Fault::Corrupt)? = word;
        Ok(())
    }

    #[inline]
    fn words_ref(&self, start: u32, end: u32) -> Result<&[u32], Fault> {
        self.words
            .get(start as usize..end as usize)
            .ok_or(Fault::Corrupt)
    }

    #[inline]
    fn words_mut(&mut self, start: u32, end: u32) -> Result<&mut [u32], Fault> {
        self.words
            .get_mut(start as usize..end as usize)
            .ok_or(Fault::Corrupt)
    }
}

/// `count` items from `index` on, of the `len` items that start at `start`.
fn part(start: usize, len: u32, index: usize, count: usize) -> Result<Range<usize>, Fault> {
    index
        .checked_add(count)
        .filter(|&end| end <= len as usize)
        .map(|end| start + index..start + end)
        .ok_or(Fault::Corrupt)
}

fn reference(offset: u32) -> Result<Value, Fault> {
    Value::reference(offset).ok_or(Fault::Corrupt)
}
