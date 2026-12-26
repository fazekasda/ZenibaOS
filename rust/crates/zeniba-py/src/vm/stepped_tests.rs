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
pub(super) fn show(code: Asm, print: u32, value: impl FnOnce(Asm) -> Asm) -> Asm {
    value(code.with(LOAD_NAME, print))
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// `function(argument)`, where both are names.
pub(super) fn call(code: Asm, function: u32, argument: u32) -> Asm {
    code.with(LOAD_NAME, function)
        .with(LOAD_NAME, argument)
        .with(CALL_FUNCTION, 1)
}

/// `name = function()`.
fn make(code: Asm, name: u32, function: u32) -> Asm {
    code.with(LOAD_NAME, function)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, name)
}

/// `object.method(...)` with `count` arguments, which `args` pushes.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
}

/// `try: body` and `except class: handler`, as `compile.c` lays it out in a
/// function. `load` is the instruction that reads the class. The labels from
/// `at` to `at + 2` are taken.
pub(super) fn catching(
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

/// `try: body` and `finally: last`. The body ends where it stands.
pub(super) fn finally(
    at: u32,
    code: Asm,
    body: impl FnOnce(Asm) -> Asm,
    last: impl FnOnce(Asm) -> Asm,
) -> Asm {
    let code = body(code.forward(SETUP_FINALLY, at))
        .op(LOAD_CONST_NONE)
        .label(at);
    last(code).op(END_FINALLY)
}

/// `print(text)` inside a function.
pub(super) fn say(code: Asm, print: u32, text: u32) -> Asm {
    code.with(LOAD_GLOBAL, print)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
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
/// def g():
///     yield 1
///     return 2
///
/// x = g()
/// print(next(x))
/// print(next(x, 3))
/// print(next(x, 3))
/// y = g()
/// print(y.__next__())
/// next(y)
/// ```
#[test]
fn next_gives_an_item_a_default_or_the_return_value() {
    let mut image = Image::new();
    let [g, x, y, print] = ["g", "x", "y", "print"].map(|name| image.name(name));
    let [next, dunder] = ["next", "__next__"].map(|name| image.name(name));
    let body = yielding(Asm::default(), 1).small(2).op(RETURN_VALUE);
    let mut code = make(define(&[g]), x, g);
    code = show(code, print, |code| call(code, next, x));
    for _ in 0..2 {
        code = show(code, print, |code| {
            code.with(LOAD_NAME, next)
                .with(LOAD_NAME, x)
                .small(3)
                .with(CALL_FUNCTION, 2)
        });
    }
    code = make(code, y, g);
    code = show(code, print, |code| method(code, y, dunder, 0, |code| code));
    let code = call(code, next, y).op(POP_TOP).end();
    let children = std::vec![generator(g, Vec::new(), 4, body)];
    let image = image.build(module(0, children, code));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Value::int(2).map(Error::StopIteration));
            assert!(output(vm).starts_with(b"1\n3\n3\n1\n"));
        });
    }
}

/// ```python
/// def g():
///     x = yield 1
///     print(x)
///     y = yield 2
///     print(y)
///
/// c = g()
/// print(c.send(None))
/// print(c.send("a"))
/// try:
///     c.send("b")
/// except StopIteration:
///     print("stop")
/// g().send("a")
/// ```
#[test]
fn send_gives_the_value_of_the_yield() {
    let mut image = Image::new();
    let [g, c, print, send] = ["g", "c", "print", "send"].map(|name| image.name(name));
    let [a, b, stop, iteration] = ["a", "b", "stop", "StopIteration"].map(|name| image.name(name));
    let mut body = Asm::default();
    for (n, local) in [(1, 0), (2, 1)] {
        body = body
            .small(n)
            .op(YIELD_VALUE)
            .store(local)
            .with(LOAD_GLOBAL, print)
            .load(local)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
    }
    let mut code = make(define(&[g]), c, g);
    code = show(code, print, |code| {
        method(code, c, send, 1, |code| code.op(LOAD_CONST_NONE))
    });
    code = show(code, print, |code| {
        method(code, c, send, 1, |code| code.with(LOAD_CONST_STRING, a))
    });
    code = catching(
        0,
        code,
        LOAD_NAME,
        iteration,
        |code| method(code, c, send, 1, |code| code.with(LOAD_CONST_STRING, b)).op(POP_TOP),
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, stop)),
    );
    let code = code
        .with(LOAD_NAME, g)
        .with(CALL_FUNCTION, 0)
        .with(LOAD_METHOD, send)
        .with(LOAD_CONST_STRING, a)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .end();
    let children = std::vec![generator(g, Vec::new(), 8, body.end())];
    let image = image.build(module(1, children, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::SendNonNone));
        assert!(output(vm).starts_with(b"1\na\n2\nb\nstop\n"));
    });
}

/// ```python
/// def inner():
///     try:
///         yield 1
///     except ValueError:
///         print("in")
///     yield 2
/// def outer():
///     yield from inner()
///     yield 3
///
/// c = outer()
/// print(next(c))
/// print(c.throw(ValueError))
/// print(next(c))
/// try:
///     c.throw(KeyError)
/// except KeyError:
///     print("out")
/// print(next(c, 4))
/// ```
#[test]
fn throw_goes_through_a_delegation_to_the_yield() {
    let mut image = Image::new();
    let [inner, outer, c, print] = ["inner", "outer", "c", "print"].map(|name| image.name(name));
    let [next, throw, out, said] = ["next", "throw", "out", "in"].map(|name| image.name(name));
    let [value, key] = ["ValueError", "KeyError"].map(|name| image.name(name));
    let inner_body = catching(
        0,
        Asm::default(),
        LOAD_GLOBAL,
        value,
        |code| yielding(code, 1),
        |code| say(code, print, said),
    );
    let inner_body = yielding(inner_body, 2).end();
    let outer_body = Asm::default()
        .with(LOAD_GLOBAL, inner)
        .with(CALL_FUNCTION, 0)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .op(POP_TOP);
    let outer_body = yielding(outer_body, 3).end();
    let mut code = make(define(&[inner, outer]), c, outer);
    code = show(code, print, |code| call(code, next, c));
    code = show(code, print, |code| {
        method(code, c, throw, 1, |code| code.with(LOAD_NAME, value))
    });
    code = show(code, print, |code| call(code, next, c));
    code = catching(
        0,
        code,
        LOAD_NAME,
        key,
        |code| method(code, c, throw, 1, |code| code.with(LOAD_NAME, key)).op(POP_TOP),
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, out)),
    );
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, next)
            .with(LOAD_NAME, c)
            .small(4)
            .with(CALL_FUNCTION, 2)
    });
    let mut inner = generator(inner, Vec::new(), 8, inner_body);
    inner.n_exc_stack = 1;
    let children = std::vec![inner, generator(outer, Vec::new(), 8, outer_body)];
    let image = image.build(module(1, children, code.end()));
    prints(16 * 1024, &image, "1\nin\n2\n3\nout\n4\n");
}

/// ```python
/// def inner():
///     try:
///         yield 1
///     finally:
///         print("i")
/// def outer():
///     try:
///         yield from inner()
///     finally:
///         print("o")
/// def keeps():
///     try:
///         yield 1
///     except GeneratorExit:
///         print("k")
/// def over():
///     yield from keeps()
///     print("never")
///
/// c = outer()
/// next(c)
/// print(c.close())
/// print(c.close())
/// print(outer().close())
/// c = over()
/// next(c)
/// print(c.close())
/// ```
#[test]
fn close_runs_the_cleanup_of_a_delegation() {
    let mut image = Image::new();
    let [inner, outer, keeps, over] =
        ["inner", "outer", "keeps", "over"].map(|name| image.name(name));
    let [c, print, next, close, exit] =
        ["c", "print", "next", "close", "GeneratorExit"].map(|name| image.name(name));
    let [i, o, k, never] = ["i", "o", "k", "never"].map(|name| image.name(name));
    let delegate = |code: Asm, to: u32| {
        code.with(LOAD_GLOBAL, to)
            .with(CALL_FUNCTION, 0)
            .op(GET_ITER)
            .op(LOAD_CONST_NONE)
            .op(YIELD_FROM)
            .op(POP_TOP)
    };
    let inner_body = finally(
        0,
        Asm::default(),
        |code| yielding(code, 1),
        |code| say(code, print, i),
    );
    let outer_body = finally(
        0,
        Asm::default(),
        |code| delegate(code, inner),
        |code| say(code, print, o),
    );
    let keeps_body = catching(
        0,
        Asm::default(),
        LOAD_GLOBAL,
        exit,
        |code| yielding(code, 1),
        |code| say(code, print, k),
    );
    let over_body = say(delegate(Asm::default(), keeps), print, never);
    let closing = |code: Asm| method(code, c, close, 0, |code| code);
    let mut code = make(define(&[inner, outer, keeps, over]), c, outer);
    code = call(code, next, c).op(POP_TOP);
    code = show(code, print, closing);
    code = show(code, print, closing);
    code = show(code, print, |code| {
        code.with(LOAD_NAME, outer)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_METHOD, close)
            .with(CALL_METHOD, 0)
    });
    code = make(code, c, over);
    code = call(code, next, c).op(POP_TOP);
    code = show(code, print, closing);
    let children = [
        (inner, inner_body),
        (outer, outer_body),
        (keeps, keeps_body),
        (over, over_body),
    ];
    let children = children
        .into_iter()
        .map(|(name, body)| {
            let mut child = generator(name, Vec::new(), 8, body.end());
            child.n_exc_stack = 1;
            child
        })
        .collect();
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "i\no\nNone\nNone\nNone\nk\nNone\n");
}

/// ```python
/// def g():
///     try:
///         yield 1
///     except GeneratorExit:
///         yield 2
///
/// c = g()
/// next(c)
/// c.close()
/// ```
#[test]
fn a_generator_that_ignores_close_is_an_error() {
    let mut image = Image::new();
    let [g, c, next, close, exit] =
        ["g", "c", "next", "close", "GeneratorExit"].map(|name| image.name(name));
    let body = catching(
        0,
        Asm::default(),
        LOAD_GLOBAL,
        exit,
        |code| yielding(code, 1),
        |code| yielding(code, 2),
    );
    let code = make(define(&[g]), c, g);
    let code = call(code, next, c).op(POP_TOP);
    let code = method(code, c, close, 0, |code| code).op(POP_TOP).end();
    let mut child = generator(g, Vec::new(), 8, body.end());
    child.n_exc_stack = 1;
    let image = image.build(module(0, std::vec![child], code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::GeneratorIgnoredExit));
    });
}

/// ```python
/// next((1,))
/// ```
#[test]
fn next_takes_iterators_only() {
    let mut image = Image::new();
    let next = image.name("next");
    let code = Asm::default()
        .with(LOAD_NAME, next)
        .small(1)
        .with(BUILD_TUPLE, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let image = image.build(module(0, Vec::new(), code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert!(matches!(vm.error(), Some(Error::NotIterator(_))));
    });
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
