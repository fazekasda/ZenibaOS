extern crate std;

mod model;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use self::model::{Fail, Model, Step};
use super::*;
use crate::{
    Completion, Event, MESSAGE, PAGE, RequestValues, StreamEnd, TOPIC_VALUE, TOPICS, Target,
    TopicValues,
};

const APPS_KB: u32 = 4096;
const FG: Slot = Slot::Foreground;
const APP: App = App(1);
const OTHER: App = App(2);

struct Memory {
    requests: Box<RequestValues>,
    topics: Box<TopicValues>,
    pool: Vec<u8>,
}

impl Memory {
    fn new() -> Self {
        Self {
            requests: Box::new([[0; MESSAGE]; 16]),
            topics: Box::new([[0; TOPIC_VALUE]; TOPICS]),
            pool: vec![0; 256 * PAGE],
        }
    }

    fn ipc(&mut self) -> Ipc<'_> {
        Ipc::new(&mut self.requests, &mut self.topics, &mut self.pool)
    }
}

fn list(orders: Orders) -> Vec<Order> {
    orders.iter().collect()
}

fn loaded_process(orders: &[Order]) -> Option<ProcessId> {
    orders.iter().find_map(|order| match order {
        Order::Load { process, .. } => Some(*process),
        _ => None,
    })
}

fn page(orders: &[Order]) -> Option<u32> {
    orders.iter().find_map(|order| match order {
        Order::ShowError { serial, .. } | Order::ShowNotResponding { serial, .. } => Some(*serial),
        _ => None,
    })
}

/// A supervisor and its `Ipc`, with the calls that the tests make often.
struct Run<'m> {
    supervisor: Supervisor,
    ipc: Ipc<'m>,
    /// What the ends of processes left, where `both` made them.
    closed: Vec<(ProcessId, Closed)>,
}

impl<'m> Run<'m> {
    fn new(memory: &'m mut Memory) -> Self {
        Self {
            supervisor: Supervisor::new(APPS_KB),
            ipc: memory.ipc(),
            closed: Vec::new(),
        }
    }

    fn start(&mut self, place: Place, app: App, now: u64) -> Result<Vec<Order>, Refused> {
        let started =
            self.supervisor
                .start(&mut self.ipc, place, app, 1024, Starter::Wearer, Time(now));
        started.map(list)
    }

    fn running(&mut self, place: Place, app: App) -> ProcessId {
        let id = loaded_process(&self.start(place, app, 0).unwrap()).unwrap();
        assert!(list(self.supervisor.loaded(id).unwrap()).is_empty());
        id
    }

    fn finished(&mut self, id: ProcessId, outcome: Result<(), Cause>, now: u64) -> Vec<Order> {
        list(self.supervisor.finished(id, outcome, Time(now)).unwrap())
    }

    fn dropped(&mut self, id: ProcessId) -> Vec<Order> {
        let (_, orders) = self.supervisor.dropped(&mut self.ipc, id).unwrap();
        list(orders)
    }

    fn fail(&mut self, place: Place, app: App, now: u64) -> Vec<Order> {
        let id = self.running(place, app);
        let mut orders = self.finished(id, Err(Cause::Exception), now);
        assert_eq!(orders.remove(0), Order::Drop(id));
        orders.extend(self.dropped(id));
        orders
    }

    fn exited(&mut self, id: ProcessId) -> Vec<Order> {
        list(self.supervisor.exited(id).unwrap())
    }

    fn state(&self, slot: Slot) -> State {
        self.supervisor.info(slot).state
    }

    fn last(&self, slot: Slot) -> Option<End> {
        self.supervisor.info(slot).last
    }

    /// The process computes for `ms` from `from`, a slice each 1000 ms.
    fn busy(&mut self, id: ProcessId, from: u64, ms: u64) -> Vec<Order> {
        let mut all = Vec::new();
        for now in (from..=from + ms).step_by(1000) {
            let orders = self.supervisor.slice(id, Slice::Busy, Time(now)).unwrap();
            all.extend(orders.iter());
        }
        all
    }
}

/// Gives the step to the supervisor and to the model. They must agree on the
/// orders and on the table that is left.
fn both(run: &mut Run<'_>, model: &mut Model, step: Step) -> Result<Vec<Order>, Fail> {
    let Run {
        supervisor,
        ipc,
        closed: ends,
    } = run;
    let got = match step {
        Step::Start(place, app, kb, starter, now) => supervisor
            .start(ipc, place, app, kb, starter, Time(now))
            .map_err(Fail::Refused),
        Step::StartRepl => supervisor.start_repl(ipc).map_err(Fail::Refused),
        Step::Loaded(id) => supervisor.loaded(id).map_err(Fail::Error),
        Step::Finished(id, outcome, now) => supervisor
            .finished(id, outcome, Time(now))
            .map_err(Fail::Error),
        Step::Failing(id, cause, now) => supervisor
            .failing(id, cause, Time(now))
            .map_err(Fail::Error),
        Step::Exited(id) => supervisor.exited(id).map_err(Fail::Error),
        Step::Dropped(id) => supervisor
            .dropped(ipc, id)
            .map(|(closed, orders)| {
                ends.push((id, closed));
                orders
            })
            .map_err(Fail::Error),
        Step::Home(now) => Ok(supervisor.home(Time(now))),
        Step::Stop(id, now) => supervisor.stop(id, Time(now)).map_err(Fail::Error),
        Step::Pause(id) => supervisor.pause(id).map_err(Fail::Error),
        Step::Resume(id) => supervisor.resume(id, Time(0)).map_err(Fail::Error),
        Step::Slice(id, slice, now) => supervisor.slice(id, slice, Time(now)).map_err(Fail::Error),
        Step::Answer(serial, answer, now) => supervisor
            .answer(ipc, serial, answer, Time(now))
            .map_err(Fail::Refused),
        Step::Expire(now) => Ok(supervisor.expire(Time(now))),
    };
    let got = got.map(list);
    assert_eq!(got, model.apply(step), "{step:?}");
    if let Step::Dropped(id) = step
        && got.is_ok()
        && let Some((_, closed)) = ends.last()
    {
        // Only live processes are woken, and only its results come back.
        for slot in Slot::ALL {
            assert!(!closed.wake.contains(slot) || model.info(slot).process.is_some());
        }
        let own = [id.slot() as u32, id.generation().get()];
        assert!(closed.results.iter().flatten().all(|r| r.words == own));
    }
    for slot in Slot::ALL {
        assert_eq!(supervisor.info(slot), model.info(slot), "{step:?}");
    }
    assert_eq!(supervisor.next_deadline(), model.deadline(), "{step:?}");
    got
}

/// What the foreground can be in when an input arrives.
#[derive(Clone, Copy, Debug)]
enum Setup {
    Empty,
    Starting,
    /// A page is up before it has loaded.
    StartingPaused,
    Running,
    Paused,
    Stopping,
    Ending,
    /// "Not responding" is up.
    Asked,
    /// "Not responding" is up and a page pauses the process.
    AskedPaused,
    /// It has failed and still says why.
    Failing,
    /// It has failed and its error page is up.
    ErrorUp,
    /// Another app waits for its place.
    Queued,
}

#[derive(Clone, Copy, Debug)]
enum Input {
    Start,
    StartRepl,
    Loaded,
    Finished,
    Failed,
    Failing,
    Exited,
    Dropped,
    Home,
    Stop,
    Pause,
    Resume,
    Busy,
    Alive,
    Answer(Answer),
    Expire,
}

#[test]
fn every_state_meets_every_input() {
    use Setup::*;
    let setups = [
        Empty,
        Starting,
        StartingPaused,
        Running,
        Paused,
        Stopping,
        Ending,
        Asked,
        AskedPaused,
        Failing,
        ErrorUp,
        Queued,
    ];
    let inputs = [
        Input::Start,
        Input::StartRepl,
        Input::Loaded,
        Input::Finished,
        Input::Failed,
        Input::Failing,
        Input::Exited,
        Input::Dropped,
        Input::Home,
        Input::Stop,
        Input::Pause,
        Input::Resume,
        Input::Busy,
        Input::Alive,
        Input::Answer(Answer::Restart),
        Input::Answer(Answer::Close),
        Input::Answer(Answer::Wait),
        Input::Answer(Answer::Stop),
        Input::Expire,
    ];
    for setup in setups {
        for input in inputs {
            let mut memory = Memory::new();
            let mut run = Run::new(&mut memory);
            let mut model = Model::default();
            let started = Step::Start(Place::Foreground, APP, 1024, Starter::Wearer, 0);
            let first = both(&mut run, &mut model, started).unwrap();
            // In `Empty` it is the id of a process that has ended.
            let id = loaded_process(&first).unwrap();
            let failed = Step::Finished(id, Err(Cause::Exception), 0);
            let loaded = Step::Loaded(id);
            let other = Step::Start(Place::Foreground, OTHER, 1024, Starter::Wearer, 0);
            let steps: &[Step] = match setup {
                Starting => &[],
                StartingPaused => &[Step::Pause(id)],
                Running => &[loaded],
                Paused => &[loaded, Step::Pause(id)],
                Stopping => &[loaded, Step::Stop(id, 0)],
                Ending => &[loaded, failed],
                Empty => &[
                    loaded,
                    Step::Stop(id, 0),
                    Step::Expire(500),
                    Step::Dropped(id),
                ],
                Asked => &[
                    loaded,
                    Step::Slice(id, Slice::Busy, 0),
                    Step::Slice(id, Slice::Busy, NOT_RESPONDING_MS),
                ],
                AskedPaused => &[
                    loaded,
                    Step::Slice(id, Slice::Busy, 0),
                    Step::Slice(id, Slice::Busy, NOT_RESPONDING_MS),
                    Step::Pause(id),
                ],
                Failing => &[loaded, Step::Failing(id, Cause::Exception, 0)],
                ErrorUp => &[loaded, failed, Step::Dropped(id)],
                Queued => &[loaded, other],
            };
            for step in steps {
                both(&mut run, &mut model, *step).unwrap();
            }
            let serial = model.asked().or(model.error.map(|e| e.0)).unwrap_or(77);
            let step = match input {
                Input::Start => other,
                Input::StartRepl => Step::StartRepl,
                Input::Loaded => loaded,
                Input::Finished => Step::Finished(id, Ok(()), 9),
                Input::Failed => Step::Finished(id, Err(Cause::ArenaFull), 9),
                Input::Failing => Step::Failing(id, Cause::Broken, 9),
                Input::Exited => Step::Exited(id),
                Input::Dropped => Step::Dropped(id),
                Input::Home => Step::Home(9),
                Input::Stop => Step::Stop(id, 9),
                Input::Pause => Step::Pause(id),
                Input::Resume => Step::Resume(id),
                Input::Busy => Step::Slice(id, Slice::Busy, 9000),
                Input::Alive => Step::Slice(id, Slice::Alive, 9000),
                Input::Answer(answer) => Step::Answer(serial, answer, 9),
                Input::Expire => Step::Expire(ON_EXIT_MS),
            };
            let _ = both(&mut run, &mut model, step);
        }
    }
}

#[test]
fn home_after_a_failed_load_leaves_no_error_page() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = loaded_process(&run.start(Place::Foreground, APP, 0).unwrap()).unwrap();
    assert_eq!(run.finished(id, Err(Cause::Broken), 1), [Order::Drop(id)]);
    assert!(list(run.supervisor.home(Time(2))).is_empty());
    assert!(run.dropped(id).is_empty());
}

#[test]
fn a_failure_that_is_still_told_stays_a_failure() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let failing = |run: &mut Run<'_>, id, now| {
        let orders = run.supervisor.failing(id, Cause::Broken, Time(now));
        assert!(list(orders.unwrap()).is_empty());
    };
    // Also before it has loaded, and whatever asks it to end.
    let id = loaded_process(&run.start(Place::Foreground, APP, 0).unwrap()).unwrap();
    failing(&mut run, id, 0);
    assert!(list(run.supervisor.stop(id, Time(1)).unwrap()).is_empty());
    assert_eq!(run.state(FG), State::Stopping);
    assert_eq!(run.finished(id, Err(Cause::Broken), 2), [Order::Drop(id)]);
    let orders = run.dropped(id);
    assert!(matches!(
        orders[..],
        [Order::ShowError {
            cause: Cause::Broken,
            ..
        }]
    ));
    // A second stop ends it.
    let id = run.running(Place::Foreground, APP);
    failing(&mut run, id, 10);
    assert!(list(run.supervisor.stop(id, Time(11)).unwrap()).is_empty());
    assert_eq!(
        list(run.supervisor.stop(id, Time(12)).unwrap()),
        [Order::Drop(id)]
    );
    assert_eq!(run.dropped(id).len(), 1);
    assert_eq!(run.last(FG), Some(End::Failed(Cause::Broken)));
    // The time limit does too, and this is the third failure.
    let id = run.running(Place::Background, APP);
    failing(&mut run, id, 20);
    assert_eq!(run.supervisor.next_deadline(), Some(Time(20 + ON_EXIT_MS)));
    let orders = list(run.supervisor.expire(Time(20 + ON_EXIT_MS)));
    assert_eq!(orders, [Order::Drop(id)]);
    assert!(run.dropped(id).contains(&Order::NoticeGivenUp { app: APP }));
}

#[test]
fn a_sign_of_life_withdraws_the_page_while_a_pause_is_pending() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = run.running(Place::Foreground, APP);
    let serial = page(&run.busy(id, 0, 5000)).unwrap();
    let _ = run.supervisor.pause(id).unwrap();
    let alive = run.supervisor.slice(id, Slice::Alive, Time(5100)).unwrap();
    assert_eq!(list(alive), [Order::WithdrawNotResponding]);
    let stop = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Stop, Time(5200));
    assert_eq!(stop, Err(Refused::Stale));
}

#[test]
fn a_start_by_the_system_that_waits_is_checked_again() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    for now in 0..2 {
        run.fail(Place::Background, APP, now);
    }
    // It fails to load, and the system asks for it again before it is gone.
    let started = system_start_in(&mut run, Place::Foreground, APP, 2).unwrap();
    let id = loaded_process(&started).unwrap();
    assert!(
        run.finished(id, Err(Cause::Broken), 3)
            .contains(&Order::Drop(id))
    );
    assert_eq!(
        system_start_in(&mut run, Place::Foreground, APP, 4),
        Err(Refused::Failures)
    );
    // Queued before the failure that gives it up.
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    for now in 0..2 {
        run.fail(Place::Background, APP, now);
    }
    let id = run.running(Place::Foreground, OTHER);
    system_start_in(&mut run, Place::Foreground, APP, 2).unwrap();
    let background = run.running(Place::Background, APP);
    let _ = run.finished(background, Err(Cause::Exception), 3);
    let _ = run.finished(id, Ok(()), 4);
    let _ = run.exited(id);
    assert_eq!(loaded_process(&run.dropped(id)), None);
    assert_eq!(run.state(FG), State::Empty);
}

#[test]
fn a_failure_counts_from_when_it_happens() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let given_up = Order::NoticeGivenUp { app: APP };
    for now in [0, 1] {
        run.fail(Place::Background, APP, now);
    }
    let id = run.running(Place::Background, APP);
    // It is dropped after the window has passed, which does not matter.
    let _ = run.finished(id, Err(Cause::Exception), FAILURE_WINDOW_MS - 1);
    assert!(run.dropped(id).contains(&given_up));
    assert_eq!(
        system_start(&mut run, APP, FAILURE_WINDOW_MS),
        Err(Refused::Failures)
    );
}

#[test]
fn only_a_loaded_start_by_the_wearer_forgets_failures() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    for now in 0..3 {
        run.fail(Place::Background, APP, now);
    }
    // Queued and then cancelled.
    let front = run.running(Place::Foreground, OTHER);
    run.start(Place::Foreground, APP, 3).unwrap();
    let _ = run.supervisor.home(Time(4));
    let _ = run.exited(front);
    assert!(run.dropped(front).is_empty());
    assert_eq!(system_start(&mut run, APP, 6), Err(Refused::Failures));
    // Loaded: the count begins again.
    let id = run.running(Place::Background, APP);
    let _ = run.finished(id, Ok(()), 7);
    let _ = run.exited(id);
    let _ = run.dropped(id);
    let given_up = Order::NoticeGivenUp { app: APP };
    for now in [8, 9] {
        assert!(!run.fail(Place::Background, APP, now).contains(&given_up));
    }
    assert!(run.fail(Place::Background, APP, 10).contains(&given_up));
}

#[test]
fn a_history_that_is_not_given_up_is_forgotten_first() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    // Every place holds an app that is given up, and the first is the oldest.
    for app in 0..APPS_REMEMBERED as u32 {
        for _ in 0..FAILURES {
            run.fail(Place::Background, App(app), u64::from(app));
        }
    }
    run.fail(Place::Background, App(100), 100);
    assert!(system_start(&mut run, App(0), 101).is_ok());
    assert_eq!(system_start(&mut run, App(1), 101), Err(Refused::Failures));
}

#[test]
fn a_replaced_process_ends_fully_before_the_new_one_starts() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let old = run.running(Place::Foreground, APP);
    assert_eq!(
        run.start(Place::Foreground, OTHER, 100),
        Ok(vec![Order::Exit(old, Time(600))])
    );
    // A later start takes the place of the one that waits.
    assert_eq!(run.start(Place::Foreground, App(3), 110), Ok(vec![]));
    assert_eq!(run.supervisor.next_deadline(), Some(Time(600)));
    assert!(list(run.supervisor.expire(Time(599))).is_empty());
    assert_eq!(list(run.supervisor.expire(Time(600))), [Order::Drop(old)]);
    assert_eq!(run.supervisor.next_deadline(), None);
    let orders = run.dropped(old);
    let new = loaded_process(&orders).unwrap();
    assert_ne!(new, old);
    assert!(matches!(orders[..], [Order::Load { app: App(3), .. }]));
    assert_eq!(run.last(FG), Some(End::Replaced));
    assert_eq!(run.supervisor.loaded(old), Err(Error::Stale));
    assert_eq!(run.supervisor.stop(old, Time(700)), Err(Error::Stale));
    assert_eq!(run.supervisor.dropped(&mut run.ipc, old), Err(Error::Stale));
}

#[test]
fn home_forgets_the_app_that_waits() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let old = run.running(Place::Foreground, APP);
    run.start(Place::Foreground, OTHER, 0).unwrap();
    assert!(list(run.supervisor.home(Time(1))).is_empty());
    let _ = run.exited(old);
    assert!(run.dropped(old).is_empty());
    assert_eq!(run.state(FG), State::Empty);
    assert_eq!(run.last(FG), Some(End::Replaced));
}

#[test]
fn not_responding_is_asked_after_five_seconds_and_the_wearer_decides() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = run.running(Place::Foreground, APP);
    assert!(run.busy(id, 0, 4000).is_empty());
    let asked = run.busy(id, 5000, 3000);
    let serial = page(&asked).unwrap();
    assert!(matches!(
        asked[..],
        [Order::ShowNotResponding { app: APP, .. }]
    ));

    let wait = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Wait, Time(9000));
    assert_eq!(wait, Ok(Orders::default()));
    assert!(run.busy(id, 9000, 4000).is_empty());
    let again = run.busy(id, 14_000, 0);
    let next = page(&again).unwrap();
    assert_ne!(next, serial);
    for stale in [serial, next.wrapping_add(1)] {
        let got = run
            .supervisor
            .answer(&mut run.ipc, stale, Answer::Stop, Time(9000));
        assert_eq!(got, Err(Refused::Stale));
    }
    let wrong = run
        .supervisor
        .answer(&mut run.ipc, next, Answer::Restart, Time(9000));
    assert_eq!(wrong, Err(Refused::Stale));

    // A sign of life takes the page away.
    let alive = run
        .supervisor
        .slice(id, Slice::Alive, Time(15_000))
        .unwrap();
    assert_eq!(list(alive), [Order::WithdrawNotResponding]);
    let asked = run.busy(id, 20_000, 5000);
    let serial = page(&asked).unwrap();
    let stop = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Stop, Time(26_000));
    // The display takes the page away when it ends the process.
    assert_eq!(list(stop.unwrap()), [Order::Drop(id)]);
    // No error page: the wearer chose.
    assert!(run.dropped(id).is_empty());
    assert_eq!(run.last(FG), Some(End::Failed(Cause::NotResponding)));
}

#[test]
fn a_process_that_does_not_respond_gets_no_on_exit() {
    for end in [End::Home, End::Stopped, End::Replaced, End::Exited] {
        let mut memory = Memory::new();
        let mut run = Run::new(&mut memory);
        let id = run.running(Place::Foreground, APP);
        assert!(page(&run.busy(id, 0, 5000)).is_some());
        let orders = match end {
            End::Home => list(run.supervisor.home(Time(6000))),
            End::Stopped => list(run.supervisor.stop(id, Time(6000)).unwrap()),
            End::Replaced => run.start(Place::Foreground, OTHER, 6000).unwrap(),
            _ => run.finished(id, Err(Cause::Exception), 6000),
        };
        assert_eq!(orders, [Order::Drop(id)]);
    }
}

#[test]
fn a_pause_and_the_time_under_it_do_not_count() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = run.running(Place::Foreground, APP);
    assert!(run.busy(id, 0, 4000).is_empty());
    let _ = run.supervisor.pause(id).unwrap();
    assert!(run.busy(id, 5000, 10_000).is_empty());
    let _ = run.supervisor.resume(id, Time(0)).unwrap();
    assert!(run.busy(id, 16_000, 4000).is_empty());
    assert!(page(&run.busy(id, 21_000, 0)).is_some());
}

#[test]
fn background_and_repl_processes_may_compute_for_ever() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let background = run.running(Place::Background, APP);
    let repl = loaded_process(&list(run.supervisor.start_repl(&mut run.ipc).unwrap())).unwrap();
    let _ = run.supervisor.loaded(repl).unwrap();
    for id in [background, repl] {
        assert!(run.busy(id, 0, 60_000).is_empty());
        assert!(list(run.supervisor.pause(id).unwrap()).is_empty());
    }
    assert!(list(run.supervisor.home(Time(1))).is_empty());
}

#[test]
fn memory_is_checked_before_anything_changes() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let start = |run: &mut Run<'_>, place, arena_kb| {
        let got =
            run.supervisor
                .start(&mut run.ipc, place, APP, arena_kb, Starter::Wearer, Time(0));
        got.map(list)
    };
    let refused = |asked_kb, free_kb| Err(Refused::Memory { asked_kb, free_kb });
    assert_eq!(start(&mut run, Place::Foreground, 0), Err(Refused::Invalid));
    assert_eq!(
        start(&mut run, Place::Foreground, 4097),
        refused(4097, 4096)
    );
    assert_eq!(
        start(&mut run, Place::Background, u32::MAX),
        refused(u32::MAX, 4096)
    );
    let fg = loaded_process(&start(&mut run, Place::Foreground, 2048).unwrap()).unwrap();
    start(&mut run, Place::Background, 1024).unwrap();
    assert_eq!(
        start(&mut run, Place::Background, 1025),
        refused(1025, 1024)
    );
    // The foreground keeps running after a refused replacement.
    assert_eq!(
        start(&mut run, Place::Foreground, 3073),
        refused(3073, 3072)
    );
    assert_eq!(run.state(FG), State::Starting);

    // A smaller replacement does not free memory until the old one is gone.
    start(&mut run, Place::Foreground, 512).unwrap();
    assert_eq!(
        start(&mut run, Place::Background, 1025),
        refused(1025, 1024)
    );
    let _ = run.dropped(fg);
    start(&mut run, Place::Background, 1025).unwrap();
    assert_eq!(start(&mut run, Place::Background, 1), Err(Refused::Busy));
    // The REPL has its arena always.
    assert!(run.supervisor.start_repl(&mut run.ipc).is_ok());
    assert_eq!(run.supervisor.start_repl(&mut run.ipc), Err(Refused::Busy));
}

#[test]
fn a_waiting_app_keeps_its_memory() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    run.running(Place::Foreground, APP);
    let got = run.supervisor.start(
        &mut run.ipc,
        Place::Foreground,
        OTHER,
        4096,
        Starter::Wearer,
        Time(0),
    );
    assert!(got.is_ok());
    let free = Refused::Memory {
        asked_kb: 1024,
        free_kb: 0,
    };
    assert_eq!(run.start(Place::Background, APP, 0), Err(free));
}

#[test]
fn a_failure_shows_a_page_in_front_and_a_notice_behind() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let notice = run.fail(Place::Background, APP, 0);
    let cause = Cause::Exception;
    assert_eq!(notice, [Order::NoticeFailed { app: APP, cause }]);
    let shown = run.fail(Place::Foreground, OTHER, 0);
    assert!(matches!(shown[..], [Order::ShowError { app: OTHER, .. }]));

    let serial = page(&shown).unwrap();
    let restart = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Restart, Time(1));
    let restart = list(restart.unwrap());
    let id = loaded_process(&restart).unwrap();
    let load = Order::Load {
        process: id,
        app: OTHER,
        arena_kb: 1024,
    };
    // The display has closed the page itself.
    assert_eq!(restart, [load]);
    assert_eq!(run.supervisor.info(FG).process, Some((id, OTHER, 1024)));
    let again = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Restart, Time(1));
    assert_eq!(again, Err(Refused::Stale));

    // A load failure, then another start and Home each close the page.
    let _ = run.finished(id, Err(Cause::Broken), 2);
    assert!(page(&run.dropped(id)).is_some());
    let started = run.start(Place::Foreground, APP, 3).unwrap();
    assert_eq!(started[0], Order::WithdrawError);
    let id = loaded_process(&started).unwrap();
    let _ = run.finished(id, Err(Cause::NoArena), 4);
    assert!(page(&run.dropped(id)).is_some());
    assert_eq!(list(run.supervisor.home(Time(5))), [Order::WithdrawError]);
}

#[test]
fn a_refused_restart_gives_the_reason() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let serial = page(&run.fail(Place::Foreground, APP, 0)).unwrap();
    let got = run.supervisor.start(
        &mut run.ipc,
        Place::Background,
        OTHER,
        4096,
        Starter::Wearer,
        Time(0),
    );
    assert!(got.is_ok());
    let restart = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Restart, Time(1));
    let free = Refused::Memory {
        asked_kb: 1024,
        free_kb: 0,
    };
    assert_eq!(restart, Err(free));
}

#[test]
fn no_page_for_a_failure_that_another_app_replaces() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = run.running(Place::Foreground, APP);
    let _ = run.finished(id, Err(Cause::Exception), 0);
    assert_eq!(run.start(Place::Foreground, OTHER, 0), Ok(vec![]));
    let orders = run.dropped(id);
    assert!(matches!(orders[..], [Order::Load { app: OTHER, .. }]));
}

fn system_start(run: &mut Run<'_>, app: App, now: u64) -> Result<Vec<Order>, Refused> {
    system_start_in(run, Place::Background, app, now)
}

fn system_start_in(
    run: &mut Run<'_>,
    place: Place,
    app: App,
    now: u64,
) -> Result<Vec<Order>, Refused> {
    let got = run
        .supervisor
        .start(&mut run.ipc, place, app, 1024, Starter::System, Time(now));
    got.map(list)
}

#[test]
fn three_failures_in_ten_minutes_end_the_starts_by_the_system() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let given_up = Order::NoticeGivenUp { app: APP };
    for now in [0, 1, FAILURE_WINDOW_MS] {
        assert!(!run.fail(Place::Background, APP, now).contains(&given_up));
    }
    // The first has left the window, the others have not.
    assert!(
        run.fail(Place::Background, APP, FAILURE_WINDOW_MS)
            .contains(&given_up)
    );
    let later = 10 * FAILURE_WINDOW_MS;
    assert_eq!(system_start(&mut run, APP, later), Err(Refused::Failures));
    assert!(system_start(&mut run, OTHER, later).is_ok());

    // The wearer may, and after that the system again, until three more.
    let id = run.running(Place::Foreground, APP);
    let _ = run.finished(id, Ok(()), later);
    let _ = run.exited(id);
    let _ = run.dropped(id);
    let id = loaded_process(&system_start(&mut run, APP, later).unwrap()).unwrap();
    let _ = run.finished(id, Err(Cause::Broken), later);
    assert!(!run.dropped(id).contains(&given_up));
}

#[test]
fn a_new_app_takes_the_place_of_the_quietest_that_was_not_given_up() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    for now in 0..3 {
        run.fail(Place::Background, APP, now);
    }
    for other in 0..APPS_REMEMBERED as u32 * 2 {
        run.fail(Place::Background, App(100 + other), u64::from(10 + other));
    }
    assert_eq!(system_start(&mut run, APP, 100), Err(Refused::Failures));
    let kept = run.supervisor.histories.iter().flatten().count();
    assert_eq!(kept, APPS_REMEMBERED);
}

#[test]
fn the_end_of_the_clock() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let near = u64::MAX - 100;
    let id = run.running(Place::Foreground, APP);
    assert!(run.busy(id, near, 0).is_empty());
    assert!(run.busy(id, u64::MAX, 0).is_empty());
    let _ = run.supervisor.stop(id, Time(near)).unwrap();
    assert_eq!(run.supervisor.next_deadline(), Some(Time(u64::MAX)));
    assert!(list(run.supervisor.expire(Time(u64::MAX - 1))).is_empty());
    assert_eq!(
        list(run.supervisor.expire(Time(u64::MAX))),
        [Order::Drop(id)]
    );
    for _ in 0..2 {
        run.fail(Place::Background, OTHER, near);
    }
    let third = run.fail(Place::Background, OTHER, u64::MAX);
    assert!(third.contains(&Order::NoticeGivenUp { app: OTHER }));
}

/// xorshift64, so that a failure repeats.
struct Random(u64);

impl Random {
    fn below(&mut self, limit: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % limit
    }
}

/// Opens things that only the end of the process takes away again.
fn use_ipc(ipc: &mut Ipc<'_>, random: &mut Random, id: ProcessId, peer: ProcessId) {
    let _ = ipc.requests.register(id, "s");
    let _ = ipc
        .requests
        .request(id, Target::Name("s"), &[1], Time(0), 10);
    let _ = ipc.topics.publish(id, "t", &[2]);
    if let Ok(operation) = ipc.operations.open(id) {
        let done = Completion {
            status: Ok(()),
            words: [id.slot() as u32, id.generation().get()],
        };
        let _ = ipc.operations.complete(operation, done);
    }
    let _ = ipc.timers.every(id, Time(0), 7);
    let _ = ipc.events.post(id, Event { kind: 1, arg: 2 });
    let stream = ipc
        .streams
        .create(&mut ipc.pool, id, StreamEnd::Writer, 4096, peer);
    if let Ok((_, handle)) = stream
        && random.below(2) == 0
    {
        let _ = ipc.streams.accept(peer, &handle);
    }
    if let Ok(buffer) = ipc.buffers.create(&mut ipc.pool, id, 100) {
        let _ = ipc.buffers.seal(buffer);
        let _ = ipc.buffers.grant(buffer, peer);
    }
}

/// The number of an order's kind.
fn kind(order: &Order) -> usize {
    match order {
        Order::Load { .. } => 0,
        Order::Drop(_) => 1,
        Order::Exit(..) => 2,
        Order::Pause(_) | Order::Resume(_) => 3,
        Order::ShowError { .. } => 4,
        Order::ShowNotResponding { .. } => 5,
        Order::WithdrawError | Order::WithdrawNotResponding => 6,
        Order::NoticeFailed { .. } => 7,
        Order::NoticeGivenUp { .. } => 8,
    }
}

const KINDS: usize = 9;

#[test]
fn random_inputs_give_the_orders_of_the_model() {
    let mut reached = [0; KINDS];
    let mut results = 0;
    for seed in 1..=64_u64 {
        results += random_run(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15), &mut reached);
    }
    assert!(results > 100, "{results}");
    assert!(reached[0] > 1000, "{reached:?}");
    assert!(reached.iter().all(|count| *count > 20), "{reached:?}");
}

/// Returns how many results the ends of processes handed back.
fn random_run(seed: u64, reached: &mut [u32; KINDS]) -> usize {
    let mut random = Random(seed);
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let mut model = Model::default();
    let mut past: Vec<ProcessId> = Vec::new();
    let mut serials = vec![0];
    let mut counts = [0; KINDS];
    // Some runs cross the end of the clock.
    let mut now = if seed & 8 == 0 {
        0
    } else {
        u64::MAX - 2_000_000
    };

    let mut give = |run: &mut Run<'_>,
                    model: &mut Model,
                    past: &mut Vec<ProcessId>,
                    serials: &mut Vec<u32>,
                    step| {
        for order in both(run, model, step).unwrap_or_default() {
            counts[kind(&order)] += 1;
            if let Order::Load { process, .. } = order {
                past.push(process);
            }
            serials.extend(page(&[order]));
        }
    };
    let live = |run: &Run<'_>| {
        let all = Slot::ALL.map(|slot| run.supervisor.info(slot).process);
        all.into_iter().flatten().map(|p| p.0).collect::<Vec<_>>()
    };

    for _ in 0..3000 {
        now = now.saturating_add(random.below(800));
        // Mostly a live process, sometimes one from the past.
        let alive = live(&run);
        let pool = if alive.is_empty() || random.below(6) == 0 {
            &past
        } else {
            &alive
        };
        let id = match pool.len() {
            0 => None,
            len => Some(pool[random.below(len as u64) as usize]),
        };
        let step = match (random.below(15), id) {
            (0, _) => {
                let place = [Place::Foreground, Place::Background][random.below(2) as usize];
                let starter = [Starter::Wearer, Starter::System][random.below(2) as usize];
                let app = App(random.below(3) as u32);
                Step::Start(place, app, random.below(2048) as u32, starter, now)
            }
            (1, _) if random.below(4) == 0 => Step::StartRepl,
            (1, _) => Step::Expire(now),
            (2, _) if random.below(8) == 0 => Step::Home(now),
            (2, _) => {
                let serial = match serials.last() {
                    Some(last) if random.below(4) != 0 => *last,
                    _ => random.below(serials.len() as u64 + 2) as u32,
                };
                let answers = [Answer::Restart, Answer::Close, Answer::Wait, Answer::Stop];
                Step::Answer(serial, answers[random.below(4) as usize], now)
            }
            (_, None) => continue,
            (3, Some(id)) => Step::Loaded(id),
            (4, Some(id)) => {
                let causes = [Cause::Exception, Cause::ArenaFull, Cause::Broken];
                let outcome = if random.below(2) == 0 {
                    Ok(())
                } else {
                    Err(causes[random.below(3) as usize])
                };
                Step::Finished(id, outcome, now)
            }
            (5, Some(id)) => Step::Dropped(id),
            (12, Some(id)) => Step::Exited(id),
            (13, Some(id)) => Step::Failing(id, Cause::Exception, now),
            (6, Some(id)) => Step::Stop(id, now),
            (7, Some(id)) => Step::Pause(id),
            (8, Some(id)) => Step::Resume(id),
            (9..=11, Some(id)) => {
                // A long stretch of computing, so that the page is reached.
                now = now.saturating_add(random.below(3000));
                Step::Slice(id, Slice::Busy, now)
            }
            (_, Some(id)) => {
                if alive.contains(&id) {
                    let peer = alive.iter().copied().find(|p| *p != id);
                    use_ipc(&mut run.ipc, &mut random, id, peer.unwrap_or(id));
                }
                Step::Slice(id, Slice::Alive, now)
            }
        };
        give(&mut run, &mut model, &mut past, &mut serials, step);
    }

    // Whatever happened, everything can be brought to an end.
    give(
        &mut run,
        &mut model,
        &mut past,
        &mut serials,
        Step::Home(now),
    );
    for _ in 0..3 {
        for id in live(&run) {
            give(
                &mut run,
                &mut model,
                &mut past,
                &mut serials,
                Step::Stop(id, now),
            );
        }
        let expire = Step::Expire(u64::MAX);
        give(&mut run, &mut model, &mut past, &mut serials, expire);
        for id in live(&run) {
            give(
                &mut run,
                &mut model,
                &mut past,
                &mut serials,
                Step::Dropped(id),
            );
        }
    }
    assert!(live(&run).is_empty());
    // Every process that was loaded has been dropped.
    assert_eq!(counts[0], counts[1]);
    assert_eq!(run.supervisor.next_deadline(), None);
    assert_eq!(run.ipc.pool.used_pages(), (0, 0, 0));
    assert_eq!(run.ipc.next_deadline(), None);
    for (total, count) in reached.iter_mut().zip(counts) {
        *total += count;
    }
    run.closed
        .iter()
        .map(|(_, closed)| closed.results.iter().flatten().count())
        .sum()
}

#[test]
fn on_exit_still_runs_after_the_program_has_ended() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = run.running(Place::Foreground, APP);
    assert_eq!(run.finished(id, Ok(()), 0), [Order::Exit(id, Time(500))]);
    assert!(list(run.supervisor.home(Time(1))).is_empty());
    assert!(run.finished(id, Ok(()), 2).is_empty());
    assert_eq!(run.exited(id), [Order::Drop(id)]);
    assert!(run.exited(id).is_empty());
    let _ = run.dropped(id);
    assert_eq!(run.last(FG), Some(End::Exited));
}

#[test]
fn a_stopped_process_says_so_and_the_earlier_deadline_counts() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let first = run.running(Place::Background, APP);
    let second = run.running(Place::Background, OTHER);
    let _ = run.supervisor.stop(second, Time(100)).unwrap();
    let _ = run.supervisor.stop(first, Time(200)).unwrap();
    assert_eq!(run.supervisor.next_deadline(), Some(Time(600)));
    assert_eq!(run.exited(second), [Order::Drop(second)]);
    assert_eq!(run.supervisor.next_deadline(), Some(Time(700)));
    let _ = run.dropped(second);
    assert_eq!(run.last(Slot::Background1), Some(End::Stopped));
}

#[test]
fn a_page_before_loading_pauses_the_process_once_it_has_loaded() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = loaded_process(&run.start(Place::Foreground, APP, 0).unwrap()).unwrap();
    assert!(list(run.supervisor.pause(id).unwrap()).is_empty());
    assert_eq!(list(run.supervisor.loaded(id).unwrap()), [Order::Pause(id)]);
    assert_eq!(run.state(FG), State::Paused);
}

/// `APP` has failed twice and its third process has just failed too.
fn third_failure(run: &mut Run<'_>) -> ProcessId {
    for now in 0..2 {
        run.fail(Place::Background, APP, now);
    }
    let id = run.running(Place::Foreground, APP);
    assert_eq!(
        run.finished(id, Err(Cause::Exception), 2),
        [Order::Drop(id)]
    );
    id
}

#[test]
fn the_third_failure_counts_before_the_process_is_dropped() {
    for place in [Place::Foreground, Place::Background] {
        let mut memory = Memory::new();
        let mut run = Run::new(&mut memory);
        let id = third_failure(&mut run);
        let again = system_start_in(&mut run, place, APP, 3);
        assert_eq!(again, Err(Refused::Failures), "{place:?}");
        let orders = run.dropped(id);
        assert_eq!(loaded_process(&orders), None);
        assert!(orders.contains(&Order::NoticeGivenUp { app: APP }));
    }
}

#[test]
fn a_start_by_the_wearer_wins_over_the_third_failure() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let id = third_failure(&mut run);
    run.start(Place::Foreground, APP, 3).unwrap();
    let orders = run.dropped(id);
    assert!(!orders.contains(&Order::NoticeGivenUp { app: APP }));
    let new = loaded_process(&orders).unwrap();
    let _ = run.supervisor.loaded(new).unwrap();
    assert!(system_start(&mut run, APP, 4).is_ok());
}

#[test]
fn a_block_that_was_told_is_not_told_again_by_an_old_process() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let given_up = Order::NoticeGivenUp { app: APP };
    for now in [0, 1] {
        run.fail(Place::Background, APP, now);
    }
    // The third leaves its drop open.
    let old = run.running(Place::Background, APP);
    assert_eq!(
        run.finished(old, Err(Cause::Exception), 2),
        [Order::Drop(old)]
    );
    // The wearer's start loads, which clears the block, and the app is given
    // up once more in the other background slot.
    run.running(Place::Foreground, APP);
    for now in [3, 4] {
        assert!(!run.fail(Place::Background, APP, now).contains(&given_up));
    }
    assert!(run.fail(Place::Background, APP, 5).contains(&given_up));
    assert!(!run.dropped(old).contains(&given_up));
}

#[test]
fn the_notice_stays_due_when_the_new_start_does_not_load() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let given_up = Order::NoticeGivenUp { app: APP };
    let mut id = third_failure(&mut run);
    // Twice, so the notice goes on to a third process.
    for now in [3, 5] {
        run.start(Place::Foreground, APP, now).unwrap();
        let orders = run.dropped(id);
        assert!(!orders.contains(&given_up));
        id = loaded_process(&orders).unwrap();
        assert_eq!(
            run.finished(id, Err(Cause::Broken), now + 1),
            [Order::Drop(id)]
        );
    }
    assert!(run.dropped(id).contains(&given_up));
    assert!(system_start(&mut run, APP, 9).is_err());
}

/// A report of a busy slice can come after what ended the count that it was
/// part of.
#[test]
fn a_busy_report_from_before_counts_from_what_came_since() {
    for what in ["resume", "wait", "sign of life"] {
        let mut memory = Memory::new();
        let mut run = Run::new(&mut memory);
        let id = run.running(Place::Foreground, APP);
        let busy = |run: &mut Run<'_>, at| {
            let orders = run.supervisor.slice(id, Slice::Busy, Time(at)).unwrap();
            list(orders)
                .iter()
                .any(|order| matches!(order, Order::ShowNotResponding { .. }))
        };
        match what {
            "resume" => {
                let _ = run.supervisor.pause(id).unwrap();
                let _ = run.supervisor.resume(id, Time(20_000)).unwrap();
            }
            "wait" => {
                assert!(!busy(&mut run, 0));
                let orders = run.supervisor.slice(id, Slice::Busy, Time(5_000));
                let serial = list(orders.unwrap()).iter().find_map(|order| match order {
                    Order::ShowNotResponding { serial, .. } => Some(*serial),
                    _ => None,
                });
                let ipc = &mut run.ipc;
                let waited =
                    run.supervisor
                        .answer(ipc, serial.unwrap(), Answer::Wait, Time(20_000));
                assert!(waited.is_ok());
            }
            // As when a job gives the process back.
            _ => {
                let _ = run.supervisor.slice(id, Slice::Alive, Time(20_000));
            }
        }
        assert!(!busy(&mut run, 900), "{what}");
        assert!(!busy(&mut run, 20_000 + NOT_RESPONDING_MS - 1), "{what}");
        assert!(busy(&mut run, 20_000 + NOT_RESPONDING_MS), "{what}");
    }
}
