//! Things that finish later: a wait, a job, a network call.
//!
//! Each operation ends once: completed, cancelled, or closed with its process.

use crate::Error;
use crate::id::{PerProcess, ProcessId, WakeSet};
use crate::table::{Key, Table};

/// Operations that one process can have at a time.
pub const OPERATIONS: usize = 8;

/// Names one operation of one process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OpId {
    process: ProcessId,
    key: Key,
}

impl OpId {
    pub const fn process(self) -> ProcessId {
        self.process
    }
}

/// The result of finished work. The table never reads it. The kind of work
/// says what the words mean.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Completion {
    pub status: Result<(), Error>,
    pub words: [u32; 2],
}

/// The operations of all processes. An entry is `None` while its work runs.
pub struct Operations {
    processes: PerProcess<Table<Option<Completion>, OPERATIONS>>,
}

impl Operations {
    pub const fn new() -> Self {
        Self {
            processes: PerProcess::new(),
        }
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.start(process, Table::new())
    }

    /// Ends every operation of the process. Work that completes later gets
    /// `Stale`. The results that were accepted and not taken come back, so that
    /// the caller can release what they refer to.
    #[must_use = "release what the results refer to"]
    pub(crate) fn close_all(
        &mut self,
        process: ProcessId,
    ) -> Result<[Option<Completion>; OPERATIONS], Error> {
        let table = self.processes.close(process)?;
        Ok(table.into_values().map(Option::flatten))
    }

    /// `Limit` when the process has [`OPERATIONS`] already.
    pub fn open(&mut self, process: ProcessId) -> Result<OpId, Error> {
        let table = self.processes.get_mut(process)?;
        let key = table.insert(None).ok_or(Error::Limit)?;
        Ok(OpId { process, key })
    }

    /// Stores the result. `Stale` means that nobody will ever see it, so the
    /// caller releases what the result refers to. The first completion wins.
    pub fn complete(&mut self, id: OpId, result: Completion) -> Result<WakeSet, Error> {
        let state = self.state(id)?;
        if state.is_some() {
            return Err(Error::Stale);
        }
        *state = Some(result);
        Ok(WakeSet::of(id.process.slot()))
    }

    /// Ends the operation. If it had completed already, the result that was not
    /// taken comes back, so that the caller can release what it refers to.
    pub fn cancel(&mut self, id: OpId) -> Result<Option<Completion>, Error> {
        let table = self.processes.get_mut(id.process)?;
        table.remove(id.key).ok_or(Error::Stale)
    }

    /// The result of a completed operation, which frees it. `None` while the
    /// work runs.
    pub fn take(&mut self, id: OpId) -> Result<Option<Completion>, Error> {
        let result = *self.state(id)?;
        if result.is_some() {
            self.cancel(id)?;
        }
        Ok(result)
    }

    fn state(&mut self, id: OpId) -> Result<&mut Option<Completion>, Error> {
        let table = self.processes.get_mut(id.process)?;
        table.get_mut(id.key).ok_or(Error::Stale)
    }
}

impl Default for Operations {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Generations, Slot};

    const DONE: Completion = Completion {
        status: Ok(()),
        words: [7, 8],
    };
    const FAILED: Completion = Completion {
        status: Err(Error::PeerGone),
        words: [0, 0],
    };

    fn started(slot: Slot) -> (Generations, Operations, ProcessId) {
        let mut generations = Generations::new();
        let mut operations = Operations::new();
        let process = generations.issue(slot);
        operations.start(process).unwrap();
        (generations, operations, process)
    }

    #[test]
    fn complete_then_take_once() {
        let (_, mut operations, process) = started(Slot::Background1);
        let id = operations.open(process).unwrap();
        assert_eq!(operations.take(id), Ok(None));
        assert_eq!(
            operations.complete(id, DONE),
            Ok(WakeSet::of(Slot::Background1))
        );
        assert_eq!(operations.complete(id, FAILED), Err(Error::Stale));
        assert_eq!(operations.take(id), Ok(Some(DONE)));
        assert_eq!(operations.take(id), Err(Error::Stale));
        assert_eq!(operations.cancel(id), Err(Error::Stale));
        assert_eq!(operations.complete(id, DONE), Err(Error::Stale));
    }

    #[test]
    fn cancel_ends_and_returns_an_untaken_result() {
        let (_, mut operations, process) = started(Slot::Foreground);
        let pending = operations.open(process).unwrap();
        assert_eq!(operations.cancel(pending), Ok(None));
        assert_eq!(operations.complete(pending, DONE), Err(Error::Stale));

        let done = operations.open(process).unwrap();
        let _ = operations.complete(done, DONE).unwrap();
        assert_eq!(operations.cancel(done), Ok(Some(DONE)));
        assert_eq!(operations.take(done), Err(Error::Stale));
    }

    #[test]
    fn the_table_is_bounded_and_a_reused_entry_has_a_new_id() {
        let (_, mut operations, process) = started(Slot::Foreground);
        let mut ids = [operations.open(process).unwrap(); OPERATIONS];
        for id in ids.iter_mut().skip(1) {
            *id = operations.open(process).unwrap();
        }
        assert_eq!(operations.open(process), Err(Error::Limit));
        assert_eq!(operations.cancel(ids[3]), Ok(None));
        let reused = operations.open(process).unwrap();
        assert_ne!(reused, ids[3]);
        assert_eq!(operations.complete(ids[3], DONE), Err(Error::Stale));
        assert_eq!(operations.take(reused), Ok(None));
    }

    #[test]
    fn closing_returns_the_results_that_were_not_taken() {
        let (_, mut operations, process) = started(Slot::Foreground);
        let taken = operations.open(process).unwrap();
        let pending = operations.open(process).unwrap();
        let untaken = operations.open(process).unwrap();
        let _ = operations.complete(taken, FAILED).unwrap();
        let _ = operations.complete(untaken, DONE).unwrap();
        assert_eq!(operations.take(taken), Ok(Some(FAILED)));

        let mut expected = [None; OPERATIONS];
        expected[2] = Some(DONE);
        assert_eq!(operations.close_all(process), Ok(expected));
        assert_eq!(operations.complete(pending, DONE), Err(Error::Stale));
        assert_eq!(operations.close_all(process), Err(Error::Stale));
    }

    #[test]
    fn nothing_of_a_dead_process_reaches_its_replacement() {
        let (mut generations, mut operations, old) = started(Slot::Foreground);
        let id = operations.open(old).unwrap();
        let new = generations.issue(Slot::Foreground);
        assert_eq!(operations.start(new), Err(Error::Busy));
        assert_eq!(operations.close_all(new), Err(Error::Stale));
        assert_eq!(operations.close_all(old), Ok([None; OPERATIONS]));
        assert_eq!(operations.complete(id, DONE), Err(Error::Stale));
        operations.start(new).unwrap();
        let replacement = operations.open(new).unwrap();
        assert_eq!(operations.open(old), Err(Error::Stale));
        assert_eq!(operations.complete(id, DONE), Err(Error::Stale));
        assert_eq!(operations.cancel(id), Err(Error::Stale));
        assert_eq!(operations.take(id), Err(Error::Stale));
        assert_eq!(operations.close_all(old), Err(Error::Stale));
        assert_eq!(operations.take(replacement), Ok(None));
    }
}
