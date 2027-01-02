extern crate std;

use core::num::NonZeroU64;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use zeniba_core::supervisor::{App, Cause, Order, Orders, Place, Slice, Starter, Supervisor};
use zeniba_core::{Ipc, PAGE, ProcessId, Time, TimerId};
use zeniba_py::module::ModuleList;
use zeniba_py::{Answer, Files, Frame, Stat, Status, Value, object};

use super::{Platform, ProcessHost, Program, Runner, Turn};
use crate::testing::Shared;

#[crate::py_module(name = "net")]
mod net {
    use super::Board;
    use crate::runner::ProcessHost;
    use core::num::NonZeroU64;
    use zeniba_py::bind::{Callable, Py};
    use zeniba_py::handle::NewHandle;
    use zeniba_py::{Error, Fault};

    #[py_class(kind = 1, name = "file")]
    pub struct File;

    #[py_fn]
    pub fn open(mut py: Py) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, (), |host: &mut ProcessHost<Board>, ()| {
            host.platform.opened += 1;
            let number = host.platform.opened;
            host.platform.open.push(number);
            NonZeroU64::new(number).ok_or(Error::IntOverflow)
        })
    }

    /// Sets `on_exit`.
    #[py_fn]
    pub fn set(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut ProcessHost<Board>, number, ()| {
            Ok(host.state.on_exit.replace(number))
        })
    }

    /// Keeps a function that the test calls.
    #[py_fn]
    pub fn add(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut ProcessHost<Board>, number, ()| {
            Ok(host.platform.kept.replace(number))
        })
    }
}

static MODULES: ModuleList = ModuleList::new(&[&net::MODULE, &crate::badge::zeniba::MODULE]);

#[derive(Default)]
struct Board {
    written: Vec<u8>,
    now_us: u64,
    kept: Option<u32>,
    /// How far `ticks_us` goes on at each call.
    ticks_step: u64,
    /// What `ticks_us` is ahead of the time of `Ipc`.
    ticks_from: u64,
    /// How many handles were made, and those that are open.
    opened: u64,
    open: Vec<u64>,
    /// The files of the drive.
    files: Vec<(&'static str, Vec<u8>)>,
    /// Every answer of the drive comes later, as the operation after the last.
    slow: bool,
    asked: Option<u32>,
    /// With it, the drive is this one instead.
    remote: Option<Box<crate::app::Remote>>,
    bytes_read: usize,
    ipc: Shared,
}

/// The first operation of the drive.
const DRIVE: u32 = 1 << 31;

impl Board {
    /// `Some` for an answer that has to be waited for: the call that asks
    /// again after `asked` gets it.
    fn later(&mut self) -> Option<u32> {
        if !self.slow || self.asked.take().is_some() {
            return None;
        }
        self.asked = Some(DRIVE);
        self.asked
    }

    fn file(&self, path: &[u8]) -> Option<&[u8]> {
        let found = self.files.iter().find(|file| file.0.as_bytes() == path);
        found.map(|file| file.1.as_slice())
    }
}

impl Files for Board {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        if let Some(operation) = self.later() {
            return Answer::Later(operation);
        }
        Answer::Now(match self.file(path) {
            Some(content) => Stat::File {
                size: content.len() as u32,
                mark: 0,
            },
            None => Stat::Missing,
        })
    }

    fn read(&mut self, path: &[u8], _: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        if let Some(operation) = self.later() {
            return Answer::Later(operation);
        }
        let content = self.file(path).unwrap_or_default();
        let rest = content.get(offset as usize..).unwrap_or_default();
        let count = rest.len().min(into.len());
        into[..count].copy_from_slice(&rest[..count]);
        self.bytes_read += count;
        Answer::Now(count)
    }
}

impl Board {
    /// The clock of the badge has come to `ms` of the time of `Ipc`.
    fn tick(&mut self, ms: u64) {
        self.now_us = self.ticks_from.wrapping_add(ms * 1000);
    }
}

impl Platform for Board {
    fn write(&mut self, bytes: &[u8]) {
        // Output comes from a program that runs, which holds no lock.
        drop(self.ipc.lock());
        self.written.extend_from_slice(bytes);
    }

    fn close_handle(&mut self, _: u16, number: NonZeroU64) {
        let before = self.open.len();
        self.open.retain(|&open| open != number.get());
        assert_eq!(self.open.len() + 1, before, "closed once");
    }

    fn wake(&mut self, _: zeniba_core::WakeSet) {}

    fn ticks_us(&mut self) -> u64 {
        self.now_us += self.ticks_step;
        self.now_us
    }

    fn unix_ns(&mut self) -> u64 {
        self.now_us * 1000
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        self.ipc.with(with)
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        match self.remote {
            Some(ref mut remote) => Some(remote.as_mut()),
            None => Some(self),
        }
    }
}

const ARENA_WORDS: usize = 16 * 1024;

fn leak<T: Clone>(value: T, len: usize) -> &'static mut [T] {
    Box::leak(vec![value; len].into_boxed_slice())
}

fn runner(
    id: ProcessId,
    words: usize,
    program: Program<'_>,
    ipc: &Shared,
) -> Result<Runner<'static, Board>, Cause> {
    let board = Board {
        ipc: ipc.clone(),
        ..Board::default()
    };
    Runner::new(
        id,
        leak(0xA5A5_A5A5, words),
        leak(Value::NULL, 512),
        leak(Frame::EMPTY, 32),
        Box::leak(Box::new(ProcessHost::new(board))),
        &MODULES,
        program,
    )
}

/// One process without a supervisor.
struct One {
    ipc: Shared,
    runner: Runner<'static, Board>,
    now: u64,
}

impl One {
    fn new(source: &str) -> Self {
        Self::sized(source, ARENA_WORDS)
    }

    fn sized(source: &str, words: usize) -> Self {
        Self::of(Program::Source(source.as_bytes(), "app.py"), words).unwrap()
    }

    fn of(program: Program<'_>, words: usize) -> Result<Self, Cause> {
        let ipc = Shared::default();
        let mut supervisor = Supervisor::new(4096);
        let orders = supervisor
            .start(
                &mut ipc.lock(),
                Place::Foreground,
                App(1),
                64,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let id = loading(orders).unwrap().0;
        let runner = runner(id, words, program, &ipc)?;
        Ok(Self {
            ipc,
            runner,
            now: 0,
        })
    }

    /// One slice, a millisecond after the last.
    fn slice(&mut self, fuel: u32) -> Turn {
        self.now += 1;
        let now = Time(self.now);
        let _ = self.ipc.lock().expire(now);
        self.runner.host().unwrap().platform.tick(now.0);
        self.ipc.slice(&mut self.runner, now, fuel)
    }

    /// Slices until the turn is one that `wanted` takes.
    fn until(&mut self, fuel: u32, wanted: impl Fn(Turn) -> bool) -> Turn {
        for _ in 0..200_000 {
            let turn = self.slice(fuel);
            if wanted(turn) {
                return turn;
            }
        }
        panic!("no such turn: {}", self.written());
    }

    fn end(&mut self) -> Turn {
        self.until(64, |turn| matches!(turn, Turn::Finished(_) | Turn::Exited))
    }

    fn run(&mut self, slices: usize) {
        for _ in 0..slices {
            let turn = self.slice(64);
            assert!(
                matches!(turn, Turn::Loaded | Turn::Ran(_) | Turn::Waits),
                "{turn:?}: {}",
                self.written()
            );
        }
    }

    fn exit(&mut self) -> bool {
        self.runner.exit()
    }

    fn written(&mut self) -> std::string::String {
        let written = &self.runner.host().unwrap().platform.written;
        std::string::String::from_utf8_lossy(written).into_owned()
    }

    fn kept(&mut self) -> u32 {
        self.runner.host().unwrap().platform.kept.unwrap()
    }

    fn text(&mut self) -> std::string::String {
        std::string::String::from_utf8_lossy(self.runner.error_text()).into_owned()
    }
}

fn loading(orders: Orders) -> Option<(ProcessId, App)> {
    orders.iter().find_map(|order| match order {
        Order::Load { process, app, .. } => Some((process, app)),
        _ => None,
    })
}

#[test]
fn loads_runs_and_ends() {
    let mut one = One::new("print('hi')\n");
    assert_eq!(one.until(1, |turn| turn == Turn::Loaded), Turn::Loaded);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "hi\n");
    assert_eq!(one.slice(64), Turn::Waits);
    assert_eq!(one.text(), "");
    // There is no `on_exit`.
    assert!(!one.exit());
}

#[test]
fn tells_why_a_program_failed() {
    let mut broken = One::new("def (\n");
    assert_eq!(broken.end(), Turn::Finished(Err(Cause::Broken)));
    assert!(broken.text().contains("SyntaxError"), "{}", broken.text());

    let mut raised = One::new("x = 1\nraise ValueError('boom')\n");
    assert_eq!(raised.end(), Turn::Finished(Err(Cause::Exception)));
    let text = raised.text();
    assert!(text.contains("\"app.py\", line 2"), "{text}");
    assert!(text.ends_with("ValueError: boom\n"), "{text}");

    let mut left = One::new("raise SystemExit(1)\n");
    assert_eq!(left.end(), Turn::Finished(Ok(())));

    let mut full = One::sized("l = []\nwhile True:\n    l.append(bytearray(100))\n", 4096);
    assert_eq!(full.end(), Turn::Finished(Err(Cause::ArenaFull)));
}

#[test]
fn keeps_the_end_of_a_long_traceback() {
    let mut one = One::new("raise ValueError('a' * 600 + 'end')\n");
    assert_eq!(one.end(), Turn::Finished(Err(Cause::Exception)));
    let text = one.text();
    assert_eq!(text.len(), super::ERROR_TEXT);
    assert!(text.ends_with("aaaend\n"), "{text}");
}

#[test]
fn an_exit_takes_effect_wherever_the_program_is() {
    let programs = [
        "while True:\n    pass\n",
        "def key(x):\n    while True:\n        pass\nsorted([2, 1], key=key)\n",
        "def key(x):\n    return x\nwhile True:\n    sorted(range(20), key=key)\n",
        "def g():\n    while True:\n        yield 1\nfor x in g():\n    pass\n",
        "def g():\n    while True:\n        pass\n    yield 1\nsum(g())\n",
        "while True:\n    try:\n        while True:\n            pass\n    except:\n        pass\n",
        "try:\n    while True:\n        pass\nfinally:\n    print('no')\n",
        "import time\ntime.sleep(100)\n",
        "l = list(range(2000))\nwhile True:\n    sorted(l)\n",
        "import zeniba\nfor event in zeniba.events(every=1000):\n    pass\n",
    ];
    for program in programs {
        let source =
            std::format!("import net\ndef bye():\n    print('bye')\nnet.set(bye)\n{program}");
        for slices in [40, 41, 45, 200] {
            let mut one = One::new(&source);
            assert_eq!(one.until(64, |turn| turn == Turn::Loaded), Turn::Loaded);
            one.run(slices);
            assert!(one.exit(), "{program}");
            assert_eq!(one.end(), Turn::Exited, "{program}");
            assert_eq!(one.written(), "bye\n", "{program}");
            // No timer of a sleep is left.
            assert_eq!(one.ipc.lock().next_deadline(), None, "{program}");
        }
    }
}

#[test]
fn on_exit_runs_after_the_end_of_the_program_too() {
    let source = "import net\nn = 7\ndef bye():\n    print('bye', n)\nnet.set(bye)\n";
    let mut one = One::new(source);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert!(one.exit());
    assert!(!one.exit(), "it runs already");
    assert_eq!(one.end(), Turn::Exited);
    assert_eq!(one.written(), "bye 7\n");
    assert!(!one.exit(), "it has run");
}

#[test]
fn an_on_exit_that_fails_or_does_not_end() {
    let mut raises = One::new("import net\ndef bye():\n    raise ValueError\nnet.set(bye)\n");
    assert_eq!(raises.end(), Turn::Finished(Ok(())));
    assert!(raises.exit());
    assert_eq!(raises.end(), Turn::Exited);

    let mut spins = One::new(
        "import net\ndef bye():\n    while True:\n        pass\nnet.set(bye)\nwhile True:\n    pass\n",
    );
    spins.run(40);
    assert!(spins.exit());
    for _ in 0..1000 {
        assert_eq!(spins.slice(64), Turn::Ran(Slice::Busy));
    }
}

#[test]
fn takes_calls_at_every_step_and_still_goes_on() {
    let source = "
import net
n = 0
def f(x):
    global n
    n += x
net.add(f)
def g():
    for i in range(5):
        yield i
print(sorted(range(30), key=lambda v: -v)[0], sum(g()))
while n < 40:
    pass
print('done')
";
    for fuel in [1, 2, 3, 64] {
        let mut one = One::new(source);
        one.until(1, |turn| turn == Turn::Loaded);
        let mut end = None;
        for _ in 0..200_000 {
            if let Some(number) = one.runner.host().unwrap().platform.kept {
                while one.runner.call(number, Value::int(1).unwrap()) {}
            }
            let turn = one.slice(fuel);
            if matches!(turn, Turn::Finished(_)) {
                end = Some(turn);
                break;
            }
        }
        assert_eq!(end, Some(Turn::Finished(Ok(()))), "{fuel}");
        assert_eq!(one.written(), "29 10\ndone\n", "{fuel}");
    }
}

#[test]
fn takes_queued_calls_in_order_while_it_waits() {
    let source = "
import net
import time
def f(x):
    print(x)
net.add(f)
time.sleep_ms(100000)
";
    let mut one = One::new(source);
    one.until(64, |turn| turn == Turn::Waits);
    // The slice that began the wait ran the program, the next one does not.
    assert!(one.runner.ran());
    assert_eq!(one.slice(64), Turn::Waits);
    assert!(!one.runner.ran());
    let number = one.kept();
    for i in 0..super::CALL_QUEUE {
        let i = i32::try_from(i).unwrap();
        assert!(one.runner.call(number, Value::int(i).unwrap()));
    }
    assert!(!one.runner.call(number, Value::NONE), "the queue is full");
    one.until(64, |turn| turn == Turn::Waits);
    assert_eq!(one.written(), "0\n1\n2\n3\n4\n5\n6\n7\n");
    // A number that names nothing is passed over.
    assert!(one.runner.call(999, Value::NONE));
    assert!(one.runner.call(number, Value::TRUE));
    one.until(64, |turn| turn == Turn::Waits);
    assert!(one.written().ends_with("7\nTrue\n"));
}

#[test]
fn ends_a_wait_that_leaves_no_room_for_a_call() {
    // With a timer for the sleep and without one.
    assert_eq!(wait_with_no_room(false), wait_with_no_room(true));
}

/// What is written at each depth at which the program gets to wait.
fn wait_with_no_room(full: bool) -> Vec<(usize, std::string::String)> {
    let mut stuck = 0;
    let mut all = Vec::new();
    // Around the 32 frames of the runner.
    for depth in 24..34 {
        let source = std::format!(
            "
import net
import time
def f(x):
    print('called')
net.add(f)
def down(n):
    if n:
        down(n - 1)
    else:
        time.sleep_ms(100000)
        print('awake')
try:
    down({depth})
except RuntimeError as e:
    print('ended', str(e) == '')
"
        );
        let mut one = One::new(&source);
        one.until(64, |turn| turn == Turn::Loaded);
        let timers = if full {
            use_up_timers(&mut one)
        } else {
            Vec::new()
        };
        // Into the sleep, which is long enough to be still there.
        if (0..200).any(|_| matches!(one.slice(64), Turn::Finished(_))) {
            continue;
        }
        let number = one.kept();
        assert!(one.runner.call(number, Value::NONE));
        let from = one.now;
        let end = one.end();
        assert_eq!(
            end,
            Turn::Finished(Ok(())),
            "{depth}: {} {}",
            one.written(),
            one.text()
        );
        let written = one.written();
        match written.as_str() {
            // The call had room, and the program slept on after it.
            "called\nawake\n" => {}
            // It had none: the runner ended the wait, with an exception that
            // has no message, and the call ran once there was room.
            "called\nended True\n" | "ended True\ncalled\n" => {
                // Not only when the sleep is over.
                assert!(one.now - from < 100, "{depth}: {}", one.now - from);
                stuck += 1;
            }
            // The call itself ran out of depth, and the program got that.
            "called\nended False\n" => {}
            _ => panic!("{depth}: {written}"),
        }
        for timer in timers {
            one.ipc.lock().timers.cancel(timer).unwrap();
        }
        assert_eq!(one.ipc.lock().next_deadline(), None, "{depth}");
        all.push((depth, written));
    }
    assert!(stuck > 0, "no depth left the call without room");
    all
}

#[test]
fn a_sleep_ends_with_its_timer() {
    let source = "import time\nfor i in range(3):\n    time.sleep_ms(50)\n    print(i)\n";
    let mut one = One::new(source);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert!((150..250).contains(&one.now), "{}", one.now);
    assert_eq!(one.ipc.lock().next_deadline(), None);
}

#[test]
fn a_call_that_ends_a_sleep_leaves_no_timer() {
    let source = "
import net
import time
def f(x):
    raise KeyError
net.add(f)
try:
    time.sleep(1000)
except KeyError:
    print('woken')
while True:
    pass
";
    let mut one = One::new(source);
    one.until(64, |turn| turn == Turn::Waits);
    assert!(one.ipc.lock().next_deadline().is_some());
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    one.run(20);
    assert_eq!(one.written(), "woken\n");
    assert_eq!(one.ipc.lock().next_deadline(), None);
}

/// Small numbers that repeat from run to run.
struct Random(u64);

impl Random {
    fn below(&mut self, n: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        usize::try_from(self.0 % u64::try_from(n).unwrap()).unwrap()
    }
}

const APPS: [&str; 6] = [
    "import net\ndef bye():\n    print('bye')\nnet.set(bye)\nimport time\nwhile True:\n    time.sleep_ms(3)\n",
    "l = []\nwhile True:\n    l.append([1] * 50)\n",
    "def g():\n    while True:\n        yield 1\nfor x in g():\n    pass\n",
    "import time\ntime.sleep_ms(20)\nraise ValueError\n",
    "import net\nnet.set(print)\n",
    "import net\nf = net.open()\ng = net.open()\nh = net.open()\ng.close()\nwhile True:\n    pass\n",
];

/// A supervisor with its owner, which does what it is told.
struct World {
    ipc: Shared,
    supervisor: Supervisor,
    runners: Vec<(Runner<'static, Board>, bool)>,
    now: Time,
    ended: usize,
    /// Pages of the pool taken for handles, and handles that the owner closed.
    pages: usize,
    closed: u64,
}

impl World {
    fn find(&mut self, id: ProcessId) -> Option<usize> {
        self.runners
            .iter()
            .position(|(runner, _)| runner.id() == id)
    }

    fn carry_out(&mut self, orders: Orders) {
        for order in orders.iter() {
            let next = match order {
                Order::Load { process, app, .. } => {
                    let source = APPS[usize::try_from(app.0).unwrap()];
                    let program = Program::Source(source.as_bytes(), "app.py");
                    let runner = runner(process, 4096, program, &self.ipc).unwrap();
                    self.runners.push((runner, false));
                    continue;
                }
                Order::Pause(id) | Order::Resume(id) => {
                    if let Some(at) = self.find(id) {
                        self.runners[at].1 = matches!(order, Order::Pause(_));
                    }
                    continue;
                }
                Order::Exit(id, _) => {
                    let at = self.find(id).unwrap();
                    self.runners[at].1 = false;
                    if self.runners[at].0.exit() {
                        continue;
                    }
                    self.supervisor.exited(id).unwrap()
                }
                Order::Drop(id) => {
                    let at = self.find(id).unwrap();
                    let (mut runner, _) = self.runners.swap_remove(at);
                    // No run and no collection closes these.
                    self.closed += runner.host().unwrap().platform.open.len() as u64;
                    drop(runner.host().unwrap().platform.open.drain(..));
                    self.ended += 1;
                    let (_, orders) = self.supervisor.dropped(&mut self.ipc.lock(), id).unwrap();
                    orders
                }
                _ => continue,
            };
            self.carry_out(next);
        }
    }

    fn step(&mut self, at: usize, fuel: u32) {
        let (runner, paused) = &mut self.runners[at];
        if *paused {
            return;
        }
        let id = runner.id();
        runner.host().unwrap().platform.tick(self.now.0);
        let before = runner.host().unwrap().platform.opened;
        let turn = self.ipc.slice(runner, self.now, fuel);
        for _ in before..runner.host().unwrap().platform.opened {
            // The owner gives each handle a page, as the object of a module.
            let mut ipc = self.ipc.lock();
            let ipc = &mut *ipc;
            if ipc.buffers.create(&mut ipc.pool, id, PAGE).is_ok() {
                self.pages += 1;
            }
        }
        let orders = match turn {
            Turn::Failing(cause) => {
                *paused = false;
                self.supervisor.failing(id, cause, self.now)
            }
            Turn::Loaded => self.supervisor.loaded(id),
            Turn::Ran(slice) => self.supervisor.slice(id, slice, self.now),
            Turn::Waits => self.supervisor.slice(id, Slice::Alive, self.now),
            Turn::Finished(outcome) => self.supervisor.finished(id, outcome, self.now),
            Turn::Exited => self.supervisor.exited(id),
        }
        .unwrap();
        self.carry_out(orders);
    }
}

#[test]
fn three_processes_killed_at_random_points_leave_nothing() {
    let mut world = World {
        ipc: Shared::default(),
        supervisor: Supervisor::new(4096),
        runners: Vec::new(),
        now: Time(0),
        ended: 0,
        pages: 0,
        closed: 0,
    };
    let mut random = Random(0x2545_F491_4F6C_DD1D);
    let mut most = 0;
    for _ in 0..30_000 {
        world.now = Time(world.now.0 + 1);
        let _ = world.ipc.lock().expire(world.now);
        let orders = world.supervisor.expire(world.now);
        world.carry_out(orders);
        match random.below(200) {
            0..6 => {
                let place = [Place::Foreground, Place::Background][random.below(2)];
                let app = App(u32::try_from(random.below(APPS.len())).unwrap());
                let started = world.supervisor.start(
                    &mut world.ipc.lock(),
                    place,
                    app,
                    16,
                    Starter::Wearer,
                    world.now,
                );
                if let Ok(orders) = started {
                    world.carry_out(orders);
                }
            }
            6 if !world.runners.is_empty() => {
                let id = world.runners[random.below(world.runners.len())].0.id();
                let orders = world.supervisor.stop(id, world.now).unwrap();
                world.carry_out(orders);
            }
            7 => {
                let orders = world.supervisor.home(world.now);
                world.carry_out(orders);
            }
            _ => {}
        }
        most = most.max(world.runners.len());
        if !world.runners.is_empty() {
            let at = random.below(world.runners.len());
            let fuel = u32::try_from(1 + random.below(40)).unwrap();
            world.step(at, fuel);
        }
    }
    assert_eq!(most, 3);
    assert!(world.ended > 100, "{}", world.ended);
    assert!(world.pages > 20, "{}", world.pages);
    assert!(world.closed > 20, "{}", world.closed);
    while !world.runners.is_empty() {
        let id = world.runners[0].0.id();
        let orders = world.supervisor.stop(id, world.now).unwrap();
        world.carry_out(orders);
        world.now = Time(world.now.0 + 1000);
        let orders = world.supervisor.expire(world.now);
        world.carry_out(orders);
    }
    assert_eq!(world.ipc.lock().pool.used(), 0);
    assert_eq!(world.ipc.lock().next_deadline(), None);
}

/// `n = 6`, `def f(x): return x * 7`, `print('image', f(n))` as `app.py`.
const IMAGE: &[u8] = &[
    0x4d, 0x06, 0x00, 0x1f, 0x07, 0x00, 0x0c, 0x61, 0x70, 0x70, 0x2e, 0x70, 0x79, 0x00, 0x0f, 0x0a,
    0x69, 0x6d, 0x61, 0x67, 0x65, 0x00, 0x02, 0x66, 0x00, 0x02, 0x6e, 0x00, 0x81, 0x77, 0x02, 0x78,
    0x00, 0x81, 0x5c, 0x18, 0x06, 0x01, 0x23, 0x44, 0x86, 0x16, 0x04, 0x32, 0x00, 0x16, 0x03, 0x11,
    0x05, 0x10, 0x02, 0x11, 0x03, 0x11, 0x04, 0x34, 0x01, 0x34, 0x02, 0x59, 0x51, 0x63, 0x01, 0x48,
    0x11, 0x06, 0x03, 0x06, 0x40, 0xb0, 0x87, 0xf4, 0x63,
];

#[test]
fn runs_an_image() {
    let mut one = One::of(Program::Image(IMAGE), ARENA_WORDS).unwrap();
    assert_eq!(one.until(1, |turn| turn == Turn::Loaded), Turn::Loaded);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "image 42\n");
}

#[test]
fn a_damaged_image_is_broken() {
    let mut magic = IMAGE.to_vec();
    magic[0] = b'N';
    for image in [&magic[..], &IMAGE[..IMAGE.len() - 9], &IMAGE[..3], &[]] {
        let mut one = One::of(Program::Image(image), ARENA_WORDS).unwrap();
        assert_eq!(one.end(), Turn::Finished(Err(Cause::Broken)), "{image:?}");
        assert_eq!(one.written(), one.text());
        // No frame, so no place: the page shows what there is.
        let placed = one
            .runner
            .facts()
            .map(|facts| (facts.line, facts.file.as_str().len()));
        assert!(placed.is_none_or(|placed| placed == (0, 0)), "{placed:?}");
    }
}

#[test]
fn an_image_too_large_for_its_arena() {
    let mut large = IMAGE.to_vec();
    large.resize(20_000, 0);
    let refused = One::of(Program::Image(&large), 4096).err();
    assert_eq!(refused, Some(Cause::ArenaFull));
    // One that is taken, and leaves no room to load it.
    let mut full = 0;
    for len in (8000..16_384).step_by(64) {
        large.resize(len, 0);
        if let Ok(mut one) = One::of(Program::Image(&large), 4096) {
            let turn = one.end();
            full += usize::from(turn == Turn::Finished(Err(Cause::ArenaFull)));
        }
    }
    assert!(full > 0);
}

/// A process of the file `app/main.py` with this content.
fn of_file(content: Option<&str>, slow: bool, words: usize) -> One {
    let mut one = One::of(Program::File("app/main.py"), words).unwrap();
    let drive = &mut one.runner.host().unwrap().platform;
    drive.slow = slow;
    if let Some(content) = content {
        drive
            .files
            .push(("app/main.py", content.as_bytes().to_vec()));
    }
    one
}

#[test]
fn runs_a_file_that_comes_in_pieces() {
    let source = std::format!("{}print('file', __name__, __file__)\n", "#\n".repeat(5000));
    let mut one = of_file(Some(&source), false, ARENA_WORDS);
    // A piece takes more than the fuel of one slice.
    assert_eq!(loads_by_pieces(&mut one, 64, 1), source.len());
    assert_eq!(one.written(), "");
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "file __main__ app/main.py\n");
}

/// Slices `one` until it is loaded, and says how many bytes it has read. No
/// slice reads more than `pieces` of them.
fn loads_by_pieces(one: &mut One, fuel: u32, pieces: usize) -> usize {
    let mut read = 0;
    loop {
        let turn = one.slice(fuel);
        let now = one.runner.host().unwrap().platform.bytes_read;
        assert!(now - read <= pieces * 4096, "{}", now - read);
        read = now;
        match turn {
            Turn::Ran(Slice::Busy) => {}
            turn => {
                assert_eq!(turn, Turn::Loaded);
                return read;
            }
        }
    }
}

#[test]
fn a_large_file_of_a_fast_drive_comes_in_many_slices() {
    let source = "#\n".repeat(500_000);
    let mut one = of_file(Some(&source), false, 1024 * 1024);
    // A piece is 128 of the fuel, so 400 of it are four pieces.
    assert_eq!(loads_by_pieces(&mut one, 400, 4), source.len());
}

#[test]
fn waits_for_a_file_of_a_slow_drive() {
    let mut one = of_file(Some("print('slow')\n"), true, ARENA_WORDS);
    let mut waits = 0;
    loop {
        match one.slice(64) {
            Turn::Waits => {
                waits += 1;
                assert!(one.runner.deliver(DRIVE, Value::NONE, Time(one.now)));
            }
            Turn::Ran(_) => {}
            turn => {
                assert_eq!(turn, Turn::Loaded);
                break;
            }
        }
    }
    // One `stat` and one read.
    assert_eq!(waits, 2);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "slow\n");
}

#[test]
fn a_file_that_is_missing_or_no_python_is_broken() {
    for content in [None, Some("def\n")] {
        let mut one = of_file(content, false, ARENA_WORDS);
        assert_eq!(one.end(), Turn::Finished(Err(Cause::Broken)), "{content:?}");
        assert_eq!(one.written(), one.text());
    }
    // A failure of what it runs is one of the program.
    let mut one = of_file(Some("raise ValueError\n"), false, ARENA_WORDS);
    assert_eq!(one.until(64, |turn| turn == Turn::Loaded), Turn::Loaded);
    assert_eq!(one.end(), Turn::Finished(Err(Cause::Exception)));
}

#[test]
fn a_file_too_large_for_its_arena() {
    let large = "#\n".repeat(20_000);
    let mut one = of_file(Some(&large), false, 4096);
    assert_eq!(one.end(), Turn::Finished(Err(Cause::ArenaFull)));
}

#[test]
fn a_program_of_a_file_imports_what_lies_beside_it() {
    let source = "import sys, helper\nprint(helper.x, sys.path, sys.argv)\n";
    let mut one = of_file(Some(source), false, ARENA_WORDS);
    let drive = &mut one.runner.host().unwrap().platform;
    drive.files.push(("app/helper.py", b"x = 1\n".to_vec()));
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "1 ['app'] ['app/main.py']\n");
}

/// Where a process is when its VM breaks.
#[derive(Clone, Copy, Debug)]
enum Broken {
    Loading,
    Running,
    Reporting,
    OnExit,
}

#[test]
fn a_corrupt_vm_ends_its_process_once() {
    let sleeps = "import time\nwhile True:\n    time.sleep_ms(3)\n";
    let fails = "raise ValueError\n";
    let exits =
        "import net\nimport time\ndef bye():\n    time.sleep(100)\nnet.set(bye)\ntime.sleep(100)\n";
    for (at, source) in [
        (Broken::Loading, sleeps),
        (Broken::Running, sleeps),
        (Broken::Reporting, fails),
        (Broken::OnExit, exits),
    ] {
        let ipc = Shared::default();
        let mut supervisor = Supervisor::new(4096);
        let orders = supervisor
            .start(
                &mut ipc.lock(),
                Place::Foreground,
                App(1),
                64,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let id = loading(orders).unwrap().0;
        let program = Program::Source(source.as_bytes(), "app.py");
        let mut runner = runner(id, ARENA_WORDS, program, &ipc).unwrap();
        match at {
            Broken::Loading => {
                assert_eq!(ipc.slice(&mut runner, Time(1), 1), Turn::Ran(Slice::Busy))
            }
            Broken::Running | Broken::OnExit => {
                while ipc.slice(&mut runner, Time(1), 64) != Turn::Waits {}
                assert!(ipc.lock().next_deadline().is_some());
                let _ = supervisor.loaded(id).unwrap();
            }
            Broken::Reporting => {
                while ipc.slice(&mut runner, Time(1), 1) != Turn::Loaded {}
                let _ = supervisor.loaded(id).unwrap();
                // The first turn after the failure only starts the report.
                let turn = ipc.slice(&mut runner, Time(1), 64);
                assert_eq!(turn, Turn::Failing(Cause::Exception));
                let _ = supervisor.failing(id, Cause::Exception, Time(1)).unwrap();
            }
        }
        if matches!(at, Broken::OnExit) {
            let _ = supervisor.stop(id, Time(1)).unwrap();
            assert!(runner.exit());
            assert_eq!(ipc.slice(&mut runner, Time(1), 64), Turn::Waits);
        }
        runner.vm.corrupt_for_tests();
        let orders = match ipc.slice(&mut runner, Time(2), 64) {
            Turn::Finished(outcome) => supervisor.finished(id, outcome, Time(2)),
            Turn::Exited => supervisor.exited(id),
            turn => panic!("{at:?}: {turn:?}"),
        }
        .unwrap();
        assert!(
            orders.iter().any(|order| order == Order::Drop(id)),
            "{at:?}"
        );
        for _ in 0..3 {
            assert_eq!(ipc.slice(&mut runner, Time(3), 64), Turn::Waits, "{at:?}");
        }
        assert!(!runner.exit(), "{at:?}");
        let _ = supervisor.dropped(&mut ipc.lock(), id).unwrap();
        assert_eq!(ipc.lock().next_deadline(), None, "{at:?}");
        assert_eq!(ipc.lock().pool.used(), 0);
    }
}

#[test]
fn a_sleep_never_takes_less_than_asked() {
    // The task is held up for this long after the owner has read `now`.
    for gap_us in [0, 1, 4000, 70_000] {
        for (sleep, us) in [
            ("sleep_ms(5)", 5000),
            ("sleep_us(1)", 1),
            ("sleep_ms(0)", 0),
        ] {
            let mut one = One::new(&std::format!("import time\ntime.{sleep}\nprint()\n"));
            one.until(64, |turn| turn == Turn::Loaded);
            // The zero points of the two clocks differ, and `ticks_us` wraps.
            one.runner.host().unwrap().platform.ticks_from = u64::MAX - 20_000;
            let mut called = None;
            while one.written().is_empty() {
                one.now += 1;
                let now = Time(one.now);
                let _ = one.ipc.lock().expire(now);
                let board = &mut one.runner.host().unwrap().platform;
                board.tick(now.0);
                if called.is_none() {
                    board.now_us = board.now_us.wrapping_add(gap_us);
                }
                let ticks = board.now_us;
                let _ = one.ipc.slice(&mut one.runner, now, 64);
                if one.ipc.lock().next_deadline().is_some() && called.is_none() {
                    called = Some(ticks);
                    // The time has gone on for the owner too.
                    one.now += gap_us / 1000;
                }
                assert!(one.now < 1000, "{sleep} {gap_us}");
            }
            // A sleep of nothing may end in its own slice.
            let Some(called) = called else {
                assert_eq!(us, 0, "{sleep}");
                continue;
            };
            let ended = one.runner.host().unwrap().platform.now_us;
            let slept = ended.wrapping_sub(called);
            // Never less, and no more than two slices late.
            assert!(slept >= us, "{sleep} {gap_us}: {slept}");
            assert!(slept <= us + 2000, "{sleep} {gap_us}: {slept}");
        }
    }
}

/// Takes every timer that the process has left.
fn use_up_timers(one: &mut One) -> Vec<TimerId> {
    let id = one.runner.id();
    core::iter::from_fn(|| one.ipc.lock().timers.once(id, Time(0), 1_000_000).ok()).collect()
}

#[test]
fn a_sleep_without_a_free_timer_still_ends() {
    let mut one = One::new("import time\ntime.sleep_ms(5)\nprint('awake')\n");
    one.until(64, |turn| turn == Turn::Loaded);
    let _ = use_up_timers(&mut one);
    let from = one.now;
    // Nothing would wake it, so it does not say that it waits.
    let turn = one.until(64, |turn| matches!(turn, Turn::Waits | Turn::Finished(_)));
    assert_eq!(turn, Turn::Finished(Ok(())));
    assert!((5..12).contains(&(one.now - from)), "{}", one.now - from);
    assert_eq!(one.written(), "awake\n");
}

#[test]
fn a_program_and_a_call_that_sleep_without_timers_both_end() {
    let source = "
import net
import time
def f(x):
    try:
        next(map(time.sleep_ms, (5,)))
    except RuntimeError:
        print('caught')
    print('f')
net.add(f)
next(map(time.sleep_ms, (5,)))
print('main')
";
    for frees in [false, true] {
        let mut both = 0;
        // Ask for the call after each single step, so also when the program
        // is on its way into its sleep.
        for steps in 0..60 {
            let mut one = One::new(source);
            one.until(64, |turn| turn == Turn::Loaded);
            let timers = use_up_timers(&mut one);
            while one.runner.host().unwrap().platform.kept.is_none() {
                one.slice(1);
            }
            let ended = (0..steps).any(|_| matches!(one.slice(1), Turn::Finished(_)));
            if ended {
                break;
            }
            let number = one.kept();
            assert!(one.runner.call(number, Value::NONE));
            let turn = one.slice(1000);
            if one.runner.sleeping.iter().flatten().count() == 2 {
                both += 1;
                assert_eq!(turn, Turn::Ran(Slice::Alive), "{steps}");
                if frees {
                    for &timer in &timers {
                        one.ipc.lock().timers.cancel(timer).unwrap();
                    }
                    one.until(64, |turn| turn == Turn::Waits);
                }
            }
            if turn != Turn::Finished(Ok(())) {
                assert_eq!(one.end(), Turn::Finished(Ok(())), "{steps}");
            }
            let written = one.written();
            assert!(written.contains("f\n"), "{steps}: {written}");
            assert!(written.contains("main\n"), "{steps}: {written}");
            assert!(!written.contains("caught"), "{steps}: {written}");
        }
        assert!(both > 0, "{frees}");
    }
}

#[test]
fn a_process_ends_while_a_sleep_waits_for_a_timer() {
    let source =
        "import net\nimport time\ndef bye():\n    print('bye')\nnet.set(bye)\ntime.sleep(100)\n";
    for exit in [true, false] {
        let mut one = One::new(source);
        one.until(64, |turn| turn == Turn::Loaded);
        let _ = use_up_timers(&mut one);
        one.run(40);
        assert!(matches!(one.runner.sleeping[0], Some((_, None))));
        if exit {
            assert!(one.exit());
            assert_eq!(one.end(), Turn::Exited);
            assert_eq!(one.written(), "bye\n");
        }
        let id = one.runner.id();
        let One { ipc, runner, .. } = one;
        let _ = runner;
        let _ = ipc.lock().close_all(id).unwrap();
        assert_eq!(ipc.lock().next_deadline(), None);
    }
}

#[test]
fn takes_only_the_marks_of_its_own_timers() {
    let mut one = One::new("import time\ntime.sleep_ms(20)\ntime.sleep_ms(20)\n");
    let id = one.runner.id();
    let other = one.ipc.lock().timers.once(id, Time(0), 3).unwrap();
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.ipc.lock().timers.take(other), Ok(true));
}

#[test]
fn a_released_function_does_not_start() {
    let source = "import net\ndef f(x):\n    print('called')\nnet.add(f)\nwhile True:\n    pass\n";
    let mut one = One::new(source);
    one.run(40);
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    // The VM has the call, and no frame for it yet.
    assert_eq!(one.slice(0), Turn::Ran(Slice::Busy));
    assert!(one.runner.vm.call_pending());
    one.runner.release(number);
    assert!(!one.runner.vm.call_pending());
    one.run(40);
    assert_eq!(one.written(), "");
}

#[test]
fn a_long_traceback_is_cut_between_characters() {
    for pad in ["", "a", "aa", "aaa"] {
        let source = std::format!("raise ValueError('{pad}' + '\u{20ac}' * 300)\n");
        let mut one = One::new(&source);
        assert_eq!(one.end(), Turn::Finished(Err(Cause::Exception)));
        let text = one.runner.error_text().to_vec();
        assert!(text.len() > super::ERROR_TEXT - 3, "{}", text.len());
        assert!(core::str::from_utf8(&text).is_ok(), "{pad}");
        // Read again, it is the same.
        assert_eq!(one.runner.error_text(), text);
    }
}

#[test]
fn a_stop_while_the_traceback_is_written_leaves_it_a_failure() {
    let ipc = Shared::default();
    let mut supervisor = Supervisor::new(4096);
    let orders = supervisor
        .start(
            &mut ipc.lock(),
            Place::Foreground,
            App(1),
            64,
            Starter::Wearer,
            Time(0),
        )
        .unwrap();
    let id = loading(orders).unwrap().0;
    let source = "def f(n):\n    if n:\n        f(n - 1)\n    raise KeyError(n)\nf(5)\n";
    let program = Program::Source(source.as_bytes(), "app.py");
    let mut runner = runner(id, ARENA_WORDS, program, &ipc).unwrap();
    let cause = loop {
        match ipc.slice(&mut runner, Time(1), 1) {
            Turn::Loaded => assert_eq!(supervisor.loaded(id).unwrap().iter().count(), 0),
            Turn::Failing(cause) => break cause,
            _ => {}
        }
    };
    assert_eq!(
        supervisor
            .failing(id, cause, Time(1))
            .unwrap()
            .iter()
            .count(),
        0
    );
    assert_eq!(supervisor.stop(id, Time(2)).unwrap().iter().count(), 0);
    assert!(!runner.exit());
    let outcome = loop {
        if let Turn::Finished(outcome) = ipc.slice(&mut runner, Time(3), 1) {
            break outcome;
        }
    };
    assert_eq!(outcome, Err(Cause::Exception));
    let orders = supervisor.finished(id, outcome, Time(3)).unwrap();
    assert!(orders.iter().eq([Order::Drop(id)]));
    let (_, orders) = supervisor.dropped(&mut ipc.lock(), id).unwrap();
    let cause = Cause::Exception;
    let page = |order| matches!(order, Order::ShowError { cause: c, .. } if c == cause);
    assert!(orders.iter().any(page));
}

/// Loads, then does `steps` single steps, then asks for the end. `None` once
/// the program ends before that.
fn exit_after(source: &str, steps: usize) -> Option<std::string::String> {
    let mut one = One::new(source);
    one.until(64, |turn| turn == Turn::Loaded);
    for _ in 0..steps {
        if matches!(one.slice(1), Turn::Failing(_) | Turn::Finished(_)) {
            return None;
        }
    }
    if one.runner.host().unwrap().state.on_exit.is_none() {
        return Some("unset".into());
    }
    assert!(one.exit(), "{steps}");
    assert_eq!(one.end(), Turn::Exited, "{steps}");
    Some(one.written())
}

#[test]
fn on_exit_runs_also_while_an_exception_is_on_its_way() {
    for raise in ["sys.exit()", "raise ValueError"] {
        let source = std::format!(
            "import net\nimport sys\ndef bye():\n    print('bye')\nnet.set(bye)\ndef c():\n    {raise}\ndef b():\n    c()\ndef a():\n    b()\na()\n"
        );
        let mut steps = 0;
        let mut ran = 0;
        while let Some(written) = exit_after(&source, steps) {
            if written != "unset" {
                assert_eq!(written, "bye\n", "{raise} {steps}");
                ran += 1;
            }
            steps += 1;
            assert!(steps < 500);
        }
        assert!(ran > 5, "{raise} {ran}");
    }
}

#[test]
fn an_exit_after_each_single_step_runs_on_exit() {
    let source = "
import net
def bye():
    print('bye')
net.set(bye)
def g():
    for i in range(3):
        yield [i] * 40
def k(x):
    return -x[0]
for n in range(3):
    sorted(g(), key=k)
    try:
        {}[1]
    except KeyError:
        pass
while True:
    pass
";
    for steps in 0..700 {
        let written = exit_after(source, steps).unwrap();
        assert!(
            written == "unset" || written == "bye\n",
            "{steps}: {written}"
        );
    }
}

#[test]
fn on_exit_starts_when_the_program_has_no_room_left() {
    let head = "
import net
import time
def bye():
    print('bye')
net.set(bye)
def deep(n, end):
    if n:
        deep(n - 1, end)
    else:
        end()
def sleeps():
    time.sleep(100)
def spins():
    n = 0
    while True:
        n += 1
";
    // At the end of the frame table, and in a call that is that deep.
    for depth in 22..34 {
        for end in ["sleeps", "spins"] {
            for call in [false, true] {
                let main = match call {
                    false => std::format!(
                        "try:\n    deep({depth}, {end})\nexcept RuntimeError:\n    pass\nwhile True:\n    pass\n"
                    ),
                    true => std::format!(
                        "def f(x):\n    deep({depth}, {end})\nnet.add(f)\nwhile True:\n    pass\n"
                    ),
                };
                let mut one = One::new(&std::format!("{head}{main}"));
                one.run(400);
                if call {
                    let number = one.kept();
                    assert!(one.runner.call(number, Value::NONE));
                }
                for _ in 0..200 {
                    let _ = one.slice(64);
                }
                if one.runner.stage == super::Stage::Running {
                    assert!(one.exit(), "{depth} {end} {call}");
                    assert_eq!(one.end(), Turn::Exited, "{depth} {end} {call}");
                    assert!(one.written().ends_with("bye\n"), "{depth} {end} {call}");
                }
            }
        }
    }
    // A stack that is full before the frame table is.
    let many: Vec<_> = (0..24).map(|i| std::format!("v{i}")).collect();
    let many = many.join(" = ");
    let full = std::format!(
        "{head}def fill():\n    {many} = 0\n    try:\n        fill()\n    except RuntimeError:\n        spins()\nfill()\n"
    );
    let mut one = One::new(&full);
    one.run(200);
    assert!(one.exit());
    assert_eq!(one.end(), Turn::Exited);
    assert_eq!(one.written(), "bye\n");
}

#[test]
fn a_wait_below_on_exit_takes_no_result() {
    let mut one = One::new("import net\nimport time\nnet.set(print)\ntime.sleep(100)\n");
    one.until(64, |turn| turn == Turn::Waits);
    let operation = one.runner.sleeping[0].unwrap().0.number;
    assert!(one.runner.vm.waits_for(operation));
    assert!(one.exit());
    assert!(!one.runner.vm.waits_for(operation));
    assert!(!one.runner.deliver(operation, Value::NONE, Time(one.now)));
    assert_eq!(one.end(), Turn::Exited);
    assert!(!one.runner.deliver(operation, Value::NONE, Time(one.now)));
}

#[test]
fn a_raise_at_a_program_that_has_ended_breaks_nothing() {
    let mut one = One::new("import net\ndef bye():\n    print('bye')\nnet.set(bye)\n");
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    one.runner.vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    assert_eq!(one.runner.vm.run(64), Status::Finished);
    assert!(one.exit());
    one.runner.vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    assert_ne!(one.runner.vm.run(1), Status::Corrupt);
    assert_eq!(one.end(), Turn::Exited);
}

#[test]
fn a_released_function_of_a_pending_call_is_collected() {
    let source = "
import net
import time
def make():
    big = bytearray(36000)
    def f(x):
        print(len(big))
    net.add(f)
make()
time.sleep_ms(50)
big = bytearray(36000)
print('fits')
";
    let mut one = One::new(source);
    one.until(64, |turn| turn == Turn::Waits);
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    // The VM has the call, and no frame for it yet.
    let _ = one.slice(0);
    assert!(one.runner.vm.call_pending());
    one.runner.release(number);
    assert_eq!(one.end(), Turn::Finished(Ok(())), "{}", one.text());
    assert_eq!(one.written(), "fits\n");
}

/// The clock goes on between the call of `sleep` and the making of its timer,
/// which is then for what is left.
#[test]
fn a_sleep_counts_from_its_call() {
    for (step_us, left) in [(3_000, 7), (20_000, 0)] {
        let mut one = One::new("import time\ntime.sleep_ms(10)\n");
        one.runner.host().unwrap().platform.ticks_step = step_us;
        one.until(64, |turn| turn == Turn::Waits);
        let due = one.ipc.lock().timers.next_deadline();
        assert_eq!(due, Some(Time(one.now + left)), "{step_us}");
    }
}

/// A job takes a process to the other core.
#[test]
fn a_process_can_move_between_the_cores() {
    fn send<T: Send>() {}
    send::<Runner<'static, Board>>();
    send::<&mut Runner<'static, Board>>();
}

#[test]
fn a_slice_tells_whether_it_used_its_fuel_or_only_looked() {
    let mut one = One::new("while True:\n    pass\n");
    one.run(20);
    assert!(one.runner.used_its_fuel() && !one.runner.polls());

    let source = "import time\ntime.sleep(100)\n";
    for full in [false, true] {
        let mut one = One::new(source);
        if full {
            use_up_timers(&mut one);
        }
        one.run(40);
        assert!(!one.runner.used_its_fuel());
        assert_eq!(one.runner.polls(), full);
    }
}

/// Closed, and an exception at the waiting line: neither takes an event, and
/// the next wait gets it.
#[test]
fn a_wait_for_events_that_ends_otherwise_takes_none() {
    let ends = [
        ("e.close()", "OSError", "zeniba.events()"),
        ("raise ValueError", "ValueError", "e"),
    ];
    for (end, error, again) in ends {
        let source = std::format!(
            "import net, zeniba\ne = zeniba.events()\ndef f(x):\n    {end}\nnet.add(f)\n\
             try:\n    next(e)\nexcept {error}:\n    print('ended')\nprint(next({again}))\n"
        );
        let mut one = One::new(&source);
        one.run(200);
        let number = one.kept();
        let id = one.runner.id();
        assert!(one.runner.call(number, Value::NONE));
        one.run(200);
        assert_eq!(one.written(), "ended\n", "{end}");
        let _ = one.ipc.lock().events.button(id, 4, true).unwrap();
        assert_eq!(one.end(), Turn::Finished(Ok(())), "{end}");
        assert_eq!(one.written(), "ended\n(1, 4)\n", "{end}");
    }
}

/// The program waits below a call that sleeps and then asks for itself: one
/// press is the event of one of them.
#[test]
fn an_event_belongs_to_one_wait() {
    let source = "import net, time, zeniba\na = zeniba.events()\nb = zeniba.events()\n\
                  def f(x):\n    time.sleep_ms(50)\n    print('call', next(b))\n\
                  net.add(f)\nprint('main', next(a))\n";
    let mut one = One::new(source);
    one.run(200);
    let number = one.kept();
    let id = one.runner.id();
    assert!(one.runner.call(number, Value::NONE));
    one.run(10);
    let _ = one.ipc.lock().events.button(id, 4, true).unwrap();
    one.run(300);
    assert_eq!(one.written(), "call (1, 4)\n");
    let _ = one.ipc.lock().events.button(id, 4, false).unwrap();
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "call (1, 4)\nmain (2, 4)\n");
}

/// Buttons and ticks take turns, so neither hides the other.
#[test]
fn edges_that_wait_do_not_hide_the_tick() {
    let source = "import time, zeniba\ne = zeniba.events(every=10)\nnext(e)\ntime.sleep_ms(500)\n\
                  print([next(e)[0] for _ in range(4)])\n";
    let mut one = One::new(source);
    one.run(200);
    let id = one.runner.id();
    for button in 0..4 {
        let _ = one.ipc.lock().events.button(id, button, true).unwrap();
    }
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "[1, 3, 1, 1]\n");
}

/// Iterators without `every` need no place, and many with it keep their own
/// time.
#[test]
fn an_iterator_keeps_its_time_among_many() {
    let source = "import time, zeniba\nfirst = zeniba.events(every=10000)\nnext(first)\n\
                  loops = [zeniba.events(every=20000) for _ in range(9)]\n\
                  for loop in loops:\n    next(loop)\n\
                  print('made')\nprint(next(first))\n";
    let mut one = One::new(source);
    one.run(400);
    assert_eq!(one.written(), "made\n");
    one.run(100);
    assert_eq!(one.written(), "made\n");
}

/// As [`an_event_belongs_to_one_wait`], with one tick of one object.
#[test]
fn a_tick_belongs_to_one_wait() {
    let source = "import net, time, zeniba\ne = zeniba.events(every=100)\nnext(e)\n\
                  def f(x):\n    time.sleep_ms(150)\n    next(e)\n    print(time.ticks_ms())\n\
                  net.add(f)\nnext(e)\nprint(time.ticks_ms())\n";
    let mut one = One::new(source);
    while one.runner.host().unwrap().platform.kept.is_none() {
        one.run(1);
    }
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    let written = one.written();
    let times: Vec<u64> = written.lines().map(|line| line.parse().unwrap()).collect();
    let [of_call, of_main] = times[..] else {
        panic!("{written}");
    };
    // The second tick, in step with the first: not the same one again.
    assert!(of_main >= of_call + 40, "{written}");
}

impl One {
    /// Runs until `end` ms as an owner does: a slice only after one that left
    /// something to do, or when a deadline wakes the process. Meanwhile the
    /// clock jumps.
    fn owned_until(&mut self, asleep: &mut bool, end: u64) {
        let slot = self.runner.id().slot();
        while self.now < end {
            if *asleep {
                let next = self.ipc.lock().next_deadline().map_or(end, |at| at.0);
                self.now = next.min(end).max(self.now + 1);
            } else {
                self.now += 1;
            }
            let now = Time(self.now);
            if !self.ipc.lock().expire(now).contains(slot) && *asleep {
                continue;
            }
            self.runner.host().unwrap().platform.tick(now.0);
            let turn = self.ipc.slice(&mut self.runner, now, 4096);
            if matches!(turn, Turn::Finished(_)) {
                assert_eq!(turn, Turn::Finished(Ok(())), "{}", self.written());
                return;
            }
            *asleep = turn == Turn::Waits;
        }
    }

    fn times(&mut self) -> Vec<u64> {
        let written = self.written();
        written.lines().map(|line| line.parse().unwrap()).collect()
    }
}

/// An object is not taken for another, however many are made after it.
#[test]
fn closing_another_object_does_not_end_a_wait() {
    let source = "import net, zeniba\ne = zeniba.events()\n\
                  def f(x):\n    for _ in range(254):\n        zeniba.events()\n    \
                  zeniba.events().close()\nnet.add(f)\nprint(next(e))\n";
    let mut one = One::new(source);
    one.run(200);
    let number = one.kept();
    let id = one.runner.id();
    assert!(one.runner.call(number, Value::NONE));
    one.run(400);
    assert_eq!(one.written(), "");
    let _ = one.ipc.lock().events.button(id, 4, true).unwrap();
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert_eq!(one.written(), "(1, 4)\n");
}

/// A call takes the tick that a wait below it has set its timer for. The wait
/// is still woken for the next one.
#[test]
fn a_wait_below_a_call_that_takes_its_tick_wakes() {
    let source = "import net, time, zeniba\ne = zeniba.events(every=100)\nnext(e)\n\
                  def f(x):\n    time.sleep_ms(150)\n    print(next(e)[0])\n\
                  net.add(f)\nprint(next(e)[0])\n";
    let mut one = One::new(source);
    let mut asleep = false;
    one.owned_until(&mut asleep, 20);
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    asleep = false;
    one.owned_until(&mut asleep, 1000);
    assert_eq!(one.written(), "3\n3\n");
}

/// Ticks that were missed are skipped, and the rhythm stays.
#[test]
fn missed_ticks_keep_the_rhythm() {
    let source = "import time, zeniba\ne = zeniba.events(every=100)\nnext(e)\n\
                  print(time.ticks_ms())\ntime.sleep_ms(250)\nfor _ in range(3):\n    \
                  next(e)\n    print(time.ticks_ms())\n";
    let mut one = One::new(source);
    let mut asleep = false;
    one.owned_until(&mut asleep, 600);
    let times = one.times();
    let [first, late, third, fourth] = times[..] else {
        panic!("{times:?}");
    };
    assert!(late - first >= 249, "{times:?}");
    assert!((298..=303).contains(&(third - first)), "{times:?}");
    assert!((398..=403).contains(&(fourth - first)), "{times:?}");
}

/// What the model of [`two_waits_match_a_model`] knows.
#[derive(Default)]
struct Model {
    /// Bytes of the output that have been read.
    read: usize,
    /// How often each object has been replaced.
    made: [u64; 2],
    /// When the object that is there now was made, and its ticks.
    ticks: [(u64, u64); 2],
    /// When the last two ticks of each object that is there now were shown.
    last: [[u64; 2]; 2],
    /// How many events each button has given.
    buttons: [u32; 5],
    waited: u32,
}

impl Model {
    const EVERY: [u64; 2] = [40, 70];

    fn read(&mut self, one: &mut One, seed: u64) {
        let written = one.written();
        for line in written[self.read..].lines() {
            let mut words = line.split(' ');
            let kind = words.next().unwrap();
            let mut number = || words.next().unwrap().parse::<u64>().unwrap();
            let object = number() as usize;
            // How often the object had been replaced when it was read.
            let of = number();
            let context = || std::format!("seed {seed}, {line:?} at {}", self.read);
            match kind {
                "new" => {
                    self.made[object] = of;
                    self.ticks[object] = (number(), 0);
                    self.last[object] = [0; 2];
                }
                "wait" => self.waited += 1,
                // Only a close ends a wait without an event.
                "closed" => assert!(of < self.made[object], "{}", context()),
                "button" => {
                    let _at = number();
                    self.buttons[number() as usize] += 1;
                }
                // Old objects have no say: a call can replace one before
                // its last tick is shown.
                "tick" if of < self.made[object] => {}
                "tick" => {
                    // The first tick comes at once and each later one a step
                    // of the rhythm after it, so no more fit in the time. A
                    // call can run before a tick is shown, which only makes
                    // `now` later.
                    let now = number();
                    let (made, count) = &mut self.ticks[object];
                    *count += 1;
                    self.last[object] = [self.last[object][1], now];
                    let fit = (now - *made) / Self::EVERY[object] + 1;
                    assert!(*count <= fit, "{}\n{}", context(), written);
                }
                _ => panic!("{}", context()),
            }
        }
        self.read = written.len();
    }
}

/// The program waits for two objects in turn, and calls above it read them,
/// replace them, sleep and make many more, while buttons are pressed and the
/// process is paused. The process is sliced only when it is woken.
#[test]
fn two_waits_match_a_model() {
    let source = "import net, time, zeniba\nevery = (40, 70)\n\
        o = [(zeniba.events(every=e), 0) for e in every]\n\
        def read(i):\n    \
            e, made = o[i]\n    \
            try:\n        kind, what = next(e)\n    \
            except OSError:\n        print('closed', i, made)\n        return\n    \
            print('tick' if kind == 3 else 'button', i, made, time.ticks_ms(), what)\n\
        def f(x):\n    i = x % 2\n    a = x // 2\n    \
            if a == 0:\n        read(i)\n    \
            elif a == 1:\n        e, made = o[i]\n        e.close()\n        \
            o[i] = (zeniba.events(every=every[i]), made + 1)\n        \
            print('new', i, made + 1, time.ticks_ms())\n    \
            elif a == 2:\n        time.sleep_ms(100)\n    \
            else:\n        for _ in range(254):\n            zeniba.events()\n\
        net.add(f)\n\
        while True:\n    for i in (0, 1):\n        print('wait', i, 0)\n        read(i)\n";
    for seed in 1..=24u64 {
        let mut random = seed.wrapping_mul(0x9E37_79B9_7F4A_7C15);
        let mut below = move |n: u64| {
            random ^= random << 13;
            random ^= random >> 7;
            random ^= random << 17;
            random % n
        };
        let mut one = One::new(source);
        let mut asleep = false;
        one.owned_until(&mut asleep, 20);
        let number = one.kept();
        let id = one.runner.id();
        let mut model = Model::default();
        let mut presses = [0; 5];
        for step in 0..150 {
            match below(8) {
                0..=3 => {
                    let argument = Value::int(below(8) as i32).unwrap();
                    asleep &= !one.runner.call(number, argument);
                }
                4 => {
                    let button = below(5) as u32;
                    for down in [true, false] {
                        let wake = one.ipc.lock().events.button(id, button, down);
                        asleep &= !wake.unwrap().contains(id.slot());
                        presses[button as usize] += 1;
                    }
                }
                // The process is not sliced for a while.
                5 if asleep => one.now += below(300),
                _ => {}
            }
            let end = one.now + 1 + below(120);
            one.owned_until(&mut asleep, end);
            model.read(&mut one, seed);
            // Without anything from outside the program goes on, whatever
            // has happened: nothing it waits for is lost.
            if step % 10 == 9 {
                let before = model.waited;
                // Calls that are queued sleep one after another.
                let end = one.now + 1000;
                one.owned_until(&mut asleep, end);
                model.read(&mut one, seed);
                assert!(model.waited > before + 4, "seed {seed}, step {step}");
                assert_eq!(model.buttons, presses, "seed {seed}, step {step}");
                // With nothing else to do, the ticks of the slower object
                // come in its rhythm.
                let [before, now] = model.last[1];
                if before > 0 {
                    let apart = (now - before) % Model::EVERY[1];
                    assert!(!(3..=67).contains(&apart), "seed {seed}, step {step}");
                }
            }
        }
    }
}

/// After 25 days the clock of the ticks takes a due time as far ahead. The
/// timer that has fired says that the tick is due.
#[test]
fn a_tick_comes_after_a_pause_of_weeks() {
    let source = "import zeniba\ne = zeniba.events(every=100)\nnext(e)\n\
                  for _ in range(3):\n    print(next(e)[0])\n";
    let mut one = One::new(source);
    let mut asleep = false;
    one.owned_until(&mut asleep, 20);
    assert!(asleep);
    one.now += 25 * 86_400_000;
    let end = one.now + 1000;
    one.owned_until(&mut asleep, end);
    assert_eq!(one.written(), "3\n3\n3\n");
}

#[test]
fn a_bad_interval_says_what_is_wrong() {
    let mut one = One::new(
        "import zeniba\nfor every in (0, 8388608):\n    try:\n        zeniba.events(every)\n    \
         except ValueError as error:\n        print(error)\n",
    );
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    let line = "every must be 1 to 8388607\n";
    assert_eq!(one.written(), std::format!("{line}{line}"));
}

/// As [`a_tick_comes_after_a_pause_of_weeks`], with a button that goes first.
#[test]
fn a_button_does_not_hide_the_tick_of_a_pause_of_weeks() {
    let source = "import zeniba\ne = zeniba.events(every=100)\nfor _ in range(4):\n    \
                  print(next(e)[0])\n";
    let mut one = One::new(source);
    let mut asleep = false;
    one.owned_until(&mut asleep, 20);
    assert!(asleep);
    one.now += 25 * 86_400_000;
    let id = one.runner.id();
    for down in [true, false] {
        let _ = one.ipc.lock().events.button(id, 0, down).unwrap();
    }
    let end = one.now + 1000;
    one.owned_until(&mut asleep, end);
    assert_eq!(one.written(), "3\n1\n3\n2\n");
}

#[test]
fn a_call_from_outside_imports_what_the_program_is_importing() {
    // Long enough for several reads, and quick to compile.
    let helper = std::format!("v = 1\n#{}\n", "-".repeat(1200));
    let helper: &'static [u8] = helper.leak().as_bytes();
    let calls = ["import helper", "execfile('helper.py')"];
    // Runs in which both imports waited for the drive at once.
    let mut together = 0;
    for (call, delay) in calls.into_iter().flat_map(|call| [(call, 1), (call, 3)]) {
        let source = std::format!(
            "import net\ndef f(x):\n    {call}\n    print('outer')\nnet.add(f)\n\
             import helper\nfor i in range(100):\n    pass\nprint('main', helper.v)\n"
        );
        // The call starts at many points of the import of the program.
        for at in 0..100 {
            // From a file, so that `sys.path` has the folder of the drive.
            let mut one = One::of(Program::File("app.py"), ARENA_WORDS).unwrap();
            one.runner.host().unwrap().platform.remote = Some(Box::default());
            let mut volume = Board::default();
            volume.files.push(("helper.py", helper.to_vec()));
            volume.files.push(("app.py", source.clone().into_bytes()));
            let mut replies: Vec<(usize, u32, crate::app::Reply)> = Vec::new();
            let mut called = false;
            let mut end = None;
            // The slice at which the function to call was there.
            let mut kept = None;
            let mut both = false;
            for slice in 0..20_000 {
                if !called
                    && let Some(number) = one.runner.host().unwrap().platform.kept
                    && slice >= *kept.get_or_insert(slice) + at
                {
                    called = one.runner.call(number, Value::NONE);
                }
                let turn = one.slice(8);
                if matches!(turn, Turn::Finished(_)) {
                    end = Some(turn);
                    break;
                }
                // What the owner of a process does with its drive.
                let remote = one.runner.host().unwrap().platform.remote.as_mut();
                let held = remote.unwrap().operations();
                let gone = held.map(|held| held.filter(|&held| !one.runner.expects(held)));
                let remote = one.runner.host().unwrap().platform.remote.as_mut();
                let remote = remote.unwrap();
                both |= remote.operations().iter().flatten().count() > 1;
                for operation in gone.into_iter().flatten() {
                    remote.forget(operation);
                }
                while let Some((operation, ask)) = remote.take() {
                    replies.push((slice + delay, operation, ask.reply(&mut volume)));
                }
                let mut due = Vec::new();
                replies.retain(|&(when, operation, reply)| {
                    let now = when <= slice;
                    if now && remote.reply(operation, reply) {
                        due.push(operation);
                    }
                    !now
                });
                for operation in due {
                    let now = Time(one.now);
                    one.runner.deliver(operation, Value::NONE, now);
                }
            }
            together += usize::from(both);
            let written = one.written();
            let case = std::format!("{call}, delay {delay}, at {at}: {written}");
            assert_eq!(end, Some(Turn::Finished(Ok(()))), "{case}");
            assert!(
                written.contains("outer") && written.contains("main 1"),
                "{case}"
            );
        }
    }
    assert!(together > 20, "{together}");
}

use std::string::String;

/// The class, message, file and line that a program ends with.
fn facts(source: &str) -> (String, String, String, u32) {
    let mut one = One::new(source);
    assert_eq!(one.end(), Turn::Finished(Err(Cause::Exception)));
    let failure = one.runner.facts().expect("no facts");
    (
        failure.class.as_str().into(),
        failure.message.as_str().into(),
        failure.file.as_str().into(),
        failure.line,
    )
}

fn said(class: &str, message: &str, file: &str, line: u32) -> (String, String, String, u32) {
    (class.into(), message.into(), file.into(), line)
}

#[test]
fn the_facts_of_a_failure_are_not_read_from_its_text() {
    // A message that looks like a line of a traceback.
    let forged =
        "x = 1\nraise ValueError('bad\\n  File \"wrong.py\", line 99\\nTypeError: fake')\n";
    assert_eq!(
        facts(forged),
        said(
            "ValueError",
            "bad\n  File \"wrong.py\", line 99\nTypeError: fake",
            "app.py",
            2
        )
    );
    // A message that is longer than the text that is kept.
    let (class, message, file, line) = facts("raise KeyError('k' * 2000)\n");
    assert_eq!(
        (class.as_str(), file.as_str(), line),
        ("KeyError", "app.py", 1)
    );
    assert_eq!(message, "k".repeat(260));
    assert_eq!(
        facts("raise OSError('a: b')\n"),
        said("OSError", "a: b", "app.py", 1)
    );
    assert_eq!(
        facts("raise ValueError('\\nsecond')\n"),
        said("ValueError", "\nsecond", "app.py", 1)
    );
    assert_eq!(
        facts("raise ValueError\n"),
        said("ValueError", "", "app.py", 1)
    );
    let long = "class AVeryLongNameOfAnExceptionThatNoPageHasRoomFor_0123456789(Exception):\n    pass\nraise AVeryLongNameOfAnExceptionThatNoPageHasRoomFor_0123456789\n";
    let (class, ..) = facts(long);
    assert_eq!(
        class,
        "AVeryLongNameOfAnExceptionThatNoPageHasRoomFor_01234"
    );
    // Three bytes each: the start ends in the middle of one.
    let (_, message, ..) = facts("raise ValueError('\u{20ac}' * 200)\n");
    assert_eq!(message, "\u{20ac}".repeat(86));
}

#[test]
fn a_failure_says_the_innermost_place_of_the_last_exception() {
    let nested = "def f():\n    raise TypeError('inner')\n\nf()\n";
    assert_eq!(facts(nested), said("TypeError", "inner", "app.py", 2));
    let chained = "try:\n    raise KeyError(1)\nexcept KeyError:\n    raise ValueError('after')\n";
    assert_eq!(facts(chained), said("ValueError", "after", "app.py", 4));
    let (class, _, file, line) = facts("x = 1\ncompile('y = 1\\nz = = 2', 'other.py', 'exec')\n");
    assert_eq!(
        (class.as_str(), file.as_str(), line),
        ("SyntaxError", "other.py", 2)
    );
}

#[test]
fn a_program_that_ends_well_has_no_facts() {
    let mut one = One::new("print(1)\n");
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert!(one.runner.facts().is_none());
}

/// A class of an exception can have no name.
#[test]
fn a_class_without_a_name_keeps_its_message_and_place() {
    let source = "raise type('', (Exception,), {})('said')\n";
    assert_eq!(facts(source), said("", "said", "app.py", 1));
}
