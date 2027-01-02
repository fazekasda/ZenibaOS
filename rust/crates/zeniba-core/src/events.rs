//! A bounded queue of plain events for each process: buttons and system events.
//!
//! A press that the queue has taken always gets its release into the queue
//! too, so no program believes that a button is held for ever.

use crate::Error;
use crate::id::{PerProcess, ProcessId, WakeSet};

/// Events that can wait for one process.
pub const EVENTS: usize = 8;

/// A button went down. The argument is the button.
pub const BUTTON_PRESS: u16 = 1;
/// A button went up.
pub const BUTTON_RELEASE: u16 = 2;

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
    /// One bit for each button whose press was taken and whose release has
    /// not come. As many places are kept free.
    held: u32,
}

impl Queue {
    fn free(&self) -> usize {
        self.waiting.iter().filter(|entry| entry.is_none()).count()
    }

    /// Appends the event. The caller has seen that there is room.
    fn push(&mut self, event: Event) {
        if let Some(free) = self.waiting.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(event);
        }
    }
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

    /// Appends the event. A queue with no room for it beside the releases
    /// that it still owes refuses it with `Busy`, keeps what it holds and
    /// counts the refusal.
    pub fn post(&mut self, process: ProcessId, event: Event) -> Result<WakeSet, Error> {
        let queue = self.processes.get_mut(process)?;
        if queue.free() <= queue.held.count_ones() as usize {
            queue.dropped = queue.dropped.saturating_add(1);
            return Err(Error::Busy);
        }
        queue.push(event);
        Ok(WakeSet::of(process.slot()))
    }

    /// Appends the [`BUTTON_PRESS`] or [`BUTTON_RELEASE`] of a button, numbered below 32.
    /// A press is taken only if there is room for it, for its release and for
    /// the releases of the buttons already held: else `Busy`, and its release
    /// does nothing, as does every release without a press.
    pub fn button(
        &mut self,
        process: ProcessId,
        button: u32,
        down: bool,
    ) -> Result<WakeSet, Error> {
        let queue = self.processes.get_mut(process)?;
        let bit = 1_u32.checked_shl(button).ok_or(Error::Invalid)?;
        let held = queue.held & bit != 0;
        if held == down {
            return Ok(WakeSet::EMPTY);
        }
        if down && queue.free() < queue.held.count_ones() as usize + 2 {
            queue.dropped = queue.dropped.saturating_add(1);
            return Err(Error::Busy);
        }
        queue.held ^= bit;
        queue.push(Event {
            kind: if down { BUTTON_PRESS } else { BUTTON_RELEASE },
            arg: button,
        });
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

    fn take_all(events: &mut Events, process: ProcessId) -> u32 {
        let mut taken = 0;
        while events.take(process).unwrap().is_some() {
            taken += 1;
        }
        taken
    }

    #[test]
    fn a_taken_press_always_gets_its_release() {
        let mut generations = Generations::new();
        let mut events = Events::new();
        let process = generations.issue(Slot::Foreground);
        events.start(process).unwrap();
        let mut pressed = 0;
        for button in 0..5 {
            if events.button(process, button, true).is_ok() {
                pressed += 1;
            }
        }
        // Eight places hold four presses and their releases.
        assert_eq!(pressed, 4);
        // Nothing else takes the places of the releases.
        assert_eq!(events.post(process, event(0)), Err(Error::Busy));
        for button in 0..5 {
            assert!(events.button(process, button, false).is_ok());
        }
        assert_eq!(events.dropped(process), Ok(2));
        assert_eq!(take_all(&mut events, process), 8);
    }

    #[test]
    fn a_dropped_press_drops_its_release() {
        let mut generations = Generations::new();
        let mut events = Events::new();
        let process = generations.issue(Slot::Foreground);
        events.start(process).unwrap();
        for arg in 0..7 {
            let _ = events.post(process, event(arg)).unwrap();
        }
        assert_eq!(events.button(process, 1, true), Err(Error::Busy));
        assert_eq!(events.button(process, 1, false), Ok(WakeSet::EMPTY));
        assert_eq!(take_all(&mut events, process), 7);
        // Twice down and twice up is one of each.
        for down in [true, true, false, false] {
            let _ = events.button(process, 1, down).unwrap();
        }
        assert_eq!(take_all(&mut events, process), 2);
        assert_eq!(events.button(process, 32, true), Err(Error::Invalid));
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
