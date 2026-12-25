extern crate std;

use std::string::String;
use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::{define, for_loop, generator, module};
use super::testing::{Asm, Image, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;

/// `print(value)`.
fn show(code: Asm, print: u32, value: impl FnOnce(Asm) -> Asm) -> Asm {
    value(code.with(LOAD_NAME, print))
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
/// print(list(g()))
/// print(list())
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
    let [g, print] = ["g", "print"].map(|name| image.name(name));
    let [list, sum, any, all] = ["list", "sum", "any", "all"].map(|name| image.name(name));
    let body = yielding(yielding(yielding(Asm::default(), 1), 0), 2).end();
    let generated = |code: Asm, function: u32| {
        code.with(LOAD_NAME, function)
            .with(LOAD_NAME, g)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    };
    let mut code = define(&[g]);
    code = show(code, print, |code| generated(code, list));
    code = show(code, print, |code| {
        code.with(LOAD_NAME, list).with(CALL_FUNCTION, 0)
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
        "[1, 0, 2]\n[]\n3\n13\nTrue\nFalse\nFalse\nTrue\n",
    );
}

/// ```python
/// try:
///     list((1, 2, 3))
/// except KeyboardInterrupt:
///     print("k")
/// ```
/// The program has no jump before the call ends.
#[test]
fn an_outside_exception_is_taken_between_items() {
    let mut image = Image::new();
    let [list, print, k, interrupt] =
        ["list", "print", "k", "KeyboardInterrupt"].map(|name| image.name(name));
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        interrupt,
        |code| {
            code.with(LOAD_NAME, list)
                .small(1)
                .small(2)
                .small(3)
                .with(BUILD_TUPLE, 3)
                .with(CALL_FUNCTION, 1)
                .op(POP_TOP)
        },
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, k)),
    );
    let image = image.build(module(1, Vec::new(), code.end()));
    run_with(
        Room::default(),
        &image,
        |vm| vm.raise(object::KEYBOARD_INTERRUPT).unwrap(),
        |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), b"k\n");
        },
    );
}

/// ```python
/// def g(text):
///     for c in text:
///         yield c
///
/// for x in g("aaa...a"):
///     y = list((x, x, x, x))
/// print(y)
/// ```
/// The arena holds far less than the lists of all the rounds, so steps of a
/// native frame run out of room and run again.
#[test]
fn a_native_frame_repeats_a_step_after_a_collection() {
    let mut image = Image::new();
    let [g, text, x, y, list, print] =
        ["g", "text", "x", "y", "list", "print"].map(|name| image.name(name));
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
    let code = show(code, print, |code| code.with(LOAD_NAME, y)).end();
    let children = std::vec![generator(g, std::vec![text], 8, body)];
    let image = image.build(module(0, children, code));
    let room = Room {
        arena: 2048,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"['a', 'a', 'a', 'a']\n");
        assert!(vm.heap.stats().collections > 0);
    });
}
