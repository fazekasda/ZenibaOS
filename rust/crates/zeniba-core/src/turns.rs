//! Whose turn it is on the core of the background processes, and how long a
//! turn is.
//!
//! A slice is the turn of one process. The owner runs it as chunks of fuel and
//! reads a clock of microseconds between them, so that slow code does not make
//! a slice long. [`Turns`] says who runs next and when the core is left to the
//! work below it.

use core::ops::ControlFlow;

use crate::Time;

/// A slice is over by then, unless code gets more than ten times slower in the
/// middle of it.
pub const SLICE_US: u64 = 5_000;
/// What one chunk of fuel is meant to take.
pub const CHUNK_US: u64 = 250;
/// No chunk starts once the slice has run this long, however fast the code.
pub const LAST_START_US: u64 = SLICE_US - SLOWDOWN * CHUNK_US - CLOCK_MARGIN_US;
/// How much slower than the chunk before a chunk may get, and the slice still
/// ends in [`SLICE_US`].
const SLOWDOWN: u64 = 10;
/// For a clock that counts whole microseconds.
const CLOCK_MARGIN_US: u64 = 100;
/// How long the processes leave the core after a slice while something below
/// them waits for it.
pub const GIVE_WAY_US: u64 = 5_000;
/// How long a process that can only look again waits before it does.
pub const POLL_PAUSE_US: u64 = 1_000;
/// Chunks of one slice at most, which ends a slice when the clock stands still.
const CHUNKS: u32 = 1024;

/// 16 units take [`CHUNK_US`] of code that takes 15 µs for a unit.
const FUEL_MIN: u32 = 16;
/// A last chunk of this many units that take under 13 µs each ends the slice in
/// [`SLICE_US`], however fast the code was before.
const FUEL_MAX: u32 = 200;

/// The fuel of a chunk, learned from what the last chunks took.
#[derive(Clone, Copy, Debug)]
pub struct Fuel(u32);

impl Fuel {
    /// The fewest units there are, because nothing says yet how fast the code
    /// is.
    pub const fn new() -> Self {
        Self(FUEL_MIN)
    }

    pub const fn units(self) -> u32 {
        self.0
    }

    /// A chunk used all its fuel and took `took_us`. The fuel goes down at once
    /// and up by a factor of two at most.
    pub fn learn(&mut self, took_us: u64) {
        let meant = u64::from(self.0).saturating_mul(CHUNK_US) / took_us.max(1);
        let most = u64::from(self.0).saturating_mul(2);
        let next = u32::try_from(meant.min(most)).unwrap_or(FUEL_MAX);
        self.0 = next.clamp(FUEL_MIN, FUEL_MAX);
    }
}

impl Default for Fuel {
    fn default() -> Self {
        Self::new()
    }
}

/// Runs one slice. `run` runs the process for the fuel that it is given and
/// says `Continue` if that was used up and the process can go on, or `Break`
/// with why it stopped, which is returned.
///
/// The first chunk has the fewest units, whatever the slice before learned: a
/// speed from before a rest or a pause says nothing about the code now.
pub fn slice<T>(
    mut clock_us: impl FnMut() -> u64,
    mut run: impl FnMut(u32) -> ControlFlow<T>,
) -> Option<T> {
    let mut fuel = Fuel::new();
    let start = clock_us();
    let mut before = start;
    for _ in 0..CHUNKS {
        let units = fuel.units();
        if let ControlFlow::Break(why) = run(units) {
            return Some(why);
        }
        let after = clock_us();
        let took = after.wrapping_sub(before);
        fuel.learn(took);
        // The next chunk at the speed of this one, and then ten times slower.
        let next = took.saturating_mul(u64::from(fuel.units())) / u64::from(units.max(1));
        let elapsed = after.wrapping_sub(start);
        let worst = elapsed.saturating_add(next.saturating_mul(SLOWDOWN));
        if elapsed >= LAST_START_US || worst > SLICE_US - CLOCK_MARGIN_US {
            break;
        }
        before = after;
    }
    None
}

/// A deadline on the clock of microseconds, which starts with that of [`Time`].
pub const fn micros(time: Time) -> u64 {
    time.0.saturating_mul(1_000)
}

/// What the task of the processes does now.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Next {
    /// A slice of the process with this index.
    Run(usize),
    /// Sleep, and leave the core to the work below. `None` until something
    /// wakes the task.
    Rest { until_us: Option<u64> },
}

/// The turns of `N` processes that share a task, round and round.
#[derive(Clone, Copy, Debug)]
pub struct Turns<const N: usize> {
    /// Who ran last.
    last: usize,
    /// Before this a process does not run again.
    not_before: [u64; N],
    /// Before this nobody runs.
    give_way_until: u64,
}

impl<const N: usize> Turns<N> {
    pub const fn new() -> Self {
        Self {
            last: N.saturating_sub(1),
            not_before: [0; N],
            give_way_until: 0,
        }
    }

    /// `ready` says which processes have something to do.
    ///
    /// `wake_us` is the earliest deadline that the task sees to itself without a
    /// slice, such as that of `Ipc` when it calls `expire`, and none that another
    /// task sees to. It ends a rest also while the task gives way, and the task
    /// sees to what is due before it asks again. `load_us` is the earliest
    /// deadline of a load of a process, which only a slice can see to: one that
    /// is due makes its process ready, and it waits for the end of giving way.
    pub fn next(
        &self,
        ready: [bool; N],
        now_us: u64,
        wake_us: Option<u64>,
        load_us: Option<u64>,
    ) -> Next {
        if now_us < self.give_way_until {
            return Next::Rest {
                until_us: Some(
                    wake_us.map_or(self.give_way_until, |wake| wake.min(self.give_way_until)),
                ),
            };
        }
        let after = self.last.saturating_add(1);
        let load_us = load_us.filter(|&load| load > now_us);
        let mut until_us = [wake_us, load_us].into_iter().flatten().min();
        for at in (after..N).chain(0..after.min(N)) {
            let (Some(true), Some(&from)) = (ready.get(at), self.not_before.get(at)) else {
                continue;
            };
            if now_us >= from {
                return Next::Run(at);
            }
            until_us = Some(until_us.map_or(from, |other| other.min(from)));
        }
        Next::Rest { until_us }
    }

    /// The process `at` has had its slice, which ended at `now_us`. `polls`: it
    /// waits for something that only a later slice can see. `others_wait`: TLS
    /// or a job waits for this core.
    pub fn ran(&mut self, at: usize, polls: bool, others_wait: bool, now_us: u64) {
        if let Some(from) = self.not_before.get_mut(at) {
            self.last = at;
            *from = match polls {
                true => now_us.saturating_add(POLL_PAUSE_US),
                false => 0,
            };
        }
        if others_wait {
            self.give_way_until = now_us.saturating_add(GIVE_WAY_US);
        }
    }
}

impl<const N: usize> Default for Turns<N> {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests;
