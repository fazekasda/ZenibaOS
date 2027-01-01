//! The lives of processes. Every input is a call, and it answers with a short
//! list of [`Order`]s that the owner carries out. `DESIGN.md` has the rules.
//!
//! An input about a process that has ended gets `Stale`. One that comes too
//! late for the state of its process changes nothing, because such races are
//! normal. [`Supervisor::dropped`] alone refuses that, since it closes things.

use crate::id::{Generations, PROCESSES, ProcessId, Slot, following};
use crate::ipc::{Closed, Ipc};
use crate::{Error, Time};

/// The arena of the REPL. It is always kept free for it.
pub const REPL_ARENA_KB: u32 = 512;
/// How long a process has to end after it was asked to.
pub const ON_EXIT_MS: u64 = 500;
/// How long the foreground process may compute without a sign of life.
pub const NOT_RESPONDING_MS: u64 = 5_000;
/// Failures within [`FAILURE_WINDOW_MS`] after which the system no longer
/// starts an app by itself.
pub const FAILURES: usize = 3;
pub const FAILURE_WINDOW_MS: u64 = 600_000;
/// Apps whose failures are remembered.
pub const APPS_REMEMBERED: usize = 8;
/// Orders that one input can give at most: one for each slot.
pub const ORDERS: usize = PROCESSES;

/// Names an app. The owner gives the numbers out, the same app the same one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct App(pub u32);

/// Where an app is started.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Place {
    Foreground,
    /// Either of the two background slots.
    Background,
}

/// Who asked for a start.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Starter {
    Wearer,
    /// The system by itself, such as at boot.
    System,
}

/// Why a process failed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cause {
    /// An exception that it did not catch.
    Exception,
    /// A `MemoryError` that it did not catch.
    ArenaFull,
    /// The source or `.mpy` file did not load.
    Broken,
    /// Its arena could not be made.
    NoArena,
    /// It did not respond and the wearer stopped it.
    NotResponding,
}

/// Why a process ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    /// Its program ended, or it raised `SystemExit`.
    Exited,
    Home,
    /// Another app took the foreground.
    Replaced,
    /// The process list, or the system, asked for it.
    Stopped,
    Failed(Cause),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    Empty,
    /// The owner loads it.
    Starting,
    Running,
    /// A system page covers the screen.
    Paused,
    /// `on_exit` runs.
    Stopping,
    /// Waits for [`Supervisor::dropped`].
    Ending,
}

/// What a slice of a process showed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slice {
    /// It called `present`, took an event or waits.
    Alive,
    /// It only computed.
    Busy,
}

/// The wearer's answer to a page.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Answer {
    Restart,
    Close,
    Wait,
    Stop,
}

/// Why a start was refused. Nothing has changed then.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    /// No slot is free.
    Busy,
    /// The app asks for `asked_kb` and `free_kb` are free.
    Memory { asked_kb: u32, free_kb: u32 },
    /// It failed too often to be started by the system.
    Failures,
    /// An arena of no size.
    Invalid,
    /// The page that was answered is not up any more.
    Stale,
}

/// What the owner has to do.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Order {
    /// Make the arena and load what the slot says: the app, or the REPL, whose
    /// app number means nothing. For the foreground, clear the frame and tell
    /// the display of its new process. Then call `loaded`, or `finished` with
    /// why it failed. Loading has to come to an end.
    Load {
        process: ProcessId,
        app: App,
        arena_kb: u32,
    },
    /// Stop running it at its next `present`, or within 100 ms.
    Pause(ProcessId),
    Resume(ProcessId),
    /// Run it, also out of a pause, and call its `on_exit` if it has one, also
    /// when its program has ended. Call `exited` when that is done. The `Time`
    /// is when the supervisor gives up: no `on_exit` starts then or later, and
    /// one that runs gets no turn from then on.
    Exit(ProcessId, Time),
    /// Stop the VM, cancel what the hardware does for it, forget its kept
    /// functions and drop its arena. For the foreground, end it on the display,
    /// which takes its pages away. Then call `dropped`.
    Drop(ProcessId),
    ShowError {
        serial: u32,
        process: ProcessId,
        app: App,
        cause: Cause,
    },
    ShowNotResponding {
        serial: u32,
        process: ProcessId,
        app: App,
    },
    WithdrawError,
    WithdrawNotResponding,
    /// A background app failed.
    NoticeFailed {
        app: App,
        cause: Cause,
    },
    /// The system no longer starts this app by itself.
    NoticeGivenUp {
        app: App,
    },
}

/// The orders of one input, to be carried out in this order.
#[must_use = "carry out the orders"]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Orders([Option<Order>; ORDERS]);

impl Orders {
    pub fn iter(&self) -> impl Iterator<Item = Order> + '_ {
        self.0.iter().copied().flatten()
    }

    /// No input gives more than [`ORDERS`].
    fn push(&mut self, order: Order) {
        if let Some(free) = self.0.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(order);
        }
    }
}

/// What the process list shows of a slot.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Info {
    pub state: State,
    /// The process, its app and its arena in KB, unless the slot is empty.
    pub process: Option<(ProcessId, App, u32)>,
    /// Why the last process of the slot ended.
    pub last: Option<End>,
}

#[derive(Clone, Copy)]
enum Phase {
    Starting,
    Running,
    Stopping { end: End, deadline: Time },
    Ending(End),
}

#[derive(Clone, Copy)]
struct Process {
    id: ProcessId,
    app: App,
    arena_kb: u32,
    phase: Phase,
    paused: bool,
    /// Started by the wearer, so loading it forgets the app's failures.
    wearer: bool,
    /// HOME was pressed, so no error page follows.
    dismissed: bool,
    /// The first slice without a sign of life since the last one with.
    busy_since: Option<Time>,
    /// A busy slice counts from here at the earliest: the last sign of life,
    /// resume or Wait. A report of a slice from before it can come after it.
    counts_from: Time,
    /// The serial of the "not responding" page about it.
    asked: Option<u32>,
    /// It was asked to end after it had failed.
    stopped_failing: bool,
}

/// The failures of one app.
#[derive(Clone, Copy)]
struct History {
    app: App,
    /// The newest first.
    times: [Option<Time>; FAILURES],
    given_up: bool,
    /// The notice of that has not gone out.
    owed: bool,
}

/// The process table. There is one for the whole system.
pub struct Supervisor {
    generations: Generations,
    processes: [Option<Process>; PROCESSES],
    last: [Option<End>; PROCESSES],
    /// What the arenas of the apps may take together.
    apps_kb: u32,
    /// The app, its arena and who asked, to take the foreground when it is
    /// free.
    next: Option<(App, u32, Starter)>,
    /// The serial, app and arena of the error page.
    error: Option<(u32, App, u32)>,
    /// The serial of the last page.
    serial: u32,
    histories: [Option<History>; APPS_REMEMBERED],
}

impl Supervisor {
    /// `apps_kb` is what the arenas of the foreground and background apps may
    /// take together. The REPL's arena is not part of it.
    pub const fn new(apps_kb: u32) -> Self {
        Self {
            generations: Generations::new(),
            processes: [None; PROCESSES],
            last: [None; PROCESSES],
            apps_kb,
            next: None,
            error: None,
            serial: 0,
            histories: [None; APPS_REMEMBERED],
        }
    }

    pub fn info(&self, slot: Slot) -> Info {
        let process = slot.of(&self.processes).as_ref();
        let state = process.map_or(State::Empty, |process| match process.phase {
            Phase::Starting => State::Starting,
            Phase::Running if process.paused => State::Paused,
            Phase::Running => State::Running,
            Phase::Stopping { .. } => State::Stopping,
            Phase::Ending(_) => State::Ending,
        });
        Info {
            state,
            process: process.map(|p| (p.id, p.app, p.arena_kb)),
            last: *slot.of(&self.last),
        }
    }

    /// Starts an app. In a foreground that is taken, the process there is
    /// ended first and the app starts from `dropped`. A later such start takes
    /// the place of the one that waits.
    pub fn start(
        &mut self,
        ipc: &mut Ipc<'_>,
        place: Place,
        app: App,
        arena_kb: u32,
        starter: Starter,
        now: Time,
    ) -> Result<Orders, Refused> {
        if arena_kb == 0 {
            return Err(Refused::Invalid);
        }
        if starter == Starter::System && self.history(app).is_some_and(|h| h.given_up) {
            return Err(Refused::Failures);
        }
        let slot = match place {
            Place::Foreground => Slot::Foreground,
            Place::Background => [Slot::Background0, Slot::Background1]
                .into_iter()
                .find(|slot| slot.of(&self.processes).is_none())
                .ok_or(Refused::Busy)?,
        };
        let free_kb = self.free_kb(place);
        if arena_kb > free_kb {
            return Err(Refused::Memory {
                asked_kb: arena_kb,
                free_kb,
            });
        }
        let mut orders = Orders::default();
        if place == Place::Foreground {
            self.close_error(&mut orders);
            if slot.of(&self.processes).is_some() {
                self.next = Some((app, arena_kb, starter));
                self.end(slot, End::Replaced, now, &mut orders);
                return Ok(orders);
            }
        }
        self.begin(ipc, slot, app, arena_kb, starter, &mut orders)?;
        Ok(orders)
    }

    /// Starts the REPL, which has its arena always.
    pub fn start_repl(&mut self, ipc: &mut Ipc<'_>) -> Result<Orders, Refused> {
        if Slot::Repl.of(&self.processes).is_some() {
            return Err(Refused::Busy);
        }
        let mut orders = Orders::default();
        // It is no app, so it has no failures to forget.
        let starter = Starter::System;
        self.begin(ipc, Slot::Repl, App(0), REPL_ARENA_KB, starter, &mut orders)?;
        Ok(orders)
    }

    /// The app is loaded and can run.
    pub fn loaded(&mut self, id: ProcessId) -> Result<Orders, Error> {
        let process = self.live(id)?;
        let mut orders = Orders::default();
        if matches!(process.phase, Phase::Starting) {
            process.phase = Phase::Running;
            if process.paused {
                orders.push(Order::Pause(id));
            }
            let (app, wearer) = (process.app, process.wearer);
            if wearer && self.history(app).is_some_and(|h| h.given_up) {
                self.forget_failures(app);
            }
        }
        Ok(orders)
    }

    /// The program ended or failed, or loading it failed.
    pub fn finished(
        &mut self,
        id: ProcessId,
        outcome: Result<(), Cause>,
        now: Time,
    ) -> Result<Orders, Error> {
        let phase = self.live(id)?.phase;
        let mut orders = Orders::default();
        match (phase, outcome) {
            (Phase::Starting | Phase::Running, Err(cause)) => {
                self.fail(id.slot(), cause, now, &mut orders);
            }
            // Nothing is registered that could run before it has loaded.
            (Phase::Starting, Ok(())) => self.drop_now(id.slot(), End::Exited, &mut orders),
            (Phase::Running, Ok(())) => self.end(id.slot(), End::Exited, now, &mut orders),
            // `on_exit` is still to run. A failure ends that too, and the
            // reason stays the one that stopped it.
            (Phase::Stopping { end, .. }, Err(_)) => self.drop_now(id.slot(), end, &mut orders),
            (Phase::Stopping { .. }, Ok(())) | (Phase::Ending(_), _) => {}
        }
        Ok(orders)
    }

    /// The program has failed, and the owner is still writing what it says
    /// about that. From here the end of the process is this failure, told and
    /// counted once: a stop does not replace it. `finished` then ends the
    /// process, as does a second `stop` or [`ON_EXIT_MS`].
    pub fn failing(&mut self, id: ProcessId, cause: Cause, now: Time) -> Result<Orders, Error> {
        let process = self.live(id)?;
        let mut orders = Orders::default();
        if !matches!(process.phase, Phase::Starting | Phase::Running) {
            return Ok(orders);
        }
        if process.asked.take().is_some() {
            orders.push(Order::WithdrawNotResponding);
        }
        let end = End::Failed(cause);
        let deadline = Time(now.0.saturating_add(ON_EXIT_MS));
        process.phase = Phase::Stopping { end, deadline };
        let app = process.app;
        if id.slot() != Slot::Repl {
            self.record_failure(app, now);
        }
        Ok(orders)
    }

    /// What [`Order::Exit`] asked for is done.
    pub fn exited(&mut self, id: ProcessId) -> Result<Orders, Error> {
        let phase = self.live(id)?.phase;
        let mut orders = Orders::default();
        if let Phase::Stopping { end, .. } = phase {
            self.drop_now(id.slot(), end, &mut orders);
        }
        Ok(orders)
    }

    /// The owner has done what [`Order::Drop`] says. This closes what the
    /// process had in `ipc`, frees the slot and starts what waits for it.
    /// Release the results of [`Closed`] before carrying out the orders.
    /// `Invalid` unless the order was given.
    pub fn dropped(&mut self, ipc: &mut Ipc<'_>, id: ProcessId) -> Result<(Closed, Orders), Error> {
        let process = *self.live(id)?;
        let Phase::Ending(end) = process.phase else {
            return Err(Error::Invalid);
        };
        let closed = ipc.close_all(id)?;
        let slot = id.slot();
        *slot.of_mut(&mut self.processes) = None;
        *slot.of_mut(&mut self.last) = Some(end);
        let mut next = None;
        if slot == Slot::Foreground {
            // The app that waits may have been given up since it was asked for.
            next = self.next.take().filter(|&(app, _, starter)| {
                starter == Starter::Wearer || !self.history(app).is_some_and(|h| h.given_up)
            });
        }
        let mut orders = Orders::default();
        // The wearer chose the end of a process that did not respond.
        if let End::Failed(cause) = end
            && cause != Cause::NotResponding
            && slot != Slot::Repl
        {
            let app = process.app;
            if slot != Slot::Foreground {
                orders.push(Order::NoticeFailed { app, cause });
            } else if next.is_none() && !process.dismissed {
                let serial = self.next_serial();
                self.error = Some((serial, app, process.arena_kb));
                orders.push(Order::ShowError {
                    serial,
                    process: id,
                    app,
                    cause,
                });
            }
        }
        // Not if the wearer has started it again at once: the notice then
        // stays owed, unless the new process loads, which clears the block.
        let app = process.app;
        let restarted = next.is_some_and(|(a, _, s)| a == app && s == Starter::Wearer);
        if slot != Slot::Repl
            && !restarted
            && let Some(history) = self.history_mut(app)
            && core::mem::take(&mut history.owed)
        {
            orders.push(Order::NoticeGivenUp { app });
        }
        if let Some((app, arena_kb, starter)) = next {
            // The slot was just closed, so this cannot be refused.
            let _ = self.begin(ipc, slot, app, arena_kb, starter, &mut orders);
        }
        Ok((closed, orders))
    }

    /// HOME: the foreground process is ended, the error page closes and no app
    /// waits for the foreground any more. No error page follows for a process
    /// that was there.
    pub fn home(&mut self, now: Time) -> Orders {
        let mut orders = Orders::default();
        self.close_error(&mut orders);
        self.next = None;
        if let Some(process) = Slot::Foreground.of_mut(&mut self.processes) {
            process.dismissed = true;
        }
        self.end(Slot::Foreground, End::Home, now, &mut orders);
        orders
    }

    /// Asks a process to end, from the process list or from the system.
    pub fn stop(&mut self, id: ProcessId, now: Time) -> Result<Orders, Error> {
        let process = self.live(id)?;
        let mut orders = Orders::default();
        // Only `failing` leaves a failure to wait for.
        if let Phase::Stopping { end, .. } = process.phase
            && matches!(end, End::Failed(_))
        {
            if core::mem::replace(&mut process.stopped_failing, true) {
                self.drop_now(id.slot(), end, &mut orders);
            }
        } else {
            self.end(id.slot(), End::Stopped, now, &mut orders);
        }
        Ok(orders)
    }

    /// A system page covers the screen of the foreground process. For other
    /// processes this changes nothing.
    pub fn pause(&mut self, id: ProcessId) -> Result<Orders, Error> {
        self.set_paused(id, true, None)
    }

    pub fn resume(&mut self, id: ProcessId, now: Time) -> Result<Orders, Error> {
        self.set_paused(id, false, Some(now))
    }

    /// A process has run. Only the foreground process can be "not
    /// responding": a background process may compute as long as it likes.
    ///
    /// `now` is the time of the slice, however long the report of it has waited.
    pub fn slice(&mut self, id: ProcessId, slice: Slice, now: Time) -> Result<Orders, Error> {
        let mut orders = Orders::default();
        let serial = following(self.serial).get();
        let process = self.live(id)?;
        if id.slot() != Slot::Foreground || !matches!(process.phase, Phase::Running) {
            return Ok(orders);
        }
        match slice {
            // Also with a pause under way: the display asks for one before it
            // shows the page, and the process may then reach its `present`.
            Slice::Alive => {
                process.busy_since = None;
                process.counts_from = process.counts_from.max(now);
                if process.asked.take().is_some() {
                    orders.push(Order::WithdrawNotResponding);
                }
            }
            Slice::Busy if process.paused => {}
            Slice::Busy => {
                let from = now.max(process.counts_from);
                let since = *process.busy_since.get_or_insert(from);
                if process.asked.is_none() && now.0.saturating_sub(since.0) >= NOT_RESPONDING_MS {
                    process.asked = Some(serial);
                    orders.push(Order::ShowNotResponding {
                        serial,
                        process: id,
                        app: process.app,
                    });
                    self.serial = serial;
                }
            }
        }
        Ok(orders)
    }

    /// The wearer answered the page with this serial. `Stale` if it is not up,
    /// or has no such answer. A restart can be refused as any start.
    pub fn answer(
        &mut self,
        ipc: &mut Ipc<'_>,
        serial: u32,
        answer: Answer,
        now: Time,
    ) -> Result<Orders, Refused> {
        let mut orders = Orders::default();
        if let Some((up, app, arena_kb)) = self.error
            && up == serial
        {
            return match answer {
                // The display has closed the page, also if the start is refused.
                Answer::Restart => {
                    self.error = None;
                    self.start(ipc, Place::Foreground, app, arena_kb, Starter::Wearer, now)
                }
                Answer::Close => {
                    self.error = None;
                    Ok(orders)
                }
                Answer::Wait | Answer::Stop => Err(Refused::Stale),
            };
        }
        let process = Slot::Foreground.of_mut(&mut self.processes).as_mut();
        let process = process.filter(|p| p.asked == Some(serial));
        let process = process.ok_or(Refused::Stale)?;
        match answer {
            Answer::Wait => {
                process.asked = None;
                process.busy_since = None;
                process.counts_from = process.counts_from.max(now);
            }
            Answer::Stop => {
                self.fail(Slot::Foreground, Cause::NotResponding, now, &mut orders);
            }
            Answer::Restart | Answer::Close => return Err(Refused::Stale),
        }
        Ok(orders)
    }

    /// The earliest time at which [`Self::expire`] has something to do.
    pub fn next_deadline(&self) -> Option<Time> {
        self.processes
            .iter()
            .flatten()
            .filter_map(|process| match process.phase {
                Phase::Stopping { deadline, .. } => Some(deadline),
                _ => None,
            })
            .min()
    }

    /// Drops the processes whose time to end is over.
    pub fn expire(&mut self, now: Time) -> Orders {
        let mut orders = Orders::default();
        for slot in Slot::ALL {
            if let Some(process) = slot.of(&self.processes)
                && let Phase::Stopping { end, deadline } = process.phase
                && deadline <= now
            {
                self.drop_now(slot, end, &mut orders);
            }
        }
        orders
    }

    fn live(&mut self, id: ProcessId) -> Result<&mut Process, Error> {
        let process = id.slot().of_mut(&mut self.processes).as_mut();
        process.filter(|p| p.id == id).ok_or(Error::Stale)
    }

    /// What is free for an app that starts in `place`. A new foreground app
    /// gets the memory of the one that it replaces. Until that one is gone,
    /// the larger of the two counts for the others.
    fn free_kb(&self, place: Place) -> u32 {
        let [foreground, first, second, _] = &self.processes;
        let arena = |process: &Option<Process>| process.map_or(0, |p| p.arena_kb);
        let mut taken = arena(first).saturating_add(arena(second));
        if place == Place::Background {
            let next = self.next.map_or(0, |(_, arena_kb, _)| arena_kb);
            taken = taken.saturating_add(arena(foreground).max(next));
        }
        self.apps_kb.saturating_sub(taken)
    }

    fn begin(
        &mut self,
        ipc: &mut Ipc<'_>,
        slot: Slot,
        app: App,
        arena_kb: u32,
        starter: Starter,
        orders: &mut Orders,
    ) -> Result<(), Refused> {
        let id = self.generations.issue(slot);
        // Refused only if somebody else has started a process in `ipc`.
        ipc.start(id).map_err(|_| Refused::Busy)?;
        *slot.of_mut(&mut self.processes) = Some(Process {
            id,
            app,
            arena_kb,
            phase: Phase::Starting,
            paused: false,
            wearer: starter == Starter::Wearer,
            dismissed: false,
            busy_since: None,
            counts_from: Time(0),
            asked: None,
            stopped_failing: false,
        });
        orders.push(Order::Load {
            process: id,
            app,
            arena_kb,
        });
        Ok(())
    }

    /// Ends the process of the slot as its state asks for: with `on_exit` only
    /// if it runs and responds.
    fn end(&mut self, slot: Slot, end: End, now: Time, orders: &mut Orders) {
        let Some(process) = slot.of_mut(&mut self.processes) else {
            return;
        };
        match process.phase {
            Phase::Running if process.asked.is_none() => {
                let deadline = Time(now.0.saturating_add(ON_EXIT_MS));
                process.phase = Phase::Stopping { end, deadline };
                orders.push(Order::Exit(process.id, deadline));
            }
            Phase::Starting | Phase::Running => self.drop_now(slot, end, orders),
            Phase::Stopping { .. } | Phase::Ending(_) => {}
        }
    }

    /// Ends a process that has failed, and counts it at the time of the
    /// failure.
    fn fail(&mut self, slot: Slot, cause: Cause, now: Time, orders: &mut Orders) {
        self.drop_now(slot, End::Failed(cause), orders);
        let Some(app) = slot.of(&self.processes).map(|p| p.app) else {
            return;
        };
        if slot != Slot::Repl {
            self.record_failure(app, now);
        }
    }

    fn drop_now(&mut self, slot: Slot, end: End, orders: &mut Orders) {
        let Some(process) = slot.of_mut(&mut self.processes) else {
            return;
        };
        process.asked = None;
        process.phase = Phase::Ending(end);
        orders.push(Order::Drop(process.id));
    }

    /// `resumed` is the time of a resume, which a pause has none of.
    fn set_paused(
        &mut self,
        id: ProcessId,
        paused: bool,
        resumed: Option<Time>,
    ) -> Result<Orders, Error> {
        let process = self.live(id)?;
        let mut orders = Orders::default();
        if id.slot() == Slot::Foreground && process.paused != paused {
            process.paused = paused;
            // A pause is a sign of life.
            process.busy_since = None;
            process.counts_from =
                resumed.map_or(process.counts_from, |at| at.max(process.counts_from));
            if matches!(process.phase, Phase::Running) {
                orders.push(if paused {
                    Order::Pause(id)
                } else {
                    Order::Resume(id)
                });
            }
        }
        Ok(orders)
    }

    fn close_error(&mut self, orders: &mut Orders) {
        if self.error.take().is_some() {
            orders.push(Order::WithdrawError);
        }
    }

    fn next_serial(&mut self) -> u32 {
        self.serial = following(self.serial).get();
        self.serial
    }

    fn history(&self, app: App) -> Option<&History> {
        self.histories.iter().flatten().find(|h| h.app == app)
    }

    fn history_mut(&mut self, app: App) -> Option<&mut History> {
        self.histories.iter_mut().flatten().find(|h| h.app == app)
    }

    fn forget_failures(&mut self, app: App) {
        for place in &mut self.histories {
            if place.is_some_and(|history| history.app == app) {
                *place = None;
            }
        }
    }

    fn record_failure(&mut self, app: App, now: Time) {
        if self.history(app).is_none() {
            // A free place, else the app that was quiet longest, of those not
            // given up if there is one.
            let place = self.histories.iter_mut().min_by_key(|place| {
                place.map(|h| (h.given_up, h.times.first().copied().flatten()))
            });
            if let Some(place) = place {
                *place = Some(History {
                    app,
                    times: [None; FAILURES],
                    given_up: false,
                    owed: false,
                });
            }
        }
        let Some(history) = self.history_mut(app) else {
            return;
        };
        history.times.rotate_right(1);
        if let Some(newest) = history.times.first_mut() {
            *newest = Some(now);
        }
        let recent = |time: &Option<Time>| {
            time.is_some_and(|time| now.0.saturating_sub(time.0) < FAILURE_WINDOW_MS)
        };
        if !history.given_up && history.times.iter().all(recent) {
            history.given_up = true;
            history.owed = true;
        }
    }
}

#[cfg(test)]
mod tests;
