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
/// No chunk starts once the slice has run this long. A chunk ten times slower
/// than meant then still ends the slice in [`SLICE_US`], with room for a clock
/// that counts whole microseconds.
pub const LAST_START_US: u64 = SLICE_US - 10 * CHUNK_US - 100;
/// How long the processes leave the core after a slice while something below
/// them waits for it.
pub const GIVE_WAY_US: u64 = 5_000;
/// How long a process that can only look again waits before it does.
pub const POLL_PAUSE_US: u64 = 1_000;
/// Chunks of one slice at most, which ends a slice when the clock stands still.
const CHUNKS: u32 = 512;

const FUEL_MIN: u32 = 32;
/// Small, so that the last chunk of a slice stays short however much slower the
/// code has become.
const FUEL_MAX: u32 = 256;

/// The fuel of a chunk, learned from what the last chunks took.
#[derive(Clone, Copy, Debug)]
pub struct Fuel(u32);

impl Fuel {
    pub const fn new() -> Self {
        Self(FUEL_MAX)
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
pub fn slice<T>(
    fuel: &mut Fuel,
    mut clock_us: impl FnMut() -> u64,
    mut run: impl FnMut(u32) -> ControlFlow<T>,
) -> Option<T> {
    let start = clock_us();
    let mut before = start;
    for _ in 0..CHUNKS {
        if let ControlFlow::Break(why) = run(fuel.units()) {
            return Some(why);
        }
        let after = clock_us();
        fuel.learn(after.wrapping_sub(before));
        if after.wrapping_sub(start) >= LAST_START_US {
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

    /// `ready` says which processes have something to do. `wake_us` is the
    /// earliest deadline of the supervisor, of `Ipc` and of a load, which the
    /// task has to see to while it rests, also while it gives way. It sees to
    /// what is due before it asks again.
    pub fn next(&self, ready: [bool; N], now_us: u64, wake_us: Option<u64>) -> Next {
        if now_us < self.give_way_until {
            return Next::Rest {
                until_us: Some(
                    wake_us.map_or(self.give_way_until, |wake| wake.min(self.give_way_until)),
                ),
            };
        }
        let after = self.last.saturating_add(1);
        let mut until_us = wake_us;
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
