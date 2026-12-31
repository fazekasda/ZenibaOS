//! Tests of the modules of the VM, `sys`, `gc` and `micropython`, which the
//! suite of MicroPython does not reach in small arenas and between steps.

extern crate std;

use std::string::String;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;

/// How a test drives the VM: the fuel of each run, and whether a collection
/// starts before each one.
#[derive(Clone, Copy)]
struct Drive {
    fuel: u32,
    collect: bool,
}

const DRIVES: [Drive; 3] = [
    Drive {
        fuel: u32::MAX,
        collect: false,
    },
    Drive {
        fuel: 1,
        collect: false,
    },
    Drive {
        fuel: 1,
        collect: true,
    },
];

/// Runs the source with these arguments to its end and gives the status and
/// what it has written, with the report of an uncaught exception.
fn run(arena: usize, source: &str, drive: Drive, argv: &[&str]) -> (Status, String) {
    let room = Room::default();
    let mut arena = std::vec![0; arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    vm.set_arguments(argv, &["", "lib"]).unwrap();
    let mut status = Status::Spent;
    for _ in 0..1_000_000 {
        if drive.collect {
            vm.collect_garbage().unwrap();
        }
        status = vm.run(drive.fuel);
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
fn writes_with(source: &str, argv: &[&str], expected: &str) {
    for drive in DRIVES {
        let (status, written) = run(64 * 1024, source, drive, argv);
        assert_eq!(
            (status, written.as_str()),
            (Status::Finished, expected),
            "fuel {}, collect {}",
            drive.fuel,
            drive.collect
        );
    }
}

#[track_caller]
fn writes(source: &str, expected: &str) {
    writes_with(source, &[], expected);
}

#[test]
fn sys_says_what_and_where_it_is() {
    writes_with(
        "import sys\n\
         print(sys.__name__, sys.byteorder, sys.platform, sys.maxsize)\n\
         print(sys.version, sys.version_info)\n\
         i = sys.implementation\n\
         print(i.name, i.version, i._mpy, i._machine)\n\
         print(sys.argv, sys.path)\n\
         sys.path.append('a'); sys.argv.append(1)\n\
         print(sys.argv, sys.path)\n\
         sys.path = []\n\
         from sys import path, argv as a\n\
         print(path, a)\n",
        &["t.py", "x"],
        "sys little rp2 2147483647\n\
         3.4.0; ZenibaOS (3, 4, 0)\n\
         micropython (1, 30, 0, 'preview') 6 ZenibaOS with RP2350\n\
         ['t.py', 'x'] ['', 'lib']\n\
         ['t.py', 'x', 1] ['', 'lib', 'a']\n\
         [] ['t.py', 'x', 1]\n",
    );
}

#[test]
fn a_store_to_sys_is_refused() {
    writes(
        "import sys, gc\n\
         for f in (lambda: setattr(sys, 'argv', 1), lambda: setattr(gc, 'path', 1),\n\
         \x20         lambda: delattr(sys, 'path')):\n\
         \x20   try:\n\
         \x20       f()\n\
         \x20   except AttributeError:\n\
         \x20       print('refused')\n",
        "refused\nrefused\nrefused\n",
    );
}

#[test]
fn exit_raises_system_exit_with_its_argument() {
    writes(
        "import sys\n\
         for args in ((), (42,), ('text',)):\n\
         \x20   try:\n\
         \x20       sys.exit(*args)\n\
         \x20   except SystemExit as e:\n\
         \x20       print(e.args)\n",
        "()\n(42,)\n('text',)\n",
    );
}

#[test]
fn print_exception_writes_the_report() {
    writes(
        "import sys\n\
         def f():\n\
         \x20   raise ValueError('bad', 1)\n\
         try:\n\
         \x20   f()\n\
         except ValueError as e:\n\
         \x20   sys.print_exception(e)\n\
         sys.print_exception(KeyError('k'))\n\
         sys.print_exception(TypeError())\n\
         sys.print_exception('not one')\n\
         sys.print_exception(OSError(2, 'x'))\n",
        "Traceback (most recent call last):\n\
         \x20 File \"t.py\", line 5, in <module>\n\
         \x20 File \"t.py\", line 3, in f\n\
         ValueError: ('bad', 1)\n\
         KeyError: k\n\
         TypeError: \n\
         'not one'\n\
         OSError: [Errno 2] ENOENT: x\n",
    );
}

#[test]
fn print_exception_asks_a_class_of_the_program_for_its_repr_only() {
    writes(
        "import sys\n\
         class A(Exception):\n\
         \x20   def __str__(self):\n\
         \x20       return 'str'\n\
         class B(Exception):\n\
         \x20   def __repr__(self):\n\
         \x20       return 'repr'\n\
         class C(B):\n\
         \x20   def __str__(self):\n\
         \x20       return 'str'\n\
         class D(OSError):\n\
         \x20   pass\n\
         for e in (A(), A('arg'), A(1, 2), B('x'), C('x'), D(2, 'y')):\n\
         \x20   sys.print_exception(e)\n",
        "A: \nA: arg\nA: (1, 2)\nrepr\nrepr\nD: [Errno 2] ENOENT: y\n",
    );
}

#[test]
fn print_exception_takes_no_stream_yet() {
    writes(
        "import sys\n\
         try:\n\
         \x20   sys.print_exception(ValueError(), 1)\n\
         except NotImplementedError as e:\n\
         \x20   print(e)\n",
        "not supported yet (RS82)\n",
    );
}

#[test]
fn print_exception_writes_a_long_message_in_pieces() {
    let source = "import sys\nsys.print_exception(ValueError('ab' * 3000))\n";
    let expected = std::format!("ValueError: {}\n", "ab".repeat(3000));
    for drive in DRIVES {
        let (status, written) = run(64 * 1024, source, drive, &[]);
        assert_eq!((status, written), (Status::Finished, expected.clone()));
    }
}

#[test]
fn a_collection_frees_what_is_dead() {
    writes(
        "import gc\n\
         gc.collect()\n\
         before = gc.mem_alloc()\n\
         a = [bytearray(1000) for _ in range(8)]\n\
         held = gc.mem_alloc()\n\
         del a\n\
         print(gc.collect())\n\
         print(held - before >= 8000, gc.mem_alloc() - before < 1000)\n\
         print(gc.mem_free() > 0)\n",
        "None\nTrue True\nTrue\n",
    );
}

#[test]
fn a_disabled_collector_runs_out_of_memory_but_still_collects_when_asked() {
    let source = "import gc\n\
                  print(gc.isenabled())\n\
                  gc.disable()\n\
                  print(gc.isenabled())\n\
                  try:\n\
                  \x20   for i in range(1000):\n\
                  \x20       bytearray(1000)\n\
                  except MemoryError:\n\
                  \x20   print('full', i > 3)\n\
                  gc.collect()\n\
                  bytearray(1000)\n\
                  gc.enable()\n\
                  for i in range(1000):\n\
                  \x20   bytearray(1000)\n\
                  print('done', gc.isenabled())\n";
    let (status, written) = run(16 * 1024, source, DRIVES[0], &[]);
    assert_eq!(
        (status, written.as_str()),
        (Status::Finished, "True\nFalse\nfull True\ndone True\n")
    );
}

#[test]
fn the_threshold_is_kept_in_blocks() {
    writes(
        "import gc\n\
         print(gc.threshold())\n\
         for n in (1, 100, -5, 1 << 29):\n\
         \x20   print(gc.threshold(n), gc.threshold())\n\
         try:\n\
         \x20   gc.threshold('x')\n\
         except TypeError:\n\
         \x20   print('TypeError')\n",
        "-1\nNone 0\nNone 96\nNone -1\nNone 536870912\nTypeError\n",
    );
}

#[test]
fn const_gives_its_argument() {
    writes(
        "import micropython\nfrom micropython import const\n\
         X = const(5)\nprint(X, micropython.const('a'))\n",
        "5 a\n",
    );
}

#[test]
fn import_looks_into_sys_modules_first() {
    writes(
        "import sys\n\
         print(sys.modules)\n\
         class A:\n\
         \x20   def __init__(self):\n\
         \x20       self.x = 1\n\
         \x20   def m(self):\n\
         \x20       return self.x + 1\n\
         \x20   @property\n\
         \x20   def p(self):\n\
         \x20       return 'p'\n\
         sys.modules['mod'] = A()\n\
         sys.modules['a.b'] = 2\n\
         sys.modules['a'] = 1\n\
         import mod\n\
         from mod import x, m, p\n\
         print(mod.x, x, m(), p)\n\
         import a.b\n\
         print(a)\n\
         try:\n\
         \x20   import a.b as c\n\
         except AttributeError:\n\
         \x20   print('no b')\n\
         sys.modules['gc'] = 3\n\
         import gc\n\
         print(gc)\n\
         try:\n\
         \x20   from mod import gone\n\
         except ImportError as e:\n\
         \x20   print(e)\n\
         try:\n\
         \x20   from mod import *\n\
         except NotImplementedError:\n\
         \x20   print('later')\n",
        "{}\n1 1 2 p\n1\nno b\n3\ncan't import name gone\nlater\n",
    );
}

#[test]
fn a_stop_during_a_report_is_taken_after_it() {
    let source = "import sys\n\
                  e = ValueError('a' * 5000)\n\
                  while True:\n\
                  \x20   sys.print_exception(e)\n";
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    let mut written = 0;
    for _ in 0..100_000 {
        assert_eq!(vm.run(1), Status::Spent);
        written = vm.host.as_any().downcast_mut::<Output>().unwrap().0.len();
        if written > 100 {
            break;
        }
    }
    // The message has begun and is not done.
    let report = "ValueError: ".len() + 5000 + 1;
    assert!(written > 100 && written < report);
    vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    assert!(vm.exception().is_some());
    let output = &vm.host.as_any().downcast_mut::<Output>().unwrap().0;
    // All of the first report and none of a second one.
    assert_eq!(output.len(), report);
}

#[test]
fn import_star_stores_one_name_in_each_step() {
    let source = "d = {}\n\
                  for i in range(600):\n\
                  \x20   d['k%d' % i] = i\n\
                  exec('from gc import *', d)\n\
                  exec('from sys import *', d)\n\
                  print(d['collect']().__class__ is type(None), 'argv' in d, 'path' in d)\n";
    writes(source, "True True False\n");
}

#[test]
fn an_exit_message_is_what_str_gives() {
    let room = Room::default();
    let mut arena = std::vec![0; 64 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    let source = "import sys\n\
                  class S:\n\
                  \x20   def __str__(self):\n\
                  \x20       return 'own'\n\
                  sys.exit([1, 'a'] * 200 + [S])\n";
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    vm.print_system_exit().unwrap();
    let output = &vm.host.as_any().downcast_mut::<Output>().unwrap().0;
    assert!(output.starts_with(b"[1, 'a', 1, 'a', "));
    assert!(output.ends_with(b"<class 'S'>]\n"));
}

#[test]
fn print_exception_needs_no_memory_for_the_native_text() {
    let source = "import sys, gc\n\
                  class E(Exception):\n\
                  \x20   pass\n\
                  class O(OSError):\n\
                  \x20   pass\n\
                  a, b, c, d = E('message'), E(1, 'two'), O(2, 'x'), E()\n\
                  gc.collect()\n\
                  gc.disable()\n\
                  held = None\n\
                  try:\n\
                  \x20   while True:\n\
                  \x20       held = (held, bytes(1))\n\
                  except MemoryError:\n\
                  \x20   pass\n\
                  sys.print_exception(a)\n\
                  sys.print_exception(b)\n\
                  sys.print_exception(c)\n\
                  sys.print_exception(d)\n";
    let (status, written) = run(16 * 1024, source, DRIVES[0], &[]);
    assert_eq!(
        (status, written.as_str()),
        (
            Status::Finished,
            "E: message\nE: (1, 'two')\nO: [Errno 2] ENOENT: x\nE: \n"
        )
    );
}
