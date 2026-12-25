extern crate std;

use std::string::String;
use std::vec::Vec;

use super::exception_tests::prints;
use super::testing::{Asm, Func, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::code::GENERATOR;
use crate::opcode::*;

/// A generator function with `n_state` slots.
pub(super) fn generator(name: u32, params: Vec<u32>, n_state: u32, code: Asm) -> Func {
    Func {
        name,
        n_state,
        flags: u32::from(GENERATOR),
        params,
        code,
        ..Func::default()
    }
}

pub(super) fn module(n_exc_stack: u32, children: Vec<Func>, code: Asm) -> Func {
    let mut module = Image::module(16, code);
    module.n_exc_stack = n_exc_stack;
    module.children = children;
    module
}

/// Makes the children as functions under these names.
pub(super) fn define(names: &[u32]) -> Asm {
    let mut code = Asm::default();
    for (child, &name) in names.iter().enumerate() {
        code = code
            .with(MAKE_FUNCTION, child as u32)
            .with(STORE_NAME, name);
    }
    code
}

/// `for target in iterable: body`, with the labels `at` and `at + 1`.
pub(super) fn for_loop(
    at: u32,
    code: Asm,
    iterable: impl FnOnce(Asm) -> Asm,
    target: u32,
    body: impl FnOnce(Asm) -> Asm,
) -> Asm {
    let code = iterable(code)
        .op(GET_ITER_STACK)
        .label(at)
        .forward(FOR_ITER, at + 1)
        .with(STORE_NAME, target);
    body(code).jump(JUMP, at).label(at + 1)
}

pub(super) fn say_name(code: Asm, print: u32, name: u32) -> Asm {
    code.with(LOAD_NAME, print)
        .with(LOAD_NAME, name)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// `yield <code>` as a statement.
fn yield_one(code: Asm) -> Asm {
    code.op(YIELD_VALUE).op(POP_TOP)
}

/// ```python
/// def g(a):
///     yield a
///     yield 2
///
/// for x in g(1):
///     print(x)
/// for x in g(3):
///     print(x)
/// ```
#[test]
fn a_for_loop_takes_what_a_generator_yields() {
    let mut image = Image::new();
    let [g, a, x, print] = ["g", "a", "x", "print"].map(|name| image.name(name));
    let body = yield_one(yield_one(Asm::default().load(0)).small(2)).end();
    let mut code = define(&[g]);
    for (at, n) in [(0, 1), (2, 3)] {
        code = for_loop(
            at,
            code,
            |code| code.with(LOAD_NAME, g).small(n).with(CALL_FUNCTION, 1),
            x,
            |code| say_name(code, print, x),
        );
    }
    let child = generator(g, std::vec![a], 4, body);
    let image = image.build(module(0, std::vec![child], code.end()));
    prints(16 * 1024, &image, "1\n2\n3\n2\n");
}

/// ```python
/// def inner():
///     yield 1
///     return 2
/// def outer():
///     x = yield from inner()
///     yield x
///     yield from (3, 4)
///
/// for v in outer():
///     print(v)
/// ```
#[test]
fn yield_from_passes_items_on_and_gives_the_return_value() {
    let mut image = Image::new();
    let [inner, outer, v, print] = ["inner", "outer", "v", "print"].map(|name| image.name(name));
    let inner_body = yield_one(Asm::default().small(1)).small(2).op(RETURN_VALUE);
    let outer_body = Asm::default()
        .with(LOAD_GLOBAL, inner)
        .with(CALL_FUNCTION, 0)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .store(0)
        .load(0);
    let outer_body = yield_one(outer_body)
        .small(3)
        .small(4)
        .with(BUILD_TUPLE, 2)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .op(POP_TOP)
        .end();
    let code = for_loop(
        0,
        define(&[inner, outer]),
        |code| code.with(LOAD_NAME, outer).with(CALL_FUNCTION, 0),
        v,
        |code| say_name(code, print, v),
    );
    let children = std::vec![
        generator(inner, Vec::new(), 4, inner_body),
        generator(outer, Vec::new(), 8, outer_body),
    ];
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "1\n2\n3\n4\n");
}

/// ```python
/// def c(n):
///     yield n
///     if n:
///         yield from c(n - 1)
///
/// for v in c(9):
///     print(v)
/// ```
#[test]
fn a_deep_delegation_goes_one_frame_at_a_time() {
    let mut image = Image::new();
    let [c, n, v, print] = ["c", "n", "v", "print"].map(|name| image.name(name));
    let body = yield_one(Asm::default().load(0))
        .load(0)
        .jump(POP_JUMP_IF_FALSE, 0)
        .with(LOAD_GLOBAL, c)
        .load(0)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(CALL_FUNCTION, 1)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .op(POP_TOP)
        .label(0)
        .end();
    let code = for_loop(
        0,
        define(&[c]),
        |code| code.with(LOAD_NAME, c).small(9).with(CALL_FUNCTION, 1),
        v,
        |code| say_name(code, print, v),
    );
    let children = std::vec![generator(c, std::vec![n], 8, body)];
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "9\n8\n7\n6\n5\n4\n3\n2\n1\n0\n");
}

/// ```python
/// def g():
///     try:
///         yield 1
///         raise StopIteration
///     finally:
///         print("f")
///
/// it = g()
/// try:
///     for x in it:
///         print(x)
/// except RuntimeError as e:
///     print(e)
/// for x in it:
///     print(x)
/// ```
#[test]
fn stop_iteration_inside_a_generator_is_a_runtime_error() {
    let mut image = Image::new();
    let [g, it, x, e, print, f] = ["g", "it", "x", "e", "print", "f"].map(|name| image.name(name));
    let [stop, runtime] = ["StopIteration", "RuntimeError"].map(|name| image.name(name));
    let body = yield_one(Asm::default().forward(SETUP_FINALLY, 0).small(1))
        .with(LOAD_GLOBAL, stop)
        .op(RAISE_OBJ)
        .label(0)
        .with(LOAD_GLOBAL, print)
        .with(LOAD_CONST_STRING, f)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .op(END_FINALLY)
        .end();
    let mut child = generator(g, Vec::new(), 4, body);
    child.n_exc_stack = 1;
    let code = define(&[g])
        .with(LOAD_NAME, g)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, it)
        .forward(SETUP_EXCEPT, 10);
    let code = for_loop(
        0,
        code,
        |code| code.with(LOAD_NAME, it),
        x,
        |code| say_name(code, print, x),
    )
    .forward(POP_EXCEPT_JUMP, 12)
    .label(10)
    .op(DUP_TOP)
    .with(LOAD_NAME, runtime)
    .binary(BinaryOp::ExceptionMatch)
    .jump(POP_JUMP_IF_FALSE, 11)
    .with(STORE_NAME, e);
    let code = say_name(code, print, e)
        .forward(POP_EXCEPT_JUMP, 12)
        .label(11)
        .op(END_FINALLY)
        .label(12);
    let code = for_loop(
        2,
        code,
        |code| code.with(LOAD_NAME, it),
        x,
        |code| say_name(code, print, x),
    );
    let image = image.build(module(1, std::vec![child], code.end()));
    prints(16 * 1024, &image, "1\nf\ngenerator raised StopIteration\n");
}

/// ```python
/// def g():
///     for x in it:
///         yield x
///
/// it = g()
/// for x in it:
///     print(x)
/// ```
#[test]
fn a_running_generator_cannot_be_run_again() {
    let mut image = Image::new();
    let [g, it, x] = ["g", "it", "x"].map(|name| image.name(name));
    let body = Asm::default()
        .with(LOAD_GLOBAL, it)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 1)
        .store(0)
        .load(0);
    let body = yield_one(body).jump(JUMP, 0).label(1).end();
    let code = define(&[g])
        .with(LOAD_NAME, g)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, it);
    let code = for_loop(0, code, |code| code.with(LOAD_NAME, it), x, |code| code);
    let children = std::vec![generator(g, Vec::new(), 8, body)];
    let image = image.build(module(0, children, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::GeneratorRunning));
    });
}

/// ```python
/// for y in (x for x in "abc"):
///     print(y)
/// ```
#[test]
fn a_generator_expression_runs() {
    let mut image = Image::new();
    let [genexpr, arg, y, abc, print] =
        ["<genexpr>", "arg", "y", "abc", "print"].map(|name| image.name(name));
    let body = Asm::default()
        .op(LOAD_NULL)
        .load(0)
        .op(LOAD_NULL)
        .op(LOAD_NULL)
        .label(0)
        .forward(FOR_ITER, 1)
        .store(1)
        .load(1);
    let body = yield_one(body).jump(JUMP, 0).label(1).end();
    let code = for_loop(
        0,
        Asm::default(),
        |code| {
            code.with(MAKE_FUNCTION, 0)
                .with(LOAD_CONST_STRING, abc)
                .op(GET_ITER)
                .with(CALL_FUNCTION, 1)
        },
        y,
        |code| say_name(code, print, y),
    );
    let children = std::vec![generator(genexpr, std::vec![arg], 8, body)];
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "a\nb\nc\n");
}

/// ```python
/// def g(text):
///     kept = [7]
///     for c in text:
///         yield kept[0]
///
/// for x in g("aaa...a"):
///     y = [x, x, x, x]
/// print(x)
/// ```
/// The arena holds far less than the lists of all the rounds.
#[test]
fn a_collection_keeps_what_a_paused_generator_holds() {
    let mut image = Image::new();
    let [g, text, x, y, print] = ["g", "text", "x", "y", "print"].map(|name| image.name(name));
    let many = image.name(&String::from("a").repeat(200));
    let body = Asm::default()
        .small(7)
        .with(BUILD_LIST, 1)
        .store(1)
        .load(0)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 1)
        .store(2)
        .load(1)
        .small(0)
        .op(LOAD_SUBSCR);
    let body = yield_one(body).jump(JUMP, 0).label(1).end();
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
            let code = (0..4).fold(code, |code, _| code.with(LOAD_NAME, x));
            code.with(BUILD_LIST, 4).with(STORE_NAME, y)
        },
    );
    let code = say_name(code, print, x).end();
    let children = std::vec![generator(g, std::vec![text], 8, body)];
    let image = image.build(module(0, children, code));
    let room = Room {
        arena: 2048,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(super::exception_tests::output(vm), b"7\n");
        assert!(vm.heap.stats().collections > 0);
    });
}
