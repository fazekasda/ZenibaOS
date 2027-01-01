//! Long library work that a process waits for (`DESIGN.md`).
//!
//! A job gets the whole process: the owner moves it into the [`Worker`] and
//! gets it back with the end of the job. Nothing else can run the process or
//! free its arena meanwhile, because nothing else has it. [`Custody`] is the
//! owner's side: what to do with an order about a process that is away.

use crate::id::{PROCESSES, ProcessId};
use crate::supervisor::{ON_EXIT_MS, Order};
use crate::turns::Fuel;
use crate::{Completion, Error, OpId, Time};

/// What a step of a job says.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Step {
    More,
    /// The result of the operation that the process waits for.
    Done(Completion),
}

/// Work on a process, in steps.
pub trait Job<P> {
    /// Does about `units` of work, which is meant to take
    /// [`crate::turns::CHUNK_US`]. What a unit is, the job chooses: a step gets
    /// 16 to 200 of them, as its earlier steps took, and 16 in the first one
    /// and after a pause.
    fn step(&mut self, process: &mut P, units: u32) -> Step;

    /// The job is cancelled. `true` once nothing it started still uses the
    /// memory of the process, such as a transfer of the hardware. It is asked
    /// again until then.
    fn stop(&mut self, process: &mut P) -> bool;
}

/// A process that comes back from the worker.
#[derive(Debug, PartialEq, Eq)]
pub struct Back<P> {
    pub op: OpId,
    pub process: P,
    /// `None` for a job that was cancelled.
    pub result: Option<Completion>,
}

struct Entry<P, J> {
    op: OpId,
    process: P,
    job: J,
    /// Learned from the steps of this job alone.
    fuel: Fuel,
    started: bool,
    cancelled: bool,
    held: bool,
}

/// The jobs that wait for the one worker, oldest first. A process has one job
/// at most, so there is always room.
pub struct Worker<P, J> {
    queue: [Option<Entry<P, J>>; PROCESSES],
}

impl<P, J: Job<P>> Worker<P, J> {
    pub const fn new() -> Self {
        Self {
            queue: [const { None }; PROCESSES],
        }
    }

    /// Takes a job and its process. Gives both back if [`PROCESSES`] jobs are
    /// here.
    pub fn start(&mut self, op: OpId, process: P, job: J, held: bool) -> Result<(), (P, J)> {
        let Some(free) = self.queue.iter_mut().find(|entry| entry.is_none()) else {
            return Err((process, job));
        };
        *free = Some(Entry {
            op,
            process,
            job,
            fuel: Fuel::new(),
            started: false,
            cancelled: false,
            held,
        });
        Ok(())
    }

    /// Ends the job of `op`. A job that has not started gives its process back
    /// at once. One that has is asked to stop by the next steps. An `op` that
    /// has no job here, because it just ended, changes nothing.
    pub fn cancel(&mut self, op: OpId) -> Option<Back<P>> {
        let at = self.find(op)?;
        let entry = self.queue.get_mut(at)?.as_mut()?;
        entry.cancelled = true;
        if entry.started {
            return None;
        }
        self.remove(at, None)
    }

    /// A held job takes no step until it is released: its process is paused.
    pub fn hold(&mut self, op: OpId, held: bool) {
        let at = self.find(op);
        if let Some(Some(entry)) = at.and_then(|at| self.queue.get_mut(at)) {
            // A speed from before the rest says nothing about the step now.
            if entry.held && !held {
                entry.fuel = Fuel::new();
            }
            entry.held = held;
        }
    }

    /// Whether [`Self::step`] has something to do.
    pub fn waits(&self) -> bool {
        self.due().is_some()
    }

    /// One step: of a cancelled job if there is one, else of the oldest job
    /// that is not held. Gives the process back when the job is over.
    /// `clock_us` says what the step took.
    pub fn step(&mut self, mut clock_us: impl FnMut() -> u64) -> Option<Back<P>> {
        let at = self.due()?;
        let entry = self.queue.get_mut(at)?.as_mut()?;
        entry.started = true;
        let result = if entry.cancelled {
            entry.job.stop(&mut entry.process).then_some(None)
        } else {
            let before = clock_us();
            match entry.job.step(&mut entry.process, entry.fuel.units()) {
                Step::More => {
                    entry.fuel.learn(clock_us().wrapping_sub(before));
                    None
                }
                Step::Done(result) => Some(Some(result)),
            }
        };
        self.remove(at, result?)
    }

    fn due(&self) -> Option<usize> {
        let entries = || self.queue.iter().map(Option::as_ref);
        entries()
            .position(|entry| entry.is_some_and(|entry| entry.cancelled))
            .or_else(|| entries().position(|entry| entry.is_some_and(|entry| !entry.held)))
    }

    fn find(&self, op: OpId) -> Option<usize> {
        self.queue
            .iter()
            .position(|entry| entry.as_ref().is_some_and(|entry| entry.op == op))
    }

    fn remove(&mut self, at: usize, result: Option<Completion>) -> Option<Back<P>> {
        let rest = self.queue.get_mut(at..)?;
        let entry = rest.first_mut()?.take()?;
        rest.rotate_left(1);
        Some(Back {
            op: entry.op,
            process: entry.process,
            result,
        })
    }
}

impl<P, J: Job<P>> Default for Worker<P, J> {
    fn default() -> Self {
        Self::new()
    }
}

/// How the owner carries out an order while it may not have the process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Do {
    /// The process is here, or the order is not about one: carry it out.
    Now,
    /// Nothing now. [`Custody::returned`] says what is left to do.
    Later,
    /// Send the worker [`Worker::cancel`].
    Cancel(OpId),
    /// Send the worker [`Worker::hold`] with `true`.
    Hold(OpId),
    /// Send the worker [`Worker::hold`] with `false`.
    Release(OpId),
}

/// What is left to do when a process has come back.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Then {
    /// Give this result to the operation that the process waits for, and
    /// release what it refers to if the operation has gone.
    Result(Completion),
    /// Carry out `Order::Exit`.
    Exit,
    /// Nothing: the time for `on_exit` is over and `Order::Drop` is coming.
    AwaitDrop,
    /// Carry out `Order::Drop`.
    Drop,
}

/// What a job that ended without a result gives the process. Only an order
/// cancels a job, and then the result is not given.
const LOST: Completion = Completion {
    status: Err(Error::Stale),
    words: [0; 2],
};

/// A process that has come back from the worker.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Returned {
    pub then: Then,
    /// A page covers its screen, so it gets no turn until `Order::Resume`.
    pub paused: bool,
}

#[derive(Clone, Copy)]
enum Owed {
    Nothing,
    /// `on_exit`, if the process is back before this time.
    Exit(Time),
    Drop,
}

#[derive(Clone, Copy)]
struct Away {
    op: OpId,
    owed: Owed,
}

/// Which processes the owner has lent to the worker, and which are paused. It
/// sees every order about its processes, also while they are at home.
#[derive(Default)]
pub struct Custody {
    away: [Option<Away>; PROCESSES],
    paused: [Option<ProcessId>; PROCESSES],
}

impl Custody {
    pub const fn new() -> Self {
        Self {
            away: [None; PROCESSES],
            paused: [None; PROCESSES],
        }
    }

    /// The owner moves the process of `op` into the worker now. Says whether
    /// its job starts held, as the process is paused. `Busy` while the process
    /// is there already.
    pub fn lend(&mut self, op: OpId) -> Result<bool, Error> {
        let place = op.process().slot().of_mut(&mut self.away);
        if place.is_some() {
            return Err(Error::Busy);
        }
        *place = Some(Away {
            op,
            owed: Owed::Nothing,
        });
        Ok(self.paused(op.process()))
    }

    fn paused(&self, process: ProcessId) -> bool {
        *process.slot().of(&self.paused) == Some(process)
    }

    /// The operation whose job has the process.
    pub fn away(&self, process: ProcessId) -> Option<OpId> {
        let away = (*process.slot().of(&self.away))?;
        (away.op.process() == process).then_some(away.op)
    }

    /// What to do with an order of the supervisor, which the owner has at
    /// `now`.
    pub fn order(&mut self, order: Order, now: Time) -> Do {
        let (id, owed) = match order {
            Order::Pause(id) | Order::Resume(id) => (id, Owed::Nothing),
            Order::Exit(id) => {
                let until = Time(now.0.saturating_add(ON_EXIT_MS));
                (id, Owed::Exit(until))
            }
            Order::Drop(id) => (id, Owed::Drop),
            _ => return Do::Now,
        };
        // `Exit` and `Drop` end a pause too. A second `Exit` keeps the time of
        // the first.
        let paused = id.slot().of_mut(&mut self.paused);
        match order {
            Order::Pause(_) => *paused = Some(id),
            _ if *paused == Some(id) => *paused = None,
            _ => {}
        }
        let place = id.slot().of_mut(&mut self.away).as_mut();
        let Some(away) = place.filter(|away| away.op.process() == id) else {
            return Do::Now;
        };
        match order {
            Order::Pause(_) => Do::Hold(away.op),
            Order::Resume(_) => Do::Release(away.op),
            _ => {
                let cancelled = !matches!(away.owed, Owed::Nothing);
                // A drop takes the place of an `on_exit` that has no time left.
                if !matches!(away.owed, Owed::Drop)
                    && !matches!((away.owed, owed), (Owed::Exit(_), Owed::Exit(_)))
                {
                    away.owed = owed;
                }
                match cancelled {
                    true => Do::Later,
                    false => Do::Cancel(away.op),
                }
            }
        }
    }

    /// The worker has given the process of `op` back at `now`, with the result
    /// of [`Back`]. `None` for a process that was not lent for it.
    pub fn returned(
        &mut self,
        op: OpId,
        result: Option<Completion>,
        now: Time,
    ) -> Option<Returned> {
        let place = op.process().slot().of_mut(&mut self.away);
        let away = place.filter(|away| away.op == op)?;
        *place = None;
        let then = match away.owed {
            Owed::Nothing => Then::Result(result.unwrap_or(LOST)),
            Owed::Exit(until) if now < until => Then::Exit,
            Owed::Exit(_) => Then::AwaitDrop,
            Owed::Drop => Then::Drop,
        };
        Some(Returned {
            then,
            paused: self.paused(op.process()),
        })
    }
}

#[cfg(test)]
mod tests;
