//! Free lists by size class, two levels as in TLSF. The heads lie in the first
//! words of the arena and the links in the free blocks, so a list costs nothing.

use super::{HEADER_WORDS, Header, Heap, Kind};
use crate::Fault;

const SL_BITS: u32 = 4;
const SL_COUNT: usize = 1 << SL_BITS;
/// Sizes below `SL_COUNT` share level 0. The largest block has 21 bits.
pub(super) const FL_COUNT: usize = 21 - SL_BITS as usize + 1;
pub(super) const HEAD_WORDS: u32 = (FL_COUNT * SL_COUNT) as u32;

/// Which lists are not empty.
#[derive(Default)]
pub(super) struct Lists {
    levels: u32,
    classes: [u16; FL_COUNT],
}

/// The list that holds free blocks of this size.
fn class_of(size: u32) -> (usize, usize) {
    if size < SL_COUNT as u32 {
        return (0, size as usize);
    }
    let top = size.ilog2();
    let second = (size >> (top - SL_BITS)) as usize & (SL_COUNT - 1);
    ((top - SL_BITS + 1) as usize, second)
}

/// The smallest size from which every block of a class is at least `size`.
fn round_up(size: u32) -> u32 {
    if size < SL_COUNT as u32 {
        size
    } else {
        size + (1 << (size.ilog2() - SL_BITS)) - 1
    }
}

fn head_index(level: usize, class: usize) -> u32 {
    (level * SL_COUNT + class) as u32
}

impl Heap<'_> {
    pub(super) fn clear_lists(&mut self) -> Result<(), Fault> {
        self.lists = Lists::default();
        self.words
            .get_mut(..HEAD_WORDS as usize)
            .ok_or(Fault::Corrupt)?
            .fill(0);
        Ok(())
    }

    /// Writes a free block and puts it on its list. A gap of one word has no
    /// room for a link and waits for the next sweep.
    pub(super) fn make_free(&mut self, offset: u32, size: u32) -> Result<(), Fault> {
        self.set_start(offset, true)?;
        self.set_word(offset, Header::new(size, Kind::Free).0)?;
        if size < HEADER_WORDS {
            return Ok(());
        }
        let (level, class) = class_of(size);
        let head = head_index(level, class);
        let next = self.word(head)?;
        self.set_word(offset + 1, next)?;
        self.set_word(head, offset)?;
        self.lists.levels |= 1 << level;
        if let Some(map) = self.lists.classes.get_mut(level) {
            *map |= 1 << class;
        }
        Ok(())
    }

    /// The first non-empty list at or above a class.
    fn search(&self, level: usize, class: usize) -> Option<(usize, usize)> {
        let here = *self.lists.classes.get(level)? & (u16::MAX << class);
        if here != 0 {
            return Some((level, here.trailing_zeros() as usize));
        }
        let above = self.lists.levels & (u32::MAX << (level + 1));
        if above == 0 {
            return None;
        }
        let level = above.trailing_zeros() as usize;
        let map = *self.lists.classes.get(level)?;
        Some((level, map.trailing_zeros() as usize))
    }

    /// Takes a free block of at least `need` words off its list, in constant
    /// time. Returns its offset and size.
    pub(super) fn take(&mut self, need: u32) -> Result<(u32, u32), Fault> {
        let (level, class) = class_of(round_up(need));
        let found = match self.search(level, class) {
            Some(found) => found,
            // The first block of the class of `need` itself may still fit.
            None => {
                let (level, class) = class_of(need);
                let head = self.word(head_index(level, class))?;
                if head == 0 || Header(self.word(head)?).size() < need {
                    return Err(Fault::NoSpace);
                }
                (level, class)
            }
        };
        let (level, class) = found;
        let head = head_index(level, class);
        let offset = self.word(head)?;
        if !self.is_start(offset) {
            return Err(Fault::Corrupt);
        }
        let header = Header(self.word(offset)?);
        if header.kind() != Some(Kind::Free) || header.size() < need {
            return Err(Fault::Corrupt);
        }
        let next = self.word(offset + 1)?;
        self.set_word(head, next)?;
        if next == 0 {
            let map = self.lists.classes.get_mut(level).ok_or(Fault::Corrupt)?;
            *map &= !(1 << class);
            if *map == 0 {
                self.lists.levels &= !(1 << level);
            }
        }
        Ok((offset, header.size()))
    }

    /// The size of the largest free block. It walks one list.
    pub(super) fn largest_free(&self) -> u32 {
        if self.lists.levels == 0 {
            return 0;
        }
        let level = self.lists.levels.ilog2() as usize;
        let Some(map) = self.lists.classes.get(level).filter(|&&map| map != 0) else {
            return 0;
        };
        let mut next = self
            .word(head_index(level, map.ilog2() as usize))
            .unwrap_or(0);
        let mut largest = 0;
        // The bound ends a list that was damaged into a circle.
        for _ in 0..self.words.len() / HEADER_WORDS as usize {
            if next == 0 {
                break;
            }
            largest = largest.max(Header(self.word(next).unwrap_or(0)).size());
            next = self.word(next + 1).unwrap_or(0);
        }
        largest
    }
}

const _: () = assert!(SL_COUNT <= u16::BITS as usize && FL_COUNT < u32::BITS as usize);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounded_size_never_lands_in_a_class_with_smaller_blocks() {
        for size in 2..5000 {
            let wanted = class_of(round_up(size));
            assert!(class_of(size - 1) < wanted);
            assert!(wanted.0 < FL_COUNT);
        }
        assert!(class_of((1 << 21) - 1).0 < FL_COUNT);
    }
}
