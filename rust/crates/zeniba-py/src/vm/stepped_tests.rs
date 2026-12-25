extern crate std;

use std::string::String;
use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::{define, for_loop, generator, module};
use super::testing::{Asm, Func, Image, Output, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;

/// `print(value)`.
fn show(code: Asm, print: u32, value: impl FnOnce(Asm) -> Asm) -> Asm {
    value(code.with(LOAD_NAME, print))
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// `function(argument)`, where both are names.
fn call(code: Asm, function: u32, argument: u32) -> Asm {
    code.with(LOAD_NAME, function)
        .with(LOAD_NAME, argument)
        .with(CALL_FUNCTION, 1)
}

/// `object.method(...)` with `count` arguments, which `args` pushes.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
}

/// `print(text)` inside a function.
fn say(code: Asm, print: u32, text: u32) -> Asm {
    code.with(LOAD_GLOBAL, print)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// `try: body` and `except class: handler`, as `compile.c` lays it out in a
/// function. `load` is the instruction that reads the class. The labels from
/// `at` to `at + 2` are taken.
fn catching(
    at: u32,
    code: Asm,
    load: u8,
    class: u32,
    body: impl FnOnce(Asm) -> Asm,
    handler: impl FnOnce(Asm) -> Asm,
) -> Asm {
    let code = body(code.forward(SETUP_EXCEPT, at))
        .forward(POP_EXCEPT_JUMP, at + 2)
        .label(at)
        .op(DUP_TOP)
        .with(load, class)
        .binary(BinaryOp::ExceptionMatch)
        .jump(POP_JUMP_IF_FALSE, at + 1)
        .op(POP_TOP);
    handler(code)
        .forward(POP_EXCEPT_JUMP, at + 2)
        .label(at + 1)
        .op(END_FINALLY)
        .label(at + 2)
}

/// `yield n` as a statement.
fn yielding(code: Asm, n: i32) -> Asm {
    code.small(n).op(YIELD_VALUE).op(POP_TOP)
}

/// ```python
/// def g():
///     yield 1
///     yield 0
///     yield 2
///
/// for x in list(g()):
///     print(x)
/// print(len(list()))
/// print(sum(g()))
/// print(sum((1, 2), 10))
/// print(any(g()))
/// print(all(g()))
/// print(any(()))
/// print(all(()))
/// ```
#[test]
fn list_sum_any_and_all_take_the_items() {
    let mut image = Image::new();
    let [g, x, print, len] = ["g", "x", "print", "len"].map(|name| image.name(name));
    let [list, sum, any, all] = ["list", "sum", "any", "all"].map(|name| image.name(name));
    let body = yielding(yielding(yielding(Asm::default(), 1), 0), 2).end();
    let generated = |code: Asm, function: u32| {
        code.with(LOAD_NAME, function)
            .with(LOAD_NAME, g)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    };
    let mut code = for_loop(
        0,
        define(&[g]),
        |code| generated(code, list),
        x,
        |code| show(code, print, |code| code.with(LOAD_NAME, x)),
    );
    code = show(code, print, |code| {
        code.with(LOAD_NAME, len)
            .with(LOAD_NAME, list)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    });
    code = show(code, print, |code| generated(code, sum));
    code = show(code, print, |code| {
        code.with(LOAD_NAME, sum)
            .small(1)
            .small(2)
            .with(BUILD_TUPLE, 2)
            .small(10)
            .with(CALL_FUNCTION, 2)
    });
    code = show(code, print, |code| generated(code, any));
    code = show(code, print, |code| generated(code, all));
    for function in [any, all] {
        code = show(code, print, |code| {
            code.with(LOAD_NAME, function)
                .with(BUILD_TUPLE, 0)
                .with(CALL_FUNCTION, 1)
        });
    }
    let children = std::vec![generator(g, Vec::new(), 4, body)];
    let image = image.build(module(0, children, code.end()));
    prints(
        16 * 1024,
        &image,
        "1\n0\n2\n0\n3\n13\nTrue\nFalse\nFalse\nTrue\n",
    );
}

/// ```python
/// def enter():
///     print("taken")
///     list((1, 2))
///
/// enter()
/// try:
///     list((1, 2))
/// finally:
///     list((1, 2))
///     print("released")
/// ```
/// `enter` and the `finally` stand for an `__enter__` and an `__exit__`, which
/// no object has yet: `SETUP_WITH` sets up the same handler right behind the
/// call. The exception is asked for after each unit of fuel in turn.
#[test]
fn a_short_list_takes_no_outside_exception() {
    let mut image = Image::new();
    let [enter, list, print] = ["enter", "list", "print"].map(|name| image.name(name));
    let [taken, released] = ["taken", "released"].map(|name| image.name(name));
    let short = |code: Asm, load: u8| {
        code.with(load, list)
            .small(1)
            .small(2)
            .with(BUILD_TUPLE, 2)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
    };
    let body = short(say(Asm::default(), print, taken), LOAD_GLOBAL).end();
    let code = define(&[enter])
        .with(LOAD_NAME, enter)
        .with(CALL_FUNCTION, 0)
        .op(POP_TOP)
        .forward(SETUP_FINALLY, 0);
    let code = short(code, LOAD_NAME).op(LOAD_CONST_NONE).label(0);
    let code = show(short(code, LOAD_NAME), print, |code| {
        code.with(LOAD_CONST_STRING, released)
    })
    .op(END_FINALLY)
    .end();
    let child = Func {
        name: enter,
        n_state: 8,
        code: body,
        ..Func::default()
    };
    let image = image.build(module(1, std::vec![child], code));
    let mut arena = std::vec![0; 16 * 1024];
    for steps in 0.. {
        let mut stack = std::vec![Value::NULL; 256];
        let mut frames = std::vec![Frame::EMPTY; 16];
        let mut host = Output::default();
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
        vm.start(&image).unwrap();
        let ended = (0..steps).any(|_| vm.run(1) != Status::Spent);
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert_eq!(vm.run(u32::MAX), Status::Finished, "after {steps}");
        assert_eq!(output(&mut vm), b"taken\nreleased\n", "after {steps}");
        if ended {
            break;
        }
    }
}

/// ```python
/// items = []
/// for c in "aaa...a":
///     for n in rounds:
///         items.append(c)
/// done = 1
/// try:
///     list(items)
/// except KeyboardInterrupt:
///     print("k")
/// ```
/// The exception is asked for when `done` exists. `list` takes it at its
/// 1,024th item: 255 times 5 items reach that, 255 times 4 do not.
#[test]
fn a_long_list_takes_an_outside_exception() {
    for (rounds, expected) in [(4, &b""[..]), (5, b"k\n")] {
        let mut image = Image::new();
        let [items, c, n, done] = ["items", "c", "n", "done"].map(|name| image.name(name));
        let [append, list, print, k] =
            ["append", "list", "print", "k"].map(|name| image.name(name));
        let interrupt = image.name("KeyboardInterrupt");
        let text = image.name(&String::from("a").repeat(255));
        let code = Asm::default().with(BUILD_LIST, 0).with(STORE_NAME, items);
        let code = for_loop(
            0,
            code,
            |code| code.with(LOAD_CONST_STRING, text),
            c,
            |code| {
                for_loop(
                    2,
                    code,
                    |code| {
                        let code = (0..rounds).fold(code, |code, at| code.small(at));
                        code.with(BUILD_TUPLE, rounds as u32)
                    },
                    n,
                    |code| {
                        method(code, items, append, 1, |code| code.with(LOAD_NAME, c)).op(POP_TOP)
                    },
                )
            },
        )
        .small(1)
        .with(STORE_NAME, done);
        let code = catching(
            10,
            code,
            LOAD_NAME,
            interrupt,
            |code| call(code, list, items).op(POP_TOP),
            |code| show(code, print, |code| code.with(LOAD_CONST_STRING, k)),
        );
        let image = image.build(module(1, Vec::new(), code.end()));
        let room = Room {
            arena: 64 * 1024,
            ..Room::default()
        };
        let prepare = |vm: &mut Vm<'_>| loop {
            assert_eq!(vm.run(1), Status::Spent);
            // The first instruction comes after the module has its frame.
            if vm.depth != 0 && vm.global(vm.globals, "done").is_some() {
                vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
                break;
            }
        };
        run_with(room, &image, prepare, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), expected, "{rounds} rounds");
        });
    }
}

/// ```python
/// def g(text):
///     for c in text:
///         yield c
///
/// for x in g("aaa...a"):
///     y = list((x, x, x, x))
/// print(len(y))
/// print(y[3])
/// ```
/// The arena holds far less than the lists of all the rounds, so steps of a
/// native frame run out of room and run again.
#[test]
fn a_native_frame_repeats_a_step_after_a_collection() {
    let mut image = Image::new();
    let [g, text, x, y, list, print] =
        ["g", "text", "x", "y", "list", "print"].map(|name| image.name(name));
    let len = image.name("len");
    let many = image.name(&String::from("a").repeat(200));
    let body = Asm::default()
        .load(0)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 1)
        .store(1)
        .load(1)
        .op(YIELD_VALUE)
        .op(POP_TOP)
        .jump(JUMP, 0)
        .label(1)
        .end();
    let code = for_loop(
        0,
        define(&[g]),
        |code| {
            code.with(LOAD_NAME, g)
                .with(LOAD_CONST_STRING, many)
                .with(CALL_FUNCTION, 1)
        },
        x,
        |code| {
            let code = code.with(LOAD_NAME, list);
            let code = (0..4).fold(code, |code, _| code.with(LOAD_NAME, x));
            code.with(BUILD_TUPLE, 4)
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, y)
        },
    );
    let code = show(code, print, |code| call(code, len, y));
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, y).small(3).op(LOAD_SUBSCR)
    })
    .end();
    let children = std::vec![generator(g, std::vec![text], 8, body)];
    let image = image.build(module(0, children, code));
    let room = Room {
        arena: 2048,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"4\na\n");
        assert!(vm.heap.stats().collections > 0);
    });
}
