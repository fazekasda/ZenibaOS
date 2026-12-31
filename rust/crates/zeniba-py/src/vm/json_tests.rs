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
         print(json.dumps(set()), json.dumps(range(2)), json.dumps([ValueError(1, 'a')]))\n\
         class E(Exception): pass\n\
         print(json.dumps([E(1), E(), {E(1): E('a')}]))\n",
        "[null, true, -1, 1.5, inf, 1180591620717411303424, \"a\\\"\\\\\\n\\u0001\x7f\", \"b\", [], {}, [2]]\n\
         {\"1\": [O!], \"k\": {\"null\": {\"[1, \"a\"]\": 2}}}\n\
         [1;{\"2\"=3}]\n\
         set() range(0, 2) [[1, \"a\"]]\n\
         [E(1,), E(), {\"E(1,)\": E('a',)}]\n",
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
         t = json.dumps([s, b'\\xc3\\xa9' * 700], separators=(',' * 64, ':'))\n\
         print(len(t))\n\
         v = json.loads(t)\n\
         print(v[0] == s, len(v[1]), json.loads(' ' * 3000 + '1' + ' ' * 3000))\n\
         print(json.loads('1' * 2000) % 1000007, json.loads(bytearray(b'[%s]' % (b'2,' * 900)))[-1])\n",
        "8270\nTrue 700 1\n586221 2\n",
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

#[test]
fn texts_of_many_pieces_come_out_whole() {
    let source = "import json\n\
                  s = 'ab\\n\\u00e9\\\"' * 8000\n\
                  t = json.dumps([s, s, {'k': s}])\n\
                  print(len(t), t == '[\"%s\", \"%s\", {\"k\": \"%s\"}]' % ((s.replace('\\n', '\\\\n').replace('\"', '\\\\\"'),) * 3))\n\
                  v = json.loads(t)\n\
                  print(v[0] == s, v[1] == s, v[2]['k'] == s)\n\
                  print(len(json.dumps([1] * 9000)))\n";
    let (status, written) = run(512 * 1024, source, false);
    assert_eq!(
        (status, written.as_str()),
        (Status::Finished, "168019 True\nTrue True True\n27000\n")
    );
}

#[test]
fn a_repr_of_a_key_that_clears_the_dictionary_keeps_the_entry() {
    writes(
        "class Key:\n\
         \x20   def __repr__(self):\n\
         \x20       d.clear()\n\
         \x20       return 'key'\n\
         d = {Key(): 1}\n\
         print(json.dumps(d))\n",
        "{\"key\": 1}\n",
    );
}

#[test]
fn entries_behind_many_deleted_ones_are_found() {
    writes(
        "d = {}\n\
         for i in range(2000):\n\
         \x20   d[i] = i\n\
         for i in range(1999):\n\
         \x20   if i != 700:\n\
         \x20       del d[i]\n\
         print(json.dumps(d))\n\
         del d[700]\n\
         del d[1999]\n\
         print(json.dumps(d))\n",
        "{\"700\": 700, \"1999\": 1999}\n{}\n",
    );
}

/// Limits of ours, which keep a step short.
#[test]
fn a_long_separator_or_number_is_refused() {
    writes(
        "print(len(json.dumps([1, 2], separators=(',' * 64, ':'))))\n\
         print(json.loads('1' * 4096) % 7, json.loads('-' + '2' * 4095) % 7)\n\
         for f in (lambda: json.dumps(1, separators=(',' * 65, ':')), lambda: json.loads('1' * 4097)):\n\
         \x20   try:\n\
         \x20       f()\n\
         \x20   except ValueError as e:\n\
         \x20       print(e)\n",
        "68\n5 2\nseparator too long\nnumber too long\n",
    );
}

/// A stop is taken between two pieces of one long text.
#[test]
fn a_stop_is_taken_within_one_long_text() {
    for source in [
        "import json\ns = 'x' * 100000\nprint('go')\njson.dumps(s)\nprint('done')\n",
        "import json\ns = '\"' + 'x' * 100000 + '\"'\nprint('go')\njson.loads(s)\nprint('done')\n",
        "import json\ns = bytearray(100000)\ns[0:2] = b'1 '\ns[2:] = b' ' * 99998\nprint('go')\njson.loads(s)\nprint('done')\n",
        // Text that `repr` makes, which `json` copies.
        "import json\nb = bytearray(b'x' * 100000)\nprint('go')\njson.dumps(b)\nprint('done')\n",
        "import json\nb = bytearray(b'x' * 100000)\nprint('go')\nrepr([b])\nprint('done')\n",
        "import json\ns = 'x' * 100000\nclass R:\n    def __repr__(self): return s\nr = R()\nprint('go')\njson.dumps(r)\nprint('done')\n",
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
        for _ in 0..5 {
            assert_eq!(vm.run(16), Status::Spent);
        }
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
        while vm.run(u32::MAX) == Status::Spent {}
        assert_eq!(vm.exception(), Some(vm.keyboard_interrupt), "{source}");
        let output = vm.host.as_any_ref().downcast_ref::<Output>().unwrap();
        assert_eq!(output.0, b"go\n", "{source}");
    }
}

/// Runs the program, and after `k` units of fuel past `go` starts a call of
/// its function `h`, or stops it, for every `k` until it ends first.
fn disturbed_at_every_step(source: &str) {
    for stop in [false, true] {
        for k in 0.. {
            let room = Room::default();
            let mut arena = std::vec![0; 64 * 1024];
            let mut stack = std::vec![Value::NULL; room.stack];
            let mut frames = std::vec![Frame::EMPTY; room.frames];
            let mut output = Output::default();
            let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
            vm.start_source(source.as_bytes(), "t.py", Input::File)
                .unwrap();
            while vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0 != b"go\n" {
                assert_eq!(vm.run(1), Status::Spent);
            }
            let function = vm.global(vm.globals, "h").unwrap();
            if (0..k).any(|_| vm.run(1) != Status::Spent) {
                break;
            }
            if stop {
                vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
            } else {
                assert!(vm.interrupt(function, &[]));
            }
            let status = loop {
                let status = vm.run(u32::MAX);
                if status != Status::Spent {
                    break status;
                }
            };
            assert!(
                matches!(status, Status::Finished | Status::Failed),
                "{status:?} {:?} stop {stop} k {k} {source}",
                vm.error()
            );
        }
    }
}

#[test]
fn a_call_or_a_stop_at_any_step_does_no_harm() {
    let text = "b = bytearray(b'[' + b' ' * 3000 + b'1]')\n";
    for source in [
        format!("{text}def h():\n    b.extend(b' ' * 5000)\nprint('go')\njson.loads(b)\n"),
        format!("{text}m = memoryview(b)\ndef h():\n    b[:] = b''\nprint('go')\njson.loads(m)\n"),
        "d = {}\nfor i in range(8):\n    d[i] = i\ndef h():\n    d.clear()\nprint('go')\n\
         json.dumps([d, 1], separators=(',', ':' * 64))\n"
            .into(),
        "s = 'ab' * 1500\ndef h():\n    pass\nprint('go')\njson.loads(json.dumps([s, s]))\n".into(),
    ] {
        disturbed_at_every_step(&format!("import json\n{source}"));
    }
}

/// An empty text that comes first in a new piece of the output.
#[test]
fn an_empty_text_is_written_at_the_start_of_a_piece() {
    writes(
        "class R:\n\
         \x20   def __repr__(self): return ''\n\
         bad = 0\n\
         for n in range(4086, 4100):\n\
         \x20   s = 'a' * n\n\
         \x20   for v, sep in (([s, ''], None), ([s, b''], None), ([s, R()], None), ([s, 1], ('', ':'))):\n\
         \x20       t = json.dumps(v, separators=sep)\n\
         \x20       bad += len(t) not in (n + 6, n + 8, n + 3 + 1 * 2)\n\
         print(bad, repr(json.dumps(R())))\n\
         v = [{'name': 'n%d' % i, 'note': ''} for i in range(300)]\n\
         print(json.loads(json.dumps(v)) == v)\n\
         print(len(json.dumps([1] * 5000, separators=('', ':'))))\n",
        "0 ''\nTrue\n5002\n",
    );
}

/// A call from outside makes the `bytearray` shorter while its text is made,
/// in the look for the quote or in the writing.
#[test]
fn a_bytearray_that_is_made_shorter_is_still_written() {
    for (call, begins, ends) in [
        ("repr(b)", "bytearray(b'", "')"),
        ("repr([b])", "[bytearray(b'", "')]"),
        ("json.dumps(b)", "bytearray(b'", "')"),
        ("json.dumps([b])", "[bytearray(b'", "')]"),
    ] {
        for rest in ["b''", "b'ab'"] {
            let source = format!(
                "import json\nb = bytearray(b'x' * 40000)\ndef h():\n    b[:] = {rest}\n\
                 print('go')\nt = {call}\n\
                 print(t.startswith(\"{begins}\") and t.endswith(\"{ends}\"))\n"
            );
            for k in (0..40).chain((40..700).step_by(61)) {
                let room = Room::default();
                let mut arena = std::vec![0; 128 * 1024];
                let mut stack = std::vec![Value::NULL; room.stack];
                let mut frames = std::vec![Frame::EMPTY; room.frames];
                let mut output = Output::default();
                let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
                vm.start_source(source.as_bytes(), "t.py", Input::File)
                    .unwrap();
                while vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0 != b"go\n" {
                    assert_eq!(vm.run(1), Status::Spent);
                }
                let function = vm.global(vm.globals, "h").unwrap();
                if (0..k).any(|_| vm.run(1) != Status::Spent) {
                    break;
                }
                assert!(vm.interrupt(function, &[]));
                while vm.run(u32::MAX) == Status::Spent {}
                let output = &vm.host.as_any_ref().downcast_ref::<Output>().unwrap().0;
                assert_eq!(output, b"go\nTrue\n", "{source} k {k}");
            }
        }
    }
}

/// The class of a value is looked for again when a step runs again.
#[test]
fn instances_of_subclasses_are_written_when_the_heap_fills_up() {
    let source = "import json\n\
                  class L(list): pass\n\
                  class D(dict): pass\n\
                  class I(int): pass\n\
                  v = [L([1]), D(), I(2)]\n\
                  for i in range(100):\n\
                  \x20   if json.dumps(v) != '[[1], {}, 2]':\n\
                  \x20       print('wrong')\n\
                  print('done')\n";
    for arena in 3 * 1024..3 * 1024 + 48 {
        let (status, written) = run(arena, source, false);
        assert_eq!((status, written.as_str()), (Status::Finished, "done\n"));
    }
}
