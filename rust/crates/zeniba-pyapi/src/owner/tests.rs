extern crate std;

use core::num::NonZeroU64;
use std::boxed::Box;
use std::collections::VecDeque;
use std::string::String;
use std::vec;
use std::vec::Vec;

use crate::process::ProcessState;
use zeniba_core::Event;
use zeniba_core::jobs::{Custody, Do, Then};
use zeniba_core::supervisor::{App, Cause, Place, Starter, State};
use zeniba_py::module::ModuleList;
use zeniba_py::{Answer, Files, Frame, Stat, Value};

use super::*;
use crate::runner::{ProcessHost, Program};
use crate::testing;

#[crate::py_module(name = "net")]
mod net {
    use super::Out;
    use crate::runner::ProcessHost;
    use zeniba_py::Fault;
    use zeniba_py::bind::{Callable, Py};

    /// Sets `on_exit`.
    #[py_fn]
    pub fn set(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut ProcessHost<Out>, number, ()| {
            Ok(host.state.on_exit.replace(number))
        })
    }

    /// Keeps a function that the test calls.
    #[py_fn]
    pub fn add(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut ProcessHost<Out>, number, ()| {
            Ok(host.platform.kept.replace(number))
        })
    }
}

static MODULES: ModuleList = ModuleList::new(&[
    &net::MODULE,
    &crate::badge::zeniba::MODULE,
    &crate::talk::ipc::MODULE,
]);

type Written = std::sync::Arc<std::sync::Mutex<Vec<u8>>>;

/// A platform whose output is kept where the test can read it.
struct Out {
    written: Written,
    /// The drive answers every question with "later", and then never.
    silent: bool,
    ipc: testing::Shared,
    woken: Woken,
    /// The function that `net.add` kept.
    kept: Option<u32>,
}

/// The processes that a call of one of them has woken.
type Woken = std::sync::Arc<std::sync::Mutex<zeniba_core::WakeSet>>;

impl Out {
    fn new(written: &Written, ipc: &testing::Shared, woken: &Woken) -> Self {
        Self {
            written: written.clone(),
            silent: false,
            ipc: ipc.clone(),
            woken: woken.clone(),
            kept: None,
        }
    }

    /// No output and no file is under the lock on `Ipc`, which all wait for.
    fn unlocked(&self) {
        drop(self.ipc.lock());
    }
}

impl Files for Out {
    fn stat(&mut self, _: &[u8]) -> Answer<Stat> {
        self.unlocked();
        Answer::Later(1 << 31)
    }

    fn read(&mut self, _: &[u8], _: u32, _: u32, _: &mut [u8]) -> Answer<usize> {
        self.unlocked();
        Answer::Later(1 << 31)
    }
}

impl Platform for Out {
    fn write(&mut self, bytes: &[u8]) {
        self.unlocked();
        self.written.lock().unwrap().extend_from_slice(bytes);
    }

    fn close_handle(&mut self, _: u16, _: NonZeroU64) {}

    fn wake(&mut self, set: zeniba_core::WakeSet) {
        let mut woken = self.woken.lock().unwrap();
        *woken = woken.union(set);
    }

    fn ticks_us(&mut self) -> u64 {
        NOW.with(|now| now.get())
    }

    fn unix_ns(&mut self) -> u64 {
        0
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        self.ipc.set(Time(NOW.with(|now| now.get()) / 1000));
        self.ipc.with(with)
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        match self.silent {
            true => Some(self),
            false => None,
        }
    }
}

fn runner(id: ProcessId, out: Out, program: Program<'_>) -> Result<Runner<'static, Out>, Cause> {
    Runner::new(
        id,
        leak(0, 16 * 1024),
        leak(Value::NULL, 512),
        leak(Frame::EMPTY, 32),
        Box::leak(Box::new(ProcessHost::new(
            out,
            Box::leak(Box::new(ProcessState::new())),
        ))),
        &MODULES,
        program,
    )
}

std::thread_local! {
    static NOW: core::cell::Cell<u64> = const { core::cell::Cell::new(0) };
}

/// A clock that has gone 250 µs on at each reading. So every chunk takes what
/// it is meant to, and the fuel stays.
#[derive(Default)]
struct Clock {
    readings: u32,
}

impl Shared for Clock {
    fn clock_us(&mut self) -> u64 {
        self.readings += 1;
        NOW.with(|now| {
            now.set(now.get() + 250);
            now.get()
        })
    }

    fn others_wait(&mut self) -> bool {
        false
    }
}

fn leak<T: Clone>(value: T, len: usize) -> &'static mut [T] {
    Box::leak(vec![value; len].into_boxed_slice())
}

/// The supervisor task and the two tasks that own processes.
struct System {
    supervisor: Supervisor,
    ipc: testing::Shared,
    clock: Clock,
    /// The slices that both tasks have run.
    ran: u32,
    front: Owner<'static, Out, 2>,
    back: Owner<'static, Out, 2>,
    orders: VecDeque<Order>,
    reports: VecDeque<Report>,
    written: Written,
    /// What each process has written, and how much when it was over.
    outputs: Vec<(ProcessId, Written, Option<usize>)>,
    /// Every `Exited` that an owner has said.
    exited: Vec<ProcessId>,
    /// The source of the app of each number.
    sources: Vec<&'static str>,
    seen: Vec<Order>,
    dropped: Vec<ProcessId>,
    woken: Woken,
}

impl System {
    fn new(sources: &[&'static str]) -> Self {
        NOW.with(|now| now.set(0));
        Self {
            supervisor: Supervisor::new(4096),
            ipc: testing::Shared::default(),
            clock: Clock::default(),
            ran: 0,
            front: Owner::new(),
            back: Owner::new(),
            orders: VecDeque::new(),
            reports: VecDeque::new(),
            written: Default::default(),
            outputs: Vec::new(),
            exited: Vec::new(),
            sources: sources.to_vec(),
            seen: Vec::new(),
            dropped: Vec::new(),
            woken: Default::default(),
        }
    }

    fn now(&mut self) -> Time {
        Time(NOW.with(|now| now.get()) / 1000)
    }

    fn give(&mut self, orders: Orders) {
        self.orders.extend(orders.iter());
    }

    fn start(&mut self, place: Place, app: u32) -> ProcessId {
        let now = self.now();
        let orders = self.supervisor.start(
            &mut self.ipc.lock(),
            place,
            App(app),
            1024,
            Starter::Wearer,
            now,
        );
        let orders = orders.unwrap();
        let id = orders.iter().find_map(|order| match order {
            Order::Load { process, .. } => Some(process),
            _ => None,
        });
        self.give(orders);
        id.unwrap()
    }

    /// A task says something. The supervisor gets it later.
    fn say(&mut self, said: Report) {
        if let Report::Exited(id) = said {
            self.exited.push(id);
            for (of, written, over) in &mut self.outputs {
                if *of == id && over.is_none() {
                    *over = Some(written.lock().unwrap().len());
                }
            }
        }
        self.reports.push_back(said);
    }

    /// The supervisor takes the oldest report.
    fn hear(&mut self) {
        let Some(said) = self.reports.pop_front() else {
            return;
        };
        if let Report::Dropped(id) = said {
            self.dropped.push(id);
        }
        let now = self.now();
        let (orders, closed) = report(&mut self.supervisor, &mut self.ipc.lock(), said, now);
        assert_eq!(closed.is_some(), matches!(said, Report::Dropped(_)));
        if let Some(closed) = closed {
            let mut woken = self.woken.lock().unwrap();
            *woken = woken.union(closed.wake);
        }
        self.give(orders);
    }

    /// Carries out the oldest order.
    fn order(&mut self) {
        let Some(order) = self.orders.pop_front() else {
            return;
        };
        self.seen.push(order);
        let owner = match to(order) {
            To::Front => &mut self.front,
            To::Back => &mut self.back,
            To::Screen => return,
        };
        let said = if let Order::Load { process, app, .. } = order {
            let source = self.sources[app.0 as usize].as_bytes();
            let written = Written::default();
            self.outputs.push((process, written.clone(), None));
            match runner(
                process,
                Out::new(&written, &self.ipc, &self.woken),
                Program::Source(source, "app.py"),
            ) {
                Ok(runner) => {
                    assert!(owner.take(runner).is_ok());
                    None
                }
                Err(cause) => Some(Report::Finished(process, Err(cause))),
            }
        } else {
            owner.order(order, &mut self.clock)
        };
        if let Some(said) = said {
            self.say(said);
        }
    }

    /// One turn of one task.
    fn step(&mut self, front: bool) {
        let now = self.now();
        let called = core::mem::take(&mut *self.woken.lock().unwrap());
        let woken = self.ipc.lock().expire(now).union(called);
        for slot in Slot::ALL {
            if woken.contains(slot) {
                self.front.wake(slot);
                self.back.wake(slot);
            }
        }
        let owner = match front {
            true => &mut self.front,
            false => &mut self.back,
        };
        if let Did::Ran(said) = owner.turn(&mut self.clock, None) {
            self.ran += 1;
            if let Some(said) = said {
                self.say(said);
            }
        }
    }

    fn supervise(&mut self) {
        NOW.with(|now| now.set(now.get() + 100));
        let now = self.now();
        let orders = self.supervisor.expire(now);
        self.give(orders);
    }

    /// One turn of each task and of the supervisor, every message taken at
    /// once.
    fn turn(&mut self) {
        for front in [true, false] {
            while !self.orders.is_empty() {
                self.order();
            }
            self.step(front);
            while !self.reports.is_empty() {
                self.hear();
            }
        }
        self.supervise();
    }

    fn turns(&mut self, count: u32) {
        for _ in 0..count {
            self.turn();
        }
    }

    /// All output, of one process after the other.
    fn written(&self) -> String {
        let mut all = self.written.lock().unwrap().clone();
        for (_, written, _) in &self.outputs {
            all.extend_from_slice(&written.lock().unwrap());
        }
        String::from_utf8(all).unwrap()
    }

    /// No process has written anything after its owner said `Exited`.
    fn assert_over_is_over(&self, context: &str) {
        for (id, written, over) in &self.outputs {
            let exited = self.exited.iter().filter(|&of| of == id).count();
            assert!(exited <= 1, "{context}: {id:?} exited {exited} times");
            let length = written.lock().unwrap().len();
            if let Some(over) = over {
                assert_eq!(length, *over, "{context}: {id:?} wrote after Exited");
            }
        }
    }

    fn state(&self, slot: Slot) -> State {
        self.supervisor.info(slot).state
    }
}

const FG: Slot = Slot::Foreground;
const SPIN: &str = "while True:\n    pass\n";

#[test]
fn a_program_loads_runs_and_is_dropped_once() {
    let mut system = System::new(&["print('hi')\n"]);
    let id = system.start(Place::Foreground, 0);
    system.turns(50);
    assert_eq!(system.written(), "hi\n");
    assert_eq!(system.state(FG), State::Empty);
    assert_eq!(system.dropped, [id]);
}

#[test]
fn a_failure_writes_its_traceback_and_shows_the_page() {
    let mut system = System::new(&["raise ValueError('no')\n"]);
    let id = system.start(Place::Foreground, 0);
    system.turns(100);
    assert!(
        system.written().contains("ValueError: no"),
        "{}",
        system.written()
    );
    assert_eq!(system.dropped, [id]);
    let mut seen = system.seen.iter();
    assert!(seen.any(|o| matches!(o, Order::ShowError { .. })));
}

#[test]
fn a_busy_foreground_process_is_asked_about_and_home_ends_it() {
    let mut system = System::new(&[SPIN]);
    let id = system.start(Place::Foreground, 0);
    let asked = |system: &System| {
        let mut orders = system.seen.iter();
        orders.any(|order| matches!(order, Order::ShowNotResponding { .. }))
    };
    while system.now().0 < 4_900 {
        system.turn();
    }
    assert!(!asked(&system));
    while system.now().0 < 5_200 {
        system.turn();
    }
    assert!(asked(&system));
    let now = system.now();
    let orders = system.supervisor.home(now);
    system.give(orders);
    system.turns(5);
    assert_eq!(system.state(FG), State::Empty);
    assert_eq!(system.dropped, [id]);
}

#[test]
fn a_pause_stops_the_turns_and_a_resume_brings_them_back() {
    let mut system = System::new(&[SPIN]);
    let id = system.start(Place::Foreground, 0);
    system.turns(10);
    let orders = system.supervisor.pause(id).unwrap();
    system.give(orders);
    system.turn();
    let ran = system.ran;
    system.turns(10);
    assert_eq!(system.ran, ran);
    let orders = {
        let now = system.now();
        system.supervisor.resume(id, now)
    }
    .unwrap();
    system.give(orders);
    system.turns(2);
    assert!(system.ran > ran);
}

#[test]
fn two_background_processes_take_turns_in_slices_of_chunks() {
    let mut system = System::new(&[SPIN]);
    let first = system.start(Place::Background, 0);
    let second = system.start(Place::Background, 0);
    system.turns(2);
    let mut readings = Vec::new();
    for _ in 0..4 {
        let before = system.clock.readings;
        assert!(matches!(
            system.back.turn(&mut system.clock, None),
            Did::Ran(None)
        ));
        readings.push(system.clock.readings - before);
    }
    // Chunks of 250 µs until 2.4 ms have passed, and a reading before the turn,
    // one before the first chunk and one after the slice.
    assert_eq!(readings, [13, 13, 13, 13]);
    assert_ne!(first, second);
}

const ON_EXIT: &str = "import net, time\ndef bye():\n    print('bye')\nnet.set(bye)\n\
                       print('a')\ntime.sleep_ms(3)\nprint('b')\n";
const TICKS: &str = "import time\nwhile True:\n    time.sleep_ms(2)\n    print('t')\n";

#[test]
fn a_stop_at_any_turn_drops_once() {
    let plain = "import time\nprint('a')\ntime.sleep_ms(3)\nprint('b')\n";
    for source in [plain, ON_EXIT] {
        let mut said_bye = 0;
        for after in 0..60 {
            let mut system = System::new(&[source]);
            let id = system.start(Place::Foreground, 0);
            system.turns(after);
            let now = system.now();
            if let Ok(orders) = system.supervisor.stop(id, now) {
                system.give(orders);
            }
            system.turns(100);
            assert_eq!(system.state(FG), State::Empty, "{after}");
            assert_eq!(system.dropped, [id], "{after}");
            system.assert_over_is_over("stop");
            said_bye += u32::from(system.written().contains("bye"));
        }
        assert_eq!(said_bye > 0, source == ON_EXIT, "{said_bye}");
    }
}

/// xorshift, so that a failure comes again.
fn random(state: &mut u64, below: u64) -> u64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    *state % below
}

/// Orders and reports are on their way while the other side goes on.
#[test]
fn messages_in_any_order_drop_every_process_once() {
    let sources = [TICKS, ON_EXIT, "raise ValueError\n", SPIN];
    for seed in 1..300_u64 {
        let state = &mut (seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1);
        let mut system = System::new(&sources);
        let mut ids = vec![
            system.start(Place::Foreground, random(state, 4) as u32),
            system.start(Place::Background, random(state, 4) as u32),
        ];
        for _ in 0..400 {
            match random(state, 16) {
                0..=2 => system.order(),
                3..=5 => system.hear(),
                6..=9 => system.step(true),
                10..=13 => system.step(false),
                14 => system.supervise(),
                _ if random(state, 4) == 0 => {
                    let now = system.now();
                    let id = ids[random(state, 2) as usize];
                    if let Ok(orders) = system.supervisor.stop(id, now) {
                        system.give(orders);
                    }
                }
                _ => {}
            }
        }
        for &id in &ids {
            let now = system.now();
            if let Ok(orders) = system.supervisor.stop(id, now) {
                system.give(orders);
            }
        }
        system.turns(200);
        ids.sort_by_key(|id| id.slot() as u8);
        system.dropped.sort_by_key(|id| id.slot() as u8);
        assert_eq!(system.dropped, ids, "seed {seed}");
        system.assert_over_is_over(&std::format!("seed {seed}"));
    }
}

/// Between `Exited` and `Drop` nothing brings the program back.
#[test]
fn a_process_that_is_over_gets_no_turn() {
    let mut system = System::new(&[TICKS]);
    let id = system.start(Place::Foreground, 0);
    while !system.written().contains('t') {
        system.turn();
    }
    let until = Time(system.now().0 + 500);
    let exit = Order::Exit(id, until);
    let said = system.front.order(exit, &mut system.clock);
    assert_eq!(said, Some(Report::Exited(id)));
    let written = system.written();
    // The timer of the sleep fires, an event comes and a result.
    NOW.with(|now| now.set(now.get() + 10_000));
    let now = system.now();
    let woken = system.ipc.lock().expire(now);
    assert!(woken.contains(FG));
    system.front.wake(FG);
    let event = Event { kind: 1, arg: 0 };
    let posted = system.ipc.lock().events.post(id, event).unwrap();
    assert!(posted.contains(FG));
    system.front.wake(FG);
    assert!(!system.front.deliver(id, 1, Value::NONE, now));
    for _ in 0..5 {
        let did = system.front.turn(&mut system.clock, None);
        assert_eq!(did, Did::Rest { until_us: None });
    }
    assert_eq!(system.written(), written);
}

#[test]
fn a_sign_of_life_in_one_chunk_counts_for_the_slice() {
    let mut system = System::new(&[SPIN]);
    let id = system.start(Place::Foreground, 0);
    system.turns(5);
    let turn = |system: &mut System| match system.front.turn(&mut system.clock, None) {
        Did::Ran(Some(Report::Slice(of, slice, _))) if of == id => slice,
        other => panic!("{other:?}"),
    };
    assert_eq!(turn(&mut system), Slice::Busy);
    system.front.runner(id).unwrap().host().unwrap().state.alive = true;
    let readings = system.clock.readings;
    assert_eq!(turn(&mut system), Slice::Alive);
    let chunks = system.clock.readings - readings - 3;
    assert!(chunks > 1, "the later chunks are busy");
    assert_eq!(turn(&mut system), Slice::Busy);
}

#[test]
fn a_load_that_the_drive_never_answers_is_given_up() {
    let mut system = System::new(&[]);
    let id = system.start(Place::Foreground, 0);
    let written = Written::default();
    let mut out = Out::new(&written, &system.ipc, &system.woken);
    out.silent = true;
    let made = runner(id, out, Program::File("/app.py")).unwrap();
    assert!(system.front.take(made).is_ok());
    let until_us = loop {
        match system.front.turn(&mut system.clock, None) {
            Did::Rest { until_us } => break until_us.unwrap(),
            Did::Ran(said) => assert!(matches!(said, None | Some(Report::Slice(..)))),
        }
    };
    NOW.with(|now| now.set(until_us - 1_000));
    let rest = Did::Rest {
        until_us: Some(until_us),
    };
    assert_eq!(system.front.turn(&mut system.clock, None), rest);
    NOW.with(|now| now.set(until_us));
    let failed = Did::Ran(Some(Report::Finished(id, Err(Cause::Broken))));
    assert_eq!(system.front.turn(&mut system.clock, None), failed);
    assert_eq!(
        written.lock().unwrap().as_slice(),
        b"OSError: the drive did not answer\n"
    );
}

#[test]
fn a_process_that_sleeps_rests_until_its_timer() {
    let mut system = System::new(&["import time\ntime.sleep_ms(50)\nprint('up')\n"]);
    system.start(Place::Background, 0);
    // Until it has loaded and reached the sleep.
    let mut ran = 0;
    for _ in 0..20 {
        ran = system.ran;
        system.turn();
        if system.ran == ran {
            break;
        }
    }
    system.turns(5);
    assert_eq!(system.ran, ran);
    assert!(system.now().0 < 50);
    assert_eq!(system.written(), "");
    while system.now().0 < 100 {
        system.turn();
    }
    assert_eq!(system.written(), "up\n");
    assert_eq!(system.state(Slot::Background0), State::Empty);
}

#[test]
fn orders_go_to_the_task_that_has_the_process() {
    let mut system = System::new(&[SPIN]);
    let foreground = system.start(Place::Foreground, 0);
    let background = system.start(Place::Background, 0);
    assert_eq!(to(Order::Drop(foreground)), To::Front);
    assert_eq!(to(Order::Exit(background, Time(0))), To::Back);
    assert_eq!(to(Order::WithdrawError), To::Screen);
    // A drop of a process that was never made is answered all the same.
    let said = system
        .back
        .order(Order::Drop(foreground), &mut system.clock);
    assert_eq!(said, Some(Report::Dropped(foreground)));
}

/// An `Exit` that comes after the supervisor has given up.
#[test]
fn an_exit_that_comes_too_late_starts_no_on_exit() {
    for late in [false, true] {
        let mut system = System::new(&[ON_EXIT]);
        let id = system.start(Place::Foreground, 0);
        while !system.written().contains('a') {
            system.turn();
        }
        let until = Time(system.now().0 + 500);
        if late {
            NOW.with(|now| now.set(until.0 * 1000));
        }
        let said = system
            .front
            .order(Order::Exit(id, until), &mut system.clock);
        assert_eq!(said, late.then_some(Report::Exited(id)), "{late}");
        for _ in 0..20 {
            let _ = system.front.turn(&mut system.clock, None);
        }
        assert_eq!(system.written().contains("bye"), !late);
    }
}

/// The 5 s of "not responding" are counted between the slices, not between the
/// times at which the supervisor hears of them.
#[test]
fn reports_that_wait_keep_the_time_of_their_slice() {
    for apart in [1_000, 6_000] {
        let mut system = System::new(&[SPIN]);
        system.start(Place::Foreground, 0);
        system.turns(5);
        system.step(true);
        NOW.with(|now| now.set(now.get() + apart * 1000));
        system.step(true);
        // Both are heard now, and long after.
        NOW.with(|now| now.set(now.get() + 20_000_000));
        while !system.reports.is_empty() {
            system.hear();
        }
        let mut orders = system.orders.iter();
        let asked = orders.any(|order| matches!(order, Order::ShowNotResponding { .. }));
        assert_eq!(asked, apart == 6_000, "{apart}");
    }
}

/// The time of `Exit` holds also for an `on_exit` that was asked for in time
/// and has its first turn, or its next one, too late.
#[test]
fn an_on_exit_gets_no_turn_at_the_time_of_exit() {
    const LOOPS: &str = "import net, time\ndef bye():\n    while True:\n        \
                         time.sleep_ms(2)\n        print('bye')\nnet.set(bye)\nprint('a')\n\
                         while True:\n    time.sleep_ms(1)\n";
    for started in [false, true] {
        let mut system = System::new(&[LOOPS]);
        let id = system.start(Place::Foreground, 0);
        while !system.written().contains('a') {
            system.turn();
        }
        let until = Time(system.now().0 + 500);
        let exit = Order::Exit(id, until);
        assert_eq!(system.front.order(exit, &mut system.clock), None);
        while started && !system.written().contains("bye") {
            system.step(true);
        }
        NOW.with(|now| now.set(until.0 * 1000));
        let written = system.written();
        assert_eq!(written.contains("bye"), started);
        for _ in 0..5 {
            system.front.wake(FG);
            let did = system.front.turn(&mut system.clock, None);
            assert_eq!(did, Did::Rest { until_us: None }, "{started}");
        }
        assert_eq!(system.written(), written, "{started}");
    }
}

/// A job that gives its process back after the time of `Exit` has passed: the
/// owner hears of the `Exit` then, and a wake-up runs nothing before `Drop`.
#[test]
fn a_process_back_from_a_job_after_the_time_of_exit_gets_no_turn() {
    const SLEEPS: &str = "import time\nprint('a')\nwhile True:\n    \
                          time.sleep_ms(2)\n    print('t')\n";
    let mut system = System::new(&[SLEEPS]);
    let id = system.start(Place::Foreground, 0);
    while !system.written().contains('a') {
        system.turn();
    }
    let mut custody = Custody::new();
    let op = system.ipc.lock().operations.open(id).unwrap();
    assert_eq!(custody.lend(op), Ok(false));
    let until = Time(system.now().0 + 500);
    assert_eq!(custody.order(Order::Exit(id, until)), Do::Cancel(op));
    NOW.with(|now| now.set(until.0 * 1000 + 100_000));
    let then = custody.returned(op, None).map(|back| back.then);
    assert_eq!(then, Some(Then::Exit(until)));
    let said = system
        .front
        .order(Order::Exit(id, until), &mut system.clock);
    assert_eq!(said, Some(Report::Exited(id)));
    let written = system.written();
    for _ in 0..5 {
        system.front.wake(FG);
        let did = system.front.turn(&mut system.clock, None);
        assert_eq!(did, Did::Rest { until_us: None });
    }
    assert_eq!(system.written(), written);
}

impl System {
    /// What the process `id` has written.
    fn output(&self, id: ProcessId) -> String {
        let mut all = self.outputs.iter().filter(|(of, ..)| *of == id);
        let written = all
            .next()
            .map(|(_, written, _)| written.lock().unwrap().clone());
        String::from_utf8(written.unwrap_or_default()).unwrap()
    }
}

#[test]
fn a_request_gets_the_reply_of_the_service() {
    let server = "import ipc\ns = ipc.serve('echo')\nwhile True:\n    value, call = s.recv()\n    \
                  print('got', value)\n    print(call.reply([value, 1]), call.reply(2))\n";
    let client = "import ipc, time\ntime.sleep_ms(100)\n\
                  print(ipc.request('echo', {'a': (1.5, b'x', None, True)}))\n\
                  try:\n    ipc.request('none', 1)\nexcept ipc.Missing as error:\n    \
                  print('missing', error.errno)\n\
                  try:\n    ipc.serve('echo')\nexcept ipc.Busy:\n    print('busy')\n\
                  try:\n    ipc.serve('a b/c')\nexcept ValueError:\n    print('name')\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(1000);
    assert_eq!(
        system.output(client),
        "[{'a': [1.5, b'x', None, True]}, 1]\nmissing 2\nbusy\nname\n"
    );
    assert_eq!(
        system.output(server),
        "got {'a': [1.5, b'x', None, True]}\nTrue False\n"
    );
}

#[test]
fn a_subscription_gets_the_values_and_hears_of_a_lost_publisher() {
    let publisher = "import ipc, time\ntime.sleep_ms(100)\nipc.publish('level', 5)\n\
                     time.sleep_ms(50)\nipc.publish('level', 6)\ntime.sleep_ms(50)\n";
    let subscriber = "import ipc\ns = ipc.subscribe('level')\n\
                      try:\n    s.recv(timeout_ms=0)\nexcept ipc.Timeout:\n    print('empty')\n\
                      print(s.recv())\nprint(s.recv())\n\
                      try:\n    s.recv()\nexcept ipc.PeerGone:\n    print('gone')\n\
                      try:\n    s.recv(timeout_ms=30)\nexcept ipc.Timeout:\n    print('quiet')\n";
    let mut system = System::new(&[publisher, subscriber]);
    system.start(Place::Background, 0);
    let subscriber = system.start(Place::Foreground, 1);
    system.turns(2000);
    assert_eq!(system.output(subscriber), "empty\n5\n6\ngone\nquiet\n");
}

/// READY promises nothing: a request can end before it is taken. `recv` with
/// no time says so, and the loop still hears ticks and buttons.
#[test]
fn a_request_that_ends_after_ready_leaves_the_loop_free() {
    let server = "import ipc, time, zeniba\ns = ipc.serve('x')\n\
                  ticks = 0\nfor kind, what in zeniba.events(every=100, watch=[s]):\n    \
                  if kind == zeniba.READY:\n        print(what is s)\n        \
                  time.sleep_ms(50)\n        \
                  try:\n            s.recv(timeout_ms=0)\n            print('got')\n        \
                  except ipc.Timeout:\n            print('late')\n    \
                  elif kind == zeniba.TICK:\n        ticks += 1\n        \
                  if ticks == 20:\n            break\n    \
                  else:\n        print('button', kind)\n\
                  print('ticked')\n";
    let client = "import ipc, time\ntime.sleep_ms(600)\n\
                  try:\n    ipc.request('x', 1, timeout_ms=10)\nexcept ipc.Timeout:\n    \
                  print('timeout')\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Foreground, 0);
    let client = system.start(Place::Background, 1);
    for _ in 0..20000 {
        if system.output(server).contains("late") {
            break;
        }
        system.turn();
    }
    assert!(
        system.output(server).contains("late"),
        "{}",
        system.written()
    );
    for down in [true, false] {
        let posted = system.ipc.lock().events.button(server, 0, down).unwrap();
        *system.woken.lock().unwrap() = posted;
        system.turns(2);
    }
    system.turns(20000);
    assert_eq!(system.output(client), "timeout\n");
    assert_eq!(
        system.output(server),
        "True\nlate\nbutton 1\nbutton 2\nticked\n"
    );
}

#[test]
fn a_closed_watched_object_is_told_once() {
    let program = "import ipc, zeniba\ns = ipc.serve('y')\n\
                   for watch, error in (([1], TypeError), ([s] * 9, ValueError), (s, TypeError)):\n    \
                   try:\n        zeniba.events(watch=watch)\n    except error:\n        \
                   print('refused')\ne = zeniba.events(every=5, watch=[s])\ns.close()\n\
                   print([next(e)[0] for _ in range(4)])\n\
                   try:\n    s.recv(timeout_ms=0)\nexcept OSError:\n    print('closed')\n\
                   again = ipc.serve('y')\nprint('again')\n";
    let mut system = System::new(&[program]);
    let id = system.start(Place::Foreground, 0);
    system.turns(500);
    assert_eq!(
        system.output(id),
        "refused\nrefused\nrefused\n[4, 3, 3, 3]\nclosed\nagain\n"
    );
}

/// Fills the arena until `free` small blocks of it are left.
const FILL: &str = "
def fill(free):
    node = None
    try:
        while True:
            node = (node,)
    except MemoryError:
        pass
    while free > 0 and node is not None:
        node = node[0]
        free -= 1
    return node
";

/// A `recv` that fails for memory leaves what it was to get as it was,
/// wherever the memory ends, also when the program receives something else
/// before it asks again. With another call open, each reply goes to its own
/// client.
#[test]
fn a_recv_without_memory_loses_and_mixes_up_nothing() {
    let server = std::format!(
        "import ipc, time\n{FILL}
s = ipc.serve('x')
failed = [0, 0]
for free in range(0, 160):
    first, call = s.recv()
    time.sleep_ms(30)
    node = fill(free)
    try:
        second, other = s.recv(timeout_ms=1000)
    except MemoryError:
        node = None
        failed[0] += 1
        second, other = s.recv(timeout_ms=1000)
    node = None
    t = ipc.subscribe('level')
    node = fill(free)
    try:
        level = t.recv(timeout_ms=0)
    except MemoryError:
        node = None
        failed[1] += 1
        # Something else comes in between.
        call.reply(first)
        first, call = other.reply(second), None
        third, call = s.recv()
        call.reply(third)
        first = None
        level = t.recv(timeout_ms=0)
    node = None
    assert level == ['level', [1.5, 'text']], level
    if first is not None:
        call.reply(first)
        other.reply(second)
    t.close()
print(failed[0] > 3, failed[1] > 3)
while True:
    value, call = s.recv()
    call.reply(value)
"
    );
    let client = |who: &str, first: &str| {
        std::format!(
            "import ipc, time\ntime.sleep_ms(1000)\n{first}\
             for i in range(310):\n    \
             sent = ['{who}', i, [1.5, 'a text', b'bytes'], {{'key': [i]}}]\n    \
             got = ipc.request('x', sent, timeout_ms=30000)\n    \
             if got != sent:\n        print('{who} got', got)\n\
             print('done')\ntime.sleep_ms(1000000)\n"
        )
    };
    let a = client("A", "ipc.publish('level', ['level', [1.5, 'text']])\n");
    // The client runs out of memory too, wherever a reply finds it. A reply
    // that cannot be made is lost, and takes up none of the requests that a
    // program may have open.
    let b = std::format!(
        "import ipc, time\ntime.sleep_ms(1000)\n{FILL}
failed = 0
for i in range(150):
    sent = ['B', i, [1.5, 'a text', b'bytes'], {{'key': [i]}}]
    node = fill(i)
    try:
        got = ipc.request('x', sent, timeout_ms=30000)
    except MemoryError:
        node = None
        failed += 1
        got = ipc.request('x', sent, timeout_ms=30000)
    node = None
    if got != sent:
        print('B got', got)
print('done', failed > 3)
time.sleep_ms(1000000)
"
    );
    let leaked = |source: String| -> &'static str { Box::leak(source.into_boxed_str()) };
    let mut system = System::new(&[leaked(server), leaked(a), leaked(b)]);
    let server = system.start(Place::Foreground, 0);
    let a = system.start(Place::Background, 1);
    let b = system.start(Place::Background, 2);
    system.turns(100_000);
    assert!(
        system.output(server).starts_with("True True\n"),
        "{}",
        system.output(server)
    );
    assert_eq!(system.output(a), "done\n");
    assert_eq!(system.output(b), "done True\n");
}

/// A publisher that leaves after a `recv` has failed takes its value with it:
/// the next `recv` raises, and does not then give the old value.
#[test]
fn a_value_that_could_not_be_made_goes_with_its_publisher() {
    let subscriber = std::format!(
        "import ipc, time\n{FILL}
t = ipc.subscribe('level')
time.sleep_ms(1000)
node = fill(0)
try:
    t.recv(timeout_ms=0)
except MemoryError:
    print('no memory')
node = None
ipc.publish('failed', 1)
time.sleep_ms(2000)
for i in range(2):
    try:
        print(t.recv(timeout_ms=0))
    except ipc.PeerGone:
        print('gone')
    except ipc.Timeout:
        print('nothing')
"
    );
    let publisher = "import ipc\nfailed = ipc.subscribe('failed')\n\
                     ipc.publish('level', [1.5, 'text', [2], {'k': 3}])\nfailed.recv()\n";
    let leaked: &'static str = Box::leak(subscriber.into_boxed_str());
    let mut system = System::new(&[leaked, publisher]);
    let subscriber = system.start(Place::Foreground, 0);
    system.start(Place::Background, 1);
    system.turns(20_000);
    assert_eq!(system.output(subscriber), "no memory\ngone\nnothing\n");
}

/// A request that can no longer be answered makes room in the table of calls
/// before one that can.
#[test]
fn a_request_that_has_time_keeps_its_call() {
    let server = "import ipc, time\ns = ipc.serve('x')\n\
                  value, first = s.recv()\nprint(value)\n\
                  taken = 0\nwhile True:\n    try:\n        value, call = s.recv(timeout_ms=1000)\n    except ipc.Timeout:\n        break\n    taken += 1\n\
                  print(taken > 8, first.reply('kept'))\n";
    let patient = "import ipc, time\ntime.sleep_ms(1000)\n\
                   print(ipc.request('x', 'patient', timeout_ms=60000))\n";
    let hasty = "import ipc, time\ntime.sleep_ms(1100)\n\
                 for i in range(12):\n    try:\n        ipc.request('x', i, timeout_ms=100)\n    \
                 except ipc.Timeout:\n        pass\nprint('done')\n";
    let mut system = System::new(&[server, patient, hasty]);
    let server = system.start(Place::Foreground, 0);
    let patient = system.start(Place::Background, 1);
    let hasty = system.start(Place::Background, 2);
    system.turns(20_000);
    assert_eq!(system.output(server), "patient\nTrue True\n");
    assert_eq!(system.output(patient), "kept\n");
    assert_eq!(system.output(hasty), "done\n");
}

/// A refused argument says which it was.
#[test]
fn a_refused_argument_of_ipc_says_why() {
    let source = "import ipc\ndef why(call):\n    try:\n        call()\n    \
                  except ValueError as error:\n        print(error)\n\
                  why(lambda: ipc.serve('A'))\ns = ipc.serve('a')\n\
                  why(lambda: ipc.serve('b'))\nwhy(lambda: ipc.request('a', 1, timeout_ms=0))\n\
                  why(lambda: ipc.publish('t', 'x' * 3000))\n\
                  why(lambda: ipc.publish('t', {'k' * 3000: 1}))\n\
                  why(lambda: ipc.publish('t', ['x' * 300] * 2))\n\
                  why(lambda: ipc.subscribe('a' * 3000))\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(2000);
    assert_eq!(
        system.output(id),
        "bad name\na program has one service\ntimeout_ms must be 1 to 60000\n\
         value too long or too deep\nvalue too long or too deep\n\
         value too long or too deep\nbad name\n"
    );
}

/// `events` keeps what its `watch` list holds when it is made.
#[test]
fn a_later_change_of_the_watch_list_does_nothing() {
    let watcher = "import ipc, time, zeniba\na = ipc.subscribe('a')\nb = ipc.subscribe('b')\n\
                   watch = [a]\nevents = zeniba.events(watch=watch)\nwatch[0] = b\n\
                   watch.append(b)\nipc.publish('ready', 1)\nkind, what = next(events)\n\
                   print(kind == zeniba.READY, what is a, what.recv(timeout_ms=0))\n";
    let publisher = "import ipc\nready = ipc.subscribe('ready')\nready.recv()\n\
                     ipc.publish('a', 'for a')\nready.recv()\n";
    let mut system = System::new(&[watcher, publisher]);
    let watcher = system.start(Place::Foreground, 0);
    system.start(Place::Background, 1);
    system.turns(5000);
    assert_eq!(system.output(watcher), "True True for a\n");
}

/// What is there when a wait ends is given, however late that is.
#[test]
fn a_value_that_is_there_after_the_time_is_given() {
    let subscriber = "import ipc\ns = ipc.subscribe('level')\nprint('waits')\n\
                      print(s.recv(timeout_ms=20))\n";
    let publisher = "import ipc, time\nipc.subscribe('go').recv()\nipc.publish('level', 7)\n\
                     time.sleep_ms(100000)\n";
    let mut system = System::new(&[subscriber, publisher]);
    let id = system.start(Place::Foreground, 0);
    system.start(Place::Background, 1);
    for _ in 0..2000 {
        system.turn();
        if system.output(id) == "waits\n" {
            break;
        }
    }
    // The subscriber gets no turn for far longer than its time, in which the
    // value comes.
    let now = system.now();
    let woken = system.ipc.lock().topics.publish(id, "go", &[0]).unwrap();
    let all = system.woken.lock().unwrap().union(woken);
    *system.woken.lock().unwrap() = all;
    for _ in 0..2000 {
        system.step(false);
        system.supervise();
    }
    assert!(system.now().0 > now.0 + 100);
    system.turns(100);
    assert_eq!(system.output(id), "waits\n7\n");
}

/// A dictionary that had many keys is refused, not walked in one long step. A
/// copy of it has only the keys it has now.
#[test]
fn a_dictionary_with_many_deleted_keys_is_refused() {
    let source = "import ipc\n\
                  def with_deleted(n):\n    d = {}\n    for i in range(n):\n        d[i] = i\n    \
                  d['kept'] = 1\n    for i in range(n):\n        del d[i]\n    return d\n\
                  d = with_deleted(600)\nipc.publish('t', d)\nprint('published')\n\
                  try:\n    ipc.publish('t', [d, d])\nexcept ValueError as error:\n    \
                  print(error)\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(20_000);
    assert_eq!(system.output(id), "published\nvalue too long or too deep\n");
}

/// The 1,024 places are those of the whole value: a dictionary that has no key
/// left uses them up like any other, and so does one that is there many times.
#[test]
fn deleted_keys_count_for_the_whole_value() {
    let source = "import ipc\nd = {}\ni = 0\nwhile i < 600:\n    d[i] = i\n    i += 1\n\
                  i = 0\nwhile i < 600:\n    del d[i]\n    i += 1\n\
                  ipc.publish('t', d)\nprint('once')\n\
                  for value in ([d, d], (d,) * 8):\n    try:\n        ipc.publish('t', value)\n    \
                  except ValueError as error:\n        print(error)\n\
                  ipc.publish('t', [dict(d)] * 8)\nipc.publish('t', [d.copy()] * 8)\n\
                  print('copies')\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(20_000);
    assert_eq!(
        system.output(id),
        "once\nvalue too long or too deep\nvalue too long or too deep\ncopies\n"
    );
}

/// The live key before the deleted ones, and many dictionaries that have no
/// key left: each uses up places.
#[test]
fn deleted_keys_behind_a_key_and_in_many_dictionaries_count() {
    let source = "import ipc\ndef emptied(first, n):\n    d = {}\n    if first:\n        \
                  d['kept'] = 1\n    i = 0\n    while i < n:\n        d[i] = i\n        i += 1\n    \
                  i = 0\n    while i < n:\n        del d[i]\n        i += 1\n    return d\n\
                  def send(value):\n    try:\n        ipc.publish('t', value)\n        \
                  print('sent')\n    except ValueError as error:\n        print(error)\n\
                  a = emptied(True, 600)\nsend(a)\nsend([a, a])\nsend([dict(a), a.copy()])\n\
                  a = None\nmany = [emptied(False, 300), emptied(False, 300), \
                  emptied(False, 300)]\nsend(many)\nmany.append(emptied(False, 300))\nsend(many)\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(20_000);
    assert_eq!(
        system.output(id),
        "sent\nvalue too long or too deep\nsent\nsent\nvalue too long or too deep\n"
    );
}

/// A name that is too long is refused unread, as `bytes` too, which are not
/// asked first whether they are a text. A short one is.
#[test]
fn a_long_name_of_bytes_is_not_decoded() {
    let source = "import ipc\n\
                  calls = (ipc.serve, ipc.subscribe, ipc.unpublish,\n         \
                  lambda name: ipc.publish(name, 1), lambda name: ipc.request(name, 1))\n\
                  for name in (b'a' * 32 + b'\\xff', b'\\xff'):\n    for call in calls:\n        \
                  try:\n            call(name)\n        except UnicodeError:\n            \
                  print('unicode')\n        except ValueError as error:\n            \
                  print(error)\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(5000);
    assert_eq!(
        system.output(id),
        "bad name\n".repeat(5) + &"unicode\n".repeat(5)
    );
}

/// Reading the number of an exception of `ipc` does not change its text.
#[test]
fn an_exception_of_ipc_keeps_its_text() {
    let source = "import ipc\ntry:\n    ipc.request('none', 1)\nexcept ipc.Missing as error:\n    \
                  print(str(error))\n    print(error.errno, error.args)\n    print(str(error))\n\
                  print(str(ipc.Timeout(110)), str(ipc.PeerGone(104)), str(ipc.Busy(16)))\n\
                  print(OSError(105))\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(2000);
    assert_eq!(
        system.output(id),
        "[Errno 2] ENOENT\n2 (2,)\n[Errno 2] ENOENT\n\
         [Errno 110] ETIMEDOUT [Errno 104] ECONNRESET [Errno 16] EBUSY\n[Errno 105] ENOBUFS\n"
    );
}

/// Bytes go both ways, in pieces, and the reader gets the end.
#[test]
fn a_stream_carries_bytes_to_its_end() {
    let server = "import ipc, time\ns = ipc.serve('x')\n\
                  value, call = s.recv()\n\
                  out = value['out']\n\
                  sent = bytes(range(256)) * 40\n\
                  mine, theirs = ipc.stream(call, 'r')\n\
                  call.reply([theirs])\n\
                  while sent:\n    sent = sent[out.write(sent):]\n\
                  out.close()\n\
                  got = b''\n\
                  while True:\n    piece = mine.read()\n    if not piece:\n        break\n    got += piece\n\
                  print(got)\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\n\
                  mine, theirs = ipc.stream('x', 'r', 4096)\n\
                  back = ipc.request('x', {'out': theirs}, timeout_ms=30000)[0]\n\
                  got = b''\n\
                  while True:\n    piece = mine.read(100)\n    \
                  assert len(piece) <= 100\n    if not piece:\n        break\n    got += piece\n\
                  print(got == bytes(range(256)) * 40, mine.read())\n\
                  print(back.write(b'ab'), back.write(memoryview(b'cd')), back.write(b''))\n\
                  back.close()\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Foreground, 0);
    let client = system.start(Place::Background, 1);
    system.turns(40_000);
    assert_eq!(system.output(client), "True b''\n2 2 0\n");
    assert_eq!(system.output(server), "b'abcd'\n");
}

/// What `ipc` refuses of an offer, and what a program sees of a stream whose
/// other side never came or has gone.
#[test]
fn an_offer_goes_once_and_to_whom_it_was_made_for() {
    let server = "import ipc\ns = ipc.serve('x')\nheld = []\n\
                  while True:\n    value, call = s.recv()\n    held.append(value)\n    \
                  call.reply(len(held))\n";
    let other = "import ipc, time\no = ipc.serve('y')\ntime.sleep_ms(100000)\n";
    let client = "import ipc, time\ntime.sleep_ms(1500)\n\
                  def why(call):\n    try:\n        call()\n    \
                  except (ValueError, TypeError, OSError) as error:\n        \
                  print(type(error).__name__, error)\n\
                  mine, theirs = ipc.stream('x', 'w')\n\
                  why(lambda: ipc.request('x', [theirs, theirs]))\n\
                  why(lambda: ipc.publish('t', theirs))\n\
                  why(lambda: ipc.request('y', theirs))\n\
                  why(lambda: ipc.request('none', theirs))\n\
                  why(lambda: ipc.request('x', mine))\n\
                  why(lambda: mine.read())\n\
                  print(ipc.request('x', theirs))\n\
                  why(lambda: ipc.request('x', theirs))\n\
                  mine, theirs = ipc.stream('x', 'w')\n\
                  theirs.close()\n\
                  why(lambda: ipc.request('x', theirs))\n\
                  why(lambda: mine.write(b'a'))\n\
                  mine, theirs = ipc.stream('y', 'r')\n\
                  why(lambda: ipc.request('y', theirs, timeout_ms=50))\n\
                  why(lambda: mine.read())\n\
                  mine, theirs = ipc.stream('y', 'w')\n\
                  why(lambda: [mine.write(b'a' * 512, timeout_ms=0) for i in range(9)])\n\
                  why(lambda: ipc.stream('none'))\n\
                  why(lambda: ipc.stream('x', 'q'))\n\
                  why(lambda: ipc.stream('x', size=1))\n\
                  why(lambda: ipc.stream(3))\n\
                  why(lambda: ipc.stream(['x']))\n\
                  why(lambda: [ipc.stream('x') for i in range(12)])\n";
    let mut system = System::new(&[server, other, client]);
    system.start(Place::Background, 0);
    system.start(Place::Background, 1);
    let client = system.start(Place::Foreground, 2);
    system.turns(20_000);
    assert_eq!(
        system.output(client),
        "ValueError the offer cannot go with this\nTypeError argument has wrong type\n\
         ValueError the offer cannot go with this\nMissing [Errno 2] ENOENT\n\
         TypeError argument has wrong type\nValueError wrong end of the stream\n1\n\
         ValueError the offer cannot go with this\nValueError the offer cannot go with this\n\
         PeerGone [Errno 104] ECONNRESET\nTimeout [Errno 110] ETIMEDOUT\n\
         PeerGone [Errno 104] ECONNRESET\nTimeout [Errno 110] ETIMEDOUT\n\
         Missing [Errno 2] ENOENT\nValueError mode is 'r' or 'w'\n\
         ValueError size must be 4096 to 65536\nTypeError argument has wrong type\n\
         TypeError argument has wrong type\nOSError [Errno 105] ENOBUFS\n"
    );
}

/// A reading stream in `watch`: bytes that wait, and once that it is over.
#[test]
fn a_watched_stream_says_when_it_has_bytes_and_when_it_is_over() {
    let server = "import ipc, time\ns = ipc.serve('x')\nvalue, call = s.recv()\n\
                  out = value[0]\ncall.reply(None)\ntime.sleep_ms(50)\nout.write(b'one')\n\
                  time.sleep_ms(50)\nout.write(b'two')\nout.close()\ntime.sleep_ms(100000)\n";
    let client = "import ipc, time, zeniba\ntime.sleep_ms(1000)\n\
                  mine, theirs = ipc.stream('x')\nipc.request('x', [theirs])\n\
                  ends = 0\nfor kind, what in zeniba.events(every=20, watch=[mine]):\n    \
                  if kind == zeniba.READY:\n        piece = mine.read(timeout_ms=0)\n        \
                  print(piece)\n        ends += not piece\n        ticks = 0\n    \
                  elif ends:\n        ticks += 1\n        if ticks > 3:\n            break\n\
                  print('done', ends)\n";
    let mut system = System::new(&[server, client]);
    system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(20_000);
    assert_eq!(system.output(client), "b'one'\nb'two'\nb''\ndone 1\n");
}

/// Ends in a value that cannot be made for memory, wherever it ends. A request
/// waits and comes again with its stream whole. A reply is lost, and the other
/// side of its stream hears that its peer has gone, once.
#[test]
fn an_end_in_a_value_without_memory_is_not_lost_silently() {
    let server = std::format!(
        "import ipc\n{FILL}
s = ipc.serve('x')
retried = gone = 0
# A name that is new may need memory to be stored, so all are made first.
node = value = call = mine = theirs = n = i = None
for i in range(150):
    node = fill(i)
    try:
        value, call = s.recv(timeout_ms=30000)
    except MemoryError:
        node = None
        retried += 1
        value, call = s.recv(timeout_ms=30000)
    node = None
    value[1].write(b'in')
    value[1].close()
    mine, theirs = ipc.stream(call, 'w')
    assert call.reply([value[0], theirs])
    try:
        mine.write(b'out')
        for n in range(100):
            mine.write(b'x' * 512, timeout_ms=1000)
    except ipc.PeerGone:
        gone += 1
    mine.close()
print(retried > 3, gone)
"
    );
    let client = std::format!(
        "import ipc, time\ntime.sleep_ms(1000)\n{FILL}
lost = 0
node = value = mine = theirs = got = piece = message = i = None
for i in range(150):
    mine, theirs = ipc.stream('x')
    message = [i, theirs]
    node = fill(i)
    try:
        value = ipc.request('x', message, timeout_ms=30000)
    except MemoryError:
        value = None
        lost += 1
    node = None
    got = b''
    while True:
        piece = mine.read(timeout_ms=1000)
        if not piece:
            break
        got += piece
    assert got == b'in', got
    mine.close()
    if value is not None:
        assert value[0] == i and value[1].read(3) == b'out'
        value[1].close()
    value = None
print(lost > 3)
"
    );
    let leaked = |source: String| -> &'static str { Box::leak(source.into_boxed_str()) };
    let mut system = System::new(&[leaked(server), leaked(client)]);
    let server = system.start(Place::Foreground, 0);
    let client = system.start(Place::Background, 1);
    system.turns(100_000);
    assert_eq!(
        (
            system.output(server).as_str(),
            system.output(client).as_str()
        ),
        ("True 150\n", "True\n")
    );
}

/// A program gets no stream to itself, and is told so.
#[test]
fn a_stream_goes_to_another_program() {
    let source = "import ipc\ns = ipc.serve('me')\ntry:\n    ipc.stream('me')\n\
                  except ValueError as error:\n    print(error)\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(2000);
    assert_eq!(system.output(id), "an offer goes to another program\n");
}

/// `stream` looks at `to` and `mode` only as far as a name and a mode go: a
/// list of a million lists is refused at once, and a long one is not decoded.
#[test]
fn a_stream_takes_its_name_and_mode_at_once() {
    let source = "import ipc\ndef why(call):\n    try:\n        call()\n    \
                  except UnicodeError:\n        print('unicode')\n    \
                  except Exception as error:\n        print(type(error).__name__, error)\n\
                  many = [[[]] * 500] * 500\nwhy(lambda: ipc.stream(many))\n\
                  why(lambda: ipc.stream(7))\nwhy(lambda: ipc.stream(b'a' * 32 + b'\\xff'))\n\
                  why(lambda: ipc.stream(b'\\xff'))\n\
                  why(lambda: ipc.stream('a', mode=b'r' * 32 + b'\\xff'))\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(5000);
    let output = system.output(id);
    assert!(output.starts_with("TypeError "), "{output}");
    assert!(
        output.ends_with("ValueError bad name\nunicode\nValueError mode is 'r' or 'w'\n"),
        "{output}"
    );
}

/// A stream that has just come is known to be a writing end, so it is refused
/// as one, not watched and said to be ready with nothing to read.
#[test]
fn a_writing_end_that_has_just_come_is_not_watched() {
    let server = "import ipc, zeniba\ns = ipc.serve('x')\nend, call = s.recv()\n\
                  try:\n    zeniba.events(watch=[end])\n    print('watched')\n\
                  except ValueError:\n    print('writes')\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\nmine, theirs = ipc.stream('x')\n\
                  try:\n    ipc.request('x', theirs, timeout_ms=100)\nexcept OSError:\n    pass\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    system.start(Place::Foreground, 1);
    system.turns(10_000);
    assert_eq!(system.output(server), "writes\n");
}

/// A `write` that waits does not go out while a call of a function runs, so
/// one that raises because the call closed the stream has sent nothing.
#[test]
fn a_write_that_raises_has_sent_nothing() {
    let server = "import ipc, time\ns = ipc.serve('x')\nend, call = s.recv()\ncall.reply(1)\n\
                  time.sleep_ms(1000)\ntotal = 0\nwhile True:\n    piece = end.read()\n    \
                  if not piece:\n        break\n    total += len(piece)\nprint(total)\n";
    let client = "import ipc, time, net\ntime.sleep_ms(100)\nmine, theirs = ipc.stream('x', 'w')\n\
                  ipc.request('x', theirs)\ndef late(_):\n    time.sleep_ms(3000)\n    \
                  mine.close()\nnet.add(late)\nfor i in range(8):\n    mine.write(bytes(512))\n\
                  print('full')\ntry:\n    mine.write(bytes(512))\n    print('wrote')\n\
                  except OSError:\n    print('closed')\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    for _ in 0..10_000 {
        system.turn();
        if system.output(client) == "full\n" {
            break;
        }
    }
    for _ in 0..10 {
        system.turn();
    }
    let runner = system.front.runner(client).unwrap();
    let late = runner.host().unwrap().platform.kept.unwrap();
    assert!(runner.call(late, Value::NONE));
    // Nothing else would give it a turn to start the call.
    system.front.wake(client.slot());
    for _ in 0..10 {
        system.turn();
    }
    system.turns(20_000);
    assert_eq!(system.output(client), "full\nclosed\n");
    assert_eq!(system.output(server), "4096\n");
}

/// No bytes asked for would look like the end of the stream.
#[test]
fn a_read_of_no_bytes_is_refused() {
    let server = "import ipc, time\ns = ipc.serve('x')\ntime.sleep_ms(100000)\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\nmine, theirs = ipc.stream('x')\n\
                  try:\n    mine.read(0)\nexcept ValueError as error:\n    print(error)\n";
    let mut system = System::new(&[server, client]);
    system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(5000);
    assert_eq!(system.output(client), "n must be at least 1\n");
}

/// A buffer is written in pieces, sealed and granted, and read where it lies
/// through a view.
#[test]
fn a_buffer_is_written_once_and_read_by_another_program() {
    let service = "import ipc\ns = ipc.serve('pics')\nbuf = ipc.buffer(3000)\n\
                   data = memoryview(bytes(range(200)) * 10)\nwhile data:\n    \
                   data = data[buf.write(data):]\nprint(buf.size)\nbuf.seal()\n\
                   value, call = s.recv()\ncall.reply({'picture': buf.grant(call)})\n\
                   buf.close()\nwhile True:\n    s.recv()\n";
    let front = "import ipc, time\ntime.sleep_ms(1000)\n\
                 with ipc.request('pics', 'cat')['picture'] as buf:\n    \
                 view = buf.view()\n    print(buf.size, len(view), view[1], view[1999])\n    \
                 print(bytes(view) == bytes(range(200)) * 10, bytes(view[198:202]))\n\
                 try:\n    view[0]\nexcept ValueError as error:\n    print(error)\n";
    let mut system = System::new(&[service, front]);
    let service = system.start(Place::Background, 0);
    let front = system.start(Place::Foreground, 1);
    system.turns(20_000);
    assert_eq!(system.output(service), "2000\n");
    assert_eq!(
        system.output(front),
        "2000 2000 1 199\nTrue b'\\xc6\\xc7\\x00\\x01'\nthe shared buffer is gone\n"
    );
}

/// What a buffer refuses, and what a view of it cannot do without a copy,
/// which would read all of it in one step.
#[test]
fn a_buffer_says_what_it_refuses() {
    let source = "import ipc\ndef why(call):\n    try:\n        call()\n    \
                  except Exception as error:\n        print(type(error).__name__, error)\n\
                  s = ipc.serve('me')\nwhy(lambda: ipc.buffer(0))\n\
                  why(lambda: ipc.buffer(262145))\nbuf = ipc.buffer(4)\n\
                  why(lambda: buf.view())\nwhy(lambda: buf.grant('me'))\n\
                  print(buf.write(b'abcdef'), buf.write(b''), buf.size)\n\
                  why(lambda: buf.write(b'x'))\nbuf.seal()\nwhy(lambda: buf.seal())\n\
                  why(lambda: buf.write(b''))\nwhy(lambda: buf.grant('me'))\n\
                  why(lambda: buf.grant('nobody'))\nwhy(lambda: buf.grant(7))\n\
                  view = buf.view()\nwhy(lambda: view == b'abcd')\n\
                  why(lambda: view == view)\nwhy(lambda: 97 in view)\n\
                  why(lambda: hash(view))\nwhy(lambda: str(view, 'utf-8'))\n\
                  why(lambda: view + b'')\nwhy(lambda: b'a' + view)\nprint(b'ab' in view)\n\
                  why(lambda: ipc.publish('t', view))\n\
                  why(lambda: buf.write(view))\nprint(list(view[1:3]))\n\
                  buf.close()\nwhy(lambda: view[0])\nwhy(lambda: bytes(view))\n\
                  why(lambda: buf.size)\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(5000);
    assert_eq!(
        system.output(id),
        "ValueError size must be 1 to 262144\nValueError size must be 1 to 262144\n\
         ValueError seal the shared buffer first\nValueError seal the shared buffer first\n\
         4 0 4\nValueError the shared buffer takes no more\n\
         ValueError the shared buffer takes no more\n\
         ValueError the shared buffer takes no more\n\
         ValueError an offer goes to another program\nMissing [Errno 2] ENOENT\n\
         TypeError argument has wrong type\n\
         NotImplementedError copy a shared buffer with bytes() first\n\
         NotImplementedError copy a shared buffer with bytes() first\nNotImplementedError \n\
         TypeError unsupported type for __hash__: 'memoryview'\n\
         NotImplementedError copy a shared buffer with bytes() first\n\
         TypeError unsupported types for __add__: 'memoryview', 'bytes'\n\
         NotImplementedError copy a shared buffer with bytes() first\nFalse\n\
         TypeError argument has wrong type\n\
         NotImplementedError copy a shared buffer with bytes() first\n[98, 99]\n\
         ValueError the shared buffer is gone\nValueError the shared buffer is gone\n\
         OSError \n"
    );
}

/// The largest buffer: no call does all of it in one step.
#[test]
fn a_view_of_the_largest_buffer_is_read_in_pieces() {
    let source = "import ipc\nbuf = ipc.buffer(262144)\npiece = bytes(512)\ni = 0\n\
                  while i < 512:\n    buf.write(piece)\n    i += 1\nprint(buf.size)\n\
                  buf.seal()\nview = buf.view()\nprint(len(view), view[-1], len(view[1:]))\n\
                  print(sum(view[-3000:]))\n\
                  print(len(bytes(view[:3000])))\n\
                  try:\n    bytes(view)\nexcept MemoryError:\n    print('no room')\n";
    let mut system = System::new(&[source]);
    let id = system.start(Place::Foreground, 0);
    system.turns(100_000);
    assert_eq!(
        system.output(id),
        "262144\n262144 0 262143\n0\n3000\nno room\n"
    );
}

/// A grant that is never taken is freed: closed unsent, in a request that ran
/// out of time, and with a server that ends before it takes the message.
#[test]
fn a_grant_that_nobody_takes_is_freed() {
    let server = "import ipc, time\ns = ipc.serve('deaf')\ntime.sleep_ms(1000000)\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\nfor i in range(24):\n    \
                  with ipc.buffer(100000) as buf:\n        buf.seal()\n        \
                  offer = buf.grant('deaf')\n        if i % 2:\n            \
                  offer.close()\n        else:\n            try:\n                \
                  ipc.request('deaf', offer, timeout_ms=5)\n            \
                  except ipc.Timeout:\n                pass\n            \
                  except ipc.Busy:\n                offer.close()\nprint('all')\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(100_000);
    assert_eq!(system.output(client), "all\n");
    assert_eq!(system.output(server), "");
}

/// One message with offers of both kinds, each of which becomes the object of
/// its kind. A grant outlives the sender's own buffer, and a sender that ends.
#[test]
fn a_message_takes_streams_and_buffers_together() {
    let server = "import ipc\ns = ipc.serve('x')\nvalue, call = s.recv()\n\
                  buf = ipc.buffer(4)\nbuf.write(b'data')\nbuf.seal()\n\
                  mine, theirs = ipc.stream(call, 'w')\ngrant = buf.grant(call)\n\
                  buf.close()\ncall.reply([theirs, grant, 1])\nmine.write(b'flow')\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\n\
                  stream, buf, n = ipc.request('x', 1)\ntime.sleep_ms(1000)\n\
                  print(bytes(buf.view()), buf.size, n)\nprint(stream.read())\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(20_000);
    assert_eq!(system.output(server), "");
    assert_eq!(system.output(client), "b'data' 4 1\nb'flow'\n");
}

/// A program with 16 buffers cannot take a seventeenth. The grant is given up.
#[test]
fn a_grant_for_a_program_without_room_is_refused() {
    let server = "import ipc\ns = ipc.serve('x')\nheld = [ipc.buffer(1) for i in range(16)]\n\
                  try:\n    s.recv()\nexcept OSError as error:\n    print(error.errno)\n";
    let client = "import ipc, time\ntime.sleep_ms(1000)\nbuf = ipc.buffer(100)\nbuf.seal()\n\
                  try:\n    ipc.request('x', buf.grant('x'))\nexcept OSError as error:\n    \
                  print(error.errno)\n";
    let mut system = System::new(&[server, client]);
    let server = system.start(Place::Background, 0);
    let client = system.start(Place::Foreground, 1);
    system.turns(20_000);
    assert_eq!(system.output(server), "105\n");
    assert_eq!(system.output(client), "104\n");
}

/// Each grant is a handle of its own: the buffer stays for the one that still
/// has it when the maker and the other receiver have closed theirs.
#[test]
fn a_buffer_is_granted_to_two_programs() {
    let service = "import ipc\ns = ipc.serve('pics')\nbuf = ipc.buffer(4)\n\
                   buf.write(b'abcd')\nbuf.seal()\ni = 0\nwhile i < 2:\n    \
                   value, call = s.recv()\n    call.reply(buf.grant(call))\n    i += 1\n\
                   buf.close()\nprint('closed')\nwhile True:\n    s.recv()\n";
    let long = "import ipc, time\ntime.sleep_ms(1000)\nbuf = ipc.request('pics', 1)\n\
                time.sleep_ms(3000)\nprint(bytes(buf.view()))\nbuf.close()\n";
    let short = "import ipc, time\ntime.sleep_ms(2000)\n\
                 with ipc.request('pics', 2) as buf:\n    print(bytes(buf.view()))\n";
    let mut system = System::new(&[service, long, short]);
    let service = system.start(Place::Background, 0);
    let long = system.start(Place::Background, 1);
    let short = system.start(Place::Foreground, 2);
    system.turns(40_000);
    assert_eq!(system.output(service), "closed\n");
    assert_eq!(system.output(short), "b'abcd'\n");
    assert_eq!(system.output(long), "b'abcd'\n");
    assert_eq!(system.ipc.lock().pool.used(), 0);
}
