//! Long texts that the VM writes: how long its steps are, and that it can be
//! stopped while it writes to the host.

extern crate std;

use std::format;
use std::string::String;
use std::vec::Vec;

use super::testing::{Output, Room};
use super::*;
use crate::bytearray::at_once;
use crate::compile::parser::Input;
use crate::host::largest;

/// Values of 100,000 bytes and characters.
const SETUP: &str = "b = bytearray(b'x' * 100000)\n\
s = 'x' * 100000\n\
numbers = list(range(20000))\n\
keys = {s}\n\
gone = {i: i for i in range(2000)}\n\
for i in range(1999):\n\
\x20   del gone[i]\n\
class R:\n\
\x20   def __repr__(self): return s\n\
r = R()\n";

/// Runs `statement` behind [`SETUP`], and stops it after `stop` further units
/// of fuel. Returns the largest sum of charges of one step and the bytes written.
fn drive(statement: &str, stop: Option<u32>) -> (usize, usize) {
    drive_in(Room::default(), "", statement, stop)
}

/// [`drive`] with this room, and with `before` behind the setup.
fn drive_in(room: Room, before: &str, statement: &str, stop: Option<u32>) -> (usize, usize) {
    let source: String = format!("{SETUP}{before}print('go')\n{statement}\n");
    let mut arena = std::vec![0; 512 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    let written = |vm: &Vm<'_>| {
        vm.host
            .as_any_ref()
            .downcast_ref::<Output>()
            .unwrap()
            .0
            .len()
    };
    while written(&vm) < "go\n".len() {
        assert_eq!(vm.run(1), Status::Spent);
    }
    largest::take();
    largest::take_hashed();
    if let Some(fuel) = stop {
        assert_eq!(vm.run(fuel), Status::Spent, "{statement}");
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    }
    while vm.run(u32::MAX) == Status::Spent {}
    let expected = stop.map(|_| vm.keyboard_interrupt);
    assert_eq!(vm.exception(), expected, "{statement}: {:?}", vm.error());
    (largest::take(), written(&vm) - "go\n".len())
}

#[test]
fn a_long_text_is_written_in_short_steps() {
    let long: Vec<(&str, usize)> = [
        "repr(b)",
        "repr([b])",
        "str([s])",
        "repr(r)",
        "repr([r])",
        "repr(keys)",
        "repr(gone)",
        "repr(gone.items())",
        "repr(numbers)",
        "'{}'.format([b])",
        "'%r' % [b]",
        "str(ValueError(s))",
        "repr(ValueError(s))",
        "print([b])",
        "print(numbers)",
        "import json\njson.dumps(b)",
        "import json\njson.dumps(keys)",
    ]
    .map(|statement| (statement, drive(statement, None).0))
    .into_iter()
    // A copy of 4,096 words, and what a dictionary read.
    .filter(|&(_, words)| words > 4096 + 64)
    .collect();
    assert!(long.is_empty(), "charges in words: {long:?}");
}

#[test]
fn print_is_stopped_within_a_long_value() {
    for statement in [
        "print(s)",
        "print(b)",
        "print(bytes(b))",
        "print([b])",
        "print([s])",
        "print(r)",
        "print(numbers)",
        "print(ValueError(s))",
        "print(1, s, s)",
    ] {
        let (_, all) = drive(statement, None);
        let (_, part) = drive(statement, Some(200));
        assert!(part < all / 2, "{statement}: {part} of {all}");
    }
    // The echo of an expression at the prompt.
    let echo = "exec(compile('s', 'p', 'single'))";
    let (_, all) = drive(echo, None);
    let (_, part) = drive(echo, Some(200));
    assert!(all > 100000 && part < all / 2, "{part} of {all}");
}

#[test]
fn a_report_comes_out_whole() {
    for statement in [
        "import sys\nsys.print_exception(ValueError(b))",
        "import sys\nsys.print_exception(ValueError([s], 1))",
        // A walk long enough to look for a stop on the way.
        "import sys\nsys.print_exception(ValueError([[]] * 1100))",
    ] {
        let (_, all) = drive(statement, None);
        let source: String = format!("{SETUP}print('go')\n{statement}\n");
        let room = Room::default();
        let mut arena = std::vec![0; 512 * 1024];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut output = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
        vm.start_source(source.as_bytes(), "t.py", Input::File)
            .unwrap();
        let written = |vm: &Vm<'_>| {
            vm.host
                .as_any_ref()
                .downcast_ref::<Output>()
                .unwrap()
                .0
                .len()
        };
        while written(&vm) < 100 {
            assert_eq!(vm.run(1), Status::Spent);
        }
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
        while vm.run(u32::MAX) == Status::Spent {}
        assert_eq!(written(&vm) - "go\n".len(), all, "{statement}");
    }
}

#[test]
fn a_text_that_grows_between_collections_is_whole() {
    let source = "b = bytearray(b'x' * 20000)\n\
                  n = 0\n\
                  for i in range(12):\n\
                  \x20   made = repr([b, i])\n\
                  \x20   n += made == \"[bytearray(b'\" + 'x' * 20000 + \"'), %d]\" % i\n\
                  \x20   made = None\n\
                  print(n)\n";
    let (mut whole, mut full) = (0, 0);
    for words in (16..64).map(|n| n * 1024) {
        let room = Room::default();
        let mut arena = std::vec![0; words];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut output = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
        vm.start_source(source.as_bytes(), "t.py", Input::File)
            .unwrap();
        while vm.run(u32::MAX) == Status::Spent {}
        match vm.exception() {
            None => {
                let output = &vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0;
                assert_eq!(output, b"12\n", "{words}");
                whole += 1;
            }
            Some(_) => full += 1,
        }
    }
    // Both ends of the range are reached.
    assert!(whole > 0 && full > 0, "{whole} {full}");
}

/// Runs a program in an arena of `words`, and returns how it ends and what it
/// writes.
fn fits(words: usize, source: &str) -> (bool, Vec<u8>) {
    let room = Room::default();
    let mut arena = std::vec![0; words];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    while vm.run(u32::MAX) == Status::Spent {}
    let done = vm.exception().is_none();
    let output = vm.host.as_any_ref().downcast_ref::<Output>().unwrap();
    (done, output.0.clone())
}

#[test]
fn growth_in_steps_takes_no_more_memory() {
    let compare = |words: usize, length: usize, shown: &str| {
        // The `bytearray` only where it is shown, as it takes memory too.
        let b = match shown {
            "[b]" => length,
            _ => 0,
        };
        let source = format!(
            "s = 'x' * {length}\n\
             b = bytearray(b'x' * {b})\n\
             class R:\n\
             \x20   def __repr__(self): return s\n\
             print(len(repr({shown})))\n"
        );
        at_once::set(true);
        let before = fits(words, &source);
        at_once::set(false);
        assert_eq!(fits(words, &source), before, "{words} {length} {shown}");
        before.0
    };
    let (mut whole, mut full) = (0, 0);
    for length in [
        6_000, 7_000, 12_500, 15_000, 20_000, 24_000, 33_000, 50_000, 66_000,
    ] {
        for words in (16..96).step_by(1).map(|n| n * 1024) {
            for shown in ["R()", "[s, 1]", "[b]"] {
                match compare(words, length, shown) {
                    true => whole += 1,
                    false => full += 1,
                }
            }
        }
    }
    assert!(whole > 0 && full > 0, "{whole} {full}");
    // A text near the largest that an arena of 2 MiB holds.
    assert!(compare(512 * 1024, 480_000, "R()"));
}

/// Runs `source`, which writes `go`, until `written` bytes of its report are
/// out, stops it, and returns the bytes that came out in all. `None` if it
/// goes on for long after the stop.
fn stopped_after(source: &str, written: usize) -> Option<usize> {
    // The lists of one test nest deeper than the frames of the others allow.
    let room = Room {
        stack: 4096,
        frames: 128,
        ..Room::default()
    };
    let mut arena = std::vec![0; 512 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    let out = |vm: &Vm<'_>| {
        vm.host
            .as_any_ref()
            .downcast_ref::<Output>()
            .unwrap()
            .0
            .len()
    };
    while out(&vm) < "go\n".len() + written {
        assert_eq!(vm.run(16), Status::Spent);
    }
    vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    let ended = (0..1000).any(|_| vm.run(1000) != Status::Spent);
    ended.then(|| out(&vm) - "go\n".len())
}

#[test]
fn a_report_without_end_is_stopped() {
    let source = "import sys\n\
                  a = []\n\
                  for i in range(40):\n\
                  \x20   a = [a, a]\n\
                  print('go')\n\
                  sys.print_exception(ValueError(a))\n";
    let all = stopped_after(source, 100).expect("the report goes on");
    assert!(all < 1024 * 1024, "{all}");
}

#[test]
fn each_report_has_its_own_limit() {
    let source = "import sys\n\
                  e = ValueError([[]] * 20000)\n\
                  print('go')\n\
                  sys.print_exception(e)\n\
                  sys.print_exception(e)\n";
    let report = "ValueError: \n".len() + 20000 * "[], ".len();
    // In the second one, after both have asked for more than one limit.
    assert_eq!(stopped_after(source, report + 60_000), Some(2 * report));
}

/// `zip` and `map` take any number of sources, and a look through the classes
/// of each is long, so they take one source in each step. A built-in that reads
/// a few arguments looks at no more of them.
#[test]
fn the_classes_of_many_arguments_are_looked_through_in_steps() {
    for call in ["zip(*many)", "map(max, *many)", "list(*many)"] {
        let statement = format!(
            "C = list\n\
for i in range(41):\n\
\x20   C = type('C', (C,), {{}})\n\
many = [C([1])] * 160\n\
try:\n\
\x20   {call}\n\
except TypeError:\n\
\x20   pass"
        );
        let (longest, _) = drive(&statement, None);
        assert!(longest <= 8192, "{call}: {longest}");
    }
}

/// So does a walk by `__getattr__`, which the last class of the order has.
#[test]
fn many_sources_that_getattr_walks_are_taken_in_steps() {
    let statement = "def getattr(s, n):
    return lambda i: [1][i]
C = type('C', (int,), {'__getattr__': getattr})
for i in range(40):
    C = type('C', (C,), {})
many = [C(7)] * 160
print(len(list(zip(*many))))";
    let (longest, written) = drive(statement, None);
    assert!(longest <= 8192, "{longest}");
    assert_eq!(written, "1\n".len());
}

/// A store of `dir` may begin a rebuild of its table of names. The step ends
/// there and goes on at that name, so no rebuild is done in one go.
#[test]
fn dir_of_many_names_grows_its_table_in_steps() {
    let statement = "class C: pass
c = C()
for i in range(7000):
    setattr(c, 'a%d' % i, i)
del c.a0
assert len(dir(c)) > 6999";
    largest::take_pieces();
    drive(statement, None);
    // A few, also of the steps that store the names. A rebuild in one go is
    // dozens.
    let pieces = largest::take_pieces();
    assert!((1..=8).contains(&pieces), "{pieces}");
}

/// The names of many long keys of `**` are looked up one in a step, from a
/// dictionary and from a mapping. `dict` takes them without a `**k`.
#[test]
fn many_long_keyword_names_are_looked_up_in_several_steps() {
    for given in ["d", "M()"] {
        let statement = format!(
            "d = {{}}
for i in range(220):
    d['%03d' % i + 'x' * 237] = i
class M:
    def keys(self):
        return d.keys()
    def __getitem__(self, k):
        return d[k]
print(len(dict(**{given})))"
        );
        // 220 keywords take 440 slots.
        let room = Room {
            stack: 1024,
            ..Room::default()
        };
        let (longest, written) = drive_in(room, "", &statement, None);
        assert!(longest <= 8192, "{given}: {longest}");
        assert_eq!(written, "220\n".len(), "{given}");
    }
}

/// A step that copies a `**` dictionary hashes no more than others, also when
/// its keys are names already.
#[test]
fn a_dictionary_of_many_long_names_is_copied_without_hashing_them() {
    let before = "d = {}
for i in range(220):
    d['%03d' % i + 'x' * 237] = i
assert len(dict(**d)) == 220
class Empty:
    def keys(self):
        return ()
    def __getitem__(self, k):
        return 0
";
    let room = Room {
        stack: 1024,
        ..Room::default()
    };
    let (longest, _) = drive_in(room, before, "x = dict(**d, **Empty())", None);
    let hashed = largest::take_hashed();
    assert!(longest <= 8192 && hashed <= 8192, "{longest} {hashed}");
}

/// A step of `dir` ends once it has hashed enough, however few keys that took.
#[test]
fn dir_of_many_long_global_names_hashes_a_little_in_each_step() {
    let before = "g = globals()
for i in range(96):
    g['%03d' % i + 'x' * 2045] = i
";
    let (longest, _) = drive_in(Room::default(), before, "x = dir()", None);
    let hashed = largest::take_hashed();
    assert!(longest <= 8192 && hashed <= 8192, "{longest} {hashed}");
}

/// `dir` hashes a long key of the globals once, and pays for it.
#[test]
fn dir_of_a_long_global_name_hashes_it_once_and_charges() {
    let before = "globals()[s] = 1\n";
    largest::take_hashed();
    let (longest, _) = drive_in(Room::default(), before, "x = dir()", None);
    let hashed = largest::take_hashed();
    // The text has 100,000 bytes.
    assert!((25_000..50_000).contains(&longest), "{longest}");
    assert!((25_000..50_000).contains(&hashed), "{hashed}");
}
