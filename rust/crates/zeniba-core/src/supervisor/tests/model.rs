//! A second account of the rules, written from `DESIGN.md`, which says which
//! orders each input must give. Its structure mirrors the supervisor's: a table
//! of slots and the same inputs, so it finds slips in one of the two and not a
//! rule that both have wrong.

extern crate std;

use std::vec;
use std::vec::Vec;

use super::super::*;

const APPS_KB: u32 = super::APPS_KB;

#[derive(Clone, Copy, Debug)]
pub(super) enum Step {
    Start(Place, App, u32, Starter, u64),
    StartRepl,
    Loaded(ProcessId),
    Finished(ProcessId, Result<(), Cause>, u64),
    Failing(ProcessId, Cause, u64),
    Exited(ProcessId),
    Dropped(ProcessId),
    Home(u64),
    Stop(ProcessId, u64),
    Pause(ProcessId),
    Resume(ProcessId),
    Slice(ProcessId, Slice, u64),
    Answer(u32, Answer, u64),
    Expire(u64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Fail {
    Refused(Refused),
    Error(Error),
}

#[derive(Clone, Copy)]
enum Life {
    Loading,
    Live,
    /// `on_exit` runs until the time given.
    Leaving(End, u64),
    Gone(End),
}

#[derive(Clone, Copy)]
struct Proc {
    id: ProcessId,
    app: App,
    kb: u32,
    by_wearer: bool,
    life: Life,
    paused: bool,
    dismissed: bool,
    /// It was asked to end while it was still telling of its failure.
    stop_waits: bool,
    busy_since: Option<u64>,
    asked: Option<u32>,
}

#[derive(Default)]
pub(super) struct Model {
    ids: Generations,
    slots: [Option<Proc>; PROCESSES],
    last: [Option<End>; PROCESSES],
    waiting: Option<(App, u32, Starter)>,
    /// The serial, app and arena of the error page.
    pub(super) error: Option<(u32, App, u32)>,
    serial: u32,
    /// Every failure that still counts, oldest first. The tests use too few
    /// apps to fill the table of the supervisor.
    failures: Vec<(App, u64)>,
    blocked: Vec<App>,
    /// Apps that were blocked and have had no notice of it, and no start by
    /// the wearer that loaded them either.
    owed: Vec<App>,
}

type Orders = Result<Vec<Order>, Fail>;

impl Model {
    /// The serial of the "not responding" page.
    pub(super) fn asked(&self) -> Option<u32> {
        self.slots[0].and_then(|p| p.asked)
    }

    pub(super) fn info(&self, slot: Slot) -> Info {
        let process = *slot.of(&self.slots);
        let state = process.map_or(State::Empty, |p| match p.life {
            Life::Loading => State::Starting,
            Life::Live if p.paused => State::Paused,
            Life::Live => State::Running,
            Life::Leaving(..) => State::Stopping,
            Life::Gone(_) => State::Ending,
        });
        Info {
            state,
            process: process.map(|p| (p.id, p.app, p.kb)),
            last: *slot.of(&self.last),
        }
    }

    pub(super) fn deadline(&self) -> Option<Time> {
        let leaving = self.slots.iter().flatten().filter_map(|p| match p.life {
            Life::Leaving(_, until) => Some(Time(until)),
            _ => None,
        });
        leaving.min()
    }

    fn slot_of(&self, id: ProcessId) -> Result<Slot, Fail> {
        let there = id.slot().of(&self.slots).is_some_and(|p| p.id == id);
        there.then(|| id.slot()).ok_or(Fail::Error(Error::Stale))
    }

    fn proc(&mut self, slot: Slot) -> &mut Proc {
        slot.of_mut(&mut self.slots).as_mut().unwrap()
    }

    fn next_serial(&mut self) -> u32 {
        self.serial += 1;
        self.serial
    }

    fn close_page(&mut self, out: &mut Vec<Order>) {
        if self.error.take().is_some() {
            out.push(Order::WithdrawError);
        }
    }

    fn begin(&mut self, slot: Slot, app: App, kb: u32, by_wearer: bool, out: &mut Vec<Order>) {
        let id = self.ids.issue(slot);
        *slot.of_mut(&mut self.slots) = Some(Proc {
            id,
            app,
            kb,
            by_wearer,
            life: Life::Loading,
            paused: false,
            dismissed: false,
            stop_waits: false,
            busy_since: None,
            asked: None,
        });
        out.push(Order::Load {
            process: id,
            app,
            arena_kb: kb,
        });
    }

    /// Takes the process away without `on_exit`.
    fn kill(&mut self, slot: Slot, why: End, out: &mut Vec<Order>) {
        let process = self.proc(slot);
        process.life = Life::Gone(why);
        let id = process.id;
        process.asked = None;
        out.push(Order::Drop(id));
    }

    /// Ends the process, if there is one that still can be asked to.
    fn leave(&mut self, slot: Slot, why: End, now: u64, out: &mut Vec<Order>) {
        let Some(process) = *slot.of(&self.slots) else {
            return;
        };
        match process.life {
            Life::Live if process.asked.is_none() => {
                let until = now.saturating_add(ON_EXIT_MS);
                self.proc(slot).life = Life::Leaving(why, until);
                out.push(Order::Exit(process.id, Time(until)));
            }
            Life::Live | Life::Loading => self.kill(slot, why, out),
            Life::Leaving(..) | Life::Gone(_) => {}
        }
    }

    fn fail(&mut self, slot: Slot, cause: Cause, now: u64, out: &mut Vec<Order>) {
        self.kill(slot, End::Failed(cause), out);
        self.count(slot, now);
    }

    fn count(&mut self, slot: Slot, now: u64) {
        let app = self.proc(slot).app;
        if slot == Slot::Repl {
            return;
        }
        self.failures.push((app, now));
        let recent: Vec<u64> = self
            .failures
            .iter()
            .rev()
            .filter(|(a, _)| *a == app)
            .take(FAILURES)
            .map(|(_, time)| *time)
            .collect();
        let many = recent.len() == FAILURES
            && recent
                .iter()
                .all(|t| now.saturating_sub(*t) < FAILURE_WINDOW_MS);
        if many && !self.blocked.contains(&app) {
            self.blocked.push(app);
            self.owed.push(app);
        }
    }

    fn start(&mut self, place: Place, app: App, kb: u32, starter: Starter, now: u64) -> Orders {
        let refuse = |why| Err(Fail::Refused(why));
        if kb == 0 {
            return refuse(Refused::Invalid);
        }
        if starter == Starter::System && self.blocked.contains(&app) {
            return refuse(Refused::Failures);
        }
        let [fg, one, two, _] = self.slots.map(|p| p.map(|p| p.kb));
        let slot = match place {
            Place::Foreground => Slot::Foreground,
            Place::Background if one.is_none() => Slot::Background0,
            Place::Background if two.is_none() => Slot::Background1,
            Place::Background => return refuse(Refused::Busy),
        };
        let mut taken = one.unwrap_or(0) + two.unwrap_or(0);
        if place == Place::Background {
            taken += fg.unwrap_or(0).max(self.waiting.map_or(0, |w| w.1));
        }
        let free_kb = APPS_KB.saturating_sub(taken);
        if kb > free_kb {
            return refuse(Refused::Memory {
                asked_kb: kb,
                free_kb,
            });
        }
        let mut out = vec![];
        if place == Place::Foreground {
            self.close_page(&mut out);
            if fg.is_some() {
                self.waiting = Some((app, kb, starter));
                self.leave(slot, End::Replaced, now, &mut out);
                return Ok(out);
            }
        }
        self.begin(slot, app, kb, starter == Starter::Wearer, &mut out);
        Ok(out)
    }

    fn dropped(&mut self, id: ProcessId) -> Orders {
        let slot = self.slot_of(id)?;
        let process = *self.proc(slot);
        let Life::Gone(why) = process.life else {
            return Err(Fail::Error(Error::Invalid));
        };
        *slot.of_mut(&mut self.slots) = None;
        *slot.of_mut(&mut self.last) = Some(why);
        let waiting = if slot == Slot::Foreground {
            let waiting = self.waiting.take();
            waiting.filter(|w| w.2 == Starter::Wearer || !self.blocked.contains(&w.0))
        } else {
            None
        };
        let mut out = vec![];
        let app = process.app;
        match (why, slot) {
            (End::Failed(Cause::NotResponding), _) | (_, Slot::Repl) => {}
            (End::Failed(cause), Slot::Foreground) => {
                if waiting.is_none() && !process.dismissed {
                    let serial = self.next_serial();
                    self.error = Some((serial, app, process.kb));
                    out.push(Order::ShowError {
                        serial,
                        process: id,
                        app,
                        cause,
                    });
                }
            }
            (End::Failed(cause), _) => out.push(Order::NoticeFailed { app, cause }),
            _ => {}
        }
        let restarted = waiting.is_some_and(|w| w.0 == app && w.2 == Starter::Wearer);
        if slot != Slot::Repl && !restarted && self.owed.contains(&app) {
            self.owed.retain(|a| *a != app);
            out.push(Order::NoticeGivenUp { app });
        }
        if let Some((app, kb, starter)) = waiting {
            self.begin(slot, app, kb, starter == Starter::Wearer, &mut out);
        }
        Ok(out)
    }

    fn answer(&mut self, serial: u32, answer: Answer, now: u64) -> Orders {
        let stale = Err(Fail::Refused(Refused::Stale));
        let mut out = vec![];
        if let Some((up, app, kb)) = self.error
            && up == serial
        {
            return match answer {
                Answer::Restart => {
                    self.error = None;
                    self.start(Place::Foreground, app, kb, Starter::Wearer, now)
                }
                Answer::Close => {
                    self.error = None;
                    Ok(out)
                }
                _ => stale,
            };
        }
        if self.asked() != Some(serial) {
            return stale;
        }
        match answer {
            Answer::Wait => {
                let process = self.proc(Slot::Foreground);
                process.asked = None;
                process.busy_since = None;
            }
            Answer::Stop => self.fail(Slot::Foreground, Cause::NotResponding, now, &mut out),
            _ => return stale,
        }
        Ok(out)
    }

    pub(super) fn apply(&mut self, step: Step) -> Orders {
        let mut out = vec![];
        match step {
            Step::Start(place, app, kb, starter, now) => {
                return self.start(place, app, kb, starter, now);
            }
            Step::StartRepl => {
                if self.slots[3].is_some() {
                    return Err(Fail::Refused(Refused::Busy));
                }
                self.begin(Slot::Repl, App(0), REPL_ARENA_KB, false, &mut out);
            }
            Step::Loaded(id) => {
                let slot = self.slot_of(id)?;
                let process = self.proc(slot);
                if matches!(process.life, Life::Loading) {
                    process.life = Life::Live;
                    let (app, by_wearer, paused) = (process.app, process.by_wearer, process.paused);
                    if paused {
                        out.push(Order::Pause(id));
                    }
                    if by_wearer && self.blocked.contains(&app) {
                        self.failures.retain(|(a, _)| *a != app);
                        self.blocked.retain(|a| *a != app);
                        self.owed.retain(|a| *a != app);
                    }
                }
            }
            Step::Finished(id, outcome, now) => {
                let slot = self.slot_of(id)?;
                match (self.proc(slot).life, outcome) {
                    (Life::Loading | Life::Live, Err(cause)) => {
                        self.fail(slot, cause, now, &mut out);
                    }
                    (Life::Loading, Ok(())) => self.kill(slot, End::Exited, &mut out),
                    (Life::Live, Ok(())) => self.leave(slot, End::Exited, now, &mut out),
                    (Life::Leaving(why, _), Err(_)) => self.kill(slot, why, &mut out),
                    (Life::Leaving(..), Ok(())) | (Life::Gone(_), _) => {}
                }
            }
            Step::Failing(id, cause, now) => {
                let slot = self.slot_of(id)?;
                let process = self.proc(slot);
                if matches!(process.life, Life::Loading | Life::Live) {
                    if process.asked.take().is_some() {
                        out.push(Order::WithdrawNotResponding);
                    }
                    let until = now.saturating_add(ON_EXIT_MS);
                    process.life = Life::Leaving(End::Failed(cause), until);
                    self.count(slot, now);
                }
            }
            Step::Exited(id) => {
                let slot = self.slot_of(id)?;
                if let Life::Leaving(why, _) = self.proc(slot).life {
                    self.kill(slot, why, &mut out);
                }
            }
            Step::Dropped(id) => return self.dropped(id),
            Step::Home(now) => {
                self.close_page(&mut out);
                self.waiting = None;
                if let Some(process) = &mut self.slots[0] {
                    process.dismissed = true;
                }
                self.leave(Slot::Foreground, End::Home, now, &mut out);
            }
            Step::Stop(id, now) => {
                let slot = self.slot_of(id)?;
                let process = self.proc(slot);
                match process.life {
                    Life::Leaving(why @ End::Failed(_), _) if process.stop_waits => {
                        self.kill(slot, why, &mut out);
                    }
                    Life::Leaving(End::Failed(_), _) => process.stop_waits = true,
                    _ => self.leave(slot, End::Stopped, now, &mut out),
                }
            }
            Step::Pause(id) | Step::Resume(id) => {
                let pause = matches!(step, Step::Pause(_));
                let slot = self.slot_of(id)?;
                let process = self.proc(slot);
                if slot == Slot::Foreground && process.paused != pause {
                    process.paused = pause;
                    process.busy_since = None;
                    if matches!(process.life, Life::Live) {
                        out.push(if pause {
                            Order::Pause(id)
                        } else {
                            Order::Resume(id)
                        });
                    }
                }
            }
            Step::Slice(id, slice, now) => {
                let slot = self.slot_of(id)?;
                let process = *self.proc(slot);
                if slot != Slot::Foreground || !matches!(process.life, Life::Live) {
                    return Ok(out);
                }
                if slice == Slice::Alive {
                    self.proc(slot).busy_since = None;
                    if self.proc(slot).asked.take().is_some() {
                        out.push(Order::WithdrawNotResponding);
                    }
                } else if !process.paused {
                    let since = *self.proc(slot).busy_since.get_or_insert(now);
                    if process.asked.is_none() && now.saturating_sub(since) >= NOT_RESPONDING_MS {
                        let serial = self.next_serial();
                        self.proc(slot).asked = Some(serial);
                        out.push(Order::ShowNotResponding {
                            serial,
                            process: id,
                            app: process.app,
                        });
                    }
                }
            }
            Step::Answer(serial, answer, now) => return self.answer(serial, answer, now),
            Step::Expire(now) => {
                for slot in Slot::ALL {
                    if let Some(Proc {
                        life: Life::Leaving(why, until),
                        ..
                    }) = *slot.of(&self.slots)
                        && until <= now
                    {
                        self.kill(slot, why, &mut out);
                    }
                }
            }
        }
        Ok(out)
    }
}
