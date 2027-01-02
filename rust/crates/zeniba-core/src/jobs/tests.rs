extern crate std;

use std::boxed::Box;
use std::collections::VecDeque;
use std::vec;
use std::vec::Vec;

use super::*;
use crate::arenas::Arenas;
use crate::supervisor::{App, Place, Slice, Starter, State, Supervisor};
use crate::{
    Error, Ipc, MESSAGE, PAGE, RequestValues, TOPIC_VALUE, TOPICS, Target, Time, TopicValues,
};

const RESULT: Completion = Completion {
    status: Ok(()),
    words: [7, 8],
};

/// A process, as far as the worker sees it.
#[derive(Debug, PartialEq, Eq)]
struct Process {
    id: ProcessId,
    work: u32,
}

/// `steps` steps, and `winding` calls of `stop` after a cancel.
struct Count {
    steps: u32,
    winding: u32,
}

impl Job<Process> for Count {
    fn step(&mut self, process: &mut Process, units: u32) -> Step {
        process.work += units;
        self.steps = self.steps.saturating_sub(1);
        match self.steps {
            0 => Step::Done(RESULT),
            _ => Step::More,
        }
    }

    fn stop(&mut self, _: &mut Process) -> bool {
        let done = self.winding == 0;
        self.winding = self.winding.saturating_sub(1);
        done
    }
}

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
            pool: vec![0; 16 * PAGE],
        }
    }
}

/// The owner of one foreground process, with the real supervisor and `Ipc`,
/// and the two queues to the worker.
struct System<'m> {
    supervisor: Supervisor,
    ipc: Ipc<'m>,
    arenas: Arenas,
    custody: Custody,
    worker: Worker<Process, Count>,
    id: ProcessId,
    op: OpId,
    /// The process, while the owner has it.
    here: Option<Process>,
    /// The owner gives the process no turn.
    paused: bool,
    to_worker: VecDeque<Do>,
    to_owner: VecDeque<Back<Process>>,
    now: u64,
    dropped: u32,
    exits: u32,
}

impl<'m> System<'m> {
    fn new(memory: &'m mut Memory) -> Self {
        let mut ipc = Ipc::new(&mut memory.requests, &mut memory.topics, &mut memory.pool);
        let mut supervisor = Supervisor::new(4096);
        let orders = supervisor
            .start(
                &mut ipc,
                Place::Foreground,
                App(1),
                2048,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let Some(Order::Load { process: id, .. }) = orders.iter().next() else {
            panic!("no load");
        };
        let _ = supervisor.loaded(id).unwrap();
        let mut arenas = Arenas::new(4096);
        arenas.place(id.slot(), 2048).unwrap();
        let op = ipc.operations.open(id).unwrap();
        Self {
            supervisor,
            ipc,
            arenas,
            custody: Custody::new(),
            worker: Worker::new(),
            id,
            op,
            here: Some(Process { id, work: 0 }),
            paused: false,
            to_worker: VecDeque::new(),
            to_owner: VecDeque::new(),
            now: 0,
            dropped: 0,
            exits: 0,
        }
    }

    fn lend(&mut self, steps: u32, winding: u32) {
        let _ = self
            .supervisor
            .slice(self.id, Slice::Alive, Time(self.now))
            .unwrap();
        let _ = self.ipc.operations.cancel(self.op);
        self.op = self.ipc.operations.open(self.id).unwrap();
        let held = self.custody.lend(self.op).unwrap();
        let process = self.here.take().unwrap();
        let job = Count { steps, winding };
        assert!(self.worker.start(self.op, process, job, held).is_ok());
    }

    fn orders(&mut self, orders: crate::supervisor::Orders) {
        for order in orders.iter() {
            match self.custody.order(order) {
                Do::Now => self.carry(order),
                Do::Later => {}
                send => self.to_worker.push_back(send),
            }
        }
    }

    fn carry(&mut self, order: Order) {
        match order {
            Order::Pause(_) => self.paused = true,
            Order::Resume(_) => self.paused = false,
            Order::Exit(id, until) => {
                self.paused = false;
                assert!(self.here.is_some(), "on_exit of a process that is away");
                // As `Owner::order` does: too late starts no `on_exit`.
                if self.now < until.0 {
                    self.exits += 1;
                }
                let orders = self.supervisor.exited(id).unwrap();
                self.orders(orders);
            }
            Order::Drop(id) => {
                assert!(
                    self.here.take().is_some(),
                    "arena dropped under a job or twice"
                );
                self.arenas.release(id.slot());
                self.dropped += 1;
                let (_, orders) = self.supervisor.dropped(&mut self.ipc, id).unwrap();
                self.orders(orders);
            }
            _ => {}
        }
    }

    fn stop(&mut self) {
        if let Ok(orders) = self.supervisor.stop(self.id, Time(self.now)) {
            self.orders(orders);
        }
    }

    fn time_passes(&mut self, ms: u64) {
        self.now += ms;
        let orders = self.supervisor.expire(Time(self.now));
        self.orders(orders);
    }

    /// The worker takes one message, which it does between two steps.
    fn message(&mut self) {
        match self.to_worker.pop_front() {
            Some(Do::Cancel(op)) => self.to_owner.extend(self.worker.cancel(op)),
            Some(Do::Hold(op)) => self.worker.hold(op, true),
            Some(Do::Release(op)) => self.worker.hold(op, false),
            _ => {}
        }
    }

    fn step(&mut self) {
        self.to_owner.extend(self.worker.step(|| 0));
    }

    fn back(&mut self) {
        let Some(back) = self.to_owner.pop_front() else {
            return;
        };
        self.here = Some(back.process);
        let now = Time(self.now);
        let returned = self.custody.returned(back.op, back.result).unwrap();
        self.paused = returned.paused;
        match returned.then {
            Then::Result(result) => {
                // `Stale` would say that the operation has gone, and the
                // result with it.
                if self.ipc.operations.complete(back.op, result).is_ok() {
                    let _ = self.supervisor.slice(self.id, Slice::Alive, now).unwrap();
                }
            }
            Then::Exit(until) => self.carry(Order::Exit(self.id, until)),
            Then::Drop => self.carry(Order::Drop(self.id)),
        }
    }

    /// The owner, or the worker that has the process, knows of a pause as the
    /// supervisor does.
    fn agrees(&self) {
        let state = self.supervisor.info(self.id.slot()).state;
        if !matches!(state, State::Running | State::Paused) {
            return;
        }
        let paused = state == State::Paused;
        if self.here.is_some() {
            assert_eq!(self.paused, paused, "the owner");
        } else if self.to_worker.is_empty() && self.to_owner.is_empty() {
            assert_eq!(!self.worker.waits(), paused, "the worker");
        }
    }

    /// Lets everything that is under way happen.
    fn settle(&mut self) {
        for _ in 0..100 {
            self.message();
            self.step();
            self.back();
        }
    }
}

#[test]
fn a_job_ends_and_its_result_is_the_operations() {
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    system.lend(3, 0);
    assert_eq!(system.custody.away(system.id), Some(system.op));
    assert_eq!(system.custody.lend(system.op), Err(Error::Busy));
    system.settle();
    assert_eq!(system.here.as_ref().map(|p| p.work), Some(16 + 32 + 64));
    assert_eq!(system.ipc.operations.take(system.op), Ok(Some(RESULT)));
    assert_eq!(system.custody.away(system.id), None);
    assert_eq!(system.custody.returned(system.op, None), None);
}

#[test]
fn a_stop_at_every_step_drops_once_and_after_the_job() {
    for steps_before in 0..=6 {
        for late in [false, true] {
            for winding in [0, 3] {
                let mut memory = Memory::new();
                let mut system = System::new(&mut memory);
                system.lend(5, winding);
                for _ in 0..steps_before {
                    system.step();
                }
                let done = steps_before >= 5;
                system.stop();
                // The time to end is over while the cancel is on its way.
                if late {
                    system.time_passes(500);
                }
                system.settle();
                system.time_passes(500);
                system.settle();
                assert_eq!(system.dropped, 1, "{steps_before} {late} {winding}");
                // `on_exit` runs if the process comes back in time.
                assert_eq!(system.exits, u32::from(!late), "{steps_before} {done}");
                assert_eq!(system.custody.away(system.id), None);
            }
        }
    }
}

#[test]
fn any_order_of_stop_time_job_and_messages_drops_once() {
    for seed in 1..=4000_u64 {
        let mut random = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15);
        let mut below = |limit: u64| {
            random ^= random << 13;
            random ^= random >> 7;
            random ^= random << 17;
            random % limit
        };
        let mut memory = Memory::new();
        let mut system = System::new(&mut memory);
        system.lend(1 + below(5) as u32, below(3) as u32);
        for _ in 0..60 {
            system.agrees();
            match below(8) {
                0 => system.stop(),
                1 => system.time_passes(100),
                2 => system.message(),
                3 | 4 => system.step(),
                5 => system.back(),
                6 if system.here.is_some() && system.dropped == 0 => {
                    let state = system.supervisor.info(system.id.slot()).state;
                    if matches!(state, State::Running | State::Paused) {
                        system.lend(1 + below(5) as u32, below(3) as u32);
                    }
                }
                7 if system.dropped == 0 => {
                    let pause = match below(2) {
                        0 => system.supervisor.pause(system.id),
                        _ => system.supervisor.resume(system.id, Time(system.now)),
                    };
                    system.orders(pause.unwrap());
                }
                _ => {}
            }
        }
        system.stop();
        if system.dropped == 0 {
            let resume = system
                .supervisor
                .resume(system.id, Time(system.now))
                .unwrap();
            system.orders(resume);
        }
        system.settle();
        system.time_passes(500);
        system.settle();
        assert_eq!(system.dropped, 1, "seed {seed}");
        assert!(system.here.is_none() && !system.worker.waits());
    }
}

#[test]
fn jobs_run_oldest_first_and_a_cancel_passes_the_queue() {
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    let ops: Vec<OpId> = (0..5)
        .map(|_| system.ipc.operations.open(system.id).unwrap())
        .collect();
    let process = || Process {
        id: system.id,
        work: 0,
    };
    let job = |steps| Count { steps, winding: 1 };
    let clock = || 0;
    let mut worker: Worker<Process, Count> = Worker::new();
    for &op in &ops[..4] {
        assert!(worker.start(op, process(), job(2), false).is_ok());
    }
    assert!(worker.start(ops[4], process(), job(2), false).is_err());

    // Not started: back at once.
    assert_eq!(
        worker.cancel(ops[1]).map(|b| (b.op, b.result)),
        Some((ops[1], None))
    );
    assert_eq!(worker.step(clock), None);
    // Started: it winds down first, in two calls, before anything else goes on.
    worker.hold(ops[0], true);
    assert_eq!(worker.step(clock), None); // the third job starts
    assert_eq!(worker.cancel(ops[0]), None);
    assert_eq!(worker.step(clock), None);
    assert_eq!(
        worker.step(clock).map(|b| (b.op, b.result)),
        Some((ops[0], None))
    );
    assert_eq!(
        worker.step(clock).map(|b| (b.op, b.result)),
        Some((ops[2], Some(RESULT)))
    );
    // Held jobs wait.
    worker.hold(ops[3], true);
    assert!(!worker.waits());
    assert_eq!(worker.step(clock), None);
    worker.hold(ops[3], false);
    assert!(worker.waits());
    // An operation that is not here changes nothing.
    assert_eq!(worker.cancel(ops[2]), None);
}

#[test]
fn a_job_is_a_sign_of_life_and_callers_keep_their_time_limit() {
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    let server = system.id;
    let _ = system.ipc.requests.register(server, "service").unwrap();
    let orders = system
        .supervisor
        .start(
            &mut system.ipc,
            Place::Background,
            App(2),
            1024,
            Starter::Wearer,
            Time(0),
        )
        .unwrap();
    let Some(Order::Load {
        process: client, ..
    }) = orders.iter().next()
    else {
        panic!("no load");
    };
    let busy = |system: &mut System<'_>, at| {
        let orders = system
            .supervisor
            .slice(server, Slice::Busy, Time(at))
            .unwrap();
        orders.iter().count()
    };
    assert_eq!(busy(&mut system, 0), 0);
    assert_eq!(busy(&mut system, 4_000), 0);
    system.now = 4_000;
    system.lend(1000, 0);

    // Calls wait in `Ipc`, four of them, and end at their deadlines.
    let target = || Target::Name("service");
    let mut sent = Vec::new();
    for _ in 0..4 {
        let (id, _) = system
            .ipc
            .requests
            .request(client, target(), b"x", Time(4_000), 2_000)
            .unwrap();
        sent.push(id);
    }
    let full = system
        .ipc
        .requests
        .request(client, target(), b"x", Time(4_000), 2_000);
    assert_eq!(full.map(|_| ()), Err(Error::Limit));
    system.now = 60_000;
    let _ = system.ipc.expire(Time(60_000));
    let mut bytes = [0; MESSAGE];
    for id in sent {
        let reply = system.ipc.requests.take_reply(client, id, &mut bytes);
        assert_eq!(reply, Ok(Some(Err(Error::Timeout))));
    }

    // The supervisor waits for nothing meanwhile, well after its 5 s.
    assert_eq!(system.supervisor.next_deadline(), None);
    assert_eq!(system.supervisor.expire(Time(60_000)).iter().count(), 0);

    // A minute in a job is not "not responding", and the count starts anew.
    for _ in 0..1000 {
        system.step();
    }
    system.back();
    let taken = system.ipc.requests.take(server, Time(60_000), &mut bytes);
    assert_eq!(taken, Ok(None));
    assert_eq!(busy(&mut system, 61_000), 0);
    assert_eq!(busy(&mut system, 65_999), 0);
    assert_eq!(busy(&mut system, 66_000), 1);
}

/// A pause or a resume that crosses the start or the end of a job.
#[test]
fn a_pause_is_not_lost_when_a_process_moves() {
    let pause = |system: &mut System<'_>| {
        let orders = system.supervisor.pause(system.id).unwrap();
        system.orders(orders);
    };
    let resume = |system: &mut System<'_>| {
        let orders = system
            .supervisor
            .resume(system.id, Time(system.now))
            .unwrap();
        system.orders(orders);
    };
    // A pause while the process is on its way back.
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    system.lend(1, 0);
    system.step();
    pause(&mut system);
    system.settle();
    assert!(system.here.is_some() && system.paused);
    system.agrees();

    // A pause while it is here, then a job, then the resume.
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    pause(&mut system);
    system.lend(2, 0);
    resume(&mut system);
    system.settle();
    assert!(system.here.is_some() && !system.paused);
    system.agrees();

    // A job that starts under the page takes no step.
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    pause(&mut system);
    system.lend(2, 0);
    system.settle();
    assert!(system.here.is_none() && !system.worker.waits());
    system.agrees();
    resume(&mut system);
    system.settle();
    assert!(system.here.is_some() && !system.paused);
    system.agrees();
}

/// What a step of one job took does not size the steps of another, and a pause
/// forgets it.
#[test]
fn each_job_learns_its_own_fuel() {
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    let id = system.id;
    let mut ops = || system.ipc.operations.open(id).unwrap();
    let (first, second) = (ops(), ops());
    let process = || Process { id, work: 0 };
    let job = || Count {
        steps: 3,
        winding: 0,
    };
    let mut worker: Worker<Process, Count> = Worker::new();
    assert!(worker.start(first, process(), job(), false).is_ok());
    assert!(worker.start(second, process(), job(), false).is_ok());
    // Quick steps: the fuel doubles.
    assert_eq!(worker.step(|| 0), None);
    assert_eq!(worker.step(|| 0), None);
    assert_eq!(worker.step(|| 0).unwrap().process.work, 16 + 32 + 64);
    assert_eq!(worker.step(|| 0), None);
    worker.hold(second, true);
    worker.hold(second, false);
    assert_eq!(worker.step(|| 0), None);
    assert_eq!(worker.step(|| 0).unwrap().process.work, 16 + 16 + 32);
}

/// The time for `on_exit` is over when the process comes back, and the drop of
/// the supervisor is not there yet.
#[test]
fn a_process_that_comes_back_late_runs_no_on_exit() {
    for (back_at, exits) in [(499, 1), (500, 0), (501, 0)] {
        let mut memory = Memory::new();
        let mut system = System::new(&mut memory);
        system.lend(3, 0);
        system.stop();
        system.now = back_at;
        system.settle();
        system.time_passes(500);
        assert_eq!((system.exits, system.dropped), (exits, 1), "{back_at}");
    }
}

/// An operation can go while a job runs for it only if Rust ends it. The
/// process goes on either way.
#[test]
fn a_process_goes_on_when_its_job_or_its_operation_is_gone() {
    // The job is cancelled with no order.
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    system.lend(3, 0);
    system.step();
    assert_eq!(system.worker.cancel(system.op), None);
    system.settle();
    assert!(system.here.is_some());
    let failed = system.ipc.operations.take(system.op).unwrap().unwrap();
    assert_eq!(failed.status, Err(Error::Stale));

    // The operation is cancelled before the job ends: the result is stale.
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    system.lend(1, 0);
    assert_eq!(system.ipc.operations.cancel(system.op), Ok(None));
    system.settle();
    assert!(system.here.is_some());
    assert_eq!(system.custody.away(system.id), None);
}

/// The supervisor orders `Exit` once. Were there a second one, the first time
/// would still count.
#[test]
fn a_second_exit_keeps_the_time_of_the_first() {
    let mut memory = Memory::new();
    let mut system = System::new(&mut memory);
    system.lend(3, 0);
    let first = Order::Exit(system.id, Time(500));
    assert_eq!(system.custody.order(first), Do::Cancel(system.op));
    let second = Order::Exit(system.id, Time(900));
    assert_eq!(system.custody.order(second), Do::Later);
    let returned = system.custody.returned(system.op, None);
    assert_eq!(returned.map(|r| r.then), Some(Then::Exit(Time(500))));
}
