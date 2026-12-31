extern crate std;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use super::*;
use crate::{
    Event, MESSAGE, PAGE, RequestValues, StreamEnd, TOPIC_VALUE, TOPICS, Target, TopicValues,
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
}

impl<'m> Run<'m> {
    fn new(memory: &'m mut Memory) -> Self {
        Self {
            supervisor: Supervisor::new(APPS_KB),
            ipc: memory.ipc(),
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

    fn dropped(&mut self, id: ProcessId, now: u64) -> Vec<Order> {
        let (_, orders) = self
            .supervisor
            .dropped(&mut self.ipc, id, Time(now))
            .unwrap();
        list(orders)
    }

    fn fail(&mut self, place: Place, app: App, now: u64) -> Vec<Order> {
        let id = self.running(place, app);
        assert_eq!(
            self.finished(id, Err(Cause::Exception), now),
            [Order::Drop(id)]
        );
        self.dropped(id, now)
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

#[derive(Clone, Copy, Debug)]
enum Input {
    Start,
    Loaded,
    Finished,
    Failed,
    Dropped,
    Home,
    Stop,
    Pause,
    Resume,
    Busy,
    Alive,
    Answer,
    Expire,
}

const INPUTS: [Input; 13] = [
    Input::Start,
    Input::Loaded,
    Input::Finished,
    Input::Failed,
    Input::Dropped,
    Input::Home,
    Input::Stop,
    Input::Pause,
    Input::Resume,
    Input::Busy,
    Input::Alive,
    Input::Answer,
    Input::Expire,
];

const STATES: [State; 6] = [
    State::Empty,
    State::Starting,
    State::Running,
    State::Paused,
    State::Stopping,
    State::Ending,
];

/// Brings the foreground into `state`. In `Empty` the id is of a process that
/// has ended.
fn enter(run: &mut Run<'_>, state: State) -> ProcessId {
    let id = loaded_process(&run.start(Place::Foreground, APP, 0).unwrap()).unwrap();
    if state == State::Starting {
        return id;
    }
    let _ = run.supervisor.loaded(id).unwrap();
    match state {
        State::Paused => drop(run.supervisor.pause(id).unwrap()),
        State::Stopping => drop(run.supervisor.stop(id, Time(0)).unwrap()),
        State::Ending | State::Empty => {
            let _ = run.finished(id, Err(Cause::Exception), 0);
            if state == State::Empty {
                let serial = page(&run.dropped(id, 0)).unwrap();
                let closed = run
                    .supervisor
                    .answer(&mut run.ipc, serial, Answer::Close, Time(0));
                assert_eq!(closed, Ok(Orders::default()));
            }
        }
        _ => {}
    }
    assert_eq!(run.state(FG), state);
    id
}

/// What the input does in the state: the new state and the orders. `Err` for a
/// refusal.
fn expected(state: State, input: Input, id: ProcessId) -> Result<(State, Vec<Order>), ()> {
    use State::{Empty, Ending, Paused, Running, Starting, Stopping};
    let drop = vec![Order::Drop(id)];
    let exit = vec![Order::Exit(id)];
    let stay = Ok((state, Vec::new()));
    match (input, state) {
        (Input::Start, Empty) => Ok((Starting, Vec::new())),
        (Input::Start | Input::Home | Input::Stop, Starting) => Ok((Ending, drop)),
        (Input::Start | Input::Home | Input::Stop, Running | Paused) => Ok((Stopping, exit)),
        (Input::Start | Input::Home, Stopping | Ending) | (Input::Home, Empty) => stay,
        (Input::Stop, Stopping | Ending) => stay,
        (Input::Answer | Input::Stop, Empty) => Err(()),
        (Input::Loaded, Starting) => Ok((Running, Vec::new())),
        (Input::Finished | Input::Failed, Starting | Stopping) => Ok((Ending, drop)),
        (Input::Failed, Running | Paused) => Ok((Ending, drop)),
        (Input::Finished, Running | Paused) => Ok((Stopping, exit)),
        // The process of `Ending` has failed.
        (Input::Dropped, Ending) => {
            let page = Order::ShowError {
                serial: 1,
                process: id,
                app: APP,
                cause: Cause::Exception,
            };
            Ok((Empty, vec![page]))
        }
        (Input::Dropped, _) => Err(()),
        (Input::Pause, Starting) => stay,
        (Input::Pause, Running) => Ok((Paused, vec![Order::Pause(id)])),
        (Input::Resume, Paused) => Ok((Running, vec![Order::Resume(id)])),
        (Input::Expire, Stopping) => Ok((Ending, drop)),
        (Input::Expire, _) => stay,
        (Input::Answer, _) => Err(()),
        (
            Input::Loaded
            | Input::Finished
            | Input::Failed
            | Input::Pause
            | Input::Resume
            | Input::Busy
            | Input::Alive,
            Empty,
        ) => Err(()),
        (
            Input::Loaded
            | Input::Finished
            | Input::Failed
            | Input::Pause
            | Input::Resume
            | Input::Busy
            | Input::Alive,
            _,
        ) => stay,
    }
}

#[test]
fn every_state_meets_every_input() {
    for state in STATES {
        for input in INPUTS {
            let mut memory = Memory::new();
            let mut run = Run::new(&mut memory);
            let id = enter(&mut run, state);
            let Run { supervisor, ipc } = &mut run;
            let got: Result<Vec<Order>, ()> = match input {
                Input::Start => supervisor
                    .start(
                        ipc,
                        Place::Foreground,
                        OTHER,
                        1024,
                        Starter::Wearer,
                        Time(0),
                    )
                    .map(list)
                    .map_err(drop),
                Input::Loaded => supervisor.loaded(id).map(list).map_err(drop),
                Input::Finished => supervisor
                    .finished(id, Ok(()), Time(0))
                    .map(list)
                    .map_err(drop),
                Input::Failed => supervisor
                    .finished(id, Err(Cause::ArenaFull), Time(0))
                    .map(list)
                    .map_err(drop),
                Input::Dropped => supervisor
                    .dropped(ipc, id, Time(0))
                    .map(|(_, orders)| list(orders))
                    .map_err(drop),
                Input::Home => Ok(list(supervisor.home(Time(0)))),
                Input::Stop => supervisor.stop(id, Time(0)).map(list).map_err(drop),
                Input::Pause => supervisor.pause(id).map(list).map_err(drop),
                Input::Resume => supervisor.resume(id).map(list).map_err(drop),
                Input::Busy => supervisor
                    .slice(id, Slice::Busy, Time(9))
                    .map(list)
                    .map_err(drop),
                Input::Alive => supervisor
                    .slice(id, Slice::Alive, Time(9))
                    .map(list)
                    .map_err(drop),
                Input::Answer => supervisor
                    .answer(ipc, 77, Answer::Wait, Time(0))
                    .map(list)
                    .map_err(drop),
                Input::Expire => Ok(list(supervisor.expire(Time(ON_EXIT_MS)))),
            };
            let want = expected(state, input, id);
            let case = std::format!("{state:?} {input:?}");
            let (after, orders) = match (&got, &want) {
                (Err(()), Err(())) => (state, None),
                (Ok(orders), Ok((after, _))) => (*after, Some(orders)),
                _ => panic!("{case}: {got:?}, expected {want:?}"),
            };
            // A start in an empty slot names a new process.
            let new = matches!((input, state), (Input::Start, State::Empty));
            if let (Some(orders), Ok((_, wanted))) = (orders, &want) {
                if new {
                    assert!(loaded_process(orders).is_some(), "{case}");
                } else {
                    assert_eq!(orders, wanted, "{case}");
                }
            }
            // The app that waited starts when the old one is gone.
            assert_eq!(run.state(FG), after, "{case}");
        }
    }
}

#[test]
fn a_replaced_process_ends_fully_before_the_new_one_starts() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let old = run.running(Place::Foreground, APP);
    assert_eq!(
        run.start(Place::Foreground, OTHER, 100),
        Ok(vec![Order::Exit(old)])
    );
    // A later start takes the place of the one that waits.
    assert_eq!(run.start(Place::Foreground, App(3), 110), Ok(vec![]));
    assert_eq!(run.supervisor.next_deadline(), Some(Time(600)));
    assert!(list(run.supervisor.expire(Time(599))).is_empty());
    assert_eq!(list(run.supervisor.expire(Time(600))), [Order::Drop(old)]);
    assert_eq!(run.supervisor.next_deadline(), None);
    let orders = run.dropped(old, 600);
    let new = loaded_process(&orders).unwrap();
    assert_ne!(new, old);
    assert!(matches!(orders[..], [Order::Load { app: App(3), .. }]));
    assert_eq!(run.last(FG), Some(End::Replaced));
    assert_eq!(run.supervisor.loaded(old), Err(Error::Stale));
    assert_eq!(run.supervisor.stop(old, Time(700)), Err(Error::Stale));
    assert_eq!(
        run.supervisor.dropped(&mut run.ipc, old, Time(700)),
        Err(Error::Stale)
    );
}

#[test]
fn home_forgets_the_app_that_waits() {
    let mut memory = Memory::new();
    let mut run = Run::new(&mut memory);
    let old = run.running(Place::Foreground, APP);
    run.start(Place::Foreground, OTHER, 0).unwrap();
    assert!(list(run.supervisor.home(Time(1))).is_empty());
    let _ = run.finished(old, Ok(()), 2);
    assert!(run.dropped(old, 2).is_empty());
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
    assert_eq!(
        list(stop.unwrap()),
        [Order::WithdrawNotResponding, Order::Drop(id)]
    );
    // No error page: the wearer chose.
    assert!(run.dropped(id, 26_000).is_empty());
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
        assert_eq!(orders, [Order::WithdrawNotResponding, Order::Drop(id)]);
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
    let _ = run.supervisor.resume(id).unwrap();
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
    let _ = run.dropped(fg, 0);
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
    let id = loaded_process(&list(restart.unwrap())).unwrap();
    assert_eq!(run.supervisor.info(FG).process, Some((id, OTHER, 1024)));
    let again = run
        .supervisor
        .answer(&mut run.ipc, serial, Answer::Restart, Time(1));
    assert_eq!(again, Err(Refused::Stale));

    // A load failure, then another start and Home each close the page.
    let _ = run.finished(id, Err(Cause::Broken), 2);
    assert!(page(&run.dropped(id, 2)).is_some());
    let started = run.start(Place::Foreground, APP, 3).unwrap();
    assert_eq!(started[0], Order::WithdrawError);
    let id = loaded_process(&started).unwrap();
    let _ = run.finished(id, Err(Cause::NoArena), 4);
    assert!(page(&run.dropped(id, 4)).is_some());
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
    let orders = run.dropped(id, 0);
    assert!(matches!(orders[..], [Order::Load { app: OTHER, .. }]));
}

fn system_start(run: &mut Run<'_>, app: App, now: u64) -> Result<Vec<Order>, Refused> {
    let got = run.supervisor.start(
        &mut run.ipc,
        Place::Background,
        app,
        1024,
        Starter::System,
        Time(now),
    );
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
    let _ = run.finished(id, Ok(()), later);
    let _ = run.dropped(id, later);
    let id = loaded_process(&system_start(&mut run, APP, later).unwrap()).unwrap();
    let _ = run.finished(id, Err(Cause::Broken), later);
    assert!(!run.dropped(id, later).contains(&given_up));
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

/// What the owner of a process knows from the orders.
#[derive(Clone, Copy)]
struct Owned {
    id: ProcessId,
    arena_kb: u32,
    exit: Option<u64>,
    drop: bool,
    paused: bool,
}

#[derive(Default)]
struct Owner {
    processes: [Option<Owned>; PROCESSES],
    past: Vec<ProcessId>,
    pages: Vec<u32>,
    loads: u32,
    drops: u32,
    reached: [u32; 7],
}

impl Owner {
    fn owned(&mut self, id: ProcessId) -> &mut Owned {
        let owned = id.slot().of_mut(&mut self.processes).as_mut();
        let owned = owned.filter(|owned| owned.id == id);
        owned.expect("an order for a process that is not there")
    }

    fn carry_out(&mut self, orders: Orders, now: u64) {
        for order in orders.iter() {
            match order {
                Order::Load {
                    process, arena_kb, ..
                } => {
                    let cell = process.slot().of_mut(&mut self.processes);
                    assert!(cell.is_none(), "a slot was given twice");
                    assert!(!self.past.contains(&process));
                    *cell = Some(Owned {
                        id: process,
                        arena_kb,
                        exit: None,
                        drop: false,
                        paused: false,
                    });
                    self.past.push(process);
                    self.loads += 1;
                }
                Order::Exit(id) => {
                    let owned = self.owned(id);
                    assert!(owned.exit.is_none() && !owned.drop);
                    owned.exit = Some(now);
                    self.reached[0] += 1;
                }
                Order::Drop(id) => {
                    let owned = self.owned(id);
                    assert!(!owned.drop, "dropped twice");
                    owned.drop = true;
                    self.drops += 1;
                }
                Order::Pause(id) | Order::Resume(id) => {
                    let paused = matches!(order, Order::Pause(_));
                    let owned = self.owned(id);
                    assert!(!owned.drop);
                    owned.paused = paused;
                    self.reached[1] += 1;
                }
                Order::ShowError { serial, .. } => {
                    self.pages.push(serial);
                    self.reached[2] += 1;
                }
                Order::ShowNotResponding {
                    serial, process, ..
                } => {
                    assert_eq!(process.slot(), FG);
                    assert!(!self.owned(process).paused);
                    self.pages.push(serial);
                    self.reached[3] += 1;
                }
                Order::WithdrawError | Order::WithdrawNotResponding => self.reached[4] += 1,
                Order::NoticeFailed { .. } => self.reached[5] += 1,
                Order::NoticeGivenUp { .. } => self.reached[6] += 1,
            }
        }
    }
}

/// Opens things that only the end of the process takes away again.
fn use_ipc(ipc: &mut Ipc<'_>, random: &mut Random, id: ProcessId, peer: ProcessId) {
    let _ = ipc.requests.register(id, "s");
    let _ = ipc
        .requests
        .request(id, Target::Name("s"), &[1], Time(0), 10);
    let _ = ipc.topics.publish(id, "t", &[2]);
    let _ = ipc.operations.open(id);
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

#[test]
fn random_inputs_in_any_order_lose_no_process() {
    let mut reached = [0; 7];
    let mut loads = 0;
    for seed in 1..=64_u64 {
        let mut memory = Memory::new();
        random_run(
            seed.wrapping_mul(0x9e37_79b9_7f4a_7c15),
            &mut memory,
            &mut reached,
            &mut loads,
        );
    }
    assert!(loads > 1000, "{loads}");
    assert!(reached.iter().all(|count| *count > 20), "{reached:?}");
}

fn random_run(seed: u64, memory: &mut Memory, reached: &mut [u32; 7], loads: &mut u32) {
    let mut random = Random(seed);
    let mut run = Run::new(memory);
    let mut owner = Owner::default();
    // Some runs cross the end of the clock.
    let mut now = if seed & 8 == 0 {
        0
    } else {
        u64::MAX - 2_000_000
    };

    for _ in 0..3000 {
        now = now.saturating_add(random.below(800));
        let slot = Slot::ALL[random.below(4) as usize];
        let current = slot.of(&owner.processes).map(|owned| owned.id);
        // Mostly the live process of a slot, sometimes one from the past.
        let past = owner.past.len() as u64;
        let id = match current {
            Some(id) if random.below(6) != 0 => Some(id),
            _ if past > 0 => Some(owner.past[random.below(past) as usize]),
            _ => None,
        };
        let live = id.is_some_and(|id| id.slot().of(&owner.processes).is_some_and(|o| o.id == id));
        let input = random.below(12);
        let Run { supervisor, ipc } = &mut run;
        let orders = match (input, id) {
            (0, _) => {
                let place = [Place::Foreground, Place::Background][random.below(2) as usize];
                let starter = [Starter::Wearer, Starter::System][random.below(2) as usize];
                let app = App(random.below(3) as u32);
                let arena_kb = random.below(2048) as u32;
                supervisor
                    .start(ipc, place, app, arena_kb, starter, Time(now))
                    .unwrap_or_default()
            }
            (1, _) => {
                if random.below(4) == 0 {
                    supervisor.start_repl(ipc).unwrap_or_default()
                } else {
                    supervisor.expire(Time(now))
                }
            }
            (2, _) => {
                if random.below(8) == 0 {
                    supervisor.home(Time(now))
                } else {
                    let count = owner.pages.len() as u64;
                    let serial = match owner.pages.last() {
                        Some(last) if random.below(4) != 0 => *last,
                        _ => random.below(count + 2) as u32,
                    };
                    let answers = [Answer::Restart, Answer::Close, Answer::Wait, Answer::Stop];
                    let answer = answers[random.below(4) as usize];
                    supervisor
                        .answer(ipc, serial, answer, Time(now))
                        .unwrap_or_default()
                }
            }
            (_, None) => continue,
            (3, Some(id)) => {
                let got = supervisor.loaded(id);
                assert_eq!(got.is_ok(), live);
                got.unwrap_or_default()
            }
            (4, Some(id)) => {
                let causes = [Cause::Exception, Cause::ArenaFull, Cause::Broken];
                let outcome = if random.below(2) == 0 {
                    Ok(())
                } else {
                    Err(causes[random.below(3) as usize])
                };
                supervisor
                    .finished(id, outcome, Time(now))
                    .unwrap_or_default()
            }
            (5, Some(id)) => match supervisor.dropped(ipc, id, Time(now)) {
                Ok((closed, orders)) => {
                    assert!(owner.owned(id).drop, "closed before it was dropped");
                    let _ = closed;
                    *id.slot().of_mut(&mut owner.processes) = None;
                    orders
                }
                Err(_) => {
                    assert!(!live || !owner.owned(id).drop);
                    Orders::default()
                }
            },
            (6, Some(id)) => supervisor.stop(id, Time(now)).unwrap_or_default(),
            (7, Some(id)) => supervisor.pause(id).unwrap_or_default(),
            (8, Some(id)) => supervisor.resume(id).unwrap_or_default(),
            (9 | 10, Some(id)) => {
                // A long stretch of computing, so that the page is reached.
                now = now.saturating_add(random.below(3000));
                supervisor
                    .slice(id, Slice::Busy, Time(now))
                    .unwrap_or_default()
            }
            (_, Some(id)) if random.below(2) == 0 => supervisor
                .slice(id, Slice::Busy, Time(now))
                .unwrap_or_default(),
            (_, Some(id)) => {
                if live {
                    let peer = owner
                        .processes
                        .iter()
                        .flatten()
                        .map(|o| o.id)
                        .find(|p| *p != id);
                    use_ipc(ipc, &mut random, id, peer.unwrap_or(id));
                }
                supervisor
                    .slice(id, Slice::Alive, Time(now))
                    .unwrap_or_default()
            }
        };
        owner.carry_out(orders, now);
        check(&run.supervisor, &owner, now);
    }

    // Whatever happened, everything can be brought to an end.
    let Run { supervisor, ipc } = &mut run;
    owner.carry_out(supervisor.home(Time(now)), now);
    for _ in 0..3 {
        for owned in owner.processes.into_iter().flatten() {
            let orders = supervisor.stop(owned.id, Time(now)).unwrap();
            owner.carry_out(orders, now);
        }
        owner.carry_out(supervisor.expire(Time(u64::MAX)), now);
        for owned in owner.processes.into_iter().flatten() {
            let (_, orders) = supervisor.dropped(ipc, owned.id, Time(now)).unwrap();
            *owned.id.slot().of_mut(&mut owner.processes) = None;
            owner.carry_out(orders, now);
        }
    }
    assert!(owner.processes.iter().all(Option::is_none));
    assert_eq!(owner.loads, owner.drops);
    assert_eq!(supervisor.next_deadline(), None);
    assert_eq!(ipc.pool.used_pages(), (0, 0, 0));
    assert_eq!(ipc.next_deadline(), None);
    for (total, count) in reached.iter_mut().zip(owner.reached) {
        *total += count;
    }
    *loads += owner.loads;
}

/// The table and the owner agree, and the arenas fit.
fn check(supervisor: &Supervisor, owner: &Owner, now: u64) {
    let mut apps_kb = 0;
    for slot in Slot::ALL {
        let info = supervisor.info(slot);
        match slot.of(&owner.processes) {
            None => assert_eq!((info.state, info.process), (State::Empty, None)),
            Some(owned) => {
                assert_eq!(
                    info.process.map(|p| (p.0, p.2)),
                    Some((owned.id, owned.arena_kb))
                );
                assert_eq!(info.state == State::Ending, owned.drop);
                if info.state == State::Stopping {
                    let asked = owned.exit.expect("stopping without Exit");
                    let deadline = supervisor.next_deadline().unwrap();
                    assert!(deadline.0 <= now.saturating_add(ON_EXIT_MS), "{asked}");
                }
                if slot != Slot::Repl {
                    apps_kb += owned.arena_kb;
                }
            }
        }
    }
    assert!(apps_kb <= APPS_KB, "{apps_kb}");
}
