extern crate std;

use super::exception_tests::output;
use super::testing::{Asm, Func, Image, Room, run, run_with};
use super::*;
use crate::BinaryOp;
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
fn reports(room: Room, image: &[u8], expected: &str) {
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
    let mut host = super::testing::Output::default();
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
