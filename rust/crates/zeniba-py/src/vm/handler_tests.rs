extern crate std;

use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::testing::{Asm, Func, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;

/// `body`, then `except classes as e: handler`, as `compile.c` lays it out
/// without the `finally` that deletes `e`. Labels 100 to 102 are taken.
fn try_except(
    code: Asm,
    body: impl FnOnce(Asm) -> Asm,
    class: u32,
    e: u32,
    handler: impl FnOnce(Asm) -> Asm,
) -> Asm {
    try_except_at(100, code, body, class, e, handler)
}

/// As [`try_except`], with the labels from `at` on, so that two can nest.
fn try_except_at(
    at: u32,
    code: Asm,
    body: impl FnOnce(Asm) -> Asm,
    class: u32,
    e: u32,
    handler: impl FnOnce(Asm) -> Asm,
) -> Asm {
    let code = body(code.forward(SETUP_EXCEPT, at))
        .forward(POP_EXCEPT_JUMP, at + 2)
        .label(at)
        .op(DUP_TOP)
        .with(LOAD_NAME, class)
        .binary(BinaryOp::ExceptionMatch)
        .jump(POP_JUMP_IF_FALSE, at + 1)
        .with(STORE_NAME, e);
    handler(code)
        .forward(POP_EXCEPT_JUMP, at + 2)
        .label(at + 1)
        .op(END_FINALLY)
        .label(at + 2)
}

fn say(code: Asm, print: u32, text: u32) -> Asm {
    code.with(LOAD_NAME, print)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

fn say_name(code: Asm, print: u32, name: u32) -> Asm {
    code.with(LOAD_NAME, print)
        .with(LOAD_NAME, name)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

fn module(n_state: u32, n_exc_stack: u32, children: Vec<Func>, code: Asm) -> Func {
    let mut module = Image::module(n_state, code);
    module.n_exc_stack = n_exc_stack;
    module.children = children;
    module
}

/// For each body an error that the VM raises and the text that `print(e)`
/// shows.
#[test]
fn errors_of_the_vm_are_exceptions_with_their_text() {
    let mut image = Image::new();
    let [e, print, exception, x, k, a, int] =
        ["e", "print", "Exception", "x", "k", "a", "int"].map(|name| image.name(name));
    let bodies: [(Asm, &str); 10] = [
        (
            Asm::default().with(LOAD_NAME, x).op(POP_TOP),
            "name 'x' isn't defined",
        ),
        (
            Asm::default()
                .small(1)
                .small(0)
                .binary(BinaryOp::FloorDivide)
                .op(POP_TOP),
            "divide by zero",
        ),
        (
            Asm::default()
                .with(BUILD_MAP, 0)
                .with(LOAD_CONST_STRING, k)
                .op(LOAD_SUBSCR)
                .op(POP_TOP),
            "k",
        ),
        (
            Asm::default()
                .with(BUILD_LIST, 0)
                .small(3)
                .op(LOAD_SUBSCR)
                .op(POP_TOP),
            "list index out of range",
        ),
        (
            Asm::default()
                .small(1)
                .with(LOAD_CONST_STRING, a)
                .binary(BinaryOp::Add)
                .op(POP_TOP),
            "unsupported types for __add__: 'int', 'str'",
        ),
        (
            Asm::default().small(1).with(LOAD_ATTR, x).op(POP_TOP),
            "'int' object has no attribute 'x'",
        ),
        (
            Asm::default().small(1).with(CALL_FUNCTION, 0).op(POP_TOP),
            "'int' object isn't callable",
        ),
        (
            Asm::default()
                .small(1)
                .small(-1)
                .binary(BinaryOp::Lshift)
                .op(POP_TOP),
            "negative shift count",
        ),
        (
            Asm::default().small(1).op(GET_ITER).op(POP_TOP),
            "'int' object isn't iterable",
        ),
        (
            Asm::default()
                .with(LOAD_NAME, int)
                .with(LOAD_ATTR, x)
                .op(POP_TOP),
            "type object 'int' has no attribute 'x'",
        ),
    ];
    for (body, text) in bodies {
        let code = try_except(
            Asm::default(),
            |code| code.append(body),
            exception,
            e,
            |code| say_name(code, print, e),
        );
        let image = image.build(module(8, 1, Vec::new(), code.end()));
        let line = std::format!("{text}\n");
        prints(16 * 1024, &image, &line);
    }
}

/// ```python
/// try:
///     raise ValueError("a")
/// except TypeError as e:
///     print("no")
/// ```
#[test]
fn a_handler_for_another_class_raises_again() {
    let mut image = Image::new();
    let [e, print, type_error, value_error, a, no] =
        ["e", "print", "TypeError", "ValueError", "a", "no"].map(|name| image.name(name));
    let code = try_except(
        Asm::default(),
        |code| {
            code.with(LOAD_NAME, value_error)
                .with(LOAD_CONST_STRING, a)
                .with(CALL_FUNCTION, 1)
                .op(RAISE_OBJ)
        },
        type_error,
        e,
        |code| say(code, print, no),
    );
    let image = image.build(module(8, 1, Vec::new(), code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), None);
        let exception = vm.exception().unwrap();
        let class = crate::exception::class_of(&vm.heap, exception).unwrap();
        assert_eq!(class, crate::object::VALUE_ERROR);
        assert_eq!(output(vm), b"");
    });
}

/// `raise` alone, `raise` of a value that is no exception and `raise … from …`.
#[test]
fn what_raise_accepts() {
    let mut image = Image::new();
    let [e, print, exception, value_error] =
        ["e", "print", "Exception", "ValueError"].map(|name| image.name(name));
    let cases = [
        (
            Asm::default().op(RAISE_LAST),
            "no active exception to reraise\n",
        ),
        (
            Asm::default().small(1).op(RAISE_OBJ),
            "exceptions must derive from BaseException\n",
        ),
        (
            Asm::default()
                .with(LOAD_NAME, value_error)
                .op(LOAD_CONST_NONE)
                .op(RAISE_FROM),
            "\n",
        ),
    ];
    for (body, expected) in cases {
        let code = try_except(
            Asm::default(),
            |code| code.append(body),
            exception,
            e,
            |code| say_name(code, print, e),
        );
        let image = image.build(module(8, 1, Vec::new(), code.end()));
        prints(16 * 1024, &image, expected);
    }
}

/// ```python
/// try:
///     try:
///         raise KeyError("a")
///     except KeyError as e:
///         print(e)
///         raise          # the handler cannot catch itself
/// except KeyError as f:
///     print(f)
/// ```
#[test]
fn a_bare_raise_in_a_handler_goes_to_the_next_one() {
    let mut image = Image::new();
    let [e, print, key_error, a] = ["e", "print", "KeyError", "a"].map(|name| image.name(name));
    let inner = |code: Asm| {
        code.forward(SETUP_EXCEPT, 0)
            .with(LOAD_NAME, key_error)
            .with(LOAD_CONST_STRING, a)
            .with(CALL_FUNCTION, 1)
            .op(RAISE_OBJ)
            .forward(POP_EXCEPT_JUMP, 1)
            .label(0)
            .with(STORE_NAME, e)
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, e)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .op(RAISE_LAST)
            .label(1)
    };
    let code = try_except(Asm::default(), inner, key_error, e, |code| {
        say_name(code, print, e)
    });
    let image = image.build(module(8, 2, Vec::new(), code.end()));
    prints(16 * 1024, &image, "a\na\n");
}

/// ```python
/// try:
///     print("body")
/// finally:
///     print("end")
/// print("after")
/// try:
///     raise ValueError
/// finally:
///     print("end")
/// ```
#[test]
fn a_finally_runs_on_both_ways() {
    let mut image = Image::new();
    let [print, body, end, after, value_error] =
        ["print", "body", "end", "after", "ValueError"].map(|name| image.name(name));
    let code = say(Asm::default().forward(SETUP_FINALLY, 0), print, body)
        .op(LOAD_CONST_NONE)
        .label(0);
    let code = say(code, print, end).op(END_FINALLY);
    let code = say(code, print, after)
        .forward(SETUP_FINALLY, 1)
        .with(LOAD_NAME, value_error)
        .op(RAISE_OBJ)
        .label(1);
    let code = say(code, print, end).op(END_FINALLY);
    let image = image.build(module(8, 1, Vec::new(), code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(output(vm), b"body\nend\nafter\nend\n");
        let exception = vm.exception().unwrap();
        let class = crate::exception::class_of(&vm.heap, exception).unwrap();
        assert_eq!(class, crate::object::VALUE_ERROR);
    });
}

/// ```python
/// def f():
///     try:
///         try:
///             return "value"
///         finally:
///             print("inner")
///     finally:
///         print("outer")
/// def g():
///     try:
///         raise ValueError
///     finally:
///         return "swallowed"
/// print(f())
/// print(g())
/// ```
#[test]
fn a_return_runs_every_finally_on_its_way() {
    let mut image = Image::new();
    let [f, g, print, value, inner, outer, swallowed, value_error] = [
        "f",
        "g",
        "print",
        "value",
        "inner",
        "outer",
        "swallowed",
        "ValueError",
    ]
    .map(|name| image.name(name));
    let body = say(
        Asm::default()
            .forward(SETUP_FINALLY, 0)
            .forward(SETUP_FINALLY, 1)
            .with(LOAD_CONST_STRING, value)
            .op(RETURN_VALUE)
            .op(LOAD_CONST_NONE)
            .label(1),
        print,
        inner,
    )
    .op(END_FINALLY)
    .op(LOAD_CONST_NONE)
    .label(0);
    let body = say(body, print, outer).op(END_FINALLY).end();
    let first = Func {
        name: f,
        n_state: 8,
        n_exc_stack: 2,
        code: body,
        ..Func::default()
    };
    let second = Func {
        name: g,
        n_state: 8,
        n_exc_stack: 1,
        code: Asm::default()
            .forward(SETUP_FINALLY, 0)
            .with(LOAD_NAME, value_error)
            .op(RAISE_OBJ)
            .label(0)
            .with(LOAD_CONST_STRING, swallowed)
            .op(RETURN_VALUE)
            .op(END_FINALLY)
            .end(),
        ..Func::default()
    };
    let mut code = Asm::default();
    for (at, name) in [f, g].into_iter().enumerate() {
        code = code
            .with(MAKE_FUNCTION, at as u32)
            .with(STORE_NAME, name)
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, name)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
    }
    let image = image.build(module(8, 0, std::vec![first, second], code.end()));
    prints(16 * 1024, &image, "inner\nouter\nvalue\nswallowed\n");
}

/// ```python
/// for x in [1, 2]:
///     try:
///         break
///     finally:
///         print(x)
/// else:
///     print("no")
/// print("after")
/// ```
#[test]
fn a_break_runs_the_finally_and_drops_the_iterator() {
    let mut image = Image::new();
    let [x, print, no, after] = ["x", "print", "no", "after"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .with(BUILD_LIST, 2)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 2)
        .with(STORE_NAME, x)
        .forward(SETUP_FINALLY, 1)
        .jump(UNWIND_JUMP, 3)
        .byte(0x81)
        .op(LOAD_CONST_NONE)
        .label(1);
    let code = say_name(code, print, x)
        .op(END_FINALLY)
        .jump(JUMP, 0)
        .label(2);
    let code = say(code, print, no).label(3);
    let code = say(code, print, after);
    let image = image.build(module(16, 1, Vec::new(), code.end()));
    prints(16 * 1024, &image, "1\nafter\n");
}

/// ```python
/// def f():
///     raise KeyError("in f")
/// try:
///     f()
/// except KeyError as e:
///     print(e)
/// ```
/// The call is the last instruction of the `try` body.
#[test]
fn a_caller_catches_what_a_function_raises() {
    let mut image = Image::new();
    let [f, e, print, key_error, text] =
        ["f", "e", "print", "KeyError", "in f"].map(|name| image.name(name));
    let child = Func {
        name: f,
        n_state: 4,
        code: Asm::default()
            .with(LOAD_GLOBAL, key_error)
            .with(LOAD_CONST_STRING, text)
            .with(CALL_FUNCTION, 1)
            .op(RAISE_OBJ),
        ..Func::default()
    };
    let code = Asm::default().with(MAKE_FUNCTION, 0).with(STORE_NAME, f);
    let code = try_except(
        code,
        |code| code.with(LOAD_NAME, f).with(CALL_FUNCTION, 0).op(POP_TOP),
        key_error,
        e,
        |code| say_name(code, print, e),
    );
    let image = image.build(module(8, 1, std::vec![child], code.end()));
    prints(16 * 1024, &image, "in f\n");
}

/// Each exception is garbage once it is handled, so a small arena is enough.
#[test]
fn many_handled_exceptions_are_collected() {
    let mut image = Image::new();
    let [i, e, value_error, print] = ["i", "e", "ValueError", "print"].map(|name| image.name(name));
    let code = Asm::default().small(0).with(STORE_NAME, i).label(0);
    let code = try_except(
        code,
        |code| {
            code.with(LOAD_NAME, value_error)
                .with(LOAD_NAME, i)
                .with(CALL_FUNCTION, 1)
                .op(RAISE_OBJ)
        },
        value_error,
        e,
        |code| {
            code.with(LOAD_NAME, i)
                .small(1)
                .binary(BinaryOp::Add)
                .with(STORE_NAME, i)
        },
    )
    .with(LOAD_NAME, i)
    .int(1000)
    .binary(BinaryOp::Less)
    .jump(POP_JUMP_IF_TRUE, 0);
    let code = say_name(code, print, i);
    let image = image.build(module(8, 1, Vec::new(), code.end()));
    let room = Room {
        arena: 4096,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"1000\n");
        assert!(vm.heap.stats().collections > 1);
    });
}

/// ```python
/// l = []
/// try:
///     while True:
///         l.append(1)
/// except MemoryError as e:
///     print(e)
///     print("full")
/// ```
#[test]
fn a_full_arena_is_a_memory_error_that_a_program_catches() {
    let mut image = Image::new();
    let [l, e, memory_error, print, full, append] =
        ["l", "e", "MemoryError", "print", "full", "append"].map(|name| image.name(name));
    let code = Asm::default().with(BUILD_LIST, 0).with(STORE_NAME, l);
    let code = try_except(
        code,
        |code| {
            code.label(0)
                .with(LOAD_NAME, l)
                .with(LOAD_METHOD, append)
                .small(1)
                .with(CALL_METHOD, 1)
                .op(POP_TOP)
                .jump(JUMP, 0)
        },
        memory_error,
        e,
        |code| say(say_name(code, print, e), print, full),
    );
    let image = image.build(module(8, 1, Vec::new(), code.end()));
    prints(4096, &image, "\nfull\n");
}

/// The layout of a `with` from its `__enter__` on: `__exit__`, an empty `self`
/// slot, a handler, the body and `WITH_CLEANUP`. `__exit__` prints its second
/// argument and returns what `result` pushes.
pub(super) fn with_block(
    image: &mut Image,
    result: impl FnOnce(Asm) -> Asm,
    body: impl FnOnce(Asm) -> Asm,
) -> Func {
    let [exit, print] = ["exit", "print"].map(|name| image.name(name));
    let [t, v, b] = ["t", "v", "b"].map(|name| image.name(name));
    let child = Func {
        name: exit,
        n_state: 8,
        params: std::vec![t, v, b],
        code: result(
            Asm::default()
                .with(LOAD_GLOBAL, print)
                .load(1)
                .with(CALL_FUNCTION, 1)
                .op(POP_TOP),
        )
        .op(RETURN_VALUE),
        ..Func::default()
    };
    let code = body(
        Asm::default()
            .with(MAKE_FUNCTION, 0)
            .op(LOAD_NULL)
            .forward(SETUP_FINALLY, 50),
    )
    .op(LOAD_CONST_NONE)
    .label(50)
    .op(WITH_CLEANUP)
    .op(END_FINALLY);
    module(16, 2, std::vec![child], code.end())
}

#[test]
fn a_with_calls_exit_after_its_body() {
    let mut image = Image::new();
    let [print, body] = ["print", "body"].map(|name| image.name(name));
    let module = with_block(
        &mut image,
        |code| code.op(LOAD_CONST_NONE),
        |code| say(code, print, body),
    );
    let image = image.build(module);
    prints(16 * 1024, &image, "body\nNone\n");
}

/// `__exit__` gets the exception, and what it returns decides whether the
/// exception goes on.
#[test]
fn a_with_can_swallow_an_exception() {
    let mut image = Image::new();
    let [value_error, text] = ["ValueError", "boom"].map(|name| image.name(name));
    let raise = |code: Asm| {
        code.with(LOAD_NAME, value_error)
            .with(LOAD_CONST_STRING, text)
            .with(CALL_FUNCTION, 1)
            .op(RAISE_OBJ)
    };
    for (swallow, status) in [(true, Status::Finished), (false, Status::Failed)] {
        let module = with_block(
            &mut image,
            |code| {
                code.op(if swallow {
                    LOAD_CONST_TRUE
                } else {
                    LOAD_CONST_FALSE
                })
            },
            raise,
        );
        let image = image.build(module);
        run(Room::default(), &image, |vm, found| {
            assert_eq!(found, status);
            assert_eq!(output(vm), b"boom\n");
        });
    }
}

/// A `return` in the body passes through `__exit__` and keeps its value.
#[test]
fn a_return_in_a_with_keeps_its_value() {
    let mut image = Image::new();
    let [f, print, exit, t, v, b] =
        ["f", "print", "exit", "t", "v", "b"].map(|name| image.name(name));
    let [value, out] = ["value", "out"].map(|name| image.name(name));
    let leave = Func {
        name: exit,
        n_state: 8,
        params: std::vec![t, v, b],
        code: say(Asm::default(), print, out).end(),
        ..Func::default()
    };
    let body = Func {
        name: f,
        n_state: 16,
        n_exc_stack: 1,
        children: std::vec![leave],
        code: Asm::default()
            .with(MAKE_FUNCTION, 0)
            .op(LOAD_NULL)
            .forward(SETUP_FINALLY, 0)
            .with(LOAD_CONST_STRING, value)
            .op(RETURN_VALUE)
            .op(LOAD_CONST_NONE)
            .label(0)
            .op(WITH_CLEANUP)
            .op(END_FINALLY)
            .end(),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(module(8, 0, std::vec![body], code.end()));
    prints(16 * 1024, &image, "out\nvalue\n");
}

#[test]
fn a_context_manager_without_exit_raises_attribute_error() {
    let image = Image::new();
    let code = Asm::default()
        .small(1)
        .forward(SETUP_WITH, 0)
        .label(0)
        .end();
    let image = image.build(module(8, 1, Vec::new(), code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert!(matches!(vm.error(), Some(Error::NoAttribute { .. })));
    });
}

#[test]
fn hostile_handlers_and_markers_are_corrupt() {
    let mut image = Image::new();
    let x = image.name("x");
    // A `return` that enters a `finally`, which then misuses the markers.
    let marker = |then: Asm| {
        Asm::default()
            .forward(SETUP_FINALLY, 0)
            .small(1)
            .op(RETURN_VALUE)
            .label(0)
            .append(then)
    };
    let cases = [
        (1, Asm::default().op(LOAD_CONST_NONE).op(END_FINALLY)),
        (1, Asm::default().forward(POP_EXCEPT_JUMP, 0).label(0)),
        (
            1,
            Asm::default()
                .forward(SETUP_FINALLY, 0)
                .forward(SETUP_FINALLY, 0)
                .label(0),
        ),
        (1, Asm::default().small(1).op(END_FINALLY)),
        (1, Asm::default().jump(UNWIND_JUMP, 0).byte(1).label(0)),
        (1, marker(Asm::default().with(STORE_NAME, x))),
        (1, marker(Asm::default().op(POP_TOP).op(END_FINALLY))),
        (1, marker(Asm::default().with(BUILD_TUPLE, 2))),
    ];
    for (at, (n_exc_stack, code)) in cases.into_iter().enumerate() {
        let image = image.build(module(8, n_exc_stack, Vec::new(), code.end()));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Corrupt, "case {at}: {:?}", vm.error());
        });
    }
}

/// ```python
/// for x in [1, 2, 3]:
///     try:
///         try:
///             if x == 1:
///                 continue
///             if x == 2:
///                 break
///         finally:
///             print(x)
///     finally:
///         print(x)
/// print("after")
/// ```
#[test]
fn continue_and_break_run_two_finally_on_their_way() {
    let mut image = Image::new();
    let [x, print, after] = ["x", "print", "after"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .small(3)
        .with(BUILD_LIST, 3)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 9)
        .with(STORE_NAME, x)
        .forward(SETUP_FINALLY, 1)
        .forward(SETUP_FINALLY, 2)
        .with(LOAD_NAME, x)
        .small(1)
        .binary(BinaryOp::Equal)
        .jump(POP_JUMP_IF_FALSE, 3)
        .jump(UNWIND_JUMP, 0)
        .byte(2)
        .label(3)
        .with(LOAD_NAME, x)
        .small(2)
        .binary(BinaryOp::Equal)
        .jump(POP_JUMP_IF_FALSE, 4)
        .jump(UNWIND_JUMP, 9)
        .byte(0x82)
        .label(4)
        .op(LOAD_CONST_NONE)
        .label(2);
    let code = say_name(code, print, x)
        .op(END_FINALLY)
        .op(LOAD_CONST_NONE)
        .label(1);
    let code = say_name(code, print, x)
        .op(END_FINALLY)
        .jump(JUMP, 0)
        .label(9);
    let code = say(code, print, after);
    let image = image.build(module(16, 2, Vec::new(), code.end()));
    prints(16 * 1024, &image, "1\n1\n2\n2\nafter\n");
}

/// ```python
/// def f():
///     try:
///         return "a"
///     finally:
///         return "b"
/// print(f())
/// ```
#[test]
fn a_return_in_a_finally_replaces_the_pending_one() {
    let mut image = Image::new();
    let [f, print, a, b] = ["f", "print", "a", "b"].map(|name| image.name(name));
    let child = Func {
        name: f,
        n_state: 8,
        n_exc_stack: 1,
        code: Asm::default()
            .forward(SETUP_FINALLY, 0)
            .with(LOAD_CONST_STRING, a)
            .op(RETURN_VALUE)
            .op(LOAD_CONST_NONE)
            .label(0)
            .with(LOAD_CONST_STRING, b)
            .op(RETURN_VALUE)
            .op(END_FINALLY),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(module(8, 0, std::vec![child], code.end()));
    prints(16 * 1024, &image, "b\n");
}

/// `raise class(text)`.
fn raise_new(code: Asm, class: u32, text: u32) -> Asm {
    code.with(LOAD_NAME, class)
        .with(LOAD_CONST_STRING, text)
        .with(CALL_FUNCTION, 1)
        .op(RAISE_OBJ)
}

/// ```python
/// try:
///     try:
///         raise KeyError("a")
///     except KeyError as e:
///         try:
///             raise ValueError("b")
///         except ValueError as f:
///             print(f)
///         raise
/// except KeyError as g:
///     print(g)
/// ```
#[test]
fn a_bare_raise_after_a_nested_handler_raises_the_outer_exception() {
    let mut image = Image::new();
    let [e, f, g, print, key_error, value_error, a, b] =
        ["e", "f", "g", "print", "KeyError", "ValueError", "a", "b"].map(|name| image.name(name));
    let code = try_except_at(
        100,
        Asm::default(),
        |code| {
            try_except_at(
                110,
                code,
                |code| raise_new(code, key_error, a),
                key_error,
                e,
                |code| {
                    try_except_at(
                        120,
                        code,
                        |code| raise_new(code, value_error, b),
                        value_error,
                        f,
                        |code| say_name(code, print, f),
                    )
                    .op(RAISE_LAST)
                },
            )
        },
        key_error,
        g,
        |code| say_name(code, print, g),
    );
    let image = image.build(module(8, 3, Vec::new(), code.end()));
    prints(16 * 1024, &image, "b\na\n");
}

/// ```python
/// try:
///     try:
///         try:
///             raise KeyError("a")
///         except KeyError as e:
///             raise ValueError("b")
///     finally:
///         print("f")
/// except ValueError as g:
///     print(g)
/// ```
#[test]
fn a_raise_in_a_handler_runs_the_outer_finally() {
    let mut image = Image::new();
    let [e, g, print, key_error, value_error, a, b, f] =
        ["e", "g", "print", "KeyError", "ValueError", "a", "b", "f"].map(|name| image.name(name));
    let code = try_except_at(
        100,
        Asm::default(),
        |code| {
            let code = try_except_at(
                110,
                code.forward(SETUP_FINALLY, 0),
                |code| raise_new(code, key_error, a),
                key_error,
                e,
                |code| raise_new(code, value_error, b),
            )
            .op(LOAD_CONST_NONE)
            .label(0);
            say(code, print, f).op(END_FINALLY)
        },
        value_error,
        g,
        |code| say_name(code, print, g),
    );
    let image = image.build(module(8, 3, Vec::new(), code.end()));
    prints(16 * 1024, &image, "f\nb\n");
}

/// What `__exit__` raises goes on, in place of an exception of the body.
#[test]
fn an_exit_that_raises_replaces_the_outcome() {
    let mut image = Image::new();
    let [value_error, key_error, print, body, k] =
        ["ValueError", "KeyError", "print", "body", "k"].map(|name| image.name(name));
    let raising = |code: Asm| {
        code.with(LOAD_GLOBAL, value_error)
            .with(CALL_FUNCTION, 0)
            .op(RAISE_OBJ)
    };
    for (raise, expected) in [(false, "body\nNone\n"), (true, "k\n")] {
        let module = with_block(&mut image, raising, |code| {
            if raise {
                raise_new(code, key_error, k)
            } else {
                say(code, print, body)
            }
        });
        let image = image.build(module);
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(output(vm), expected.as_bytes());
            let exception = vm.exception().unwrap();
            let class = crate::exception::class_of(&vm.heap, exception).unwrap();
            assert_eq!(class, crate::object::VALUE_ERROR);
        });
    }
}
