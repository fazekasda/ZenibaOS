extern crate std;

use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::{define, for_loop, generator, module};
use super::stepped_tests::{call, show};
use super::testing::{Asm, Func, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;
use crate::{Error, names};

/// `print(*name)`.
fn show_all(code: Asm, print: u32, name: u32) -> Asm {
    code.with(LOAD_NAME, print)
        .with(LOAD_NAME, name)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .op(POP_TOP)
}

/// `name[start:stop]`, where `None` is left out.
fn slice(code: Asm, name: u32, start: Option<i32>, stop: Option<i32>, step: Option<i32>) -> Asm {
    let part = |code: Asm, part: Option<i32>| match part {
        Some(n) => code.int(n),
        None => code.op(LOAD_CONST_NONE),
    };
    let code = part(part(code.with(LOAD_NAME, name), start), stop);
    match step {
        Some(step) => code.int(step).with(BUILD_SLICE, 3),
        None => code.with(BUILD_SLICE, 2),
    }
}

/// `object.method(...)` as a statement, with `count` arguments.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name))
        .with(CALL_METHOD, count)
        .op(POP_TOP)
}

/// `list(range(n))`, where both are names.
fn counted(code: Asm, list: u32, range: u32, n: i32) -> Asm {
    code.with(LOAD_NAME, list)
        .with(LOAD_NAME, range)
        .int(n)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
}

/// ```python
/// a = list(range(10))
/// print(*a[2:5]); print(*a[::-3]); print(*a[-3:])
/// a[2:5] = (20, 30); print(*a)
/// del a[1:6]; print(*a)
/// a[1:1] = a; print(*a)
/// del a[-1]; print(a.pop(1)); print(*a)
/// a.insert(-1, 5); a.insert(100, 6); print(*a)
/// a.reverse(); print(*a)
/// a += (1,); a.extend(a); print(*a)
/// b = a.copy(); a.clear(); print(*a); print(len(b))
/// b *= 0; print(len(b))
/// ```
#[test]
fn a_list_takes_slices_and_its_methods() {
    let mut image = Image::new();
    let [a, b, print, len] = ["a", "b", "print", "len"].map(|name| image.name(name));
    let [list, range, pop, insert] =
        ["list", "range", "pop", "insert"].map(|name| image.name(name));
    let [reverse, extend, copy, clear] =
        ["reverse", "extend", "copy", "clear"].map(|name| image.name(name));
    let mut code = counted(Asm::default(), list, range, 10).with(STORE_NAME, a);
    for (start, stop, step) in [
        (Some(2), Some(5), None),
        (None, None, Some(-3)),
        (Some(-3), None, None),
    ] {
        code = slice(code, a, start, stop, step)
            .op(LOAD_SUBSCR)
            .with(STORE_NAME, b);
        code = show_all(code, print, b);
    }
    let code = code.int(20).int(30).with(BUILD_TUPLE, 2);
    let code = slice(code, a, Some(2), Some(5), None).op(STORE_SUBSCR);
    let code = show_all(code, print, a);
    let code = slice(code.op(LOAD_NULL), a, Some(1), Some(6), None).op(STORE_SUBSCR);
    let code = show_all(code, print, a);
    let code = slice(code.with(LOAD_NAME, a), a, Some(1), Some(1), None).op(STORE_SUBSCR);
    let code = show_all(code, print, a);
    let code = code
        .op(LOAD_NULL)
        .with(LOAD_NAME, a)
        .small(-1)
        .op(STORE_SUBSCR);
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, a)
            .with(LOAD_METHOD, pop)
            .small(1)
            .with(CALL_METHOD, 1)
    });
    let code = show_all(code, print, a);
    let code = method(code, a, insert, 2, |code| code.small(-1).small(5));
    let code = method(code, a, insert, 2, |code| code.int(100).small(6));
    let code = show_all(code, print, a);
    let code = method(code, a, reverse, 0, |code| code);
    let code = show_all(code, print, a);
    let code = code
        .with(LOAD_NAME, a)
        .small(1)
        .with(BUILD_TUPLE, 1)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, a);
    let code = method(code, a, extend, 1, |code| code.with(LOAD_NAME, a));
    let code = show_all(code, print, a);
    let code = code
        .with(LOAD_NAME, a)
        .with(LOAD_METHOD, copy)
        .with(CALL_METHOD, 0)
        .with(STORE_NAME, b);
    let code = method(code, a, clear, 0, |code| code);
    let code = show_all(code, print, a);
    let code = show(code, print, |code| call(code, len, b));
    let code = code
        .with(LOAD_NAME, b)
        .small(0)
        .binary(BinaryOp::InplaceMultiply)
        .with(STORE_NAME, b);
    let code = show(code, print, |code| call(code, len, b));
    let image = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image,
        "2 3 4\n9 6 3 0\n7 8 9\n0 1 20 30 5 6 7 8 9\n0 7 8 9\n0 0 7 8 9 7 8 9\n\
         0\n0 7 8 9 7 8\n0 7 8 9 7 5 8 6\n6 8 5 7 9 8 7 0\n\
         6 8 5 7 9 8 7 0 1 6 8 5 7 9 8 7 0 1\n\n18\n0\n",
    );
}

/// Each of these ends in its error:
/// ```python
/// [].pop()
/// del [][0]
/// (1,)[::2]
/// [1][::0]
/// [1][1]
/// range(3)[3]
/// range(1, 2, 0)
/// a, b = range(3)
/// a, b = range(1)
/// ```
#[test]
fn sequences_refuse_what_micropython_refuses() {
    let mut image = Image::new();
    let [pop, range] = ["pop", "range"].map(|name| image.name(name));
    let a = Asm::default;
    let ranged = |n: i32| a().with(LOAD_NAME, range).small(n).with(CALL_FUNCTION, 1);
    let cases = [
        (
            a().with(BUILD_LIST, 0)
                .with(LOAD_METHOD, pop)
                .with(CALL_METHOD, 0),
            Error::PopEmpty,
        ),
        (
            a().op(LOAD_NULL)
                .with(BUILD_LIST, 0)
                .small(0)
                .op(STORE_SUBSCR),
            Error::PopEmpty,
        ),
        (
            a().small(1)
                .with(BUILD_TUPLE, 1)
                .op(LOAD_CONST_NONE)
                .op(LOAD_CONST_NONE)
                .small(2)
                .with(BUILD_SLICE, 3)
                .op(LOAD_SUBSCR),
            Error::SliceStep,
        ),
        (
            a().small(1)
                .with(BUILD_LIST, 1)
                .op(LOAD_CONST_NONE)
                .op(LOAD_CONST_NONE)
                .small(0)
                .with(BUILD_SLICE, 3)
                .op(LOAD_SUBSCR),
            Error::SliceStepZero,
        ),
        (
            a().small(1).with(BUILD_LIST, 1).small(1).op(LOAD_SUBSCR),
            Error::IndexRange(names::LIST),
        ),
        (
            ranged(3).small(3).op(LOAD_SUBSCR),
            Error::IndexRange(names::RANGE),
        ),
        (
            a().with(LOAD_NAME, range)
                .small(1)
                .small(2)
                .small(0)
                .with(CALL_FUNCTION, 3),
            Error::ZeroStep,
        ),
        (
            ranged(3).with(UNPACK_SEQUENCE, 2).op(POP_TOP),
            Error::TooManyValues(2),
        ),
        (
            ranged(1).with(UNPACK_SEQUENCE, 2).op(POP_TOP),
            Error::TooFewValues(1),
        ),
    ];
    for (code, error) in cases {
        let image = image.build(Image::module(8, code.op(POP_TOP).end()));
        for fuel in [u32::MAX, 1] {
            let room = Room {
                fuel,
                ..Room::default()
            };
            run(room, &image, |vm, status| {
                assert_eq!(status, Status::Failed, "{error:?}");
                assert_eq!(vm.error(), Some(error));
            });
        }
    }
}

/// ```python
/// a = [7] * 10000
/// a[5000] = 8
/// b = a[::-1]
/// print(b[4999]); print(len(b))
/// del a[:5000]
/// print(a[0]); print(len(a))
/// a.reverse(); print(a[-1])
/// a.insert(0, 1); print(a[0]); print(a[1]); print(len(a))
/// ```
/// Each of these takes several steps.
#[test]
fn long_lists_move_in_pieces() {
    let mut image = Image::new();
    let [a, b, print, len] = ["a", "b", "print", "len"].map(|name| image.name(name));
    let [reverse, insert] = ["reverse", "insert"].map(|name| image.name(name));
    let code = Asm::default()
        .small(7)
        .with(BUILD_LIST, 1)
        .int(10_000)
        .binary(BinaryOp::Multiply)
        .with(STORE_NAME, a)
        .small(8)
        .with(LOAD_NAME, a)
        .int(5000)
        .op(STORE_SUBSCR);
    let code = slice(code, a, None, None, Some(-1))
        .op(LOAD_SUBSCR)
        .with(STORE_NAME, b);
    let item = |code: Asm, list: u32, at: i32| {
        show(code, print, |code| {
            code.with(LOAD_NAME, list).int(at).op(LOAD_SUBSCR)
        })
    };
    let code = item(code, b, 4999);
    let code = show(code, print, |code| call(code, len, b));
    let code = code.op(LOAD_NULL).with(LOAD_NAME, a);
    let code = slice(code, a, None, Some(5000), None);
    let code = code.op(ROT_TWO).op(POP_TOP).op(STORE_SUBSCR);
    let code = item(code, a, 0);
    let code = show(code, print, |code| call(code, len, a));
    let code = method(code, a, reverse, 0, |code| code);
    let code = item(code, a, -1);
    let code = method(code, a, insert, 2, |code| code.small(0).small(1));
    let code = item(item(code, a, 0), a, 1);
    let code = show(code, print, |code| call(code, len, a));
    let image = image.build(Image::module(16, code.end()));
    prints(256 * 1024, &image, "8\n10000\n8\n5000\n8\n1\n7\n5001\n");
}

/// A function of one argument `x` that runs this code, with local 0 as `x`.
fn function(name: u32, x: u32, code: Asm) -> Func {
    Func {
        name,
        n_state: 8,
        params: std::vec![x],
        code,
        ..Func::default()
    }
}

/// ```python
/// def double(x):
///     print("f")
///     return x * 2
///
/// def g():
///     yield from map(double, (4,))
///
/// for x in map(double, (1, 2)):
///     print(x)
/// for x in filter(None, (0, 1, 0, 2)):
///     print(x)
/// for x in enumerate("ab", start=5):
///     i, c = x; print(i); print(c)
/// for x in zip("abc", (1, 2)):
///     print(*x)
/// for x in reversed("ab"):
///     print(x)
/// for x in g():
///     print(x)
/// print(2 in map(double, (1, 2)))
/// a, b = map(double, (1, 2)); print(a); print(b)
/// a, *b = range(3); print(a); print(*b)
/// ```
#[test]
fn iterators_of_built_ins_give_their_items() {
    let mut image = Image::new();
    let [double, g, x, a, b, c, i] =
        ["double", "g", "x", "a", "b", "c", "i"].map(|name| image.name(name));
    let [print, map, filter, enumerate] =
        ["print", "map", "filter", "enumerate"].map(|name| image.name(name));
    let [zip, reversed, range, start] =
        ["zip", "reversed", "range", "start"].map(|name| image.name(name));
    let [f, ab, abc] = ["f", "ab", "abc"].map(|name| image.name(name));
    let twice = Asm::default()
        .with(LOAD_GLOBAL, print)
        .with(LOAD_CONST_STRING, f)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .load(0)
        .small(2)
        .binary(BinaryOp::Multiply)
        .op(RETURN_VALUE);
    let delegate = Asm::default()
        .with(LOAD_GLOBAL, map)
        .with(LOAD_GLOBAL, double)
        .small(4)
        .with(BUILD_TUPLE, 1)
        .with(CALL_FUNCTION, 2)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .op(POP_TOP)
        .end();
    let doubled = |code: Asm| {
        code.with(LOAD_NAME, map)
            .with(LOAD_NAME, double)
            .small(1)
            .small(2)
            .with(BUILD_TUPLE, 2)
            .with(CALL_FUNCTION, 2)
    };
    let show_x = |code: Asm| show(code, print, |code| code.with(LOAD_NAME, x));
    let code = for_loop(0, define(&[double, g]), doubled, x, show_x);
    let code = for_loop(
        2,
        code,
        |code| {
            code.with(LOAD_NAME, filter)
                .op(LOAD_CONST_NONE)
                .small(0)
                .small(1)
                .small(0)
                .small(2)
                .with(BUILD_TUPLE, 4)
                .with(CALL_FUNCTION, 2)
        },
        x,
        show_x,
    );
    let code = for_loop(
        4,
        code,
        |code| {
            code.with(LOAD_NAME, enumerate)
                .with(LOAD_CONST_STRING, ab)
                .with(LOAD_CONST_STRING, start)
                .small(5)
                .with(CALL_FUNCTION, 1 | 1 << 8)
        },
        x,
        |code| {
            let code = code
                .with(LOAD_NAME, x)
                .with(UNPACK_SEQUENCE, 2)
                .with(STORE_NAME, i)
                .with(STORE_NAME, c);
            let code = show(code, print, |code| code.with(LOAD_NAME, i));
            show(code, print, |code| code.with(LOAD_NAME, c))
        },
    );
    let code = for_loop(
        6,
        code,
        |code| {
            code.with(LOAD_NAME, zip)
                .with(LOAD_CONST_STRING, abc)
                .small(1)
                .small(2)
                .with(BUILD_TUPLE, 2)
                .with(CALL_FUNCTION, 2)
        },
        x,
        |code| show_all(code, print, x),
    );
    let code = for_loop(
        8,
        code,
        |code| {
            code.with(LOAD_NAME, reversed)
                .with(LOAD_CONST_STRING, ab)
                .with(CALL_FUNCTION, 1)
        },
        x,
        show_x,
    );
    let code = for_loop(
        10,
        code,
        |code| code.with(LOAD_NAME, g).with(CALL_FUNCTION, 0),
        x,
        show_x,
    );
    let code = show(code, print, |code| {
        doubled(code.small(2)).binary(BinaryOp::In)
    });
    let code = doubled(code)
        .with(UNPACK_SEQUENCE, 2)
        .with(STORE_NAME, a)
        .with(STORE_NAME, b);
    let code = show(code, print, |code| code.with(LOAD_NAME, a));
    let code = show(code, print, |code| code.with(LOAD_NAME, b));
    let code = code
        .with(LOAD_NAME, range)
        .small(3)
        .with(CALL_FUNCTION, 1)
        .with(UNPACK_EX, 1)
        .with(STORE_NAME, a)
        .with(STORE_NAME, b);
    let code = show(code, print, |code| code.with(LOAD_NAME, a));
    let code = show_all(code, print, b);
    let children = std::vec![
        function(double, x, twice),
        generator(g, Vec::new(), 8, delegate),
    ];
    let image = image.build(module(0, children, code.end()));
    prints(
        16 * 1024,
        &image,
        "f\n2\nf\n4\n1\n2\n5\na\n6\nb\na 1\nb 2\nb\na\nf\n8\nf\nTrue\nf\nf\n2\n4\n0\n1 2\n",
    );
}

/// ```python
/// def shrink(x):
///     a.pop()
///     return x
///
/// def stop(x):
///     return next(iter(()))
///
/// a = list(range(4))
/// b = list(map(shrink, a)); print(*b)
/// for x in map(stop, a):
///     print(x)
/// print("end")
/// list(map(stop, a))
/// ```
/// The function changes what `map` walks. Its `StopIteration` ends a `for`
/// loop, as in MicroPython, and passes through `list`.
#[test]
fn a_called_function_may_change_the_container_and_raise() {
    let mut image = Image::new();
    let [shrink, stop, x, a, b] = ["shrink", "stop", "x", "a", "b"].map(|name| image.name(name));
    let [print, map, list, range] = ["print", "map", "list", "range"].map(|name| image.name(name));
    let [pop, next, iter, end] = ["pop", "next", "iter", "end"].map(|name| image.name(name));
    let popping = Asm::default()
        .with(LOAD_GLOBAL, a)
        .with(LOAD_METHOD, pop)
        .with(CALL_METHOD, 0)
        .op(POP_TOP)
        .load(0)
        .op(RETURN_VALUE);
    let raising = Asm::default()
        .with(LOAD_GLOBAL, next)
        .with(LOAD_GLOBAL, iter)
        .with(BUILD_TUPLE, 0)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(RETURN_VALUE);
    let mapped = |code: Asm, function: u32| {
        code.with(LOAD_NAME, map)
            .with(LOAD_NAME, function)
            .with(LOAD_NAME, a)
            .with(CALL_FUNCTION, 2)
    };
    let code = counted(define(&[shrink, stop]), list, range, 4).with(STORE_NAME, a);
    let code = mapped(code.with(LOAD_NAME, list), shrink)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, b);
    let code = show_all(code, print, b);
    let code = for_loop(
        0,
        code,
        |code| mapped(code, stop),
        x,
        |code| show(code, print, |code| code.with(LOAD_NAME, x)),
    );
    let code = show(code, print, |code| code.with(LOAD_CONST_STRING, end));
    let code = mapped(code.with(LOAD_NAME, list), stop)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let children = std::vec![function(shrink, x, popping), function(stop, x, raising),];
    let image = image.build(module(0, children, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 4096,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(Error::StopIteration(Value::NONE)));
            assert_eq!(output(vm), b"0 1\nend\n");
        });
    }
}

/// ```python
/// def g():
///     yield 1
///     yield 2
///
/// def clearing():
///     a.clear()
///     yield 5
///
/// def bad():
///     yield 3
///     next(iter(()))
///
/// a = [0]
/// a.extend(g()); a += g(); print(*a)
/// b = tuple(g()); print(*b)
/// print(2 in g()); print(*g())
/// x, y = g(); print(x); print(y)
/// a.extend(clearing()); print(*a)
/// a.extend(bad())
/// ```
/// Each of these takes the items in a frame of its own, in an arena that is
/// soon full.
#[test]
fn frames_take_the_items_of_a_generator() {
    let mut image = Image::new();
    let [g, clearing, bad, a, b, x, y] =
        ["g", "clearing", "bad", "a", "b", "x", "y"].map(|name| image.name(name));
    let [print, extend, tuple, clear, next, iter] =
        ["print", "extend", "tuple", "clear", "next", "iter"].map(|name| image.name(name));
    let yielding = |code: Asm, n: i32| code.small(n).op(YIELD_VALUE).op(POP_TOP);
    let two = yielding(yielding(Asm::default(), 1), 2).end();
    let empties = Asm::default()
        .with(LOAD_GLOBAL, a)
        .with(LOAD_METHOD, clear)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let empties = yielding(empties, 5).end();
    let failing = yielding(Asm::default(), 3)
        .with(LOAD_GLOBAL, next)
        .with(LOAD_GLOBAL, iter)
        .with(BUILD_TUPLE, 0)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let made = |code: Asm, name: u32| code.with(LOAD_NAME, name).with(CALL_FUNCTION, 0);
    let code = define(&[g, clearing, bad])
        .small(0)
        .with(BUILD_LIST, 1)
        .with(STORE_NAME, a);
    let code = method(code, a, extend, 1, |code| made(code, g));
    let code = made(code.with(LOAD_NAME, a), g)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, a);
    let code = show_all(code, print, a);
    let code = made(code.with(LOAD_NAME, tuple), g)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, b);
    let code = show_all(code, print, b);
    let code = show(code, print, |code| {
        made(code.small(2), g).binary(BinaryOp::In)
    });
    let code = made(code.with(LOAD_NAME, print), g)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .op(POP_TOP);
    let code = made(code, g)
        .with(UNPACK_SEQUENCE, 2)
        .with(STORE_NAME, x)
        .with(STORE_NAME, y);
    let code = show(code, print, |code| code.with(LOAD_NAME, x));
    let code = show(code, print, |code| code.with(LOAD_NAME, y));
    let code = method(code, a, extend, 1, |code| made(code, clearing));
    let code = show_all(code, print, a);
    let code = method(code, a, extend, 1, |code| made(code, bad));
    let children = std::vec![
        generator(g, Vec::new(), 4, two),
        generator(clearing, Vec::new(), 4, empties),
        generator(bad, Vec::new(), 4, failing),
    ];
    let image = image.build(module(0, children, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 4096,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(Error::GeneratorStopIteration));
            assert_eq!(output(vm), b"0 1 2 1 2\n1 2\nTrue\n1 2\n1\n2\n5\n");
        });
    }
}

/// ```python
/// a, *b = range(300); print(a); print(len(b))
/// *c, d = range(300); print(len(c)); print(d)
/// ```
/// More items than the value stack holds.
#[test]
fn starred_unpacking_takes_more_items_than_the_stack_holds() {
    let mut image = Image::new();
    let [a, b, c, d] = ["a", "b", "c", "d"].map(|name| image.name(name));
    let [print, range, len] = ["print", "range", "len"].map(|name| image.name(name));
    let many = |code: Asm| code.with(LOAD_NAME, range).int(300).with(CALL_FUNCTION, 1);
    let code = many(Asm::default())
        .with(UNPACK_EX, 1)
        .with(STORE_NAME, a)
        .with(STORE_NAME, b);
    let code = show(code, print, |code| code.with(LOAD_NAME, a));
    let code = show(code, print, |code| call(code, len, b));
    let code = many(code)
        .with(UNPACK_EX, 1 << 8)
        .with(STORE_NAME, c)
        .with(STORE_NAME, d);
    let code = show(code, print, |code| call(code, len, c));
    let code = show(code, print, |code| code.with(LOAD_NAME, d));
    let image = image.build(Image::module(16, code.end()));
    prints(16 * 1024, &image, "0\n299\n299\n299\n");
}

/// ```python
/// def g():
///     return 42
///     yield
///
/// def stop(x):
///     return next(g())
///
/// def h():
///     print((yield from map(stop, (1,))))
///
/// for x in h():
///     print(x)
/// next(enumerate(g()))
/// ```
#[test]
fn a_stop_iteration_keeps_its_value_through_the_iterators_of_built_ins() {
    let mut image = Image::new();
    let [g, stop, h, x] = ["g", "stop", "h", "x"].map(|name| image.name(name));
    let [print, map, next, enumerate] =
        ["print", "map", "next", "enumerate"].map(|name| image.name(name));
    let returning = Asm::default().small(42).op(RETURN_VALUE);
    let stopping = Asm::default()
        .with(LOAD_GLOBAL, next)
        .with(LOAD_GLOBAL, g)
        .with(CALL_FUNCTION, 0)
        .with(CALL_FUNCTION, 1)
        .op(RETURN_VALUE);
    let delegating = Asm::default()
        .with(LOAD_GLOBAL, print)
        .with(LOAD_GLOBAL, map)
        .with(LOAD_GLOBAL, stop)
        .small(1)
        .with(BUILD_TUPLE, 1)
        .with(CALL_FUNCTION, 2)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let code = for_loop(
        0,
        define(&[g, stop, h]),
        |code| code.with(LOAD_NAME, h).with(CALL_FUNCTION, 0),
        x,
        |code| show(code, print, |code| code.with(LOAD_NAME, x)),
    );
    let code = code
        .with(LOAD_NAME, next)
        .with(LOAD_NAME, enumerate)
        .with(LOAD_NAME, g)
        .with(CALL_FUNCTION, 0)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let children = std::vec![
        generator(g, Vec::new(), 8, returning),
        function(stop, x, stopping),
        generator(h, Vec::new(), 8, delegating),
    ];
    let image = image.build(module(0, children, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            let answer = Value::int(42).unwrap();
            assert_eq!(vm.error(), Some(Error::StopIteration(answer)));
            assert_eq!(output(vm), b"42\n");
        });
    }
}

/// ```python
/// print(range(10)[2:8:2]); print(range(10)[::-1])
/// print(len(range(10, 0, -3))); print(range(10, 0, -3).start)
/// print(range(10, 0, -3).step); print(*range(10, 0, -3)[1:])
/// ```
#[test]
fn a_range_has_a_length_attributes_and_slices() {
    let mut image = Image::new();
    let [print, range, len] = ["print", "range", "len"].map(|name| image.name(name));
    let [start, step] = ["start", "step"].map(|name| image.name(name));
    let ten = |code: Asm| code.with(LOAD_NAME, range).small(10).with(CALL_FUNCTION, 1);
    let down = |code: Asm| {
        code.with(LOAD_NAME, range)
            .small(10)
            .small(0)
            .small(-3)
            .with(CALL_FUNCTION, 3)
    };
    let code = show(Asm::default(), print, |code| {
        ten(code)
            .small(2)
            .small(8)
            .small(2)
            .with(BUILD_SLICE, 3)
            .op(LOAD_SUBSCR)
    });
    let code = show(code, print, |code| {
        ten(code)
            .op(LOAD_CONST_NONE)
            .op(LOAD_CONST_NONE)
            .small(-1)
            .with(BUILD_SLICE, 3)
            .op(LOAD_SUBSCR)
    });
    let code = show(code, print, |code| {
        down(code.with(LOAD_NAME, len)).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |code| down(code).with(LOAD_ATTR, start));
    let code = show(code, print, |code| down(code).with(LOAD_ATTR, step));
    let code = down(code.with(LOAD_NAME, print))
        .small(1)
        .op(LOAD_CONST_NONE)
        .with(BUILD_SLICE, 2)
        .op(LOAD_SUBSCR)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image,
        "range(2, 8, 2)\nrange(9, -1, -1)\n4\n10\n-3\n7 4 1\n",
    );
}

/// ```python
/// def pop(x):
///     a.pop()
///     return x
///
/// def bad(x):
///     return {}[x]
///
/// a = [1, 2, 3]
/// print(3 in map(pop, a)); print(*a)
/// a = [1, 2, 3]
/// for x in reversed(a):
///     print(x); a.pop()
/// 1 in map(bad, (1,))
/// ```
/// A `reversed` whose list has become shorter than its position raises
/// `IndexError`, as in MicroPython:
///
/// ```python
/// a = [1, 2]
/// for x in reversed(a):
///     a.clear()
/// ```
#[test]
fn in_and_reversed_over_a_container_that_changes() {
    let mut image = Image::new();
    let [pop, bad, a, x] = ["pop", "bad", "a", "x"].map(|name| image.name(name));
    let [print, map, reversed] = ["print", "map", "reversed"].map(|name| image.name(name));
    let popping = Asm::default()
        .with(LOAD_GLOBAL, a)
        .with(LOAD_METHOD, pop)
        .with(CALL_METHOD, 0)
        .op(POP_TOP)
        .load(0)
        .op(RETURN_VALUE);
    let missing = Asm::default()
        .with(BUILD_MAP, 0)
        .load(0)
        .op(LOAD_SUBSCR)
        .op(RETURN_VALUE);
    let filled = |code: Asm| {
        code.small(1)
            .small(2)
            .small(3)
            .with(BUILD_LIST, 3)
            .with(STORE_NAME, a)
    };
    let backwards = |code: Asm| {
        code.with(LOAD_NAME, reversed)
            .with(LOAD_NAME, a)
            .with(CALL_FUNCTION, 1)
    };
    let code = filled(define(&[pop, bad]));
    let code = show(code, print, |code| {
        code.small(3)
            .with(LOAD_NAME, map)
            .with(LOAD_NAME, pop)
            .with(LOAD_NAME, a)
            .with(CALL_FUNCTION, 2)
            .binary(BinaryOp::In)
    });
    let code = show_all(code, print, a);
    let code = for_loop(0, filled(code), backwards, x, |code| {
        let code = show(code, print, |code| code.with(LOAD_NAME, x));
        method(code, a, pop, 0, |code| code)
    });
    let code = code
        .small(1)
        .with(LOAD_NAME, map)
        .with(LOAD_NAME, bad)
        .small(1)
        .with(BUILD_TUPLE, 1)
        .with(CALL_FUNCTION, 2)
        .binary(BinaryOp::In)
        .op(POP_TOP);
    let children = std::vec![function(pop, x, popping), function(bad, x, missing)];
    let image = image.build(module(0, children, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::Key(Value::int(1).unwrap())));
        assert_eq!(output(vm), b"False\n1\n3\n2\n1\n");
    });

    let mut image = Image::new();
    let [a, x, reversed, clear] = ["a", "x", "reversed", "clear"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .with(BUILD_LIST, 2)
        .with(STORE_NAME, a);
    let code = for_loop(
        0,
        code,
        |code| {
            code.with(LOAD_NAME, reversed)
                .with(LOAD_NAME, a)
                .with(CALL_FUNCTION, 1)
        },
        x,
        |code| method(code, a, clear, 0, |code| code),
    );
    let image = image.build(Image::module(16, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::IndexRange(names::LIST)));
    });
}

/// `a = [0] * 16` and then this many times `a.pop()`. A list gives half of its
/// room back when it is three quarters empty, and not when it is half empty.
#[test]
fn a_list_shrinks_when_three_quarters_are_empty() {
    for (pops, room) in [(8, 16), (11, 16), (12, 8)] {
        let mut image = Image::new();
        let [a, pop] = ["a", "pop"].map(|name| image.name(name));
        let mut code = Asm::default()
            .small(0)
            .with(BUILD_LIST, 1)
            .int(16)
            .binary(BinaryOp::Multiply)
            .with(STORE_NAME, a);
        for _ in 0..pops {
            code = method(code, a, pop, 0, |code| code);
        }
        let image = image.build(Image::module(16, code.end()));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let globals = vm.globals;
            let a = vm.global(globals, "a").unwrap();
            let block = crate::list::items(&vm.heap, a).unwrap();
            assert_eq!(vm.heap.values(block).unwrap().len(), room, "{pops} pops");
        });
    }
}

/// ```python
/// def bare(x):
///     raise StopIteration
///
/// def five(x):
///     raise StopIteration(5)
///
/// def h(f):
///     print((yield from map(f, (1,))))
///
/// for x in h(bare):
///     print(x)
/// for x in h(five):
///     print(x)
/// ```
#[test]
fn yield_from_takes_the_value_of_a_raised_stop_iteration() {
    let mut image = Image::new();
    let [bare, five, h, x, f] = ["bare", "five", "h", "x", "f"].map(|name| image.name(name));
    let [print, map, stop] = ["print", "map", "StopIteration"].map(|name| image.name(name));
    let raising = Asm::default().with(LOAD_GLOBAL, stop).op(RAISE_OBJ);
    let with_value = Asm::default()
        .with(LOAD_GLOBAL, stop)
        .small(5)
        .with(CALL_FUNCTION, 1)
        .op(RAISE_OBJ);
    let delegating = Asm::default()
        .with(LOAD_GLOBAL, print)
        .with(LOAD_GLOBAL, map)
        .load(0)
        .small(1)
        .with(BUILD_TUPLE, 1)
        .with(CALL_FUNCTION, 2)
        .op(GET_ITER)
        .op(LOAD_CONST_NONE)
        .op(YIELD_FROM)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let code = [(0, bare), (2, five)].into_iter().fold(
        define(&[bare, five, h]),
        |code, (at, function)| {
            for_loop(
                at,
                code,
                |code| {
                    code.with(LOAD_NAME, h)
                        .with(LOAD_NAME, function)
                        .with(CALL_FUNCTION, 1)
                },
                x,
                |code| show(code, print, |code| code.with(LOAD_NAME, x)),
            )
        },
    );
    let children = std::vec![
        function(bare, x, raising),
        function(five, x, with_value),
        generator(h, std::vec![f], 8, delegating),
    ];
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "None\n5\n");
}

/// `print(*range(300))`: the arguments do not fit the value stack, which is an
/// error and does not cut them off.
#[test]
fn a_star_argument_with_too_many_items_is_not_cut_off() {
    let mut image = Image::new();
    let [print, range] = ["print", "range"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, range)
        .int(300)
        .with(CALL_FUNCTION, 1)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(16, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::Recursion));
        assert_eq!(output(vm), b"");
    });
}

/// The steps that a program takes.
fn steps(source: &str) -> usize {
    let image = super::unwrap_tests::compile(source);
    let mut steps = 0;
    super::testing::run_with(
        super::testing::Room {
            arena: 256 * 1024,
            ..super::testing::Room::default()
        },
        &image,
        |vm| {
            while vm.run(1) == crate::Status::Spent {
                steps += 1;
            }
        },
        |_, status| assert_eq!(status, crate::Status::Finished, "{source}"),
    );
    steps
}

/// A walk passes over 1,024 deleted entries in a step, in a `for` loop, in a
/// built-in and in `yield from`, and in views and sets.
#[test]
fn a_walk_passes_over_deleted_entries_in_several_steps() {
    const SPARSE: &str = "d = {}
for i in range(5000):
    d[i] = i
s = set(d)
for i in range(4998):
    del d[i]
    s.remove(i)
e = {4998: 4998, 4999: 4999}
def g(a):
    yield from a
";
    for walk in [
        "for k in X:\n    pass",
        "list(X.items())",
        "max(X.values())",
        "list(g(X))",
        "for k in set(()) if 0 else X:\n    pass",
    ] {
        let [sparse, small] = ["d", "e"].map(|name| {
            let walk = walk.replace('X', name);
            steps(&std::format!("{SPARSE}{walk}\n"))
        });
        assert!(sparse >= small + 4, "{walk}: {small} {sparse}");
    }
    let [sparse, small] = ["s", "e"].map(|name| steps(&std::format!("{SPARSE}list({name})\n")));
    assert!(sparse >= small + 4, "set: {small} {sparse}");
}

/// `**` of a dictionary or of a view with many deleted keys walks it in steps.
#[test]
fn keywords_of_a_sparse_dictionary_are_collected_in_several_steps() {
    const SPARSE: &str = "d = {}
for i in range(5000):
    d['k%d' % i] = i
for i in range(4998):
    del d['k%d' % i]
e = {'k4998': 4998, 'k4999': 4999}
def f(**k):
    assert len(k) == 2
class M:
    def __init__(self, d):
        self.d = d
    def keys(self):
        return self.d.keys()
    def __getitem__(self, k):
        return 0
";
    for given in ["X", "M(X)"] {
        let [sparse, small] = ["d", "e"].map(|name| {
            let given = given.replace('X', name);
            steps(&std::format!("{SPARSE}f(**{given})\n"))
        });
        assert!(sparse >= small + 4, "{given}: {small} {sparse}");
    }
}
