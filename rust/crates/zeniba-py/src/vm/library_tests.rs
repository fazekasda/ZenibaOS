//! Tests of `math`, `struct`, `random` and `time` for what the suite of
//! MicroPython does not reach: small arenas, a stop in the middle, collections
//! between steps and a host whose clock the test turns.

extern crate std;

use core::any::Any;
use std::string::String;
use std::vec::Vec;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;
use crate::{Clock, Host};

/// A host with a clock that goes on only when the program sleeps.
#[derive(Default)]
struct Board {
    written: Vec<u8>,
    now_us: u64,
    /// The sleeps that have been started: the number is the place.
    sleeps: Vec<u64>,
    seeds: u32,
    /// Gives its clock only every other time it is asked.
    flaky: bool,
    asked: u32,
}

impl Host for Board {
    fn write(&mut self, bytes: &[u8]) {
        self.written.extend(bytes);
    }

    fn clock(&mut self) -> Option<&mut dyn Clock> {
        self.asked += 1;
        if self.flaky && self.asked % 2 == 0 {
            return None;
        }
        Some(self)
    }

    fn seed(&mut self) -> u32 {
        self.seeds += 1;
        self.seeds
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

impl Clock for Board {
    fn ticks_us(&mut self) -> u64 {
        self.now_us
    }

    fn unix_ns(&mut self) -> u64 {
        1_700_000_000_000_000_000 + self.now_us * 1000
    }

    fn sleep(&mut self, us: u64) -> u32 {
        self.sleeps.push(us);
        u32::try_from(self.sleeps.len()).unwrap()
    }
}

/// Runs the source to its end, waking it after each sleep. `collect` starts a
/// collection before each run of one unit of fuel.
fn run(arena: usize, source: &str, collect: bool) -> (Status, String, Vec<u64>) {
    let room = Room::default();
    let mut arena = std::vec![0; arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut board = Board::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut board).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    let mut status = Status::Spent;
    for _ in 0..1_000_000 {
        if collect {
            vm.collect_garbage().unwrap();
        }
        status = vm.run(if collect { 1 } else { u32::MAX });
        match status {
            Status::Spent => {}
            Status::Waiting(operation) => {
                let board = vm.host.as_any().downcast_mut::<Board>().unwrap();
                board.now_us += board.sleeps[operation as usize - 1];
                assert!(vm.deliver(operation, Value::NONE));
            }
            _ => break,
        }
    }
    if status == Status::Failed {
        while !vm.print_exception(u32::MAX).unwrap() {}
    }
    let board = vm.host.as_any().downcast_mut::<Board>().unwrap();
    let written = String::from_utf8(board.written.clone()).unwrap();
    (status, written, board.sleeps.clone())
}

#[track_caller]
fn writes(source: &str, expected: &str) {
    for collect in [false, true] {
        let (status, written, _) = run(64 * 1024, source, collect);
        assert_eq!(
            (status, written.as_str()),
            (Status::Finished, expected),
            "collect {collect}"
        );
    }
}

#[test]
fn math_gives_floats_ints_and_tuples() {
    writes(
        "import math\n\
         print(math.sqrt(16), math.floor(-1.5), math.ceil(-1.5), math.trunc(-1.5))\n\
         print(math.frexp(8), math.modf(-2.5), math.ldexp(1.5, 3), math.log(8, 2))\n\
         for f, x in ((math.sqrt, -1), (math.exp, 1000), (math.log, 0)):\n\
         \x20   try:\n\
         \x20       f(x)\n\
         \x20   except ValueError as e:\n\
         \x20       print(e)\n\
         print(math.factorial(20), math.factorial(1))\n",
        "4.0 -2 -1 -1\n(0.5, 4) (-0.5, -2.0) 12.0 3.0\n\
         math domain error\nmath domain error\nmath domain error\n\
         2432902008176640000 1\n",
    );
}

#[test]
fn a_factorial_without_end_fills_the_heap_and_can_be_stopped() {
    let source = "import math\n\
                  try:\n\
                  \x20   math.factorial(100000)\n\
                  except MemoryError:\n\
                  \x20   print('full')\n\
                  try:\n\
                  \x20   math.factorial(1 << 30)\n\
                  except MemoryError:\n\
                  \x20   print('never')\n";
    let (status, written, _) = run(16 * 1024, source, false);
    assert_eq!(
        (status, written.as_str()),
        (Status::Finished, "full\nnever\n")
    );

    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(
        b"import math\nmath.factorial(1000000)\n",
        "t.py",
        Input::File,
    )
    .unwrap();
    for _ in 0..500 {
        assert_eq!(vm.run(1), Status::Spent);
    }
    vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    assert_eq!(vm.exception(), Some(vm.keyboard_interrupt));
}

#[test]
fn struct_packs_and_unpacks() {
    writes(
        "import struct\n\
         b = struct.pack('<hbI3sf', -2, 3, 1 << 31, b'ab', 1.5)\n\
         print(b)\n\
         print(struct.unpack('<hbI3sf', b))\n\
         print(struct.calcsize('bq'), struct.unpack('>q', struct.pack('>q', -1 << 40)))\n\
         a = bytearray(6)\n\
         struct.pack_into('>H', a, -2, 0x4142)\n\
         print(a, struct.unpack_from('>H', memoryview(a), 4))\n\
         for f in ('2000000000x', '9999999999999999999999B', 'B' * 2000):\n\
         \x20   try:\n\
         \x20       struct.calcsize(f)\n\
         \x20   except ValueError as e:\n\
         \x20       print(e)\n\
         print(struct.pack('<e', 2047.9), struct.pack('<e', 6e-5))\n",
        "b'\\xfe\\xff\\x03\\x00\\x00\\x00\\x80ab\\x00\\x00\\x00\\xc0?'\n\
         (-2, 3, 2147483648, b'ab\\x00', 1.5)\n\
         16 (-1099511627776,)\n\
         bytearray(b'\\x00\\x00\\x00\\x00AB') (16706,)\n\
         format too large\nformat too large\nformat too large\n\
         b'\\x00h' b'\\xef\\x03'\n",
    );
}

#[test]
fn random_is_seeded_by_the_host_once_and_repeats_after_a_seed() {
    writes(
        "import random\n\
         a = [random.getrandbits(32) for i in range(3)]\n\
         random.seed(1)\n\
         b = [random.getrandbits(32) for i in range(3)]\n\
         print(a == b)\n\
         random.seed(2)\n\
         c = random.getrandbits(32)\n\
         random.seed(-1 << 64 | 2)\n\
         print(c == random.getrandbits(32), c == a[0])\n\
         print(all(-3 <= random.randint(-3, 3) <= 3 for i in range(50)))\n\
         print(-2147483648 <= random.randint(-2147483647, 2147483647) <= 2147483647)\n\
         print(random.choice('a'), random.choice([7]), 0 <= random.random() < 1)\n\
         random.seed(3)\n\
         print(all(0 <= random.choice(range(2147483647)) < 2147483647 for i in range(20)))\n",
        "True\nTrue False\nTrue\nTrue\na 7 True\nTrue\n",
    );
}

#[test]
fn sleeps_wait_for_the_host_and_move_its_clock() {
    let source = "import time\n\
                  t = time.ticks_ms()\n\
                  time.sleep(2)\n\
                  time.sleep(0.5)\n\
                  time.sleep_ms(3)\n\
                  time.sleep_us(4)\n\
                  time.sleep_ms(-1)\n\
                  print(time.ticks_diff(time.ticks_ms(), t), time.time())\n\
                  print(time.localtime(0))\n\
                  print(time.mktime(time.gmtime()) == time.time())\n\
                  try:\n\
                  \x20   time.sleep(-1)\n\
                  except OSError:\n\
                  \x20   print('no')\n";
    for collect in [false, true] {
        let (status, written, sleeps) = run(64 * 1024, source, collect);
        assert_eq!(status, Status::Finished);
        assert_eq!(
            written,
            "2503 1700000002\n(1970, 1, 1, 0, 0, 0, 3, 1)\nTrue\nno\n"
        );
        assert_eq!(sleeps, [2_000_000, 500_000, 3000, 4, 0]);
    }
}

#[test]
fn an_exception_ends_a_sleep() {
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut board = Board::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut board).unwrap();
    let source = "import time\n\
                  try:\n\
                  \x20   time.sleep(100)\n\
                  finally:\n\
                  \x20   print('left')\n";
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Waiting(1));
    assert!(vm.waits_for(1));
    vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    assert!(!vm.waits_for(1));
    while vm.run(u32::MAX) == Status::Spent {}
    assert!(vm.exception().is_some());
    let board = vm.host.as_any().downcast_mut::<Board>().unwrap();
    assert_eq!(board.written, b"left\n");
}

#[test]
fn a_host_without_a_clock_has_no_time() {
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    let source = "import time\n\
                  for f in (time.time, time.ticks_ms, lambda: time.sleep(1)):\n\
                  \x20   try:\n\
                  \x20       f()\n\
                  \x20   except RuntimeError:\n\
                  \x20       print('none')\n";
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    assert_eq!(output.0, b"none\nnone\nnone\n");
}

/// The text of a built-in module is static, so a report of an exception can
/// write it when the heap is full.
#[test]
fn a_report_writes_built_in_modules_on_a_full_heap() {
    let source = "import sys, gc\n\
                  class E(Exception):\n\
                  \x20   pass\n\
                  def caught(f):\n\
                  \x20   try:\n\
                  \x20       f()\n\
                  \x20   except Exception as e:\n\
                  \x20       return e\n\
                  a, b, c = E(gc), E(sys, [gc]), E({gc: sys})\n\
                  d, f = caught(lambda: {}[gc]), caught(lambda: 1 // 0)\n\
                  gc.collect()\n\
                  gc.disable()\n\
                  held = None\n\
                  try:\n\
                  \x20   while True:\n\
                  \x20       held = (held, bytes(1))\n\
                  except MemoryError:\n\
                  \x20   pass\n\
                  try:\n\
                  \x20   while True:\n\
                  \x20       held = (held,)\n\
                  except MemoryError:\n\
                  \x20   pass\n\
                  sys.print_exception(a)\n\
                  sys.print_exception(b)\n\
                  sys.print_exception(c)\n\
                  sys.print_exception(d)\n\
                  sys.print_exception(f)\n";
    let (status, written, _) = run(16 * 1024, source, false);
    assert_eq!(status, Status::Finished, "{written}");
    assert!(written.contains("E: <module 'gc'>\n"), "{written}");
    assert!(
        written.contains("E: (<module 'sys'>, [<module 'gc'>])\n"),
        "{written}"
    );
    assert!(
        written.contains("E: {<module 'gc'>: <module 'sys'>}\n"),
        "{written}"
    );
    assert!(written.contains("KeyError: <module 'gc'>\n"), "{written}");
    assert!(
        written.ends_with("ZeroDivisionError: divide by zero\n"),
        "{written}"
    );
}

/// What the reference does with an instance of a class with a built-in base,
/// except that `ticks_add` reads its value there as if it were a small `int`.
#[test]
fn the_modules_take_instances_of_built_in_types() {
    writes(
        "import math, struct, random, time, sys, gc\n\
         class I(int): pass\n\
         class F(float): pass\n\
         class S(str): pass\n\
         class B(bytes): pass\n\
         class L(list): pass\n\
         class T(tuple): pass\n\
         class A(bytearray): pass\n\
         print(math.factorial(I(5)), math.ldexp(1, I(2)))\n\
         a = A(4)\n\
         struct.pack_into('<h', a, I(1), I(5))\n\
         print(struct.pack('<h3s', I(2), B(b'ab')), struct.pack('2s', S('ab')))\n\
         print(bytes(a), struct.unpack('<h', B(b'ab')), struct.unpack_from('<h', a, I(1)))\n\
         random.seed(I(7))\n\
         x = random.getrandbits(I(16))\n\
         random.seed(7)\n\
         print(x == random.getrandbits(16), random.randint(I(2), I(2)))\n\
         print(random.choice(L([4])), random.choice(T((5,))), random.choice(S('a')))\n\
         print(time.ticks_add(I(1), I(2)), time.ticks_diff(I(3), I(1)), time.gmtime(I(0))[0])\n\
         gc.threshold(I(100))\n\
         for f, x in ((math.sqrt, I(4)), (math.floor, F(1)), (time.mktime, T((0,) * 8)), (struct.calcsize, S('h'))):\n\
         \x20   try:\n\
         \x20       f(x)\n\
         \x20   except TypeError:\n\
         \x20       print('no')\n",
        "120 4.0\n\
         b'\\x02\\x00ab\\x00' b'ab'\n\
         b'\\x00\\x05\\x00\\x00' (25185,) (5,)\n\
         True 2\n\
         4 5 a\n\
         3 2 1970\n\
         no\nno\nno\nno\n",
    );
}

/// As the reference, which exits with 1 for an instance of a subclass of
/// `int` and prints it.
#[test]
fn an_exit_with_an_instance_of_an_int_subclass_is_no_status() {
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    let source = b"import sys\nclass I(int): pass\nsys.exit(I(3))\n";
    vm.start_source(source, "t.py", Input::File).unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    assert_eq!(vm.system_exit().unwrap(), Some(SystemExit::Other));
}

#[test]
fn the_edges_of_formats_halves_and_acosh() {
    writes(
        "import math, struct\n\
         for f, a in ((struct.calcsize, b'x' * 300 + b'\\xff'), (struct.pack, '8193s'), (math.acosh, -100), (math.acosh, 0.5)):\n\
         \x20   try:\n\
         \x20       f(a) if a != '8193s' else f(a, b'')\n\
         \x20   except ValueError as e:\n\
         \x20       print(e)\n\
         print(struct.pack('<e', 6.1034e-5), math.acosh(1))\n",
        "format too large\nformat too large\nmath domain error\nmath domain error\n\
         b'\\x00\\x04' 0.0\n",
    );
}

/// A field of a long buffer costs what the field does, not what the buffer
/// does.
#[test]
fn a_field_of_a_long_buffer_is_cheap() {
    let room = Room::default();
    let mut arena = std::vec![0; 128 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    let source = b"import struct\n\
                   a = bytearray(100000)\n\
                   print('go')\n\
                   for i in range(100):\n\
                   \x20   struct.pack_into('<H', a, 0, i)\n\
                   \x20   struct.unpack_from('<H', a, 0)\n";
    vm.start_source(source, "t.py", Input::File).unwrap();
    while vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0 != b"go\n" {
        assert_eq!(vm.run(16), Status::Spent);
    }
    assert_eq!(vm.run(20_000), Status::Finished);
}

/// The clock is asked once in a call, so one that goes away is not a fault of
/// the VM.
#[test]
fn a_clock_is_asked_once_in_a_call() {
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut board = Board {
        flaky: true,
        ..Board::default()
    };
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut board).unwrap();
    let source = "import time\nprint(time.time())\n";
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    let board = vm.host.as_any().downcast_mut::<Board>().unwrap();
    assert_eq!(board.written, b"1700000000\n");
}

/// The words of the reference.
#[test]
fn what_cannot_be_slept_and_a_float_time_are_refused() {
    writes(
        "import time\n\
         for a in (float('inf'), float('nan'), -1, -1.0, 1 << 70, 1e30, None, 'a'):\n\
         \x20   try:\n\
         \x20       time.sleep(a)\n\
         \x20   except (OSError, TypeError) as e:\n\
         \x20       print(type(e).__name__, e)\n\
         for f in (time.gmtime, time.localtime):\n\
         \x20   try:\n\
         \x20       f(1.0)\n\
         \x20   except TypeError as e:\n\
         \x20       print(e)\n",
        "OSError [Errno 22] EINVAL\n\
         OSError [Errno 22] EINVAL\n\
         OSError [Errno 22] EINVAL\n\
         OSError [Errno 22] EINVAL\n\
         OSError [Errno 22] EINVAL\n\
         OSError [Errno 22] EINVAL\n\
         TypeError can't convert NoneType to float\n\
         TypeError can't convert str to float\n\
         can't convert float to int\n\
         can't convert float to int\n",
    );
}

/// Values of the reference, with leap days, a year 2100 and fields out of
/// range.
#[test]
fn the_calendar_is_that_of_the_reference() {
    writes(
        "import time\n\
         for t in (0, 951782399, 951782400, 4102444800, 2000000000):\n\
         \x20   print(time.gmtime(t), time.mktime(time.gmtime(t)))\n\
         for t in ((2000, 13, 0, 25, 61, 61, 0, 0), (1999, 0, 32, 0, 0, 0, 0, 0), (2000, -13, 1, 0, 0, 0, 0, 0)):\n\
         \x20   print(time.mktime(t))\n",
        "(1970, 1, 1, 0, 0, 0, 3, 1) 0\n\
         (2000, 2, 28, 23, 59, 59, 0, 59) 951782399\n\
         (2000, 2, 29, 0, 0, 0, 1, 60) 951782400\n\
         (2100, 1, 1, 0, 0, 0, 4, 1) 4102444800\n\
         (2033, 5, 18, 3, 33, 20, 2, 138) 2000000000\n\
         978314521\n915148800\n909878400\n",
    );
}

/// A small arena, so many draws run again after a collection. The rows are
/// those of the reference.
#[test]
fn a_seed_gives_the_same_row_when_the_heap_fills_up() {
    let source = "import random\n\
                  def row(f):\n\
                  \x20   random.seed(1)\n\
                  \x20   c = 0\n\
                  \x20   for i in range(3000):\n\
                  \x20       c = (c * 31 + f()) & 0xffffff\n\
                  \x20   return c\n\
                  print(row(lambda: int(random.random() * 256)))\n\
                  print(row(lambda: random.getrandbits(32) & 0xffff))\n\
                  print(row(lambda: int(random.uniform(0, 256))))\n\
                  print(row(lambda: random.randint(-1073741824, 1073741823) & 0xffff))\n\
                  print(row(lambda: random.choice(range(1073741824, 1073742824)) & 0xffff))\n";
    let (status, written, _) = run(4 * 1024, source, false);
    assert_eq!(
        (status, written.as_str()),
        (
            Status::Finished,
            "7392357\n13062312\n7392357\n7370514\n10484361\n"
        )
    );
}

/// The item of `choice` has a long index here, which the heap may refuse.
#[test]
fn a_choice_that_runs_again_after_a_collection_asks_the_same() {
    let source = "import random\n\
                  r = range(1073741824, 1073741825)\n\
                  for i in range(400):\n\
                  \x20   if random.choice(r) != 1073741824:\n\
                  \x20       print('wrong')\n\
                  print('done')\n";
    for arena in 3 * 1024..3 * 1024 + 24 {
        let (status, written, _) = run(arena, source, false);
        assert_eq!((status, written.as_str()), (Status::Finished, "done\n"));
    }
}

/// The heap is full when the first float is made, so the step runs again. The
/// host is asked for one seed.
#[test]
fn the_first_draw_asks_for_one_seed_when_it_runs_again() {
    let source = "import gc, random\n\
                  held = None\n\
                  gc.collect()\n\
                  gc.disable()\n\
                  spare = bytes(1000)\n\
                  try:\n\
                  \x20   while True:\n\
                  \x20       held = (held, bytes(1))\n\
                  except MemoryError:\n\
                  \x20   pass\n\
                  try:\n\
                  \x20   while True:\n\
                  \x20       held = (held,)\n\
                  except MemoryError:\n\
                  \x20   pass\n\
                  spare = None\n\
                  gc.enable()\n\
                  number = random.random()\n\
                  held = None\n\
                  print('ok')\n";
    for arena in 4000..4024 {
        let room = Room::default();
        let mut arena = std::vec![0; arena];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut board = Board::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut board).unwrap();
        vm.start_source(source.as_bytes(), "t.py", Input::File)
            .unwrap();
        while vm.run(1024) == Status::Spent {}
        let board = vm.host.as_any().downcast_mut::<Board>().unwrap();
        assert_eq!((board.written.as_slice(), board.seeds), (&b"ok\n"[..], 1));
    }
}

#[test]
fn a_sleep_that_rounds_to_nothing_is_not_negative() {
    // Half a microsecond rounds away from zero, as in the reference.
    let source = "import time\ntime.sleep(-1e-8)\nprint('ok')\n\
                  try:\n\x20   time.sleep(-5e-7)\nexcept OSError:\n\x20   print('no')\n";
    let (status, written, sleeps) = run(64 * 1024, source, false);
    assert_eq!((status, written.as_str()), (Status::Finished, "ok\nno\n"));
    assert_eq!(sleeps, [0]);
}

#[test]
fn randint_takes_the_integers_of_a_32_bit_board() {
    writes(
        "import random\n\
         top = (1 << 31) - 1\n\
         print(-top <= random.randint(-top, top) <= top)\n\
         try:\n\
         \x20   random.randint(-(1 << 31), top)\n\
         except OverflowError:\n\
         \x20   print('no')\n",
        "True\nno\n",
    );
}
