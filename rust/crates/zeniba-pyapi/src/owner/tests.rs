extern crate std;

use core::num::NonZeroU64;
use std::boxed::Box;
use std::collections::VecDeque;
use std::string::String;
use std::vec;
use std::vec::Vec;

use zeniba_core::supervisor::{App, Place, Starter, State};
use zeniba_core::{MESSAGE, PAGE, RequestValues, TOPIC_VALUE, TOPICS, TopicValues};
use zeniba_py::{Frame, Value};

use super::*;
use crate::MODULES;
use crate::runner::{ProcessHost, Program};

/// A platform whose output is kept where the test can read it.
struct Out(std::sync::Arc<std::sync::Mutex<Vec<u8>>>);

impl Platform for Out {
    fn write(&mut self, bytes: &[u8]) {
        self.0.lock().unwrap().extend_from_slice(bytes);
    }

    fn close_handle(&mut self, _: u16, _: NonZeroU64) {}

    fn ticks_us(&mut self) -> u64 {
        NOW.with(|now| now.get())
    }

    fn unix_ns(&mut self) -> u64 {
        0
    }
}

std::thread_local! {
    static NOW: core::cell::Cell<u64> = const { core::cell::Cell::new(0) };
}

/// Every chunk takes the 250 µs that it is meant to, so the fuel stays.
struct Lock {
    ipc: Ipc<'static>,
    locks: u32,
}

impl Shared for Lock {
    fn ipc<R>(&mut self, f: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        self.locks += 1;
        let now = NOW.with(|now| {
            now.set(now.get() + 250);
            now.get()
        });
        f(&mut self.ipc, Time(now / 1000))
    }

    fn clock_us(&mut self) -> u64 {
        NOW.with(|now| now.get())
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
    lock: Lock,
    front: Owner<'static, Out, 2>,
    back: Owner<'static, Out, 2>,
    orders: VecDeque<Order>,
    written: std::sync::Arc<std::sync::Mutex<Vec<u8>>>,
    /// The source of the app of each number.
    sources: Vec<&'static str>,
    seen: Vec<Order>,
    dropped: Vec<ProcessId>,
}

impl System {
    fn new(sources: &[&'static str]) -> Self {
        NOW.with(|now| now.set(0));
        let requests: &mut RequestValues = Box::leak(Box::new([[0; MESSAGE]; 16]));
        let topics: &mut TopicValues = Box::leak(Box::new([[0; TOPIC_VALUE]; TOPICS]));
        let ipc = Ipc::new(requests, topics, leak(0, 16 * PAGE));
        Self {
            supervisor: Supervisor::new(4096),
            lock: Lock { ipc, locks: 0 },
            front: Owner::new(),
            back: Owner::new(),
            orders: VecDeque::new(),
            written: Default::default(),
            sources: sources.to_vec(),
            seen: Vec::new(),
            dropped: Vec::new(),
        }
    }

    fn now(&mut self) -> Time {
        Time(self.lock.clock_us() / 1000)
    }

    fn give(&mut self, orders: Orders) {
        self.orders.extend(orders.iter());
    }

    fn start(&mut self, place: Place, app: u32) -> ProcessId {
        let now = self.now();
        let orders = self.supervisor.start(
            &mut self.lock.ipc,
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

    fn tell(&mut self, said: Report) {
        if let Report::Dropped(id) = said {
            self.dropped.push(id);
        }
        let now = self.now();
        let (orders, closed) = report(&mut self.supervisor, &mut self.lock.ipc, said, now);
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
            let host = ProcessHost::new(Out(self.written.clone()));
            let runner = Runner::new(
                process,
                leak(0, 16 * 1024),
                leak(Value::NULL, 512),
                leak(Frame::EMPTY, 32),
                Box::leak(Box::new(host)),
                &MODULES,
                Program::Source(source, "app.py"),
            );
            match runner {
                Ok(runner) => {
                    assert!(owner.take(runner).is_ok());
                    None
                }
                Err(cause) => Some(Report::Finished(process, Err(cause))),
            }
        } else {
            owner.order(order, &mut self.lock)
        };
        if let Some(said) = said {
            self.tell(said);
        }
    }

    /// One turn of each task, with a pause of 100 µs, and the time that passes.
    fn turn(&mut self) {
        while !self.orders.is_empty() {
            self.order();
        }
        let now = self.now();
        let woken = self.lock.ipc.expire(now);
        for slot in Slot::ALL {
            if woken.contains(slot) {
                self.front.wake(slot);
                self.back.wake(slot);
            }
        }
        for front in [true, false] {
            let owner = match front {
                true => &mut self.front,
                false => &mut self.back,
            };
            if let Did::Ran(Some(said)) = owner.turn(&mut self.lock, None) {
                self.tell(said);
            }
        }
        NOW.with(|now| now.set(now.get() + 100));
        let now = self.now();
        let orders = self.supervisor.expire(now);
        self.give(orders);
    }

    fn turns(&mut self, count: u32) {
        for _ in 0..count {
            self.turn();
        }
    }

    fn written(&self) -> String {
        String::from_utf8(self.written.lock().unwrap().clone()).unwrap()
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
    let locks = system.lock.locks;
    system.turns(10);
    assert_eq!(system.lock.locks, locks);
    let orders = system.supervisor.resume(id).unwrap();
    system.give(orders);
    system.turns(2);
    assert!(system.lock.locks > locks);
}

#[test]
fn two_background_processes_take_turns_in_slices_of_chunks() {
    let mut system = System::new(&[SPIN]);
    let first = system.start(Place::Background, 0);
    let second = system.start(Place::Background, 0);
    system.turns(2);
    let mut locks = Vec::new();
    for _ in 0..4 {
        let before = system.lock.locks;
        assert!(matches!(
            system.back.turn(&mut system.lock, None),
            Did::Ran(None)
        ));
        locks.push(system.lock.locks - before);
    }
    // Chunks of 250 µs until 2.4 ms have passed.
    assert_eq!(locks, [10, 10, 10, 10]);
    assert_ne!(first, second);
}

/// A stop at every turn of a program that has an `on_exit`.
#[test]
fn a_stop_at_any_turn_drops_once() {
    let source = "import time\nprint('a')\ntime.sleep_ms(3)\nprint('b')\n";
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
    }
}

#[test]
fn a_process_that_sleeps_rests_until_its_timer() {
    let mut system = System::new(&["import time\ntime.sleep_ms(50)\nprint('up')\n"]);
    system.start(Place::Background, 0);
    // Until it has loaded and reached the sleep.
    let mut locks = 0;
    for _ in 0..20 {
        locks = system.lock.locks;
        system.turn();
        if system.lock.locks == locks {
            break;
        }
    }
    system.turns(5);
    assert_eq!(system.lock.locks, locks);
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
    assert_eq!(to(Order::Exit(background)), To::Back);
    assert_eq!(to(Order::WithdrawError), To::Screen);
    // A drop of a process that was never made is answered all the same.
    let said = system.back.order(Order::Drop(foreground), &mut system.lock);
    assert_eq!(said, Some(Report::Dropped(foreground)));
}
