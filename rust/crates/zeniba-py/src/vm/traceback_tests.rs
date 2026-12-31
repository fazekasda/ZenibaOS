extern crate std;

use std::vec::Vec;

use super::exception_tests::output;
use super::handler_tests::with_block;
use super::testing::{Asm, Func, Image, Output, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::heap::Kind;
use crate::object;
use crate::opcode::*;

/// The report of the exception that ended the program, `fuel` at a time.
fn report(vm: &mut Vm<'_>, fuel: u32) -> std::string::String {
    let start = output(vm).len();
    let mut calls = 0;
    while !vm.print_exception(fuel).unwrap() {
        calls += 1;
        assert!(calls < 10_000, "the report does not end");
    }
    std::string::String::from_utf8(output(vm)[start..].to_vec()).unwrap()
}

/// Runs an image that fails and compares its report, whole and in pieces.
pub(super) fn reports(room: Room, image: &[u8], expected: &str) {
    for fuel in [1, u32::MAX] {
        run(room, image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(report(vm, fuel), expected);
            assert!(vm.print_exception(fuel).unwrap());
        });
    }
}

fn raise(code: Asm, class: u32, text: u32) -> Asm {
    code.with(LOAD_GLOBAL, class)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(RAISE_OBJ)
}

/// ```python
/// def f():
///     raise ValueError("a")
/// f()
/// ```
/// The images of these tests have no line table, so every line is 1.
#[test]
fn a_report_names_each_frame_the_outermost_first() {
    let mut image = Image::new();
    let [f, value_error, a] = ["f", "ValueError", "a"].map(|name| image.name(name));
    let child = Func {
        name: f,
        n_state: 4,
        code: raise(Asm::default(), value_error, a),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        .end();
    let mut module = Image::module(4, code);
    module.children = std::vec![child];
    let image = image.build(module);
    reports(
        Room::default(),
        &image,
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n  \
         File \"t.py\", line 1, in f\n\
         ValueError: a\n",
    );
}

/// ```python
/// try:
///     raise ValueError
/// finally:
///     pass
/// ```
/// What a `finally` passes on keeps its one entry. Without arguments nothing
/// follows the colon.
#[test]
fn passing_an_exception_on_adds_no_entry() {
    let mut image = Image::new();
    let value_error = image.name("ValueError");
    let code = Asm::default()
        .forward(SETUP_FINALLY, 0)
        .with(LOAD_NAME, value_error)
        .op(RAISE_OBJ)
        .label(0)
        .op(END_FINALLY)
        .end();
    let mut module = Image::module(4, code);
    module.n_exc_stack = 1;
    let image = image.build(module);
    reports(
        Room::default(),
        &image,
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n\
         ValueError: \n",
    );
}

/// ```python
/// try:
///     raise ValueError("a", 2)
/// except ValueError as e:
///     e.__traceback__ = None      # only in the second run
///     raise e
/// ```
#[test]
fn a_program_can_drop_a_traceback() {
    let mut image = Image::new();
    let [e, value_error, a, traceback] =
        ["e", "ValueError", "a", "__traceback__"].map(|name| image.name(name));
    for (drop, entries) in [(false, 2), (true, 1)] {
        let mut code = Asm::default()
            .forward(SETUP_EXCEPT, 0)
            .with(LOAD_NAME, value_error)
            .with(LOAD_CONST_STRING, a)
            .small(2)
            .with(CALL_FUNCTION, 2)
            .op(RAISE_OBJ)
            .label(0)
            .with(STORE_NAME, e);
        if drop {
            code = code
                .op(LOAD_CONST_NONE)
                .with(LOAD_NAME, e)
                .with(STORE_ATTR, traceback);
        }
        let code = code.with(LOAD_NAME, e).op(RAISE_OBJ).end();
        let mut module = Image::module(8, code);
        module.n_exc_stack = 1;
        let image = image.build(module);
        let line = "  File \"t.py\", line 1, in <module>\n";
        let expected = std::format!(
            "Traceback (most recent call last):\n{}ValueError: ('a', 2)\n",
            line.repeat(entries)
        );
        reports(Room::default(), &image, &expected);
    }
}

/// ```python
/// def f():
///     f()
/// f()
/// ```
/// With room for 47 calls, the innermost 32 frames are kept.
#[test]
fn a_long_traceback_keeps_the_innermost_frames() {
    let mut image = Image::new();
    let f = image.name("f");
    let child = Func {
        name: f,
        n_state: 4,
        code: Asm::default()
            .with(LOAD_GLOBAL, f)
            .with(CALL_FUNCTION, 0)
            .end(),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        .end();
    let mut module = Image::module(4, code);
    module.children = std::vec![child];
    let image = image.build(module);
    let room = Room {
        stack: 1024,
        frames: 48,
        ..Room::default()
    };
    let expected = std::format!(
        "Traceback (most recent call last):\n{}\
         RuntimeError: maximum recursion depth exceeded\n",
        "  File \"t.py\", line 1, in f\n".repeat(32)
    );
    reports(room, &image, &expected);
}

/// ```python
/// l = []
/// while True:
///     l.append(1)
/// ```
#[test]
fn a_memory_error_has_a_traceback() {
    let mut image = Image::new();
    let [l, append] = ["l", "append"].map(|name| image.name(name));
    let code = Asm::default()
        .with(BUILD_LIST, 0)
        .with(STORE_NAME, l)
        .label(0)
        .with(LOAD_NAME, l)
        .with(LOAD_METHOD, append)
        .small(1)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .jump(JUMP, 0)
        .end();
    let image = image.build(Image::module(8, code));
    let room = Room {
        arena: 4096,
        ..Room::default()
    };
    reports(
        room,
        &image,
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n\
         MemoryError: \n",
    );
}

/// `while True: pass`, stopped from outside.
#[test]
fn an_exception_raised_from_outside_stops_a_loop() {
    let image = Image::new();
    let code = Asm::default().label(0).jump(JUMP, 0).end();
    let image = image.build(Image::module(4, code));
    let raise = |vm: &mut Vm<'_>| {
        assert_eq!(vm.raise(object::INT_TYPE), Err(Fault::Corrupt));
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    };
    run_with(Room::default(), &image, raise, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::Raised(object::KEYBOARD_INTERRUPT)));
        assert_eq!(
            report(vm, u32::MAX),
            "Traceback (most recent call last):\n  \
             File \"t.py\", line 1, in <module>\n\
             KeyboardInterrupt: \n"
        );
    });
}

/// ```python
/// i = 0
/// try:
///     while True:
///         i = i + 1
/// except KeyboardInterrupt:
///     i = -1
/// ```
#[test]
fn a_program_can_catch_what_is_raised_from_outside() {
    let mut image = Image::new();
    let [i, interrupt] = ["i", "KeyboardInterrupt"].map(|name| image.name(name));
    let code = Asm::default()
        .small(0)
        .with(STORE_NAME, i)
        .forward(SETUP_EXCEPT, 1)
        .label(0)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::Add)
        .with(STORE_NAME, i)
        .jump(JUMP, 0)
        .label(1)
        .with(LOAD_NAME, interrupt)
        .binary(BinaryOp::ExceptionMatch)
        .forward(JUMP_IF_FALSE_OR_POP, 2)
        .small(-1)
        .with(STORE_NAME, i)
        .forward(POP_EXCEPT_JUMP, 3)
        .label(2)
        .op(END_FINALLY)
        .label(3)
        .end();
    let mut module = Image::module(8, code);
    module.n_exc_stack = 1;
    let image = image.build(module);
    let room = Room::default();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut host = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
    vm.start(&image).unwrap();
    // Enough to load the image and be in the loop.
    assert_eq!(vm.run(2000), Status::Spent);
    vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Finished);
    let globals = vm.globals;
    assert_eq!(vm.global(globals, "i"), Value::int(-1));
}

/// Nothing is written while there is no uncaught exception.
#[test]
fn a_program_that_ends_well_has_no_report() {
    let image = Image::new();
    let image = image.build(Image::module(1, Asm::default().end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        assert_eq!(report(vm, 1), "");
    });
}

/// `print("in")`, then `i = 0` and `while i < 3: i = i + 1`, as `compile.c`
/// lays it out, so that there are branches to be interrupted at. Labels 60 and
/// 61 are taken.
fn busy([print, text, i]: [u32; 3], code: Asm) -> Asm {
    code.with(LOAD_NAME, print)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .small(0)
        .with(STORE_NAME, i)
        .jump(JUMP, 61)
        .label(60)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::Add)
        .with(STORE_NAME, i)
        .label(61)
        .with(LOAD_NAME, i)
        .small(3)
        .binary(BinaryOp::Less)
        .jump(POP_JUMP_IF_TRUE, 60)
}

/// Runs the image once for each amount of fuel after which it can be
/// interrupted, and gives the status and output of each run.
fn interrupted_at_every_step(image: &[u8]) -> Vec<(Status, std::string::String)> {
    let room = Room::default();
    let mut runs = Vec::new();
    for fuel in 1..10_000 {
        let mut arena = std::vec![0; room.arena];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut host = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
        vm.start(image).unwrap();
        if vm.run(fuel) != Status::Spent {
            return runs;
        }
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        let status = vm.run(u32::MAX);
        let written = std::string::String::from_utf8(output(&mut vm)).unwrap();
        runs.push((status, written));
    }
    panic!("the program does not end");
}

/// ```python
/// try:
///     busy()
/// finally:
///     print("out")
/// ```
#[test]
fn an_interrupt_at_any_step_leaves_a_finally_to_run() {
    let mut image = Image::new();
    let [print, out] = ["print", "out"].map(|name| image.name(name));
    let names = ["print", "in", "i"].map(|name| image.name(name));
    let code = busy(names, Asm::default().forward(SETUP_FINALLY, 0))
        .op(LOAD_CONST_NONE)
        .label(0)
        .with(LOAD_NAME, print)
        .with(LOAD_CONST_STRING, out)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .op(END_FINALLY)
        .end();
    let mut module = Image::module(8, code);
    module.n_exc_stack = 1;
    let image = image.build(module);
    let runs = interrupted_at_every_step(&image);
    for (_, written) in &runs {
        assert_eq!(written, "in\nout\n");
    }
    assert!(runs.iter().any(|run| run.0 == Status::Failed));
}

/// The same in a `with`, whose `__exit__` prints `None`, or the empty text of
/// the `KeyboardInterrupt`.
#[test]
fn an_interrupt_at_any_step_leaves_exit_to_run() {
    let mut image = Image::new();
    let names = ["print", "in", "i"].map(|name| image.name(name));
    let module = with_block(
        &mut image,
        |code| code.op(LOAD_CONST_FALSE),
        |code| busy(names, code),
    );
    let image = image.build(module);
    let runs = interrupted_at_every_step(&image);
    for (status, written) in &runs {
        let expected = match status {
            Status::Failed => "in\n\n",
            _ => "in\nNone\n",
        };
        assert_eq!(written, expected);
    }
    assert!(runs.iter().any(|run| run.0 == Status::Failed));
}

/// `while True: pass`, caught once, then again, with a full arena. The one
/// `KeyboardInterrupt` needs no memory and keeps no frames from the first time.
#[test]
fn the_ready_made_interrupt_needs_no_memory_and_starts_anew() {
    let mut image = Image::new();
    let interrupt = image.name("KeyboardInterrupt");
    let code = Asm::default()
        .forward(SETUP_EXCEPT, 1)
        .label(0)
        .jump(JUMP, 0)
        .label(1)
        .with(LOAD_NAME, interrupt)
        .binary(BinaryOp::ExceptionMatch)
        .forward(JUMP_IF_FALSE_OR_POP, 2)
        .forward(POP_EXCEPT_JUMP, 3)
        .label(2)
        .op(END_FINALLY)
        .label(3)
        .jump(JUMP, 3)
        .end();
    let mut module = Image::module(4, code);
    module.n_exc_stack = 1;
    let image = image.build(module);
    let room = Room::default();
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut host = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
    vm.start(&image).unwrap();
    assert_eq!(vm.run(2000), Status::Spent);
    vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    assert_eq!(vm.run(2000), Status::Spent);
    let collections = vm.heap.stats().collections;
    while vm.heap.alloc(Kind::Raw, 4).is_ok() {}
    vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    assert_eq!(vm.run(u32::MAX), Status::Failed);
    assert_eq!(vm.heap.stats().collections, collections);
    assert_eq!(vm.error(), Some(Error::Raised(object::KEYBOARD_INTERRUPT)));
    assert_eq!(
        report(&mut vm, u32::MAX),
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n\
         KeyboardInterrupt: \n"
    );
}

/// ```python
/// def f():
///     pass
///     pass
///     pass
///     raise ValueError        # line 303
/// f()
/// ```
/// The line table has an entry of one byte, one of two and one behind.
#[test]
fn a_line_table_gives_the_line_of_the_instruction() {
    let mut image = Image::new();
    let [f, value_error] = ["f", "ValueError"].map(|name| image.name(name));
    let mut code = Asm::default();
    for _ in 0..3 {
        code = code.op(LOAD_CONST_NONE).op(POP_TOP);
    }
    let child = Func {
        name: f,
        n_state: 4,
        // 4 bytes and 2 lines, 4 bytes and 300 lines, 10 bytes and 1 line.
        lines: std::vec![0x44, 0x94, 0x2c, 0x2a],
        code: code.with(LOAD_GLOBAL, value_error).op(RAISE_OBJ),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        .end();
    let mut module = Image::module(4, code);
    module.children = std::vec![child];
    let image = image.build(module);
    reports(
        Room::default(),
        &image,
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n  \
         File \"t.py\", line 303, in f\n\
         ValueError: \n",
    );
}

/// ```python
/// try:
///     busy()
///     print("done")
/// except KeyboardInterrupt:
///     print("rollback")
/// ```
/// The body ends in a call and no jump, so once it has printed `done` its
/// handler does not run.
#[test]
fn an_interrupt_after_a_completed_try_body_does_not_reach_its_handler() {
    let mut image = Image::new();
    let [print, done, rollback, interrupt] =
        ["print", "done", "rollback", "KeyboardInterrupt"].map(|name| image.name(name));
    let names = ["print", "in", "i"].map(|name| image.name(name));
    let say = |code: Asm, text| {
        code.with(LOAD_NAME, print)
            .with(LOAD_CONST_STRING, text)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
    };
    let code = busy(names, Asm::default().forward(SETUP_EXCEPT, 1));
    let code = say(code, done)
        .forward(POP_EXCEPT_JUMP, 3)
        .label(1)
        .with(LOAD_NAME, interrupt)
        .binary(BinaryOp::ExceptionMatch)
        .forward(JUMP_IF_FALSE_OR_POP, 2);
    let code = say(code, rollback)
        .forward(POP_EXCEPT_JUMP, 3)
        .label(2)
        .op(END_FINALLY)
        .label(3)
        .end();
    let mut module = Image::module(8, code);
    module.n_exc_stack = 1;
    let image = image.build(module);
    let runs = interrupted_at_every_step(&image);
    for (status, written) in &runs {
        assert_eq!(*status, Status::Finished);
        assert!(written == "in\ndone\n" || written == "in\nrollback\n");
    }
    assert!(runs.iter().any(|run| run.1 == "in\nrollback\n"));
    assert!(runs.iter().any(|run| run.1 == "in\ndone\n"));
}

/// The report follows a chain that is longer than one step of it, also with
/// little fuel.
///
/// ```python
/// a = "deep"
/// for x in range(600):
///     a = ValueError(a)
/// raise a
/// ```
#[test]
fn a_report_follows_a_long_chain_of_exceptions() {
    let mut image = Image::new();
    let [a, x, range, value_error, deep] =
        ["a", "x", "range", "ValueError", "deep"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_CONST_STRING, deep)
        .with(STORE_NAME, a);
    let code = super::generator_tests::for_loop(
        0,
        code,
        |code| code.with(LOAD_NAME, range).int(600).with(CALL_FUNCTION, 1),
        x,
        |code| {
            code.with(LOAD_NAME, value_error)
                .with(LOAD_NAME, a)
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, a)
        },
    )
    .with(LOAD_NAME, a)
    .op(RAISE_OBJ);
    let mut main = super::generator_tests::module(0, std::vec![], code.end());
    main.n_state = 16;
    let image = image.build(main);
    let room = Room {
        arena: 128 * 1024,
        ..Room::default()
    };
    reports(
        room,
        &image,
        "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\nValueError: deep\n",
    );
}

/// The report writes an exception behind an error number, as `str` does.
///
/// ```python
/// raise ValueError(OSError(2, ValueError(...)))
/// ```
#[test]
fn a_report_shows_an_exception_behind_an_error_number() {
    for (inner, line) in [
        (Some("x"), "ValueError: [Errno 2] ENOENT: x\n"),
        (None, "ValueError: [Errno 2] ENOENT: \n"),
    ] {
        let mut image = Image::new();
        let names = ["ValueError", "OSError", inner.unwrap_or("x")];
        let [value_error, os_error, text] = names.map(|name| image.name(name));
        let code = Asm::default()
            .with(LOAD_NAME, value_error)
            .with(LOAD_NAME, os_error)
            .int(2)
            .with(LOAD_NAME, value_error);
        let code = match inner {
            Some(_) => code.with(LOAD_CONST_STRING, text).with(CALL_FUNCTION, 1),
            None => code.with(CALL_FUNCTION, 0),
        };
        let code = code
            .with(CALL_FUNCTION, 2)
            .with(CALL_FUNCTION, 1)
            .op(RAISE_OBJ);
        let image = image.build(Image::module(8, code.end()));
        let expected = std::format!(
            "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n{line}"
        );
        reports(Room::default(), &image, &expected);
    }
}
