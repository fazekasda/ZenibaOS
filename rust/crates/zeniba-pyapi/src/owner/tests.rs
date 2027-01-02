extern crate std;

use core::num::NonZeroU64;
use std::boxed::Box;
use std::collections::VecDeque;
use std::string::String;
use std::vec;
use std::vec::Vec;

use zeniba_core::jobs::{Custody, Do, Then};
use zeniba_core::supervisor::{App, Cause, Place, Starter, State};
use zeniba_core::{Event, Generations};
use zeniba_draw::frame::Frame as Pixels;
use zeniba_draw::picture::{HEIGHT, WIDTH};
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
}

static MODULES: ModuleList = ModuleList::new(&[
    &net::MODULE,
    &crate::badge::zeniba::MODULE,
    &crate::talk::ipc::MODULE,
    &crate::draw::draw::MODULE,
]);

type Written = std::sync::Arc<std::sync::Mutex<Vec<u8>>>;

/// A platform whose output is kept where the test can read it.
struct Out {
    written: Written,
    /// The drive answers every question with "later", and then never.
    silent: bool,
    ipc: testing::Shared,
    woken: Woken,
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
        Box::leak(Box::new(ProcessHost::new(out))),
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
    for i in range(free):
        node = node[0]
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

/// Who keeps the frame of the screen for the owner of the foreground, as the
/// supervisor and the display do on the badge.
struct Screen {
    owner: Owner<'static, Out, 2>,
    clock: Clock,
    ipc: testing::Shared,
    /// Where the frame is when neither the owner nor the process has it.
    kept: Option<Pixels<'static>>,
    shown: Option<(ProcessId, Pixels<'static>)>,
    wanted: Option<ProcessId>,
    id: ProcessId,
    ids: Generations,
    written: Written,
}

impl Screen {
    fn new(source: &str) -> Self {
        NOW.with(|now| now.set(0));
        let memory = Box::leak(Box::new([[0; WIDTH]; HEIGHT]));
        let mut ids = Generations::new();
        let mut screen = Self {
            owner: Owner::new(),
            clock: Clock::default(),
            ipc: testing::Shared::default(),
            kept: Some(Pixels::new(memory)),
            shown: None,
            wanted: None,
            id: ids.issue(Slot::Foreground),
            ids,
            written: Default::default(),
        };
        screen.load(source);
        screen
    }

    fn load(&mut self, source: &str) {
        let out = Out::new(&self.written, &self.ipc, &Woken::default());
        let program = Program::Source(source.as_bytes(), "app.py");
        let runner = runner(self.id, out, program).unwrap();
        assert!(self.owner.take(runner).is_ok());
    }

    fn turn(&mut self) {
        self.owner.turn(&mut self.clock, None);
    }

    /// Hands the frame to the process if it waits for it.
    fn give(&mut self) {
        if self.wanted == Some(self.id)
            && let Some(frame) = self.kept.take()
            && let Err(frame) = self.owner.give_frame(self.id, frame)
        {
            self.kept = Some(frame);
        }
    }

    /// Takes what the owner says, if there is room for it.
    fn take(&mut self, room: bool) {
        let Some(out) = self.owner.frame_out() else {
            return;
        };
        if !room {
            self.owner.frame_unsent(out);
            return;
        }
        match out {
            FrameOut::Want(id) => self.wanted = Some(id),
            FrameOut::Lend(id, frame) => {
                assert!(self.shown.replace((id, frame)).is_none());
            }
            FrameOut::Free(frame) => {
                assert!(self.kept.replace(frame).is_none());
            }
        }
    }

    /// The panel has the picture.
    fn back(&mut self) {
        if let Some((_, frame)) = self.shown.take() {
            assert!(self.kept.replace(frame).is_none());
        }
    }

    fn holders(&mut self) -> usize {
        let held = self.owner.runner(self.id).is_some_and(|runner| {
            let host = runner.host().unwrap();
            host.state.screen.frame.is_some()
        });
        let under_way = matches!(self.owner.out, Some(FrameOut::Lend(..) | FrameOut::Free(_)));
        usize::from(held)
            + usize::from(under_way)
            + usize::from(self.kept.is_some())
            + usize::from(self.shown.is_some())
    }

    fn written(&self) -> String {
        String::from_utf8(self.written.lock().unwrap().clone()).unwrap()
    }

    /// Turns with all that the supervisor and the display do, until the
    /// process has written `text`.
    fn until(&mut self, text: &str) {
        for _ in 0..2000 {
            if self.written().contains(text) {
                return;
            }
            self.turn();
            self.take(true);
            self.give();
            self.back();
        }
        panic!("{}", self.written());
    }

    fn drop_process(&mut self) {
        let dropped = self.owner.order(Order::Drop(self.id), &mut self.clock);
        assert_eq!(dropped, Some(Report::Dropped(self.id)));
    }
}

const DRAWS: &str = "import draw
f = draw.frame()
print('has it')
n = 0
while True:
    f.clear(n)
    f.fill_rect(1, 2, 3, 4, draw.RED)
    f.text('frame', 0, 0)
    n += 1
    if n % 7 == 0:
        f = draw.frame(n % 2 == 0)
        f.present()
";

#[test]
fn the_frame_always_has_exactly_one_holder() {
    let (mut shows, mut drops) = (0, 0);
    for seed in 1..=60_u64 {
        let mut state = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15_u64);
        let mut screen = Screen::new(DRAWS);
        for step in 0..600 {
            match random(&mut state, 16) {
                0..=4 => screen.turn(),
                5 | 6 => screen.give(),
                7 | 8 => screen.take(true),
                9 => screen.take(false),
                10 => screen.back(),
                11 => {
                    let order = Order::Pause(screen.id);
                    screen.owner.order(order, &mut screen.clock);
                }
                12 => {
                    let order = Order::Resume(screen.id);
                    screen.owner.order(order, &mut screen.clock);
                }
                13 if random(&mut state, 8) == 0 => {
                    screen.drop_process();
                    drops += 1;
                    screen.wanted = None;
                    screen.id = screen.ids.issue(Slot::Foreground);
                    screen.load(DRAWS);
                }
                _ => shows += usize::from(screen.shown.is_some()),
            }
            assert_eq!(screen.holders(), 1, "seed {seed}, step {step}");
        }
        screen.drop_process();
        screen.take(true);
        screen.back();
        assert!(screen.kept.is_some(), "seed {seed}");
    }
    assert!(shows > 100 && drops > 20, "{shows} {drops}");
}

/// A loop that never shows holds the frame until a page takes it, and goes on
/// with it afterwards.
#[test]
fn a_pause_takes_the_frame_between_two_slices_and_the_loop_goes_on() {
    let source = "import draw
f = draw.frame()
while True:
    f.clear(draw.GREEN)
";
    let mut screen = Screen::new(source);
    for _ in 0..400 {
        screen.turn();
        screen.take(true);
        screen.give();
    }
    assert!(screen.kept.is_none());
    let order = Order::Pause(screen.id);
    screen.owner.order(order, &mut screen.clock);
    screen.take(true);
    assert!(screen.shown.is_some(), "the page has the frame");
    let resume = Order::Resume(screen.id);
    screen.owner.order(resume, &mut screen.clock);
    // Without the frame it gets no turn.
    assert!(matches!(
        screen.owner.turn(&mut screen.clock, None),
        Did::Rest { .. }
    ));
    screen.back();
    screen.give();
    assert!(matches!(
        screen.owner.turn(&mut screen.clock, None),
        Did::Ran(_)
    ));
    assert_eq!(screen.holders(), 1);
}

/// HOME ends a program at once while it has no turn for want of the frame,
/// and one that ends cannot draw.
#[test]
fn a_program_without_the_frame_ends_and_cannot_draw_in_on_exit() {
    let source = "import draw, zeniba
f = draw.frame()
def end():
    try:
        f.clear()
    except OSError as error:
        print('away', error.errno)
    try:
        f.present()
    except OSError:
        print('away too')
zeniba.on_exit(end)
print('has it')
while True:
    f.clear(draw.GREEN)
";
    let mut screen = Screen::new(source);
    screen.until("has it");
    let pause = Order::Pause(screen.id);
    screen.owner.order(pause, &mut screen.clock);
    let resume = Order::Resume(screen.id);
    screen.owner.order(resume, &mut screen.clock);
    let did = screen.owner.turn(&mut screen.clock, None);
    assert_eq!(did, Did::Rest { until_us: None });
    let until = Time(NOW.with(|now| now.get()) / 1000 + 500);
    let exit = Order::Exit(screen.id, until);
    assert_eq!(screen.owner.order(exit, &mut screen.clock), None);
    for _ in 0..200 {
        screen.turn();
    }
    assert_eq!(screen.written(), "has it\naway 1\naway too\n");
    screen.drop_process();
    assert_eq!(screen.holders(), 1);
}

#[test]
fn a_frame_that_was_collected_holds_nothing_back() {
    let source = "import draw, gc
draw.frame()
gc.collect()
print('gone')
while True:
    pass
";
    let mut screen = Screen::new(source);
    screen.until("gone");
    let pause = Order::Pause(screen.id);
    screen.owner.order(pause, &mut screen.clock);
    screen.take(true);
    assert!(screen.shown.is_some());
    let resume = Order::Resume(screen.id);
    screen.owner.order(resume, &mut screen.clock);
    let did = screen.owner.turn(&mut screen.clock, None);
    assert!(matches!(did, Did::Ran(_)));
    screen.back();
    screen.drop_process();
    assert!(screen.kept.is_some());
}

/// `present` waits for the frame, and a second one right after a
/// `KeyboardInterrupt` that cut the first short waits for the same frame.
#[test]
fn present_after_a_present_that_was_interrupted_waits_again() {
    let source = "import draw
f = draw.frame()
print('has it')
try:
    f.present()
    while True:
        pass
except KeyboardInterrupt:
    f.present()
    print('shown twice')
while True:
    pass
";
    let mut screen = Screen::new(source);
    for _ in 0..200 {
        screen.turn();
        screen.take(true);
        screen.give();
    }
    assert!(screen.shown.is_some(), "present waits for the panel");
    screen.owner.runner(screen.id).unwrap().keyboard_interrupt();
    for _ in 0..50 {
        screen.turn();
    }
    assert_eq!(screen.written(), "has it\n");
    screen.until("shown twice");
    assert_eq!(screen.holders(), 1);
    screen.drop_process();
}

/// The fuel of a slice that runs `call` on the frame, and on to the end.
fn fuel_of(call: &str) -> u32 {
    let source = std::format!(
        "import draw\nf = draw.frame()\nlong = 'W' * 20000\nf.present()\n{call}\nprint('done')\n"
    );
    let mut screen = Screen::new(&source);
    for _ in 0..2000 {
        screen.turn();
        screen.take(true);
        screen.give();
    }
    screen.back();
    screen.give();
    let runner = screen.owner.runner(screen.id).unwrap();
    runner.slice(1_000_000);
    let spent = 1_000_000 - runner.fuel_left();
    for _ in 0..50 {
        screen.turn();
    }
    assert_eq!(screen.written(), "done\n", "{call}");
    screen.drop_process();
    spent
}

/// `text` is one step, so what it costs is bounded by the screen and not by
/// the string or the numbers.
#[test]
fn text_costs_no_more_than_a_full_screen() {
    let full = fuel_of("f.clear()");
    let nothing = fuel_of("f.clear");
    assert!(full - nothing >= 320 * 240 / 2 / 16, "{full} {nothing}");
    for call in [
        "f.text(long, 0, 0)",
        "f.text(long, -800000, 0)",
        "f.text(long, -800000, 0, 1, 1000)",
        "f.text(long, 0, 0, 1, 2147483647)",
        "f.text(long, -1073741824, -1073741824, 1, 2147483647)",
        "f.text(long, 2147483647, 2147483647, 1, 2147483647)",
        "f.text(long, -1073741824, 0)",
    ] {
        let spent = fuel_of(call);
        assert!(spent <= full + 16, "{call}: {spent} {full}");
    }
}
