//! The functions of Python that the host keeps to call later, such as for a
//! timer or a Bluetooth event. They are roots of the collection. The host
//! holds their numbers, and `Vm::interrupt` calls them.

use crate::Value;

/// The functions that a VM keeps at most.
pub const CALLBACKS: usize = 16;

/// Bits of a number that are the place in the table.
const PLACE_BITS: u32 = 4;
const _: () = assert!(CALLBACKS <= 1 << PLACE_BITS);

/// The table. A number has its place and a generation, so one of a released
/// function never matches a later one.
pub(crate) struct Callbacks {
    functions: [Value; CALLBACKS],
    generations: [u32; CALLBACKS],
}

impl Default for Callbacks {
    fn default() -> Self {
        Self {
            functions: [Value::NULL; CALLBACKS],
            generations: [0; CALLBACKS],
        }
    }
}

impl Callbacks {
    /// The number of the kept `function`, `None` when the table is full.
    pub(crate) fn keep(&mut self, function: Value) -> Option<u32> {
        let places = self.functions.iter_mut().zip(&mut self.generations);
        let (at, (slot, generation)) = places.enumerate().find(|(_, (slot, _))| slot.is_null())?;
        *slot = function;
        *generation = generation.wrapping_add(1) % (1 << (32 - PLACE_BITS));
        let at = u32::try_from(at).ok()?;
        Some(*generation << PLACE_BITS | at)
    }

    fn place(&self, number: u32) -> Option<usize> {
        let at = usize::try_from(number % (1 << PLACE_BITS)).ok()?;
        let good = *self.generations.get(at)? == number >> PLACE_BITS;
        (good && !self.functions.get(at)?.is_null()).then_some(at)
    }

    pub(crate) fn get(&self, number: u32) -> Option<Value> {
        self.functions.get(self.place(number)?).copied()
    }

    /// Whether there was one to forget.
    pub(crate) fn release(&mut self, number: u32) -> bool {
        let Some(slot) = self.place(number).and_then(|at| self.functions.get_mut(at)) else {
            return false;
        };
        *slot = Value::NULL;
        true
    }

    pub(crate) fn roots(&self) -> impl Iterator<Item = Value> + use<> {
        self.functions.into_iter().filter(|f| !f.is_null())
    }
}

#[cfg(test)]
mod tests {
    use super::{CALLBACKS, Callbacks};
    use crate::Value;

    #[test]
    fn a_number_of_a_released_function_stays_dead() {
        let mut table = Callbacks::default();
        let first = table.keep(Value::NONE).unwrap();
        assert_eq!(table.get(first), Some(Value::NONE));
        assert!(table.release(first));
        assert!(!table.release(first));
        let second = table.keep(Value::TRUE).unwrap();
        assert_ne!(first, second);
        assert_eq!(table.get(first), None);
        assert_eq!(table.get(second), Some(Value::TRUE));
        for _ in 1..CALLBACKS {
            assert!(table.keep(Value::NONE).is_some());
        }
        assert_eq!(table.keep(Value::NONE), None);
    }
}
