//! What the VM and its built-ins reach outside the arena.

use core::any::Any;
use core::num::NonZeroU64;

use crate::callback::Callbacks;
use crate::heap::Heap;
use crate::module::Modules;
use crate::names::Names;
use crate::{Error, Fault};

/// Words of work that one unit of fuel pays for.
pub(crate) const WORDS_PER_FUEL: usize = 16;

/// The time of the system, which `time` asks.
pub trait Clock {
    /// Microseconds since a fixed moment, which never go back.
    fn ticks_us(&mut self) -> u64;
    /// Nanoseconds since 1 January 1970.
    fn unix_ns(&mut self) -> u64;
    /// Starts a wait of `us` microseconds and says the number of the
    /// operation, which the host delivers with `None` when the time is over.
    fn sleep(&mut self, us: u64) -> u32;
}

/// The system around one process.
pub trait Host {
    /// `sys.platform`: the name that MicroPython has for this kind of system.
    fn platform(&self) -> &'static str {
        "rp2"
    }
    /// `sys.implementation._machine`.
    fn machine(&self) -> &'static str {
        "ZenibaOS with RP2350"
    }
    /// Output of the program, such as what `print` writes.
    fn write(&mut self, bytes: &[u8]);
    /// Copies bytes of the shared buffer that a handle of `kind` with `number`
    /// stands for, from `offset` on into
    /// `into`, and says how many, which may be fewer than `into` holds. `None`
    /// if the buffer is gone. A host without shared buffers has none.
    fn read_shared(
        &mut self,
        kind: u16,
        number: NonZeroU64,
        offset: usize,
        into: &mut [u8],
    ) -> Option<usize> {
        let _ = (kind, number, offset, into);
        None
    }

    /// Closes the object of a handle: `close()`, the end of a `with`, or the
    /// handle died in a collection. `number` is what the host gave for it, and
    /// `kind` that of its type. It is called once. When the VM is dropped, the
    /// host closes all objects of the process by itself.
    ///
    /// An operation that a function waits for on this object ends with it: the
    /// host still delivers a result for it, so that the process does not wait
    /// for ever.
    fn close_handle(&mut self, kind: u16, number: NonZeroU64) {
        let _ = (kind, number);
    }
    /// The clock of `time`, `None` for a host that has none.
    fn clock(&mut self) -> Option<&mut dyn Clock> {
        None
    }
    /// A seed for `random`, different on each call where the host can.
    fn seed(&mut self) -> u32 {
        0
    }
    /// How other crates reach their own type.
    fn as_any(&mut self) -> &mut dyn Any;
    /// The same to ask only, see `bind::Py::ask`.
    fn as_any_ref(&self) -> &dyn Any;
}

/// What an operation of the VM may use.
pub struct Context<'a, 'm> {
    pub heap: &'a mut Heap<'m>,
    pub names: &'a mut Names,
    pub host: &'a mut dyn Host,
    /// What is left of the fuel of this run.
    pub fuel: &'a mut u32,
    pub(crate) modules: Modules,
    pub(crate) callbacks: &'a mut Callbacks,
    pub(crate) error: &'a mut Option<Error>,
}

impl Context<'_, '_> {
    /// Pays for work on `words` words.
    pub fn charge(&mut self, words: usize) {
        #[cfg(test)]
        largest::note(words);
        let fuel = u32::try_from(words / WORDS_PER_FUEL).unwrap_or(u32::MAX);
        *self.fuel = self.fuel.saturating_sub(fuel);
    }

    /// The error that was raised and waits for the VM, for tests of built-ins.
    #[doc(hidden)]
    #[must_use]
    pub fn pending_error(&self) -> Option<Error> {
        *self.error
    }

    /// Keeps the error for the VM, which gets the returned fault.
    #[must_use]
    pub fn raise(&mut self, error: Error) -> Fault {
        *self.error = Some(error);
        Fault::Raise
    }
}

/// The most that one step of the VM was charged in a test's thread, the sum of
/// its charges.
#[cfg(test)]
pub(crate) mod largest {
    extern crate std;

    std::thread_local! {
        static STEP: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
        static WORDS: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
    }

    pub(super) fn note(words: usize) {
        STEP.with(|step| step.set(step.get().saturating_add(words)));
    }

    /// Ends a step.
    pub(crate) fn end_step() {
        let step = STEP.with(|step| step.replace(0));
        WORDS.with(|largest| largest.set(largest.get().max(step)));
    }

    /// The largest step since the last call of this.
    pub(crate) fn take() -> usize {
        WORDS.with(|largest| largest.replace(0))
    }
}
