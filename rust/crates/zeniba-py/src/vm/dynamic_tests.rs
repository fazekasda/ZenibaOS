//! Tests of `compile`, `eval`, `exec` and of a VM that starts from a source.

extern crate std;

use std::any::Any;
use std::format;
use std::string::{String, ToString};
use std::vec::Vec;

use super::testing::{Output, Room};
use super::*;
use crate::compile::parser::Input;

/// How a test drives the VM: the fuel of each run, and whether a whole
/// collection comes before every step.
#[derive(Clone, Copy)]
struct Drive {
    fuel: u32,
    collect: bool,
}

const AT_ONCE: Drive = Drive {
    fuel: u32::MAX,
    collect: false,
};
const DRIVES: [Drive; 3] = [
    AT_ONCE,
    Drive {
        fuel: 1,
        collect: false,
    },
    Drive {
        fuel: 1,
        collect: true,
    },
];

fn finish(vm: &mut Vm<'_>, drive: Drive) -> Status {
    for _ in 0..1_000_000 {
        if drive.collect && vm.collection == Collection::Off {
            vm.start_collection().unwrap();
        }
        while vm.collection != Collection::Off {
            let status = vm.run(1);
            if status != Status::Spent {
                return status;
            }
        }
        let status = vm.run(drive.fuel);
        if status != Status::Spent {
            return status;
        }
    }
    panic!("the program does not end");
}

/// Runs the sources one after the other, as a REPL does, and gives what they
/// have written, with the traceback of each that failed.
fn session(room: Room, drive: Drive, input: Input, sources: &[&[u8]]) -> String {
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    for (at, source) in sources.iter().enumerate() {
        match at {
            0 => vm.start_source(source, "t.py", input).unwrap(),
            _ => vm.next_source(source, "t.py", input).unwrap(),
        }
        match finish(&mut vm, drive) {
            Status::Finished => {}
            Status::Failed => while !vm.print_exception(u32::MAX).unwrap() {},
            status => panic!("{status:?}"),
        }
    }
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    String::from_utf8(output.0.clone()).unwrap()
}

fn roomy() -> Room {
    Room {
        arena: 64 * 1024,
        ..Room::default()
    }
}

/// The source writes this however it is driven.
#[track_caller]
fn writes(source: &str, expected: &str) {
    for drive in DRIVES {
        let got = session(roomy(), drive, Input::File, &[source.as_bytes()]);
        assert_eq!(
            got, expected,
            "fuel {}, collect {}",
            drive.fuel, drive.collect
        );
    }
}

/// For sources whose runs with a collection at every step would take minutes.
#[track_caller]
fn writes_at_once(source: &str, expected: &str) {
    let got = session(roomy(), AT_ONCE, Input::File, &[source.as_bytes()]);
    assert_eq!(got, expected);
}

#[test]
fn a_program_starts_from_its_source() {
    writes("x = 6\nprint(x * 7)\n", "42\n");
    writes("", "");
}

#[test]
fn eval_sees_the_globals_and_not_the_locals_of_a_function() {
    writes(
        "x = 6\n\
         def f():\n    y = 2\n    return eval('x * 7'), eval('x', {'x': 1}), y\n\
         print(f())\n",
        "(42, 1, 2)\n",
    );
    writes(
        "def f():\n    y = 2\n    return eval('y')\nf()\n",
        "Traceback (most recent call last):\n  File \"t.py\", line 4, in <module>\n  \
         File \"t.py\", line 3, in f\n  File \"<string>\", line 1, in <module>\n\
         NameError: name 'y' isn't defined\n",
    );
}

#[test]
fn a_class_body_gives_its_names_to_the_code_it_evaluates() {
    writes(
        "x = 6\n\
         class C:\n    q = 1\n    print(eval('q'), eval('x'))\n    exec('r = q + x')\n\
         print(C.r)\n",
        "1 6\n7\n",
    );
    // A function that the class body calls sees its names too.
    writes(
        "def f():\n    return eval('q')\nclass C:\n    q = 3\n    print(f())\n",
        "3\n",
    );
}

#[test]
fn exec_with_a_dict_makes_it_the_globals_of_the_code() {
    writes(
        "x = 6\ng = {}\nexec('a = x = 5\\ndef h():\\n    return x', g)\n\
         print(g['h'](), g['a'], x)\n",
        "5 5 6\n",
    );
    writes(
        "g = {'x': 1}\nl = {'x': 2}\nexec('y = x', g, l)\nprint(l['y'], 'y' in g)\n\
         print(eval('x', None, l), eval('x', g, None))\n",
        "2 False\n2 1\n",
    );
}

#[test]
fn a_code_object_runs_as_often_as_it_is_given() {
    writes(
        "x = 6\nc = compile('x + 1', 'file', 'eval')\n\
         print(c, repr(c), [c])\nprint(eval(c), eval(c, {'x': 10}), eval(c))\n",
        "<code> <code> [<code>]\n7 11 7\n",
    );
    writes(
        "print(exec(compile('z = 3', 'f', 'exec')), z)\n",
        "None 3\n",
    );
    writes("print(eval(compile(b'2 + 2', 'f', 'eval')))\n", "4\n");
}

#[test]
fn a_buffer_is_read_as_the_source_and_a_long_one_is_copied_in_pieces() {
    writes(
        "exec(bytearray(b'print(1)'))\nexec(memoryview(b'print(2)'))\n\
         print(eval(b'3'))\n",
        "1\n2\n3\n",
    );
    writes_at_once(
        "s = bytearray(b'# ' + b'-' * 9000 + b'\\nprint(len(\"end\"))')\nexec(s)\n",
        "3\n",
    );
}

#[test]
fn single_input_writes_the_value_of_each_expression_and_keeps_it() {
    writes(
        "exec(compile('1+1; None; \"s\"', 'f', 'single'))\nprint(_)\n",
        "2\n's'\ns\n",
    );
    for drive in DRIVES {
        let got = session(
            roomy(),
            drive,
            Input::Single,
            &[b"x = 2\n", b"x * 3\n", b"None\n", b"_ + 1\n", b"_ = 0; _\n"],
        );
        assert_eq!(got, "6\n7\n0\n");
    }
}

#[test]
fn the_next_source_keeps_the_globals_also_after_an_exception() {
    let got = session(
        roomy(),
        AT_ONCE,
        Input::File,
        &[
            b"x = 1\ndef f():\n    return x\n",
            b"raise ValueError(f())\n",
            b"x = (\n",
            b"print(f(), __name__)\n",
        ],
    );
    assert_eq!(
        got,
        "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n\
         ValueError: 1\n\
         Traceback (most recent call last):\n  File \"t.py\", line 2\n\
         SyntaxError: invalid syntax\n1 __main__\n",
    );
}

#[test]
fn a_wrong_source_fails_with_its_line() {
    for (source, expected) in [
        (
            "x = 1\ny = )\n",
            "  File \"t.py\", line 2\nSyntaxError: invalid syntax\n",
        ),
        (
            "if 1:\n  x\n x\n",
            "  File \"t.py\", line 2\nIndentationError: unindent doesn't match any outer indent level\n",
        ),
        (
            "def f():\n    nonlocal a\n",
            "  File \"t.py\", line 2, in f\nSyntaxError: no binding for nonlocal found\n",
        ),
    ] {
        writes(
            source,
            &format!("Traceback (most recent call last):\n{expected}"),
        );
    }
}

#[test]
fn what_is_wrong_in_eval_exec_or_compile_can_be_caught() {
    writes(
        "for s in ('1 +', 'def f(:', 'return 1', 'a b'):\n    try:\n        exec(s)\n    \
         except SyntaxError as e:\n        print(e)\n",
        "invalid syntax\ninvalid syntax\n'return' outside function\ninvalid syntax\n",
    );
    let cases = [
        ("compile('1', 'f', 'nope')", "ValueError: bad compile mode"),
        (
            "compile(1, 'f', 'eval')",
            "TypeError: can't convert 'int' object to str implicitly",
        ),
        (
            "compile('1', 2, 'eval')",
            "TypeError: can't convert 'int' object to str implicitly",
        ),
        (
            "compile('1', 'f', None)",
            "TypeError: can't convert 'NoneType' object to str implicitly",
        ),
        ("eval(1)", "TypeError: object with buffer protocol required"),
        (
            "compile('1', b'f', 'eval')",
            "TypeError: can't convert 'bytes' object to str implicitly",
        ),
        (
            "compile('1', 'f', b'eval')",
            "TypeError: can't convert 'bytes' object to str implicitly",
        ),
        ("eval('1', 1)", "TypeError: "),
        ("exec('1', {}, [])", "TypeError: "),
        (
            "execfile('a.py')",
            "NotImplementedError: not supported yet (RS32)",
        ),
    ];
    for (call, last) in cases {
        let got = session(roomy(), AT_ONCE, Input::File, &[call.as_bytes()]);
        assert_eq!(
            got,
            format!(
                "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n{last}\n"
            ),
            "{call}"
        );
    }
}

#[test]
fn a_traceback_names_the_file_of_the_compiled_code() {
    writes(
        "def deep():\n    exec(compile('\\nraise ValueError(3)', 'inner', 'exec'))\ndeep()\n",
        "Traceback (most recent call last):\n  File \"t.py\", line 3, in <module>\n  \
         File \"t.py\", line 2, in deep\n  File \"inner\", line 2, in <module>\n\
         ValueError: 3\n",
    );
}

#[test]
fn code_that_evaluates_itself_ends_with_an_error() {
    let source = "def f():\n    return eval('f()')\ntry:\n    f()\nexcept RuntimeError as e:\n    print(e)\n";
    writes_at_once(source, "maximum recursion depth exceeded\n");
}

#[test]
fn compiling_collects_what_earlier_code_has_left_and_reports_a_full_heap() {
    let room = Room {
        arena: 12 * 1024,
        ..Room::default()
    };
    let source: &[u8] = b"for i in range(100):\n    exec('x = [%d] * 50' % i)\nprint(x[0])\n";
    assert_eq!(session(room, AT_ONCE, Input::File, &[source]), "99\n");
    let source: &[u8] =
        b"try:\n    eval('[' + '1,' * 3000 + ']')\nexcept MemoryError:\n    print('full')\n\
          print(eval('2'))\n";
    assert_eq!(session(room, AT_ONCE, Input::File, &[source]), "full\n2\n");
}

#[test]
fn a_source_that_the_heap_cannot_hold_is_a_memory_error() {
    let room = Room {
        arena: 2 * 1024,
        ..Room::default()
    };
    let source = "x = 1\n".to_string().repeat(2000);
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    let started = vm.start_source(source.as_bytes(), "t.py", Input::File);
    assert_eq!(started, Err(Fault::NoSpace));
}

#[test]
fn exec_gives_what_the_code_gives() {
    writes(
        "print(exec(compile('7', 'f', 'eval')), exec('1'))\n",
        "7 None\n",
    );
}

#[test]
fn globals_without_a_name_have_that_of_the_built_ins() {
    writes(
        "print(eval('__name__', {}))\nexec('class C: pass', {})\nprint(__name__)\n",
        "builtins\n__main__\n",
    );
}

#[test]
fn a_long_value_is_printed_in_pieces() {
    let expected = format!("'{}'\n", "x".repeat(2000));
    for drive in DRIVES {
        let got = session(roomy(), drive, Input::Single, &[b"'x' * 2000\n"]);
        assert_eq!(got, expected, "fuel {}", drive.fuel);
    }
}

/// A scheduled function that changes the source while it is copied would leave
/// old text in front and new text behind.
#[test]
fn no_call_comes_between_the_pieces_of_a_copy() {
    let source = b"def f():\n    b[4] = 50\n    b[-2] = 50\n\
                   b = bytearray(b'x = 1\\n' + b'#' * 5000 + b'\\ny = 1\\n')\n\
                   g = {}\nexec(b, g)\nprint(g['x'], g['y'])\n";
    for steps in 0..200 {
        let room = roomy();
        let mut arena = std::vec![0; room.arena];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut output = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
        vm.start_source(source, "t.py", Input::File).unwrap();
        // To the line before `exec`, then some steps into it.
        loop {
            assert_eq!(vm.run(1), Status::Spent);
            if vm.depth != 0 && vm.global(vm.globals, "g").is_some() {
                break;
            }
        }
        for _ in 0..steps {
            if vm.run(1) != Status::Spent {
                break;
            }
        }
        let f = vm.global(vm.globals, "f").unwrap();
        vm.interrupt(f, &[]);
        assert_eq!(vm.run(u32::MAX), Status::Finished, "after {steps}");
        let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
        assert!(
            output.0 == b"1 1\n" || output.0 == b"2 2\n",
            "after {steps}: {:?}",
            String::from_utf8_lossy(&output.0)
        );
    }
}

#[test]
fn a_next_source_that_finds_no_room_collects_first() {
    let room = roomy();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(b"x = 1\n", "t.py", Input::File).unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    // Garbage up to the last block.
    for words in [256, 16, 1] {
        while vm.heap.alloc(Kind::Raw, words).is_ok() {}
    }
    vm.next_source(b"print(x)\n", "t.py", Input::File).unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    assert_eq!(output.0, b"1\n");
}

#[test]
fn a_source_too_large_to_compile_leaves_room_for_the_next() {
    let large = format!("x = [{}]\n", "1,".repeat(8000));
    let got = session(
        Room::default(),
        AT_ONCE,
        Input::File,
        &[large.as_bytes(), b"print(2)\n"],
    );
    assert!(got.contains("MemoryError"), "{got}");
    assert!(got.ends_with("2\n"), "{got}");
}

/// The two ways a REPL ran out of memory for good: garbage that no collection
/// took between two sources, and a failed build that stayed.
#[test]
fn a_repl_goes_on_when_its_heap_has_filled() {
    let room = Room::default();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(b"x = 1\n", "t.py", Input::Single).unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    for at in 0..100 {
        vm.next_source(b"x = [1] * 50\n", "t.py", Input::Single)
            .unwrap_or_else(|fault| panic!("{fault:?} at {at}"));
        assert_eq!(vm.run(u32::MAX), Status::Finished, "at {at}");
    }
    let large = format!("[{}]\n", "1,".repeat(6000));
    vm.next_source(large.as_bytes(), "t.py", Input::Single)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Failed);
    assert_eq!(vm.error(), Some(Error::MemoryError));
    assert!(vm.loader.is_null());
    for at in 0..20 {
        vm.next_source(b"x = 2\n", "t.py", Input::Single).unwrap();
        assert_eq!(vm.run(u32::MAX), Status::Finished, "at {at}");
    }
}

#[test]
fn a_refused_source_leaves_the_last_exception_and_its_report() {
    let room = Room::default();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(b"raise ValueError('first')\n", "t.py", Input::File)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Failed);
    let raised = vm.exception().unwrap();
    // Larger than the arena, so the whole collection does not help.
    let huge = std::vec![b'#'; room.arena * size_of::<u32>()];
    assert_eq!(
        vm.next_source(&huge, "t.py", Input::File),
        Err(Fault::NoSpace)
    );
    assert_eq!(vm.exception(), Some(raised));
    while !vm.print_exception(u32::MAX).unwrap() {}
    vm.next_source(b"print(2)\n", "t.py", Input::File).unwrap();
    assert_eq!(vm.exception(), None);
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    let got = String::from_utf8(output.0.clone()).unwrap();
    assert!(got.ends_with("ValueError: first\n2\n"), "{got}");
}

#[test]
fn an_interrupt_and_a_call_left_at_the_end_do_not_reach_the_next_program() {
    // Neither has a branch behind the call, so the interrupt is never taken,
    // and while it waits the call does not start.
    for (source, ends) in [
        (&b"g = 1\nx = [2]\n"[..], Status::Finished),
        (b"g = 1\nraise ValueError\n", Status::Failed),
    ] {
        let room = Room::default();
        let mut arena = std::vec![0; room.arena];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut output = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
        vm.start_source(source, "t.py", Input::File).unwrap();
        while vm.depth == 0 {
            assert_eq!(vm.run(1), Status::Spent);
        }
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert!(vm.interrupt(object::PRINT, &[Value::int(7).unwrap()]));
        assert_eq!(vm.run(u32::MAX), ends);
        assert!(!vm.call_pending());
        vm.next_source(
            b"n = 0\nwhile n < 3:\n    n += 1\nprint(n)\n",
            "t.py",
            Input::File,
        )
        .unwrap();
        assert_eq!(vm.run(u32::MAX), Status::Finished, "after {ends:?}");
        let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
        assert_eq!(output.0, b"3\n", "after {ends:?}");
    }
}

/// Keeps each write of the program by itself.
#[derive(Default)]
struct Writes(Vec<Vec<u8>>);

impl Host for Writes {
    fn write(&mut self, bytes: &[u8]) {
        self.0.push(bytes.to_vec());
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

#[test]
fn a_long_value_is_written_in_several_pieces() {
    let room = roomy();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Writes::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(b"'a' * 600\n", "t.py", Input::Single)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    let output = vm.host.as_any().downcast_mut::<Writes>().unwrap();
    let lengths: Vec<usize> = output.0.iter().map(Vec::len).collect();
    // The quotes are part of the representation.
    assert_eq!(lengths, [256, 256, 90, 1]);
}

#[test]
fn a_printed_exception_gives_its_room_to_the_next_source() {
    let room = Room::default();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start_source(b"raise ValueError('a' * 40000)\n", "t.py", Input::File)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Failed);
    let raised = vm.exception().unwrap();
    // It fits only without the exception.
    let next = format!("#{}\nprint(2)\n", "#".repeat(30000));
    let refused = vm.next_source(next.as_bytes(), "t.py", Input::File);
    assert_eq!(refused, Err(Fault::NoSpace));
    // A report that is under way stays too.
    assert!(!vm.print_exception(1).unwrap());
    let refused = vm.next_source(next.as_bytes(), "t.py", Input::File);
    assert_eq!(refused, Err(Fault::NoSpace));
    assert_eq!(vm.exception(), Some(raised));
    while !vm.print_exception(100).unwrap() {}
    vm.next_source(next.as_bytes(), "t.py", Input::File)
        .unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    let output = vm.host.as_any().downcast_mut::<Output>().unwrap();
    let got = String::from_utf8(output.0.clone()).unwrap();
    let end = format!("ValueError: {}\n2\n", "a".repeat(40000));
    assert!(got.ends_with(&end), "{}", got.len());
}
