//! Long texts that the VM writes: how long its steps are, and that it can be
//! stopped while it writes to the host.

extern crate std;

use std::format;
use std::string::String;
use std::vec::Vec;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;
use crate::host::largest;

/// Values of 100,000 bytes and characters.
const SETUP: &str = "b = bytearray(b'x' * 100000)\n\
s = 'x' * 100000\n\
numbers = list(range(20000))\n\
keys = {s}\n\
class R:\n\
\x20   def __repr__(self): return s\n\
r = R()\n";

/// Runs `statement` behind [`SETUP`], and stops it after `stop` further units
/// of fuel. Returns the largest charge and the bytes written.
fn drive(statement: &str, stop: Option<u32>) -> (usize, usize) {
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
    while written(&vm) < "go\n".len() {
        assert_eq!(vm.run(16), Status::Spent);
    }
    largest::take();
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
    .filter(|&(_, words)| words > 4096)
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
