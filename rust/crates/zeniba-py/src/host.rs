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
