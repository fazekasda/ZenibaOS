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

/// What a call of [`Files`] gives.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Answer<T> {
    Now(T),
    /// Asks again when the host has delivered this operation, with `None`.
    Later(u32),
    /// The error number of the system.
    Failed(i32),
}

/// Which field of the report of a failure [`Vm::print_exception`] writes.
///
/// [`Vm::print_exception`]: crate::Vm::print_exception
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReportPart {
    /// Words of the report itself.
    Other,
    /// A line of the traceback begins, the outermost first.
    Frame,
    File,
    Line,
    /// The name of the class of the exception.
    Class,
    Message,
}

/// What is at a path.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stat {
    Missing,
    Folder,
    /// A file of `size` bytes. The mark is a number of the host for what the
    /// file holds now, at most [`MARK_MASK`], and `read` gets it back.
    File {
        size: u32,
        mark: u32,
    },
}

/// The bits of a mark that the VM keeps.
pub const MARK_MASK: u32 = 0x3FFF_FFFF;

/// The files that `import` and `execfile` read. The host decides what a path
/// may reach: this trait knows no folders of apps and no rights.
///
/// A call may answer `Later`, and the VM then waits for the operation and
/// makes the same call again with the same arguments. That call may answer
/// `Later` once more, for the program and a call from outside can wait for
/// files at the same time and the host may have dropped the first result for
/// the second. A host must get on by itself then. A wait can also be given up,
/// by Stop or at the end of the process, so no one may ever ask for a result.
///
/// The VM asks for the size once and then for the pieces, each time with the
/// mark that came with that size. A host must compare the mark with the file as
/// it is now and answer `Failed` if the file has changed, also grown. The VM
/// cannot tell. As the mark travels with the load, a host keeps nothing for a
/// path, and two loads of one file do not disturb each other.
///
/// A mark of 30 bits is a fingerprint, not a version: two contents can have
/// the same one, and then the change goes unnoticed.
pub trait Files {
    /// Said by the VM before the calls of one of its steps: `Some` with the
    /// operation of a call that was answered `Later`, when its result has come
    /// and the call is made again now. `None` when the calls are new ones. A
    /// drive that answers at once need not care.
    ///
    /// Every caller of these methods that can be answered `Later` must say it,
    /// or a drive that keeps calls takes each for a new one.
    fn resume(&mut self, operation: Option<u32>) {
        let _ = operation;
    }
    fn stat(&mut self, path: &[u8]) -> Answer<Stat>;
    /// Copies bytes of the file from `offset` on into `into` and says how
    /// many, 0 behind the end. A failed call may have written to `into`.
    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize>;
}

/// The system around one process.
pub trait Host: Send {
    /// The files of this process, `None` for a host that has none.
    fn files(&mut self) -> Option<&mut dyn Files> {
        None
    }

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
    /// What the next calls of `write` of a report are, for a host that keeps
    /// the facts of a failure.
    fn report_part(&mut self, part: ReportPart) {
        let _ = part;
    }
    /// How other crates reach their own type.
    fn as_any(&mut self) -> &mut dyn Any;
    /// The same to ask only, see `bind::Py::ask`.
    fn as_any_ref(&self) -> &dyn Any;
    /// A second type that modules reach as they reach the host, for a host
    /// whose own type they cannot name.
    fn module_state(&mut self) -> Option<&mut dyn Any> {
        None
    }
    /// The same to ask only.
    fn module_state_ref(&self) -> Option<&dyn Any> {
        None
    }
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

    /// Whether the error that waits is that of an attribute that is not
    /// there.
    pub(crate) fn pending_is_missing(&self) -> bool {
        matches!(
            self.error,
            Some(Error::NoAttribute { .. } | Error::TypeNoAttribute { .. })
        )
    }

    pub(crate) fn forget_error(&mut self) {
        *self.error = None;
    }

    /// Keeps the error for the VM, which gets the returned fault.
    #[must_use]
    pub fn raise(&mut self, error: Error) -> Fault {
        *self.error = Some(error);
        Fault::Raise
    }
}

/// A drive that is lent.
impl<F: Files + ?Sized> Files for &mut F {
    fn resume(&mut self, operation: Option<u32>) {
        (**self).resume(operation);
    }

    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        (**self).stat(path)
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        (**self).read(path, mark, offset, into)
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
        static PIECES: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
        static MOST_PIECES: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
        static HASHED: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
        static MOST_HASHED: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
    }

    /// Counts the words of a text that is hashed, charged or not.
    pub(crate) fn hashed(words: usize) {
        HASHED.with(|hashed| hashed.set(hashed.get().saturating_add(words)));
    }

    /// The most words hashed in one step since the last call of this.
    pub(crate) fn take_hashed() -> usize {
        MOST_HASHED.with(|most| most.replace(0))
    }

    /// Counts a piece of a rebuild of a dictionary. A rebuild that is
    /// completed in one step does many of them and charges none.
    pub(crate) fn piece() {
        PIECES.with(|pieces| pieces.set(pieces.get().saturating_add(1)));
    }

    /// The most pieces in one step since the last call of this.
    pub(crate) fn take_pieces() -> usize {
        MOST_PIECES.with(|most| most.replace(0))
    }

    pub(crate) fn note(words: usize) {
        STEP.with(|step| step.set(step.get().saturating_add(words)));
    }

    /// Ends a step.
    pub(crate) fn end_step() {
        let step = STEP.with(|step| step.replace(0));
        WORDS.with(|largest| largest.set(largest.get().max(step)));
        let pieces = PIECES.with(|pieces| pieces.replace(0));
        MOST_PIECES.with(|most| most.set(most.get().max(pieces)));
        let hashed = HASHED.with(|hashed| hashed.replace(0));
        MOST_HASHED.with(|most| most.set(most.get().max(hashed)));
    }

    /// The largest step since the last call of this.
    pub(crate) fn take() -> usize {
        WORDS.with(|largest| largest.replace(0))
    }
}
