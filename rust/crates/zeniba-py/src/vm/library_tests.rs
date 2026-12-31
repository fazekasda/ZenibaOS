//! Tests of `math` and `struct` for what the suite of MicroPython does not
//! reach: small arenas, a stop in the middle and collections between steps.

extern crate std;

use std::string::String;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;

/// Runs the source to its end. `collect` starts a collection before each run of
/// one unit of fuel.
fn run(arena: usize, source: &str, collect: bool) -> (Status, String) {
    let room = Room::default();
    let mut arena = std::vec![0; arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    let mut status = Status::Spent;
    for _ in 0..1_000_000 {
        if collect {
            vm.collect_garbage().unwrap();
        }
        status = vm.run(if collect { 1 } else { u32::MAX });
        if status != Status::Spent {
            break;
        }
    }
    if status == Status::Failed {
        while !vm.print_exception(u32::MAX).unwrap() {}
    }
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    (status, String::from_utf8(output.0.clone()).unwrap())
}

#[track_caller]
fn writes(source: &str, expected: &str) {
    for collect in [false, true] {
        let (status, written) = run(64 * 1024, source, collect);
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
    let (status, written) = run(16 * 1024, source, false);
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
    let (status, written) = run(16 * 1024, source, false);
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

/// What the reference does with an instance of a class with a built-in base.
#[test]
fn the_modules_take_instances_of_built_in_types() {
    writes(
        "import math, struct\n\
         class I(int): pass\n\
         class F(float): pass\n\
         class S(str): pass\n\
         class B(bytes): pass\n\
         class A(bytearray): pass\n\
         print(math.factorial(I(5)), math.ldexp(1, I(2)))\n\
         a = A(4)\n\
         struct.pack_into('<h', a, I(1), I(5))\n\
         print(struct.pack('<h3s', I(2), B(b'ab')), struct.pack('2s', S('ab')))\n\
         print(bytes(a), struct.unpack('<h', B(b'ab')), struct.unpack_from('<h', a, I(1)))\n\
         for f, x in ((math.sqrt, I(4)), (math.floor, F(1)), (struct.calcsize, S('h'))):\n\
         \x20   try:\n\
         \x20       f(x)\n\
         \x20   except TypeError:\n\
         \x20       print('no')\n",
        "120 4.0\n\
         b'\\x02\\x00ab\\x00' b'ab'\n\
         b'\\x00\\x05\\x00\\x00' (25185,) (5,)\n\
         no\nno\nno\n",
    );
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
