extern crate std;

use std::vec::Vec;

use super::testing::{Asm, Func, Image, Output, Room, run};
use super::*;
use crate::BinaryOp;
use crate::code::{DEFKWARGS, VARARGS, VARKEYWORDS};
use crate::opcode::*;

fn output(vm: &mut Vm<'_>) -> Vec<u8> {
    let host = vm.host.as_any().downcast_mut::<Output>().unwrap();
    host.0.clone()
}

/// Runs the image with all the fuel at once and with one unit at a time, and
/// expects this output.
fn prints(arena: usize, image: &[u8], expected: &str) {
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena,
            fuel,
            ..Room::default()
        };
        run(room, image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), expected.as_bytes(), "fuel {fuel}");
        });
    }
}

fn module(children: Vec<Func>, code: Asm) -> Func {
    let mut module = Image::module(16, code);
    module.children = children;
    module
}

/// ```python
/// print(-5, "a", None, True)
/// print()
/// l = []
/// l.append(1)
/// m = l.append
/// m(2)
/// print(len(l))
/// ```
#[test]
fn built_in_functions_and_methods() {
    let mut image = Image::new();
    let [print, len, a, l, m, append] =
        ["print", "len", "a", "l", "m", "append"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, print)
        .int(-5)
        .with(LOAD_CONST_STRING, a)
        .op(LOAD_CONST_NONE)
        .op(LOAD_CONST_TRUE)
        .with(CALL_FUNCTION, 4)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(CALL_FUNCTION, 0)
        .op(POP_TOP)
        .with(BUILD_LIST, 0)
        .with(STORE_NAME, l)
        .with(LOAD_NAME, l)
        .with(LOAD_METHOD, append)
        .small(1)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, l)
        .with(LOAD_ATTR, append)
        .with(STORE_NAME, m)
        .with(LOAD_NAME, m)
        .small(2)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, len)
        .with(LOAD_NAME, l)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let image = image.build(module(Vec::new(), code));
    prints(16 * 1024, &image, "-5 a None True\n\n2\n");
}

/// ```python
/// def f(a, b=2, *c, d, e=5, **g):
///     print(a, b, len(c), d, e, len(g))
///
/// f(1, d=4)
/// f(1, 3, 6, 7, d=4, e=8, z=9)
/// f(*(1, 3), **{"d": 4})
/// print(f.__name__)
/// ```
#[test]
fn every_kind_of_argument_reaches_its_local() {
    let mut image = Image::new();
    let [f, a, b, d, e, z, print, len, dunder] =
        ["f", "a", "b", "d", "e", "z", "print", "len", "__name__"].map(|name| image.name(name));
    let body = Asm::default()
        .with(LOAD_GLOBAL, print)
        .load(0)
        .load(1)
        .with(LOAD_GLOBAL, len)
        .load(4)
        .with(CALL_FUNCTION, 1)
        .load(2)
        .load(3)
        .with(LOAD_GLOBAL, len)
        .load(5)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 6)
        .op(POP_TOP)
        .end();
    let function = Func {
        name: f,
        n_state: 16,
        flags: u32::from(VARARGS | VARKEYWORDS | DEFKWARGS),
        params: std::vec![a, b, d, e],
        kwonly: 2,
        defaults: 1,
        code: body,
        ..Func::default()
    };
    let code = Asm::default()
        .small(2)
        .with(BUILD_TUPLE, 1)
        .with(BUILD_MAP, 1)
        .small(5)
        .with(LOAD_CONST_STRING, e)
        .op(STORE_MAP)
        .with(MAKE_FUNCTION_DEFARGS, 0)
        .with(STORE_NAME, f)
        // One positional argument and one keyword pair.
        .with(LOAD_NAME, f)
        .small(1)
        .with(LOAD_CONST_STRING, d)
        .small(4)
        .with(CALL_FUNCTION, 1 | 1 << 8)
        .op(POP_TOP)
        // Four positional arguments and three keyword pairs.
        .with(LOAD_NAME, f)
        .small(1)
        .small(3)
        .small(6)
        .small(7)
        .with(LOAD_CONST_STRING, d)
        .small(4)
        .with(LOAD_CONST_STRING, e)
        .small(8)
        .with(LOAD_CONST_STRING, z)
        .small(9)
        .with(CALL_FUNCTION, 4 | 3 << 8)
        .op(POP_TOP)
        // The tuple is starred, so bit 0 of the bitmap is set.
        .with(LOAD_NAME, f)
        .small(1)
        .small(3)
        .with(BUILD_TUPLE, 2)
        .op(LOAD_NULL)
        .with(BUILD_MAP, 1)
        .small(4)
        .with(LOAD_CONST_STRING, d)
        .op(STORE_MAP)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1 | 1 << 8)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, f)
        .with(LOAD_ATTR, dunder)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let image = image.build(module(std::vec![function], code));
    prints(
        16 * 1024,
        &image,
        "1 2 0 4 5 0\n1 3 2 4 8 1\n1 3 0 4 5 0\nf\n",
    );
}

/// ```python
/// def outer(x):
///     def inner(y):
///         return x + y
///     return inner
///
/// print(outer(10)(5))
/// ```
#[test]
fn a_closure_passes_its_cells_first() {
    let mut image = Image::new();
    let [outer, inner, x, y, print] =
        ["outer", "inner", "x", "y", "print"].map(|name| image.name(name));
    let inner = Func {
        name: inner,
        n_state: 4,
        params: std::vec![x, y],
        code: Asm::default()
            .with(LOAD_DEREF, 0)
            .load(1)
            .binary(BinaryOp::Add)
            .op(RETURN_VALUE),
        ..Func::default()
    };
    let function = Func {
        name: outer,
        n_state: 4,
        params: std::vec![x],
        cells: std::vec![0],
        code: Asm::default()
            .load(0)
            .with(MAKE_CLOSURE, 0)
            // One value is closed over.
            .op(1)
            .store(1)
            .load(1)
            .op(RETURN_VALUE),
        children: std::vec![inner],
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, outer)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, outer)
        .small(10)
        .with(CALL_FUNCTION, 1)
        .small(5)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let image = image.build(module(std::vec![function], code));
    prints(16 * 1024, &image, "15\n");
}

/// ```python
/// def h(*a):
///     return len(a)
///
/// s = 0
/// i = 1000
/// while i:
///     s += h(1, 2, 3)
///     i -= 1
/// print(s)
/// ```
#[test]
fn calls_go_on_after_collections() {
    let mut image = Image::new();
    let [h, s, i, print, len] = ["h", "s", "i", "print", "len"].map(|name| image.name(name));
    let function = Func {
        name: h,
        n_state: 3,
        flags: u32::from(VARARGS),
        code: Asm::default()
            .with(LOAD_GLOBAL, len)
            .load(0)
            .with(CALL_FUNCTION, 1)
            .op(RETURN_VALUE),
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, h)
        .small(0)
        .with(STORE_NAME, s)
        .int(1000)
        .with(STORE_NAME, i)
        .label(0)
        .with(LOAD_NAME, i)
        .jump(POP_JUMP_IF_FALSE, 1)
        .with(LOAD_NAME, s)
        .with(LOAD_NAME, h)
        .small(1)
        .small(2)
        .small(3)
        .with(CALL_FUNCTION, 3)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, s)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::InplaceSubtract)
        .with(STORE_NAME, i)
        .jump(JUMP, 0)
        .label(1)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, s)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let image = image.build(module(std::vec![function], code));
    prints(2048, &image, "3000\n");
}

/// ```python
/// def f(a, b):
///     pass
///
/// def k(*, x):
///     pass
///
/// def r():
///     return r()
/// ```
#[test]
fn a_wrong_call_fails_with_its_error() {
    let mut image = Image::new();
    let [f, k, r, a, b, x, z, len] =
        ["f", "k", "r", "a", "b", "x", "z", "len"].map(|name| image.name(name));
    let call = |name: u32, code: fn(Asm, [u32; 3]) -> Asm| (name, code);
    // What goes on the stack after the callee, and the call.
    type Arguments = fn(Asm, [u32; 3]) -> Asm;
    type Expected = fn(&Vm<'_>, Error) -> bool;
    let cases: [((u32, Arguments), Expected); 10] = [
        (call(f, |c, _| c.small(1).with(CALL_FUNCTION, 1)), |_, e| {
            matches!(
                e,
                Error::ArgumentCount {
                    expected: 2,
                    given: 1
                }
            )
        }),
        (
            call(f, |c, _| {
                c.small(1).small(2).small(3).with(CALL_FUNCTION, 3)
            }),
            |_, e| {
                matches!(
                    e,
                    Error::ArgumentCount {
                        expected: 2,
                        given: 3
                    }
                )
            },
        ),
        (
            call(f, |c, [a, _, _]| {
                c.small(1)
                    .small(2)
                    .with(LOAD_CONST_STRING, a)
                    .small(3)
                    .with(CALL_FUNCTION, 2 | 1 << 8)
            }),
            |vm, e| matches!(e, Error::MultipleValues(n) if vm.text(n) == b"a"),
        ),
        (
            call(f, |c, [_, _, z]| {
                c.small(1)
                    .with(LOAD_CONST_STRING, z)
                    .small(2)
                    .with(CALL_FUNCTION, 1 | 1 << 8)
            }),
            |vm, e| matches!(e, Error::UnexpectedKeyword(n) if vm.text(n) == b"z"),
        ),
        (
            call(f, |c, [_, b, _]| {
                c.with(LOAD_CONST_STRING, b)
                    .small(1)
                    .with(CALL_FUNCTION, 1 << 8)
            }),
            |_, e| matches!(e, Error::MissingPositional(0)),
        ),
        (call(k, |c, _| c.with(CALL_FUNCTION, 0)), |_, e| {
            matches!(e, Error::MissingKeywordOnly)
        }),
        (call(r, |c, _| c.with(CALL_FUNCTION, 0)), |_, e| {
            matches!(e, Error::Recursion)
        }),
        (call(len, |c, _| c.with(CALL_FUNCTION, 0)), |_, e| {
            matches!(
                e,
                Error::ArgumentCount {
                    expected: 1,
                    given: 0
                }
            )
        }),
        (
            call(len, |c, [a, _, _]| {
                c.with(LOAD_CONST_STRING, a)
                    .small(1)
                    .with(CALL_FUNCTION, 1 << 8)
            }),
            |_, e| matches!(e, Error::NoKeywords),
        ),
        (
            // The number 1 in front of the call takes the place of `len`.
            call(len, |c, _| c.op(POP_TOP).small(1).with(CALL_FUNCTION, 0)),
            |vm, e| matches!(e, Error::NotCallable(n) if vm.text(n) == b"int"),
        ),
    ];
    for (at, ((name, arguments), expected)) in cases.into_iter().enumerate() {
        let function = |name, params, kwonly, code| Func {
            name,
            n_state: 3,
            params,
            kwonly,
            code,
            ..Func::default()
        };
        let again = Asm::default()
            .with(LOAD_GLOBAL, r)
            .with(CALL_FUNCTION, 0)
            .op(RETURN_VALUE);
        let children = std::vec![
            function(f, std::vec![a, b], 0, Asm::default().end()),
            function(k, std::vec![x], 1, Asm::default().end()),
            function(r, Vec::new(), 0, again),
        ];
        let code = Asm::default()
            .with(MAKE_FUNCTION, 0)
            .with(STORE_NAME, f)
            .with(MAKE_FUNCTION, 1)
            .with(STORE_NAME, k)
            .with(MAKE_FUNCTION, 2)
            .with(STORE_NAME, r)
            .with(LOAD_NAME, name);
        let code = arguments(code, [a, b, z]).op(POP_TOP).end();
        let image = image.build(module(children, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "case {at}");
            let error = vm.error().unwrap();
            assert!(expected(vm, error), "case {at}: {error:?}");
        });
    }
}

/// ```python
/// def outer(x):
///     def inner(y=2):
///         return x + y
///     return inner
///
/// f = outer(10)
/// print(f(), f(*[5]), f.__name__)
/// ```
#[test]
fn a_closure_has_defaults_and_the_name_of_its_function() {
    let mut image = Image::new();
    let [outer, inner, x, y, f, print, dunder] =
        ["outer", "inner", "x", "y", "f", "print", "__name__"].map(|name| image.name(name));
    let inner = Func {
        name: inner,
        n_state: 4,
        params: std::vec![x, y],
        defaults: 1,
        code: Asm::default()
            .with(LOAD_DEREF, 0)
            .load(1)
            .binary(BinaryOp::Add)
            .op(RETURN_VALUE),
        ..Func::default()
    };
    let function = Func {
        name: outer,
        n_state: 8,
        params: std::vec![x],
        cells: std::vec![0],
        code: Asm::default()
            .small(2)
            .with(BUILD_TUPLE, 1)
            .op(LOAD_NULL)
            .load(0)
            .with(MAKE_CLOSURE_DEFARGS, 0)
            .op(1)
            .store(1)
            .load(1)
            .op(RETURN_VALUE),
        children: std::vec![inner],
        ..Func::default()
    };
    let code = Asm::default()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, outer)
        .with(LOAD_NAME, outer)
        .small(10)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 0)
        // The list is starred, so bit 0 of the bitmap is set.
        .with(LOAD_NAME, f)
        .small(5)
        .with(BUILD_LIST, 1)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .with(LOAD_NAME, f)
        .with(LOAD_ATTR, dunder)
        .with(CALL_FUNCTION, 3)
        .op(POP_TOP)
        .end();
    let image = image.build(module(std::vec![function], code));
    prints(16 * 1024, &image, "12 15 inner\n");
}

/// ```python
/// def m(*, x, y=1):
///     pass
///
/// def f(a):
///     pass
///
/// m()
/// f(**{1: 2})
/// list.append(1, 2)
/// print(x=1)
/// print(file="x")
/// ```
#[test]
fn keywords_and_receivers_that_do_not_fit_fail() {
    let mut image = Image::new();
    let [m, f, a, x, y, list, append, print, file] =
        ["m", "f", "a", "x", "y", "list", "append", "print", "file"].map(|name| image.name(name));
    type Arguments = fn(Asm, [u32; 9]) -> Asm;
    type Expected = fn(&Vm<'_>, Error) -> bool;
    let cases: [(Arguments, Expected); 5] = [
        (
            |c, [m, ..]| c.with(LOAD_NAME, m).with(CALL_FUNCTION, 0),
            |vm, e| matches!(e, Error::MissingKeyword(n) if vm.text(n) == b"x"),
        ),
        (
            |c, [_, f, ..]| {
                c.with(LOAD_NAME, f)
                    .op(LOAD_NULL)
                    .with(BUILD_MAP, 1)
                    .small(2)
                    .small(1)
                    .op(STORE_MAP)
                    .small(0)
                    .with(CALL_FUNCTION_VAR_KW, 1 << 8)
            },
            |vm, e| matches!(e, Error::KeywordNotStr(n) if vm.text(n) == b"int"),
        ),
        (
            |c, [_, _, _, _, _, list, append, _, _]| {
                c.with(LOAD_NAME, list)
                    .with(LOAD_ATTR, append)
                    .small(1)
                    .small(2)
                    .with(CALL_FUNCTION, 2)
            },
            |_, e| matches!(e, Error::WrongArgumentType),
        ),
        (
            |c, [_, _, _, x, _, _, _, print, _]| {
                c.with(LOAD_NAME, print)
                    .with(LOAD_CONST_STRING, x)
                    .small(1)
                    .with(CALL_FUNCTION, 1 << 8)
            },
            |_, e| matches!(e, Error::ExtraKeywords),
        ),
        (
            |c, [_, _, _, x, _, _, _, print, file]| {
                c.with(LOAD_NAME, print)
                    .with(LOAD_CONST_STRING, file)
                    .with(LOAD_CONST_STRING, x)
                    .with(CALL_FUNCTION, 1 << 8)
            },
            |_, e| matches!(e, Error::NotImplemented(crate::Later::Rs13)),
        ),
    ];
    for (at, (arguments, expected)) in cases.into_iter().enumerate() {
        let keyword_only = Func {
            name: m,
            n_state: 3,
            flags: u32::from(DEFKWARGS),
            params: std::vec![x, y],
            kwonly: 2,
            code: Asm::default().end(),
            ..Func::default()
        };
        let one = Func {
            name: f,
            n_state: 3,
            params: std::vec![a],
            code: Asm::default().end(),
            ..Func::default()
        };
        let code = Asm::default()
            .op(LOAD_NULL)
            .with(BUILD_MAP, 1)
            .small(1)
            .with(LOAD_CONST_STRING, y)
            .op(STORE_MAP)
            .with(MAKE_FUNCTION_DEFARGS, 0)
            .with(STORE_NAME, m)
            .with(MAKE_FUNCTION, 1)
            .with(STORE_NAME, f);
        let code = arguments(code, [m, f, a, x, y, list, append, print, file])
            .op(POP_TOP)
            .end();
        let image = image.build(module(std::vec![keyword_only, one], code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "case {at}");
            let error = vm.error().unwrap();
            assert!(expected(vm, error), "case {at}: {error:?}");
        });
    }
}

/// Operands that no compiler leaves for these instructions.
#[test]
fn hostile_operands_of_functions_and_calls_are_corrupt() {
    let mut image = Image::new();
    let [g, a, print] = ["g", "a", "print"].map(|name| image.name(name));
    let child = |params: Vec<u32>, kwonly, defaults, flags: u8| Func {
        name: g,
        n_state: 3,
        flags: u32::from(flags),
        params,
        kwonly,
        defaults,
        code: Asm::default().end(),
        ..Func::default()
    };
    let cases = [
        // A tuple of defaults for a function without any.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default()
                .small(1)
                .with(BUILD_TUPLE, 1)
                .op(LOAD_NULL)
                .with(MAKE_FUNCTION_DEFARGS, 0),
        ),
        // Defaults that are no tuple.
        (
            child(std::vec![a], 0, 1, 0),
            Asm::default()
                .small(1)
                .op(LOAD_NULL)
                .with(MAKE_FUNCTION_DEFARGS, 0),
        ),
        // Missing defaults.
        (
            child(std::vec![a], 0, 1, 0),
            Asm::default().with(MAKE_FUNCTION, 0),
        ),
        // Keyword defaults that are no dictionary.
        (
            child(std::vec![a], 1, 0, DEFKWARGS),
            Asm::default()
                .op(LOAD_NULL)
                .small(1)
                .with(MAKE_FUNCTION_DEFARGS, 0),
        ),
        // More closed-over values than parameters.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default().small(1).with(MAKE_CLOSURE, 0).op(1),
        ),
        // More arguments than there are operands.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default().with(LOAD_NAME, print).with(CALL_FUNCTION, 3),
        ),
        // A `NULL` argument.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default()
                .with(LOAD_NAME, print)
                .op(LOAD_NULL)
                .with(CALL_FUNCTION, 1),
        ),
        // A `NULL` key outside a `*_VAR_KW` call.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default()
                .with(LOAD_NAME, print)
                .op(LOAD_NULL)
                .small(1)
                .with(CALL_FUNCTION, 1 << 8),
        ),
        // A bitmap that is no small integer.
        (
            child(Vec::new(), 0, 0, 0),
            Asm::default()
                .with(LOAD_NAME, print)
                .op(LOAD_CONST_NONE)
                .with(CALL_FUNCTION_VAR_KW, 0),
        ),
    ];
    for (at, (child, code)) in cases.into_iter().enumerate() {
        let image = image.build(module(std::vec![child], code.op(POP_TOP).end()));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Corrupt, "case {at}: {:?}", vm.error());
        });
    }
}
