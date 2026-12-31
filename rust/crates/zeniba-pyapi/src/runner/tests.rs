extern crate std;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use zeniba_core::supervisor::{App, Cause, Order, Orders, Place, Slice, Starter, Supervisor};
use zeniba_core::{
    Ipc, MESSAGE, PAGE, ProcessId, RequestValues, TOPIC_VALUE, TOPICS, Time, TopicValues,
};
use zeniba_py::module::ModuleList;
use zeniba_py::{Frame, Value};

use super::{Platform, ProcessHost, Program, Runner, Turn};

#[crate::py_module(name = "net")]
mod net {
    use super::Board;
    use crate::runner::ProcessHost;
    use zeniba_py::Fault;
    use zeniba_py::bind::{Callable, Py};

    /// Sets `on_exit`.
    #[py_fn]
    pub fn set(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut ProcessHost<Board>, number, ()| {
            Ok(host.on_exit.replace(number))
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

static MODULES: ModuleList = ModuleList::new(&[&net::MODULE]);

#[derive(Default)]
struct Board {
    written: Vec<u8>,
    now_us: u64,
    kept: Option<u32>,
}

impl Platform for Board {
    fn write(&mut self, bytes: &[u8]) {
        self.written.extend_from_slice(bytes);
    }

    fn ticks_us(&mut self) -> u64 {
        self.now_us
    }

    fn unix_ns(&mut self) -> u64 {
        self.now_us * 1000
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
) -> Result<Runner<'static, Board>, Cause> {
    Runner::new(
        id,
        leak(0xA5A5_A5A5, words),
        leak(Value::NULL, 512),
        leak(Frame::EMPTY, 32),
        Box::leak(Box::new(ProcessHost::new(Board::default()))),
        &MODULES,
        program,
    )
}

fn ipc() -> Ipc<'static> {
    let requests: &mut RequestValues = Box::leak(Box::new([[0; MESSAGE]; 16]));
    let topics: &mut TopicValues = Box::leak(Box::new([[0; TOPIC_VALUE]; TOPICS]));
    Ipc::new(requests, topics, leak(0, 256 * PAGE))
}

/// One process without a supervisor.
struct One {
    ipc: Ipc<'static>,
    runner: Runner<'static, Board>,
    now: u64,
}

impl One {
    fn new(source: &str) -> Self {
        Self::sized(source, ARENA_WORDS)
    }

    fn sized(source: &str, words: usize) -> Self {
        let mut ipc = ipc();
        let mut supervisor = Supervisor::new(4096);
        let orders = supervisor
            .start(
                &mut ipc,
                Place::Foreground,
                App(1),
                64,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let id = loading(orders).unwrap().0;
        let program = Program::Source(source.as_bytes(), "app.py");
        let runner = runner(id, words, program).unwrap();
        Self {
            ipc,
            runner,
            now: 0,
        }
    }

    /// One slice, a millisecond after the last.
    fn slice(&mut self, fuel: u32) -> Turn {
        self.now += 1;
        let now = Time(self.now);
        let _ = self.ipc.expire(now);
        self.runner.slice(&mut self.ipc, now, fuel)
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
        self.runner.exit(&mut self.ipc)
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
    ];
    for program in programs {
        let source =
            std::format!("import net\ndef bye():\n    print('bye')\nnet.set(bye)\n{program}");
        for slices in [40, 41, 45, 200] {
            let mut one = One::new(&source);
            one.run(slices);
            assert!(one.exit(), "{program}");
            assert_eq!(one.end(), Turn::Exited, "{program}");
            assert_eq!(one.written(), "bye\n", "{program}");
            // No timer of a sleep is left.
            assert_eq!(one.ipc.next_deadline(), None, "{program}");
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
    let mut stuck = 0;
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
        let turn = one.until(64, |turn| matches!(turn, Turn::Waits | Turn::Finished(_)));
        if turn != Turn::Waits {
            continue;
        }
        let number = one.kept();
        assert!(one.runner.call(number, Value::NONE));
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
            "called\nended True\n" | "ended True\ncalled\n" => stuck += 1,
            // The call itself ran out of depth, and the program got that.
            "called\nended False\n" => {}
            _ => panic!("{depth}: {written}"),
        }
        assert_eq!(one.ipc.next_deadline(), None, "{depth}");
    }
    assert!(stuck > 0, "no depth left the call without room");
}

#[test]
fn a_sleep_ends_with_its_timer() {
    let source = "import time\nfor i in range(3):\n    time.sleep_ms(50)\n    print(i)\n";
    let mut one = One::new(source);
    assert_eq!(one.end(), Turn::Finished(Ok(())));
    assert!((150..250).contains(&one.now), "{}", one.now);
    assert_eq!(one.ipc.next_deadline(), None);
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
    assert!(one.ipc.next_deadline().is_some());
    let number = one.kept();
    assert!(one.runner.call(number, Value::NONE));
    one.run(20);
    assert_eq!(one.written(), "woken\n");
    assert_eq!(one.ipc.next_deadline(), None);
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

const APPS: [&str; 5] = [
    "import net\ndef bye():\n    print('bye')\nnet.set(bye)\nimport time\nwhile True:\n    time.sleep_ms(3)\n",
    "l = []\nwhile True:\n    l.append([1] * 50)\n",
    "def g():\n    while True:\n        yield 1\nfor x in g():\n    pass\n",
    "import time\ntime.sleep_ms(20)\nraise ValueError\n",
    "import net\nnet.set(print)\n",
];

/// A supervisor with its owner, which does what it is told.
struct World {
    ipc: Ipc<'static>,
    supervisor: Supervisor,
    runners: Vec<(Runner<'static, Board>, bool)>,
    now: Time,
    ended: usize,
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
                    let runner = runner(process, 4096, program).unwrap();
                    self.runners.push((runner, false));
                    continue;
                }
                Order::Pause(id) | Order::Resume(id) => {
                    if let Some(at) = self.find(id) {
                        self.runners[at].1 = matches!(order, Order::Pause(_));
                    }
                    continue;
                }
                Order::Exit(id) => {
                    let at = self.find(id).unwrap();
                    self.runners[at].1 = false;
                    if self.runners[at].0.exit(&mut self.ipc) {
                        continue;
                    }
                    self.supervisor.exited(id).unwrap()
                }
                Order::Drop(id) => {
                    let at = self.find(id).unwrap();
                    self.runners.swap_remove(at);
                    self.ended += 1;
                    let (_, orders) = self.supervisor.dropped(&mut self.ipc, id).unwrap();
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
        let turn = runner.slice(&mut self.ipc, self.now, fuel);
        let orders = match turn {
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
        ipc: ipc(),
        supervisor: Supervisor::new(4096),
        runners: Vec::new(),
        now: Time(0),
        ended: 0,
    };
    let mut random = Random(0x2545_F491_4F6C_DD1D);
    let mut most = 0;
    for _ in 0..30_000 {
        world.now = Time(world.now.0 + 1);
        let _ = world.ipc.expire(world.now);
        let orders = world.supervisor.expire(world.now);
        world.carry_out(orders);
        match random.below(200) {
            0..6 => {
                let place = [Place::Foreground, Place::Background][random.below(2)];
                let app = App(u32::try_from(random.below(APPS.len())).unwrap());
                if let Ok(orders) = world.supervisor.start(
                    &mut world.ipc,
                    place,
                    app,
                    16,
                    Starter::Wearer,
                    world.now,
                ) {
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
    while !world.runners.is_empty() {
        let id = world.runners[0].0.id();
        let orders = world.supervisor.stop(id, world.now).unwrap();
        world.carry_out(orders);
        world.now = Time(world.now.0 + 1000);
        let orders = world.supervisor.expire(world.now);
        world.carry_out(orders);
    }
    assert_eq!(world.ipc.pool.used(), 0);
    assert_eq!(world.ipc.next_deadline(), None);
}
