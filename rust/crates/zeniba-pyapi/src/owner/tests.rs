extern crate std;

use core::num::NonZeroU64;
use std::boxed::Box;
use std::collections::VecDeque;
use std::string::String;
use std::vec;
use std::vec::Vec;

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
}

static MODULES: ModuleList = ModuleList::new(&[&net::MODULE]);

type Written = std::sync::Arc<std::sync::Mutex<Vec<u8>>>;

/// A platform whose output is kept where the test can read it.
struct Out {
    written: Written,
    /// The drive answers every question with "later", and then never.
    silent: bool,
    ipc: testing::Shared,
}

impl Out {
    fn new(written: &Written, ipc: &testing::Shared) -> Self {
        Self {
            written: written.clone(),
            silent: false,
            ipc: ipc.clone(),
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
                Out::new(&written, &self.ipc),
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
        let woken = self.ipc.lock().expire(now);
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
    let mut out = Out::new(&written, &system.ipc);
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
