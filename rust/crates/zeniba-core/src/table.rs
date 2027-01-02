//! A small fixed table whose keys go stale when the entry is freed.

use core::num::NonZeroU32;

use crate::codec::HANDLE;
use crate::id::following;

/// Names one use of one entry. The two parts of the sequence are 48 bits, so
/// that a kept key does not name a later use in the life of a badge: at a
/// million uses a second of one entry they take 8 years.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Key {
    index: u8,
    wraps: u16,
    sequence: NonZeroU32,
}

impl Key {
    /// The place of the entry, below the size of the table that made the key.
    /// It says nothing about whether the key is still good, so ask the table
    /// first.
    pub(crate) fn index(self) -> usize {
        usize::from(self.index)
    }

    /// The bytes of the opaque handle of the codec. `kind` keeps the handles of
    /// one table from being taken for those of another.
    pub(crate) fn to_handle(self, kind: u8) -> [u8; HANDLE] {
        let [a, b, c, d] = self.sequence.get().to_le_bytes();
        let [e, f] = self.wraps.to_le_bytes();
        [kind, self.index, a, b, c, d, e, f, 0, 0, 0, 0]
    }

    /// `None` for bytes that `to_handle` of this kind cannot make. The key may
    /// still name nothing.
    pub(crate) fn from_handle(kind: u8, handle: &[u8; HANDLE]) -> Option<Self> {
        let [made_by, index, a, b, c, d, e, f, rest @ ..] = *handle;
        if made_by != kind || rest != [0; 4] {
            return None;
        }
        let sequence = NonZeroU32::new(u32::from_le_bytes([a, b, c, d]))?;
        let wraps = u16::from_le_bytes([e, f]);
        Some(Self {
            index,
            wraps,
            sequence,
        })
    }
}

struct Entry<T> {
    /// Of the present use, or of the last one if the entry is free.
    sequence: u32,
    /// How often `sequence` has come round.
    wraps: u16,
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
                    wraps: 0,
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
        if sequence.get() <= entry.sequence {
            entry.wraps = entry.wraps.wrapping_add(1);
        }
        entry.sequence = sequence.get();
        entry.value = Some(value);
        Some(Key {
            index,
            wraps: entry.wraps,
            sequence,
        })
    }

    fn entry_mut(&mut self, key: Key) -> Option<&mut Entry<T>> {
        self.entries
            .get_mut(usize::from(key.index))
            .filter(|entry| entry.sequence == key.sequence.get() && entry.wraps == key.wraps)
    }

    pub(crate) fn get_mut(&mut self, key: Key) -> Option<&mut T> {
        self.entry_mut(key)?.value.as_mut()
    }

    pub(crate) fn remove(&mut self, key: Key) -> Option<T> {
        self.entry_mut(key)?.value.take()
    }

    /// Frees the entries for which `keep` says no.
    pub(crate) fn retain(&mut self, mut keep: impl FnMut(&mut T) -> bool) {
        for entry in &mut self.entries {
            if let Some(value) = entry.value.as_mut()
                && !keep(value)
            {
                entry.value = None;
            }
        }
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
                let wraps = entry.wraps;
                Some((
                    Key {
                        index,
                        wraps,
                        sequence,
                    },
                    value,
                ))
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
    fn a_handle_gives_back_its_key_and_nothing_else_does() {
        let mut table: Table<u8, 2> = Table::new();
        let key = table.insert(1).unwrap();
        let handle = key.to_handle(1);
        assert_eq!(Key::from_handle(1, &handle), Some(key));
        assert_eq!(Key::from_handle(2, &handle), None);
        let mut padded = handle;
        padded[8] = 1;
        assert_eq!(Key::from_handle(1, &padded), None);
        let mut wrapped = handle;
        wrapped[7] = 1;
        let other = Key::from_handle(1, &wrapped).unwrap();
        assert_eq!(other.to_handle(1), wrapped);
        assert_eq!(table.get_mut(other), None);
        assert_eq!(
            Key::from_handle(1, &[1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
            None
        );
        table.retain(|value| *value != 1);
        assert_eq!(table.iter().count(), 0);
        assert_eq!(table.get_mut(key), None);
    }

    #[test]
    fn the_sequence_skips_zero() {
        let mut table: Table<u8, 1> = Table::new();
        table.entries[0].sequence = u32::MAX;
        let key = table.insert(1).unwrap();
        assert_eq!(key.sequence, NonZeroU32::MIN);
        assert_eq!(table.remove(key), Some(1));
    }

    #[test]
    fn a_key_stays_stale_after_32_bits_of_uses() {
        let mut table: Table<u8, 1> = Table::new();
        let first = table.insert(1).unwrap();
        table.remove(first);
        // As after every other number of 32 bits.
        table.entries[0].sequence = u32::MAX;
        let again = table.insert(2).unwrap();
        assert_eq!(again.sequence, first.sequence);
        assert_eq!(table.get_mut(first), None);
        assert_eq!(table.get_mut(again), Some(&mut 2));
    }
}
