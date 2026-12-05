// SPDX-License-Identifier: Apache-2.0
//! Fixed-capacity FIFO used for per-instance event queues and lifecycle notices.

/// A first-in, first-out queue that never allocates.
#[derive(Clone, Copy, Debug)]
pub struct Ring<T: Copy, const N: usize> {
    items: [Option<T>; N],
    head: usize,
    len: usize,
}

impl<T: Copy, const N: usize> Ring<T, N> {
    pub const fn new() -> Self {
        Self {
            items: [None; N],
            head: 0,
            len: 0,
        }
    }

    pub const fn len(&self) -> usize {
        self.len
    }

    pub const fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// Appends `item`, or returns it when the queue is full.
    pub fn push(&mut self, item: T) -> Result<(), T> {
        if self.len == N {
            return Err(item);
        }
        self.items[(self.head + self.len) % N] = Some(item);
        self.len += 1;
        Ok(())
    }

    pub fn pop(&mut self) -> Option<T> {
        if self.len == 0 {
            return None;
        }
        let item = self.items[self.head].take();
        self.head = (self.head + 1) % N;
        self.len -= 1;
        item
    }

    pub fn clear(&mut self) {
        *self = Self::new();
    }
}

impl<T: Copy, const N: usize> Default for Ring<T, N> {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::Ring;

    #[test]
    fn keeps_order_across_wraparound_and_rejects_overflow() {
        let mut ring: Ring<u8, 3> = Ring::new();
        for round in 0..4u8 {
            assert_eq!(ring.push(round), Ok(()));
            assert_eq!(ring.push(round + 10), Ok(()));
            assert_eq!(ring.push(round + 20), Ok(()));
            assert_eq!(ring.push(99), Err(99));
            assert_eq!(ring.pop(), Some(round));
            assert_eq!(ring.pop(), Some(round + 10));
            assert_eq!(ring.pop(), Some(round + 20));
            assert_eq!(ring.pop(), None);
        }
        assert_eq!(ring.len(), 0);
    }
}
