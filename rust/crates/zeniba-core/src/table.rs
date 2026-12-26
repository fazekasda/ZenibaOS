//! A small fixed table whose keys go stale when the entry is freed.

use core::num::NonZeroU32;

use crate::id::following;

/// Names one use of one entry.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Key {
    index: u8,
    sequence: NonZeroU32,
}

impl Key {
    /// The place of the entry, below the size of the table that made the key.
    /// It says nothing about whether the key is still good, so ask the table
    /// first.
    pub(crate) fn index(self) -> usize {
        usize::from(self.index)
    }
}

struct Entry<T> {
    /// Of the present use, or of the last one if the entry is free.
    sequence: u32,
    value: Option<T>,
}

pub(crate) struct Table<T, const N: usize> {
    entries: [Entry<T>; N],
}

impl<T, const N: usize> Table<T, N> {
    /// The index in a key has 8 bits.
    const FITS: () = assert!(N <= 256);

    pub(crate) const fn new() -> Self {
        let () = Self::FITS;
        Self {
            entries: [const {
                Entry {
                    sequence: 0,
                    value: None,
                }
            }; N],
        }
    }

    /// `None` when every entry is in use.
    pub(crate) fn insert(&mut self, value: T) -> Option<Key> {
        let (index, entry) = (0..=u8::MAX)
            .zip(self.entries.iter_mut())
            .find(|(_, entry)| entry.value.is_none())?;
        let sequence = following(entry.sequence);
        entry.sequence = sequence.get();
        entry.value = Some(value);
        Some(Key { index, sequence })
    }

    fn entry_mut(&mut self, key: Key) -> Option<&mut Entry<T>> {
        self.entries
            .get_mut(usize::from(key.index))
            .filter(|entry| entry.sequence == key.sequence.get())
    }

    pub(crate) fn get_mut(&mut self, key: Key) -> Option<&mut T> {
        self.entry_mut(key)?.value.as_mut()
    }

    pub(crate) fn remove(&mut self, key: Key) -> Option<T> {
        self.entry_mut(key)?.value.take()
    }

    /// What the entries held, by index.
    pub(crate) fn into_values(self) -> [Option<T>; N] {
        self.entries.map(|entry| entry.value)
    }

    pub(crate) fn iter(&self) -> impl Iterator<Item = (Key, &T)> {
        (0..=u8::MAX)
            .zip(self.entries.iter())
            .filter_map(|(index, entry)| {
                let sequence = NonZeroU32::new(entry.sequence)?;
                let value = entry.value.as_ref()?;
                Some((Key { index, sequence }, value))
            })
    }

    pub(crate) fn values_mut(&mut self) -> impl Iterator<Item = &mut T> {
        self.entries
            .iter_mut()
            .filter_map(|entry| entry.value.as_mut())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_freed_key_stays_stale_and_full_is_reported() {
        let mut table: Table<u8, 2> = Table::new();
        let first = table.insert(1).unwrap();
        let second = table.insert(2).unwrap();
        assert!(table.insert(3).is_none());
        assert_eq!((first.index(), second.index()), (0, 1));
        assert_eq!(table.remove(first), Some(1));
        assert_eq!(table.remove(first), None);
        let third = table.insert(3).unwrap();
        assert_ne!(third, first);
        assert_eq!(table.get_mut(first), None);
        assert_eq!(table.get_mut(second), Some(&mut 2));
        assert_eq!(table.iter().count(), 2);
    }

    #[test]
    fn the_sequence_skips_zero() {
        let mut table: Table<u8, 1> = Table::new();
        table.entries[0].sequence = u32::MAX;
        let key = table.insert(1).unwrap();
        assert_eq!(key.sequence, NonZeroU32::MIN);
        assert_eq!(table.remove(key), Some(1));
    }
}
