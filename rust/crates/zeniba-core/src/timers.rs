//! One-shot and periodic timers.
//!
//! A timer that falls due is marked, and its process takes the mark. Nothing is
//! queued, so a mark cannot be lost and marks of one timer cannot pile up.

use crate::id::{PerProcess, ProcessId, WakeSet};
use crate::table::{Key, Table};
use crate::{Error, Time};

/// Timers that one process can have at a time.
pub const TIMERS: usize = 8;

/// Names one timer of one process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TimerId {
    process: ProcessId,
    key: Key,
}

impl TimerId {
    pub const fn process(self) -> ProcessId {
        self.process
    }
}

#[derive(Clone, Copy)]
struct Timer {
    /// When it falls due next. `None` once nothing more will come.
    due: Option<Time>,
    /// 0 for a one-shot timer.
    period_ms: u64,
    /// The first due time that the process has not taken yet.
    fired: Option<Time>,
}

/// The first time of the timer's phase that lies after `now`, or `None` if
/// there is none or it cannot be written. `due` is not after `now`.
fn following_due(due: Time, period_ms: u64, now: Time) -> Option<Time> {
    let passed = now.0.saturating_sub(due.0).checked_div(period_ms)?;
    let step = passed.checked_add(1)?.checked_mul(period_ms)?;
    due.0.checked_add(step).map(Time)
}

/// The timers of all processes.
pub struct Timers {
    processes: PerProcess<Table<Timer, TIMERS>>,
}

impl Timers {
    pub const fn new() -> Self {
        Self {
            processes: PerProcess::new(),
        }
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.start(process, Table::new())
    }

    pub(crate) fn close_all(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.close(process).map(drop)
    }

    /// A timer that fires once, `delay_ms` after `now`. A time past the end of
    /// the clock means the last millisecond of it.
    pub fn once(&mut self, process: ProcessId, now: Time, delay_ms: u64) -> Result<TimerId, Error> {
        let due = Time(now.0.saturating_add(delay_ms));
        self.insert(process, due, 0)
    }

    /// A timer that fires every `period_ms`, first one period after `now`.
    /// `Invalid` for a period of 0.
    pub fn every(
        &mut self,
        process: ProcessId,
        now: Time,
        period_ms: u64,
    ) -> Result<TimerId, Error> {
        if period_ms == 0 {
            return Err(Error::Invalid);
        }
        let due = Time(now.0.saturating_add(period_ms));
        self.insert(process, due, period_ms)
    }

    fn insert(&mut self, process: ProcessId, due: Time, period_ms: u64) -> Result<TimerId, Error> {
        let table = self.processes.get_mut(process)?;
        let timer = Timer {
            due: Some(due),
            period_ms,
            fired: None,
        };
        let key = table.insert(timer).ok_or(Error::Limit)?;
        Ok(TimerId { process, key })
    }

    /// Takes the mark of this one timer, as [`Self::take_fired`] does, and
    /// leaves the marks of the others. `false` without a mark.
    pub fn take(&mut self, id: TimerId) -> Result<bool, Error> {
        let table = self.processes.get_mut(id.process)?;
        let timer = table.get_mut(id.key).ok_or(Error::Stale)?;
        let fired = timer.fired.take().is_some();
        if fired && timer.due.is_none() {
            table.remove(id.key);
        }
        Ok(fired)
    }

    /// Ends the timer and drops a mark that was not taken.
    pub fn cancel(&mut self, id: TimerId) -> Result<(), Error> {
        let table = self.processes.get_mut(id.process)?;
        table.remove(id.key).map(drop).ok_or(Error::Stale)
    }

    /// The earliest time at which [`Self::expire`] has something to do.
    pub fn next_deadline(&self) -> Option<Time> {
        self.processes
            .values()
            .flat_map(|table| table.iter())
            .filter_map(|(_, timer)| timer.due)
            .min()
    }

    /// Marks every timer that is due and returns their processes. It looks at
    /// each entry once, so it takes at most `PROCESSES * TIMERS` steps.
    pub fn expire(&mut self, now: Time) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        for (slot, table) in self.processes.iter_mut() {
            for timer in table.values_mut() {
                let Some(due) = timer.due.filter(|due| *due <= now) else {
                    continue;
                };
                timer.fired.get_or_insert(due);
                timer.due = following_due(due, timer.period_ms, now);
                wake.insert(slot);
            }
        }
        wake
    }

    /// The marked timer that has waited longest, and takes its mark. A timer
    /// with nothing more to come is freed.
    pub fn take_fired(&mut self, process: ProcessId) -> Result<Option<TimerId>, Error> {
        let table = self.processes.get_mut(process)?;
        let oldest = table
            .iter()
            .filter_map(|(key, timer)| timer.fired.map(|fired| (fired, key)))
            .min_by_key(|(fired, _)| *fired);
        let Some((_, key)) = oldest else {
            return Ok(None);
        };
        if let Some(timer) = table.get_mut(key) {
            timer.fired = None;
            if timer.due.is_none() {
                table.remove(key);
            }
        }
        Ok(Some(TimerId { process, key }))
    }
}

impl Default for Timers {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Generations, Slot};

    fn started() -> (Generations, Timers, ProcessId) {
        let mut generations = Generations::new();
        let mut timers = Timers::new();
        let process = generations.issue(Slot::Foreground);
        timers.start(process).unwrap();
        (generations, timers, process)
    }

    #[test]
    fn a_one_shot_timer_fires_once_and_is_freed() {
        let (_, mut timers, process) = started();
        let id = timers.once(process, Time(100), 50).unwrap();
        assert_eq!(timers.next_deadline(), Some(Time(150)));
        assert!(timers.expire(Time(149)).is_empty());
        assert_eq!(timers.take_fired(process), Ok(None));
        assert_eq!(timers.expire(Time(150)), WakeSet::of(Slot::Foreground));
        assert_eq!(timers.next_deadline(), None);
        assert!(timers.expire(Time(1000)).is_empty());
        assert_eq!(timers.take_fired(process), Ok(Some(id)));
        assert_eq!(timers.take_fired(process), Ok(None));
        assert_eq!(timers.cancel(id), Err(Error::Stale));
    }

    #[test]
    fn a_late_periodic_timer_fires_once_and_keeps_its_phase() {
        let (_, mut timers, process) = started();
        let id = timers.every(process, Time(0), 100).unwrap();
        assert!(!timers.expire(Time(570)).is_empty());
        assert_eq!(timers.next_deadline(), Some(Time(600)));
        assert_eq!(timers.take_fired(process), Ok(Some(id)));
        assert_eq!(timers.take_fired(process), Ok(None));
        // Exactly on time, and a mark that nobody takes merges with the next.
        assert!(!timers.expire(Time(600)).is_empty());
        assert!(!timers.expire(Time(700)).is_empty());
        assert_eq!(timers.next_deadline(), Some(Time(800)));
        assert_eq!(timers.take_fired(process), Ok(Some(id)));
        assert_eq!(timers.take_fired(process), Ok(None));
        assert_eq!(timers.cancel(id), Ok(()));
        assert_eq!(timers.next_deadline(), None);
    }

    #[test]
    fn marks_are_taken_oldest_first() {
        let (_, mut timers, process) = started();
        let slow = timers.once(process, Time(0), 15).unwrap();
        let fast = timers.every(process, Time(0), 10).unwrap();
        let _ = timers.expire(Time(10));
        // The periodic timer falls due again. Its mark keeps the time 10.
        let _ = timers.expire(Time(20));
        assert_eq!(timers.take_fired(process), Ok(Some(fast)));
        assert_eq!(timers.take_fired(process), Ok(Some(slow)));
    }

    #[test]
    fn one_mark_is_taken_and_the_others_stay() {
        let (_, mut timers, process) = started();
        let first = timers.once(process, Time(0), 1).unwrap();
        let second = timers.once(process, Time(0), 2).unwrap();
        let every = timers.every(process, Time(0), 2).unwrap();
        assert_eq!(timers.take(second), Ok(false));
        let _ = timers.expire(Time(2));
        assert_eq!(timers.take(second), Ok(true));
        assert_eq!(timers.take(second), Err(Error::Stale));
        assert_eq!(timers.take(every), Ok(true));
        assert_eq!(timers.take(every), Ok(false));
        assert_eq!(timers.take_fired(process), Ok(Some(first)));
        assert_eq!(timers.take_fired(process), Ok(None));
    }

    #[test]
    fn zero_delay_and_zero_period() {
        let (_, mut timers, process) = started();
        assert_eq!(timers.every(process, Time(5), 0), Err(Error::Invalid));
        let id = timers.once(process, Time(5), 0).unwrap();
        let _ = timers.expire(Time(5));
        assert_eq!(timers.take_fired(process), Ok(Some(id)));
    }

    #[test]
    fn the_end_of_the_clock() {
        let (_, mut timers, process) = started();
        let near = Time(u64::MAX - 6);
        let once = timers.once(process, near, u64::MAX).unwrap();
        assert_eq!(timers.next_deadline(), Some(Time(u64::MAX)));
        let periodic = timers.every(process, near, 3).unwrap();
        let _ = timers.expire(Time(u64::MAX - 3));
        assert_eq!(timers.take_fired(process), Ok(Some(periodic)));
        // The next time of its phase is the last millisecond.
        assert_eq!(timers.next_deadline(), Some(Time(u64::MAX)));
        let _ = timers.expire(Time(u64::MAX));
        assert_eq!(timers.next_deadline(), None);
        assert!(timers.expire(Time(u64::MAX)).is_empty());
        assert_eq!(timers.take_fired(process), Ok(Some(once)));
        assert_eq!(timers.take_fired(process), Ok(Some(periodic)));
        assert_eq!(timers.take_fired(process), Ok(None));
        assert_eq!(timers.cancel(periodic), Err(Error::Stale));
    }

    #[test]
    fn phase_arithmetic_does_not_overflow() {
        assert_eq!(following_due(Time(0), 1, Time(u64::MAX)), None);
        assert_eq!(following_due(Time(1), u64::MAX, Time(1)), None);
        assert_eq!(following_due(Time(3), 0, Time(9)), None);
        assert_eq!(following_due(Time(3), 4, Time(11)), Some(Time(15)));
    }

    #[test]
    fn the_table_is_bounded() {
        let (_, mut timers, process) = started();
        for _ in 0..TIMERS {
            timers.once(process, Time(0), 1).unwrap();
        }
        assert_eq!(timers.once(process, Time(0), 1), Err(Error::Limit));
        assert_eq!(timers.every(process, Time(0), 1), Err(Error::Limit));
    }

    #[test]
    fn nothing_of_a_dead_process_reaches_its_replacement() {
        let (mut generations, mut timers, old) = started();
        let id = timers.every(old, Time(0), 10).unwrap();
        let new = generations.issue(Slot::Foreground);
        assert_eq!(timers.start(new), Err(Error::Busy));
        assert_eq!(timers.close_all(new), Err(Error::Stale));
        assert_eq!(timers.close_all(old), Ok(()));
        assert_eq!(timers.next_deadline(), None);
        timers.start(new).unwrap();
        let replacement = timers.once(new, Time(0), 10).unwrap();
        assert_eq!(timers.once(old, Time(0), 1), Err(Error::Stale));
        assert_eq!(timers.every(old, Time(0), 1), Err(Error::Stale));
        assert_eq!(timers.cancel(id), Err(Error::Stale));
        assert_eq!(timers.take_fired(old), Err(Error::Stale));
        assert_eq!(timers.close_all(old), Err(Error::Stale));
        let _ = timers.expire(Time(10));
        assert_eq!(timers.take_fired(new), Ok(Some(replacement)));
    }
}
