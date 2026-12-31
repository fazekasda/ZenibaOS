//! Tests of `json` for what the suite of MicroPython does not reach: what the
//! reference does with odd input, long texts in small arenas, a stop in the
//! middle and collections between steps.

extern crate std;

use std::format;
use std::string::String;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;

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
    for _ in 0..2_000_000 {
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
        let source = format!("import json\n{source}");
        let (status, written) = run(64 * 1024, &source, collect);
        assert_eq!(
            (status, written.as_str()),
            (Status::Finished, expected),
            "collect {collect}"
        );
    }
}

#[test]
fn dumps_writes_as_the_reference() {
    writes(
        "class I(int): pass\n\
         class S(str): pass\n\
         class L(list): pass\n\
         class O:\n\
         \x20   def __repr__(self): return 'O!'\n\
         print(json.dumps([None, True, -1, 1.5, float('inf'), 1 << 70, 'a\"\\\\\\n\\x01\\x7f', b'b', (), {}, L([I(2)])]))\n\
         print(json.dumps({1: [O()], 'k': {None: {(1, 'a'): 2}}}))\n\
         print(json.dumps([1, {2: 3}], separators=(';', b'=')))\n\
         print(json.dumps(set()), json.dumps(range(2)), json.dumps([ValueError(1, 'a')]))\n",
        "[null, true, -1, 1.5, inf, 1180591620717411303424, \"a\\\"\\\\\\n\\u0001\x7f\", \"b\", [], {}, [2]]\n\
         {\"1\": [O!], \"k\": {\"null\": {\"[1, \"a\"]\": 2}}}\n\
         [1;{\"2\"=3}]\n\
         set() range(0, 2) [[1, \"a\"]]\n",
    );
}

#[test]
fn loads_takes_what_the_reference_takes() {
    writes(
        "for text in ('[1,]', '[1 2]', '{\"a\" 1}', '[1}', '01', '1.', '-0.0', ' 123456789012345678901 ',\n\
         \x20            '\"\\\\q\\\\u00e9\\\\ud83d\\\\ude00\"', '{\"a\":1,\"a\":2}', '1\\x00x', b'[\"\\xc3\\xa9\"]',\n\
         \x20            bytearray(b'{}'), memoryview(b'2'), '[{\"a\"},{1}]'):\n\
         \x20   print(json.loads(text))\n\
         for text in ('', '-', '1e', '[', '[1]]', '{[1]:2}', '{}{}', '\"a', '\"\\\\ud800\"', '\"\\\\uzzzz\"', 'nul', ']', b'\"\\xff\"', 1):\n\
         \x20   try:\n\
         \x20       json.loads(text)\n\
         \x20   except (ValueError, TypeError) as e:\n\
         \x20       print(type(e).__name__, end=' ')\n",
        "[1]\n[1, 2]\n{'a': 1}\n[1]\n1\n1.0\n-0.0\n123456789012345678901\n\
         q\u{e9}\u{1f600}\n{'a': 2}\n1\n['\u{e9}']\n{}\n2\n[{}, {'a': 1}]\n\
         ValueError ValueError ValueError ValueError ValueError ValueError ValueError \
         ValueError ValueError ValueError ValueError ValueError UnicodeError TypeError ",
    );
}

#[test]
fn long_texts_go_in_pieces() {
    writes(
        "s = 'ab\\n\\u00e9' * 1500\n\
         t = json.dumps([s, b'\\xc3\\xa9' * 700], separators=(',' * 600, ':'))\n\
         print(len(t))\n\
         v = json.loads(t)\n\
         print(v[0] == s, len(v[1]), json.loads(' ' * 3000 + '1' + ' ' * 3000))\n\
         print(json.loads('1' * 2000) % 1000007, json.loads(bytearray(b'[%s]' % (b'2,' * 900)))[-1])\n",
        "8806\nTrue 700 1\n586221 2\n",
    );
}

#[test]
fn nesting_has_its_limit_and_a_ring_ends() {
    writes(
        "def deep(n):\n\
         \x20   v = 0\n\
         \x20   for i in range(n):\n\
         \x20       v = [v]\n\
         \x20   return v\n\
         print(len(json.dumps(deep(1024))), len(json.dumps(json.loads('[' * 1024 + ']' * 1024))))\n\
         ring = []\n\
         ring.append(ring)\n\
         for f, x in ((json.dumps, deep(1025)), (json.dumps, ring), (json.loads, '[' * 1025)):\n\
         \x20   try:\n\
         \x20       f(x)\n\
         \x20   except RuntimeError:\n\
         \x20       print('deep')\n",
        "2049 2048\ndeep\ndeep\ndeep\n",
    );
}

#[test]
fn a_heap_that_is_too_small_raises_and_the_program_goes_on() {
    let source = "import json\n\
                  t = '[' + '{},' * 3000 + ']'\n\
                  for f, x in ((json.dumps, ['x' * 100] * 2000), (json.loads, t)):\n\
                  \x20   try:\n\
                  \x20       f(x)\n\
                  \x20   except MemoryError:\n\
                  \x20       print('full')\n\
                  print(json.dumps(json.loads('[1]')))\n";
    let (status, written) = run(12 * 1024, source, false);
    assert_eq!(
        (status, written.as_str()),
        (Status::Finished, "full\nfull\n[1]\n")
    );
}

#[test]
fn streams_are_not_there() {
    writes(
        "for f, args in ((json.dump, (1, 2)), (json.load, (1,))):\n\
         \x20   try:\n\
         \x20       f(*args)\n\
         \x20   except NotImplementedError:\n\
         \x20       print('no')\n",
        "no\nno\n",
    );
}

#[test]
fn a_stop_ends_a_long_dumps_or_loads() {
    for source in [
        "import json\nv = [0] * 2000\nw = [v] * 2000\nprint('go')\njson.dumps(w)\n",
        "import json\nt = '[' + '1,' * 20000 + ']'\nprint('go')\njson.loads(t)\n",
    ] {
        let room = Room::default();
        let mut arena = std::vec![0; 512 * 1024];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut output = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
        vm.start_source(source.as_bytes(), "t.py", Input::File)
            .unwrap();
        while vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0 != b"go\n" {
            assert_eq!(vm.run(16), Status::Spent);
        }
        for _ in 0..50 {
            assert_eq!(vm.run(16), Status::Spent);
        }
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
        while vm.run(u32::MAX) == Status::Spent {}
        assert_eq!(vm.exception(), Some(vm.keyboard_interrupt));
    }
}

/// A long number is converted by a call, which the heap may refuse.
#[test]
fn a_number_that_is_converted_again_after_a_collection_is_the_same() {
    let source = "import json\n\
                  for i in range(200):\n\
                  \x20   if json.loads('[1234567890123, 0.5]') != [1234567890123, 0.5]:\n\
                  \x20       print('wrong')\n\
                  print('done')\n";
    for arena in 3 * 1024..3 * 1024 + 48 {
        let (status, written) = run(arena, source, false);
        assert_eq!((status, written.as_str()), (Status::Finished, "done\n"));
    }
}
