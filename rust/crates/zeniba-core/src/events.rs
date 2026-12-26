//! A bounded queue of plain events for each process: buttons and system events.

use crate::Error;
use crate::id::{PerProcess, ProcessId, WakeSet};

/// Events that can wait for one process.
pub const EVENTS: usize = 8;

/// What happened. The poster and the process agree on the numbers.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Event {
    pub kind: u16,
    pub arg: u32,
}

#[derive(Default)]
struct Queue {
    /// Oldest first. All `None` entries are at the end.
    waiting: [Option<Event>; EVENTS],
    dropped: u32,
}

/// The event queues of all processes.
pub struct Events {
    processes: PerProcess<Queue>,
}

impl Events {
    pub const fn new() -> Self {
        Self {
            processes: PerProcess::new(),
        }
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.start(process, Queue::default())
    }

    /// Discards the queue with the events that the process did not take.
    pub(crate) fn close_all(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.close(process).map(drop)
    }

    /// Appends the event. A full queue refuses it with `Busy`, keeps what it
    /// holds and counts the refusal.
    pub fn post(&mut self, process: ProcessId, event: Event) -> Result<WakeSet, Error> {
        let queue = self.processes.get_mut(process)?;
        let Some(free) = queue.waiting.iter_mut().find(|entry| entry.is_none()) else {
            queue.dropped = queue.dropped.saturating_add(1);
            return Err(Error::Busy);
        };
        *free = Some(event);
        Ok(WakeSet::of(process.slot()))
    }

    /// The oldest event.
    pub fn take(&mut self, process: ProcessId) -> Result<Option<Event>, Error> {
        let queue = self.processes.get_mut(process)?;
        let event = queue.waiting.first_mut().and_then(Option::take);
        if event.is_some() {
            queue.waiting.rotate_left(1);
        }
        Ok(event)
    }

    /// Events refused because the queue was full.
    pub fn dropped(&self, process: ProcessId) -> Result<u32, Error> {
        Ok(self.processes.get(process)?.dropped)
    }
}

impl Default for Events {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Generations, Slot};

    fn event(arg: u32) -> Event {
        Event { kind: 1, arg }
    }

    #[test]
    fn order_full_queue_and_count() {
        let mut generations = Generations::new();
        let mut events = Events::new();
        let process = generations.issue(Slot::Repl);
        events.start(process).unwrap();
        for arg in 0..EVENTS as u32 {
            assert_eq!(
                events.post(process, event(arg)),
                Ok(WakeSet::of(Slot::Repl))
            );
        }
        assert_eq!(events.post(process, event(100)), Err(Error::Busy));
        assert_eq!(events.post(process, event(101)), Err(Error::Busy));
        assert_eq!(events.dropped(process), Ok(2));
        assert_eq!(events.take(process), Ok(Some(event(0))));
        assert!(events.post(process, event(8)).is_ok());
        for arg in 1..=EVENTS as u32 {
            assert_eq!(events.take(process), Ok(Some(event(arg))));
        }
        assert_eq!(events.take(process), Ok(None));
        assert_eq!(events.dropped(process), Ok(2));
    }

    #[test]
    fn nothing_of_a_dead_process_reaches_its_replacement() {
        let mut generations = Generations::new();
        let mut events = Events::new();
        let old = generations.issue(Slot::Repl);
        events.start(old).unwrap();
        let _ = events.post(old, event(1)).unwrap();
        let new = generations.issue(Slot::Repl);
        assert_eq!(events.start(new), Err(Error::Busy));
        assert_eq!(events.close_all(new), Err(Error::Stale));
        assert_eq!(events.close_all(old), Ok(()));
        events.start(new).unwrap();
        assert_eq!(events.post(old, event(2)), Err(Error::Stale));
        assert_eq!(events.take(old), Err(Error::Stale));
        assert_eq!(events.dropped(old), Err(Error::Stale));
        assert_eq!(events.close_all(old), Err(Error::Stale));
        assert_eq!(events.take(new), Ok(None));
    }
}
