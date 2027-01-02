//! The owner of processes: what one task does with the processes it holds
//! (`DESIGN.md`).
//!
//! Each task that runs processes has one [`Owner`]. It carries out the orders
//! of the supervisor, gives the processes their turns and says what to tell the
//! supervisor, which [`report`] does on the other side. One owner does one
//! thing with a process at a time, so no order can come in the middle of a
//! slice.

use core::ops::ControlFlow;

use zeniba_core::supervisor::{Cause, Order, Orders, Slice, Supervisor};
use zeniba_core::turns::{self, Next, Turns};
use zeniba_core::{Closed, Ipc, ProcessId, Slot, Time};
use zeniba_draw::frame::Frame;
use zeniba_py::Value;

use crate::runner::{Platform, Runner, Turn};

/// What the task shares with the rest of the system. `Ipc` is not here: each
/// runner takes its lock through [`Platform::ipc`], for a moment at a time.
pub trait Shared {
    /// A clock of microseconds that starts with the [`Time`] of
    /// [`Platform::ipc`].
    fn clock_us(&mut self) -> u64;
    /// TLS or a job waits for this core.
    fn others_wait(&mut self) -> bool;
}

fn time(us: u64) -> Time {
    Time(us / 1000)
}

/// What the owner tells the supervisor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Report {
    Loaded(ProcessId),
    Failing(ProcessId, Cause),
    Finished(ProcessId, Result<(), Cause>),
    /// Only for the foreground process, as only it can be "not responding".
    /// The `Time` is that of the slice.
    Slice(ProcessId, Slice, Time),
    Exited(ProcessId),
    Dropped(ProcessId),
}

/// What [`Owner::turn`] did.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Did {
    /// A slice of a process, and what to tell of it.
    Ran(Option<Report>),
    /// Nothing can run. Sleep until then, or until an order, a wake-up or a
    /// result comes. Later than `wake_us` never.
    Rest { until_us: Option<u64> },
}

struct Held<'m, P> {
    runner: Runner<'m, P>,
    /// It has something to do.
    ready: bool,
    paused: bool,
    /// It writes its traceback or runs `on_exit`, which no pause stops.
    ending: bool,
    /// `Exited` has been said, or the time of `Exit` has come. Nothing runs it
    /// again: only `Drop` is to come.
    over: bool,
    /// From then on it gets no turn: the time of `Order::Exit`.
    until: Option<Time>,
}

impl<P: Platform> Held<'_, P> {
    /// Whether it gets a turn. A program with a `Frame` object gets none while
    /// the frame is away, so that its calls to draw never wait. One that ends
    /// runs all the same.
    fn runs(&mut self) -> bool {
        !self.over && self.ready && (self.ending || (!self.paused && !self.runner.held_back()))
    }
}

/// What the owner of the foreground tells who keeps the frame of the screen.
pub enum FrameOut {
    /// The process has called `draw.frame` and wants the frame, now and each
    /// time that it has been away.
    Want(ProcessId),
    /// The frame of this process, to be shown.
    Lend(ProcessId, Frame<'static>),
    /// The frame of a process that has ended.
    Free(Frame<'static>),
}

/// The processes of one task, `N` at most.
pub struct Owner<'m, P, const N: usize> {
    held: [Option<Held<'m, P>>; N],
    turns: Turns<N>,
    /// A frame that has been taken from a process and not from here.
    out: Option<FrameOut>,
}

impl<'m, P: Platform, const N: usize> Owner<'m, P, N> {
    pub const fn new() -> Self {
        Self {
            held: [const { None }; N],
            turns: Turns::new(),
            out: None,
        }
    }

    /// Takes the process that was made for `Order::Load`. Its load runs in its
    /// turns. Gives it back if there is no room, which the slots of the
    /// supervisor rule out.
    // The process comes back by value, and there is no allocator to box it.
    #[allow(clippy::result_large_err, reason = "no allocator")]
    pub fn take(&mut self, runner: Runner<'m, P>) -> Result<(), Runner<'m, P>> {
        let Some(free) = self.held.iter_mut().find(|held| held.is_none()) else {
            return Err(runner);
        };
        *free = Some(Held {
            runner,
            ready: true,
            paused: false,
            ending: false,
            over: false,
            until: None,
        });
        Ok(())
    }

    /// Every process that it holds.
    pub fn runners(&mut self) -> impl Iterator<Item = &mut Runner<'m, P>> {
        self.held.iter_mut().flatten().map(|held| &mut held.runner)
    }

    /// The process of `id`, to call into it. [`Self::wake`] it then.
    pub fn runner(&mut self, id: ProcessId) -> Option<&mut Runner<'m, P>> {
        self.held_mut(id).map(|held| &mut held.runner)
    }

    /// Carries out an order about one of the processes. Other orders change
    /// nothing. `Order::Load` is the task's own, as it makes the process; if it
    /// cannot, it reports `Finished` with the cause.
    ///
    /// `Order::Drop` takes the runner away with all it holds: handles, leases
    /// and transfers are given back before the task sends `Dropped` on. The
    /// frame comes out of [`Self::frame_out`], after this and after
    /// `Order::Pause`.
    pub fn order(&mut self, order: Order, shared: &mut impl Shared) -> Option<Report> {
        match order {
            Order::Pause(id) => {
                let held = self.held_mut(id)?;
                held.paused = true;
                if let Some(frame) = held.runner.take_frame() {
                    self.out = Some(FrameOut::Lend(id, frame));
                }
            }
            Order::Resume(id) => self.held_mut(id)?.paused = false,
            Order::Exit(id, until) => {
                let late = time(shared.clock_us()) >= until;
                let exits = self.held_mut(id).is_some_and(|held| {
                    let exits = !late && held.runner.exit();
                    held.ready = exits;
                    held.ending = exits;
                    held.over = !exits;
                    held.until = Some(until);
                    exits
                });
                return (!exits).then_some(Report::Exited(id));
            }
            // Also of a process that was never made.
            Order::Drop(id) => {
                self.release(id);
                return Some(Report::Dropped(id));
            }
            _ => {}
        }
        None
    }

    /// The one way that a runner leaves the owner, which takes its frame out
    /// first: nothing else could get it back.
    fn release(&mut self, id: ProcessId) {
        // A frame of it that is on its way out is for nobody now.
        self.out = match self.out.take() {
            Some(FrameOut::Lend(of, frame)) if of == id => Some(FrameOut::Free(frame)),
            out => out,
        };
        for held in &mut self.held {
            if let Some(ended) = held
                && ended.runner.id() == id
            {
                if let Some(frame) = ended.runner.take_frame() {
                    self.out = Some(FrameOut::Free(frame));
                }
                *held = None;
            }
        }
    }

    /// The frame has come to the process `id`. Gives it back if there is no
    /// such process, or one that runs no more.
    pub fn give_frame(
        &mut self,
        id: ProcessId,
        frame: Frame<'static>,
    ) -> Result<(), Frame<'static>> {
        match self.held_mut(id) {
            Some(held) if !held.over => {
                held.runner.give_frame(frame);
                held.ready = true;
                Ok(())
            }
            _ => Err(frame),
        }
    }

    /// What is to be said about the frame, until it gives `None`. Ask after
    /// the orders and after each turn. What cannot be passed on goes back with
    /// [`Self::frame_unsent`], and comes again.
    pub fn frame_out(&mut self) -> Option<FrameOut> {
        if let Some(out) = self.out.take() {
            return Some(out);
        }
        for held in self.held.iter_mut().flatten() {
            let id = held.runner.id();
            if let Some(frame) = held.runner.presented() {
                return Some(FrameOut::Lend(id, frame));
            }
            if held.runner.wants_frame() {
                return Some(FrameOut::Want(id));
            }
        }
        None
    }

    /// `out` was not passed on. A want stays with its process, and `self.out`
    /// only ever holds the frame itself.
    pub fn frame_unsent(&mut self, out: FrameOut) {
        match out {
            FrameOut::Want(id) => {
                if let Some(held) = self.held_mut(id) {
                    held.runner.still_wants_frame();
                }
            }
            out => self.out = Some(out),
        }
    }

    /// Something has happened for the process in `slot`: a timer, a message or
    /// a result. It gets a turn to see what.
    pub fn wake(&mut self, slot: Slot) {
        for held in self.held.iter_mut().flatten() {
            if held.runner.id().slot() == slot {
                held.ready = true;
            }
        }
    }

    /// Gives the result of an operation to its process, as [`Runner::deliver`].
    pub fn deliver(&mut self, id: ProcessId, operation: u32, value: Value, now: Time) -> bool {
        let Some(held) = self.held_mut(id).filter(|held| !held.over) else {
            return false;
        };
        let taken = held.runner.deliver(operation, value, now);
        held.ready |= taken;
        taken
    }

    /// Gives the process whose turn it is a slice. `wake_us` is the earliest
    /// deadline that the task of this owner sees to itself, such as that of
    /// `Ipc` when it calls `expire`. With one that another task sees to, its
    /// core would spin until that task has dealt with it.
    pub fn turn(&mut self, shared: &mut impl Shared, wake_us: Option<u64>) -> Did {
        let now = shared.clock_us();
        let mut load_us: Option<u64> = None;
        for held in self.held.iter_mut().flatten().filter(|held| !held.over) {
            // `on_exit` has had its time, and the supervisor's `Drop` is due.
            if held.until.is_some_and(|until| time(now) >= until) {
                held.over = true;
                continue;
            }
            // A load that the drive does not answer has to be given up.
            if let Some(end) = held.runner.load_deadline() {
                let end = turns::micros(end);
                if now >= end {
                    held.ready = true;
                } else {
                    load_us = Some(load_us.map_or(end, |other| other.min(end)));
                }
            }
        }
        let ready = core::array::from_fn(|at| {
            self.held
                .get_mut(at)
                .and_then(Option::as_mut)
                .is_some_and(Held::runs)
        });
        let at = match self.turns.next(ready, now, wake_us, load_us) {
            Next::Run(at) => at,
            Next::Rest { until_us } => return Did::Rest { until_us },
        };
        let Some(Some(held)) = self.held.get_mut(at) else {
            return Did::Rest { until_us: wake_us };
        };
        let runner = &mut held.runner;
        let mut alive = false;
        // The only place that runs a process.
        let turn = turns::slice(
            || shared.clock_us(),
            |units| {
                let turn = runner.slice(units);
                alive |= turn == Turn::Ran(Slice::Alive);
                match turn {
                    Turn::Ran(_) if runner.used_its_fuel() => ControlFlow::Continue(()),
                    _ => ControlFlow::Break(turn),
                }
            },
        );
        let polls = runner.polls();
        let (others_wait, now) = (shared.others_wait(), shared.clock_us());
        self.turns.ran(at, polls, others_wait, now);
        let sliced = time(now);

        let id = runner.id();
        let slice = |alive| {
            let slice = match alive {
                true => Slice::Alive,
                false => Slice::Busy,
            };
            (id.slot() == Slot::Foreground).then_some(Report::Slice(id, slice, sliced))
        };
        let report = match turn {
            None | Some(Turn::Ran(_)) => slice(alive),
            Some(Turn::Waits) => {
                held.ready = false;
                slice(true)
            }
            Some(Turn::Loaded) => Some(Report::Loaded(id)),
            Some(Turn::Failing(cause)) => {
                held.ending = true;
                Some(Report::Failing(id, cause))
            }
            Some(Turn::Finished(outcome)) => {
                held.ready = false;
                held.ending = false;
                Some(Report::Finished(id, outcome))
            }
            Some(Turn::Exited) => {
                held.over = true;
                Some(Report::Exited(id))
            }
        };
        Did::Ran(report)
    }

    fn held_mut(&mut self, id: ProcessId) -> Option<&mut Held<'m, P>> {
        self.held
            .iter_mut()
            .flatten()
            .find(|held| held.runner.id() == id)
    }
}

impl<P: Platform, const N: usize> Default for Owner<'_, P, N> {
    fn default() -> Self {
        Self::new()
    }
}

/// Tells the supervisor what an owner reports. A report about a process that
/// has gone changes nothing. After `Dropped` the caller releases the results of
/// [`Closed`] and wakes its processes, before it carries out the orders.
pub fn report(
    supervisor: &mut Supervisor,
    ipc: &mut Ipc<'_>,
    report: Report,
    now: Time,
) -> (Orders, Option<Closed>) {
    let orders = match report {
        Report::Loaded(id) => supervisor.loaded(id),
        Report::Failing(id, cause) => supervisor.failing(id, cause, now),
        Report::Finished(id, outcome) => supervisor.finished(id, outcome, now),
        Report::Slice(id, slice, at) => supervisor.slice(id, slice, at),
        Report::Exited(id) => supervisor.exited(id),
        Report::Dropped(id) => match supervisor.dropped(ipc, id) {
            Ok((closed, orders)) => return (orders, Some(closed)),
            Err(error) => Err(error),
        },
    };
    (orders.unwrap_or_default(), None)
}

/// Who carries out an order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum To {
    /// The task of the foreground process and the REPL, on core 0.
    Front,
    /// The task of the background processes, on core 1.
    Back,
    /// The owner of the supervisor: pages and notices for the display.
    Screen,
}

pub fn to(order: Order) -> To {
    let slot = match order {
        Order::Load { process, .. } => process.slot(),
        Order::Pause(id) | Order::Resume(id) | Order::Exit(id, _) | Order::Drop(id) => id.slot(),
        Order::ShowError { .. }
        | Order::ShowNotResponding { .. }
        | Order::WithdrawError
        | Order::WithdrawNotResponding
        | Order::NoticeFailed { .. }
        | Order::NoticeGivenUp { .. } => return To::Screen,
    };
    match slot {
        Slot::Foreground | Slot::Repl => To::Front,
        Slot::Background0 | Slot::Background1 => To::Back,
    }
}

#[cfg(test)]
mod tests;
