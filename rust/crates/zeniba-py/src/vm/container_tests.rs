extern crate std;

use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::{define, for_loop, module};
use super::stepped_tests::show;
use super::testing::{Asm, Func, Image, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;
use crate::{Error, names};

/// An operator and the code of its two operands.
type Compared = (BinaryOp, fn(Asm) -> Asm, fn(Asm) -> Asm);

fn a() -> Asm {
    Asm::default()
}

/// A list of small numbers.
pub(super) fn list(code: Asm, items: &[i32]) -> Asm {
    let code = items.iter().fold(code, |code, &n| code.int(n));
    code.with(BUILD_LIST, items.len() as u32)
}

pub(super) fn tuple(code: Asm, items: &[i32]) -> Asm {
    let code = items.iter().fold(code, |code, &n| code.int(n));
    code.with(BUILD_TUPLE, items.len() as u32)
}

/// `print(left op right)`.
fn compared(
    code: Asm,
    print: u32,
    op: BinaryOp,
    left: impl FnOnce(Asm) -> Asm,
    right: impl FnOnce(Asm) -> Asm,
) -> Asm {
    show(code, print, |code| right(left(code)).binary(op))
}

/// `object.method(args)`, which leaves what it gives.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
}

/// Each code ends in its error, also with one unit of fuel at a time.
pub(super) fn fails(image: &mut Image, cases: Vec<(Asm, Error)>) {
    for (code, error) in cases {
        let image = image.build(Image::module(16, code.op(POP_TOP).end()));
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
/// print([1, 2] == [1, 2]); print([1, 2] == [1, 3]); print([1] != [1, 2])
/// print((1, [2]) == (1, [2])); print([1] == (1,))
/// print([1, 2] < [1, 3]); print([1, 2] < [1]); print([1] <= [1])
/// print((2,) > (1, 9)); print([[1], [2]] >= [[1], [3]])
/// print({1: [2]} == {1: [2]}); print({1: 2} == {1: 3})
/// print({(1,): [2]} == {(1,): [2]}); print({1, (2,)} != {(2,), 1})
/// a = []; a.append(a); print(a == a)
/// ```
#[test]
fn containers_compare_item_by_item() {
    let mut image = Image::new();
    let [print, v, append] = ["print", "a", "append"].map(|name| image.name(name));
    let map = |code: Asm, key: fn(Asm) -> Asm, value: fn(Asm) -> Asm| {
        key(value(code.with(BUILD_MAP, 1))).op(STORE_MAP)
    };
    let one = |code: Asm| code.small(1);
    let one_tuple = |code: Asm| tuple(code, &[1]);
    let two_list = |code: Asm| list(code, &[2]);
    let mut code = a();
    let pairs: [Compared; 10] = [
        (BinaryOp::Equal, |c| list(c, &[1, 2]), |c| list(c, &[1, 2])),
        (BinaryOp::Equal, |c| list(c, &[1, 2]), |c| list(c, &[1, 3])),
        (BinaryOp::NotEqual, |c| list(c, &[1]), |c| list(c, &[1, 2])),
        (
            BinaryOp::Equal,
            |c| list(c.small(1), &[2]).with(BUILD_TUPLE, 2),
            |c| list(c.small(1), &[2]).with(BUILD_TUPLE, 2),
        ),
        (BinaryOp::Equal, |c| list(c, &[1]), |c| tuple(c, &[1])),
        (BinaryOp::Less, |c| list(c, &[1, 2]), |c| list(c, &[1, 3])),
        (BinaryOp::Less, |c| list(c, &[1, 2]), |c| list(c, &[1])),
        (BinaryOp::LessEqual, |c| list(c, &[1]), |c| list(c, &[1])),
        (BinaryOp::More, |c| tuple(c, &[2]), |c| tuple(c, &[1, 9])),
        (
            BinaryOp::MoreEqual,
            |c| list(list(c, &[1]), &[2]).with(BUILD_LIST, 2),
            |c| list(list(c, &[1]), &[3]).with(BUILD_LIST, 2),
        ),
    ];
    for (op, left, right) in pairs {
        code = compared(code, print, op, left, right);
    }
    let code = compared(
        code,
        print,
        BinaryOp::Equal,
        |c| map(c, one, two_list),
        |c| map(c, one, two_list),
    );
    let code = compared(
        code,
        print,
        BinaryOp::Equal,
        |c| map(c, one, |c| c.small(2)),
        |c| map(c, one, |c| c.small(3)),
    );
    let code = compared(
        code,
        print,
        BinaryOp::Equal,
        |c| map(c, one_tuple, two_list),
        |c| map(c, one_tuple, two_list),
    );
    let code = compared(
        code,
        print,
        BinaryOp::NotEqual,
        |c| tuple(c.small(1), &[2]).with(BUILD_SET, 2),
        |c| tuple(c, &[2]).small(1).with(BUILD_SET, 2),
    );
    let code = code.with(BUILD_LIST, 0).with(STORE_NAME, v);
    let code = method(code, v, append, 1, |c| c.with(LOAD_NAME, v)).op(POP_TOP);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, v)
            .with(LOAD_NAME, v)
            .binary(BinaryOp::Equal)
    });
    let image = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image,
        "True\nFalse\nTrue\nTrue\nFalse\nTrue\nFalse\nTrue\nTrue\nFalse\n\
         True\nFalse\nTrue\nFalse\nTrue\n",
    );
}

/// Two lists that hold themselves run out of frames, and items without an
/// order are named as MicroPython names them.
#[test]
fn comparisons_end_in_their_errors() {
    let mut image = Image::new();
    let [v, w, append] = ["a", "b", "append"].map(|name| image.name(name));
    let own = |code: Asm, name: u32| {
        let code = code.with(BUILD_LIST, 0).with(STORE_NAME, name);
        method(code, name, append, 1, |c| c.with(LOAD_NAME, name)).op(POP_TOP)
    };
    let both = |op| {
        own(own(a(), v), w)
            .with(LOAD_NAME, v)
            .with(LOAD_NAME, w)
            .binary(op)
    };
    let cases = std::vec![
        (both(BinaryOp::Equal), Error::Recursion),
        (both(BinaryOp::Less), Error::Recursion),
        (
            list(a().op(LOAD_CONST_NONE).with(BUILD_LIST, 1), &[1]).binary(BinaryOp::More),
            Error::UnsupportedBinary {
                op: BinaryOp::More,
                left: names::NONE_TYPE,
                right: names::INT,
            },
        ),
    ];
    fails(&mut image, cases);
}

/// ```python
/// a = [1, 2, 3, 2, (1,)]
/// print(a.count(2)); print(a.index(2)); print(a.index(2, 2))
/// print((1, 2, 1).count(1)); print((5, 6).index(6))
/// print((1,) in a); print([9] in a); a.remove(2); print(a)
/// ```
#[test]
fn a_sequence_is_searched_by_equality() {
    let mut image = Image::new();
    let [print, v] = ["print", "a"].map(|name| image.name(name));
    let [count, index, remove] = ["count", "index", "remove"].map(|name| image.name(name));
    let code = tuple(a().small(1).small(2).small(3).small(2), &[1])
        .with(BUILD_LIST, 5)
        .with(STORE_NAME, v);
    let code = show(code, print, |c| method(c, v, count, 1, |c| c.small(2)));
    let code = show(code, print, |c| method(c, v, index, 1, |c| c.small(2)));
    let code = show(code, print, |c| {
        method(c, v, index, 2, |c| c.small(2).small(2))
    });
    let code = show(code, print, |c| {
        tuple(c, &[1, 2, 1])
            .with(LOAD_METHOD, count)
            .small(1)
            .with(CALL_METHOD, 1)
    });
    let code = show(code, print, |c| {
        tuple(c, &[5, 6])
            .with(LOAD_METHOD, index)
            .small(6)
            .with(CALL_METHOD, 1)
    });
    let code = show(code, print, |c| {
        tuple(c, &[1]).with(LOAD_NAME, v).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        list(c, &[9]).with(LOAD_NAME, v).binary(BinaryOp::In)
    });
    let code = method(code, v, remove, 1, |c| c.small(2)).op(POP_TOP);
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let image_of = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image_of,
        "2\n1\n3\n2\n1\nTrue\nFalse\n[1, 3, 2, (1,)]\n",
    );
    let empty = |name, args: fn(Asm) -> Asm, count| {
        args(list(a(), &[1, 2]).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
    };
    fails(
        &mut image,
        std::vec![
            (empty(index, |c| c.small(9), 1), Error::NotInSequence),
            (empty(remove, |c| c.small(9), 1), Error::NotInSequence),
            (
                empty(index, |c| c.small(1).small(1), 2),
                Error::NotInSequence
            ),
        ],
    );
}

/// ```python
/// d = {}
/// d[(1, 2)] = 3; print(d[(1, 2.0)]); d[(1, 2)] = 4; print(len(d))
/// print((1, 2) in d); print((2, 1) in d); del d[(1, 2)]; print(len(d))
/// s = {(1, (2, 3)), (1, (2, 3))}; print(len(s)); print((1, (2, 3)) in s)
/// for i in range(20): d[(i,)] = i
/// print(len(d)); print(d[(7,)])
/// ```
#[test]
fn tuples_are_keys() {
    let mut image = Image::new();
    let [print, d, s, i] = ["print", "d", "s", "i"].map(|name| image.name(name));
    let [len, range, float, two] = ["len", "range", "float", "2.0"].map(|name| image.name(name));
    let key = |c| tuple(c, &[1, 2]);
    let length =
        |code: Asm, name: u32| show(code, print, |c| super::stepped_tests::call(c, len, name));
    let code = a().with(BUILD_MAP, 0).with(STORE_NAME, d);
    let code = key(code.small(3).with(LOAD_NAME, d)).op(STORE_SUBSCR);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, d)
            .small(1)
            .with(LOAD_NAME, float)
            .with(LOAD_CONST_STRING, two)
            .with(CALL_FUNCTION, 1)
            .with(BUILD_TUPLE, 2)
            .op(LOAD_SUBSCR)
    });
    let code = key(code.small(4).with(LOAD_NAME, d)).op(STORE_SUBSCR);
    let code = length(code, d);
    let code = show(code, print, |c| {
        key(c).with(LOAD_NAME, d).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        tuple(c, &[2, 1]).with(LOAD_NAME, d).binary(BinaryOp::In)
    });
    let code = key(code.op(LOAD_NULL).with(LOAD_NAME, d)).op(STORE_SUBSCR);
    let code = length(code, d);
    let nested = |c: Asm| tuple(c.small(1), &[2, 3]).with(BUILD_TUPLE, 2);
    let code = nested(nested(code)).with(BUILD_SET, 2).with(STORE_NAME, s);
    let code = length(code, s);
    let code = show(code, print, |c| {
        nested(c).with(LOAD_NAME, s).binary(BinaryOp::In)
    });
    let code = super::generator_tests::for_loop(
        0,
        code,
        |c| c.with(LOAD_NAME, range).small(20).with(CALL_FUNCTION, 1),
        i,
        |c| {
            c.with(LOAD_NAME, i)
                .with(LOAD_NAME, d)
                .with(LOAD_NAME, i)
                .with(BUILD_TUPLE, 1)
                .op(STORE_SUBSCR)
        },
    );
    let code = length(code, d);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, d)
            .small(7)
            .with(BUILD_TUPLE, 1)
            .op(LOAD_SUBSCR)
    });
    let image_of = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image_of,
        "3\n1\nTrue\nFalse\n0\n1\nTrue\n20\n7\n",
    );
    fails(
        &mut image,
        std::vec![(
            list(a().with(BUILD_MAP, 0).small(1), &[2])
                .with(BUILD_TUPLE, 2)
                .op(LOAD_SUBSCR),
            Error::Unhashable(names::LIST),
        )],
    );
}

/// ```python
/// print([1, 'x', 'y', None, True, 1.5])
/// print(()); print((1,)); print((1, 2)); print([]); print({})
/// print({1: [2, (3,)]}); print({1}); print({*()})
/// print(range(3)); print(range(1, 10, 2))
/// print([ValueError(1), ValueError()])
/// print(ValueError([1, 2])); print(ValueError([1], 2))
/// print(repr(['ab'])); print(str((1,))); print(str(ValueError([1])))
/// print([1 << 100])
/// print('a', [1], sep='-')
/// ```
#[test]
fn containers_are_written_as_micropython_writes_them() {
    let mut image = Image::new();
    let [print, value_error, repr, str_name] =
        ["print", "ValueError", "repr", "str"].map(|name| image.name(name));
    let [range, x, y, ab, letter] = ["range", "x", "y", "ab", "a"].map(|name| image.name(name));
    let [float, half, sep, dash] = ["float", "1.5", "sep", "-"].map(|name| image.name(name));
    let code = show(a(), print, |c| {
        c.small(1)
            .with(LOAD_CONST_STRING, x)
            .with(LOAD_CONST_STRING, y)
            .op(LOAD_CONST_NONE)
            .op(LOAD_CONST_TRUE)
            .with(LOAD_NAME, float)
            .with(LOAD_CONST_STRING, half)
            .with(CALL_FUNCTION, 1)
            .with(BUILD_LIST, 6)
    });
    let code = show(code, print, |c| c.with(BUILD_TUPLE, 0));
    let code = show(code, print, |c| tuple(c, &[1]));
    let code = show(code, print, |c| tuple(c, &[1, 2]));
    let code = show(code, print, |c| c.with(BUILD_LIST, 0));
    let code = show(code, print, |c| c.with(BUILD_MAP, 0));
    let code = show(code, print, |c| {
        tuple(c.with(BUILD_MAP, 1).small(2), &[3])
            .with(BUILD_LIST, 2)
            .small(1)
            .op(STORE_MAP)
    });
    let code = show(code, print, |c| c.small(1).with(BUILD_SET, 1));
    let code = show(code, print, |c| c.with(BUILD_SET, 0));
    let ranged = |c: Asm, args: &[i32]| {
        let c = args.iter().fold(c.with(LOAD_NAME, range), |c, &n| c.int(n));
        c.with(CALL_FUNCTION, args.len() as u32)
    };
    let code = show(code, print, |c| ranged(c, &[3]));
    let code = show(code, print, |c| ranged(c, &[1, 10, 2]));
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, value_error)
            .small(1)
            .with(CALL_FUNCTION, 1)
            .with(LOAD_NAME, value_error)
            .with(CALL_FUNCTION, 0)
            .with(BUILD_LIST, 2)
    });
    let code = show(code, print, |c| {
        list(c.with(LOAD_NAME, value_error), &[1, 2]).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        list(c.with(LOAD_NAME, value_error), &[1])
            .small(2)
            .with(CALL_FUNCTION, 2)
    });
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, repr)
            .with(LOAD_CONST_STRING, ab)
            .with(BUILD_LIST, 1)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        tuple(c.with(LOAD_NAME, str_name), &[1]).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        list(
            c.with(LOAD_NAME, str_name).with(LOAD_NAME, value_error),
            &[1],
        )
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        c.small(1)
            .int(100)
            .binary(BinaryOp::Lshift)
            .with(BUILD_LIST, 1)
    });
    let code = list(
        code.with(LOAD_NAME, print).with(LOAD_CONST_STRING, letter),
        &[1],
    )
    .with(LOAD_CONST_STRING, sep)
    .with(LOAD_CONST_STRING, dash)
    .with(CALL_FUNCTION, 2 | 1 << 8)
    .op(POP_TOP);
    let image = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image,
        "[1, 'x', 'y', None, True, 1.5]\n()\n(1,)\n(1, 2)\n[]\n{}\n\
         {1: [2, (3,)]}\n{1}\nset()\nrange(0, 3)\nrange(1, 10, 2)\n\
         [ValueError(1,), ValueError()]\n[1, 2]\n([1], 2)\n['ab']\n(1,)\n[1]\n\
         [1267650600228229401496703205376]\na-[1]\n",
    );
}

/// ```python
/// print(sorted((3, 1, 2))); print(sorted((3, 1, 2), reverse=True))
/// a = ['bb', 'a', 'cc', 'd']; a.sort(key=len); print(a)
/// a.sort(key=len, reverse=True); print(a)
/// print(sorted([(2, 1), (1, 2), (1, 1)]))
/// print(min(3, 1, 2)); print(max((3, 1, 2))); print(min((), default=7))
/// print(max(['ab', 'cd', 'e'], key=len)); print(min([(1, 2), (1, 1)]))
/// ```
#[test]
fn sorted_min_and_max_order_the_items() {
    let mut image = Image::new();
    let [print, sorted, sort, len] = ["print", "sorted", "sort", "len"].map(|n| image.name(n));
    let [min, max, key, reverse] = ["min", "max", "key", "reverse"].map(|n| image.name(n));
    let [default, v] = ["default", "v"].map(|n| image.name(n));
    let [bb, x, cc, d, ab, cd] = ["bb", "x", "cc", "d", "ab", "cd"].map(|n| image.name(n));
    let strings = |c: Asm, all: &[u32]| {
        let c = all.iter().fold(c, |c, &s| c.with(LOAD_CONST_STRING, s));
        c.with(BUILD_LIST, all.len() as u32)
    };
    let code = show(a(), print, |c| {
        tuple(c.with(LOAD_NAME, sorted), &[3, 1, 2]).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        tuple(c.with(LOAD_NAME, sorted), &[3, 1, 2])
            .with(LOAD_CONST_STRING, reverse)
            .op(LOAD_CONST_TRUE)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = strings(code, &[bb, x, cc, d]).with(STORE_NAME, v);
    let code = code
        .with(LOAD_NAME, v)
        .with(LOAD_METHOD, sort)
        .with(LOAD_CONST_STRING, key)
        .with(LOAD_NAME, len)
        .with(CALL_METHOD, 1 << 8)
        .op(POP_TOP);
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let code = code
        .with(LOAD_NAME, v)
        .with(LOAD_METHOD, sort)
        .with(LOAD_CONST_STRING, key)
        .with(LOAD_NAME, len)
        .with(LOAD_CONST_STRING, reverse)
        .op(LOAD_CONST_TRUE)
        .with(CALL_METHOD, 2 << 8)
        .op(POP_TOP);
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let code = show(code, print, |c| {
        let c = tuple(
            tuple(tuple(c.with(LOAD_NAME, sorted), &[2, 1]), &[1, 2]),
            &[1, 1],
        );
        c.with(BUILD_LIST, 3).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, min)
            .small(3)
            .small(1)
            .small(2)
            .with(CALL_FUNCTION, 3)
    });
    let code = show(code, print, |c| {
        tuple(c.with(LOAD_NAME, max), &[3, 1, 2]).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, min)
            .with(BUILD_TUPLE, 0)
            .with(LOAD_CONST_STRING, default)
            .small(7)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = show(code, print, |c| {
        strings(c.with(LOAD_NAME, max), &[ab, cd, x])
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, len)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = show(code, print, |c| {
        tuple(tuple(c.with(LOAD_NAME, min), &[1, 2]), &[1, 1])
            .with(BUILD_LIST, 2)
            .with(CALL_FUNCTION, 1)
    });
    let image_of = image.build(Image::module(16, code.end()));
    prints(
        16 * 1024,
        &image_of,
        "[1, 2, 3]\n[3, 2, 1]\n['x', 'd', 'bb', 'cc']\n['bb', 'cc', 'x', 'd']\n\
         [(1, 1), (1, 2), (2, 1)]\n1\n3\n7\nab\n(1, 1)\n",
    );
    let call = |name, args: fn(Asm) -> Asm| args(a().with(LOAD_NAME, name)).with(CALL_FUNCTION, 1);
    fails(
        &mut image,
        std::vec![
            (call(min, |c| c.with(BUILD_LIST, 0)), Error::EmptySequence),
            (call(sorted, |c| c.small(1)), Error::NotIterable(names::INT)),
        ],
    );
}

/// `def name(x): <code>; return x`.
fn taking(name: u32, x: u32, code: Asm) -> Func {
    Func {
        name,
        n_state: 8,
        params: std::vec![x],
        code: code.load(0).op(RETURN_VALUE),
        ..Func::default()
    }
}

/// ```python
/// def grow(x):
///     a.append(0)
///     return x
/// a = [2, 1]
/// print(sorted(a, key=grow)); print(a)
/// a.sort(key=grow)  # ValueError
/// ```
#[test]
fn a_key_function_may_change_the_list() {
    let mut image = Image::new();
    let [grow, x, v, append] = ["grow", "x", "a", "append"].map(|name| image.name(name));
    let [print, sorted, sort, key] = ["print", "sorted", "sort", "key"].map(|n| image.name(n));
    let growing = || {
        a().with(LOAD_GLOBAL, v)
            .with(LOAD_METHOD, append)
            .small(0)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
    };
    let start = list(define(&[grow]), &[2, 1]).with(STORE_NAME, v);
    let code = show(start, print, |c| {
        c.with(LOAD_NAME, sorted)
            .with(LOAD_NAME, v)
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, grow)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let built = image.build(module(0, std::vec![taking(grow, x, growing())], code.end()));
    prints(16 * 1024, &built, "[1, 2]\n[2, 1, 0, 0]\n");
    let code = list(define(&[grow]), &[2, 1])
        .with(STORE_NAME, v)
        .with(LOAD_NAME, v)
        .with(LOAD_METHOD, sort)
        .with(LOAD_CONST_STRING, key)
        .with(LOAD_NAME, grow)
        .with(CALL_METHOD, 1 << 8)
        .op(POP_TOP);
    let built = image.build(module(0, std::vec![taking(grow, x, growing())], code.end()));
    run(Room::default(), &built, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::SortChanged));
    });
}

/// Runs the image with a whole collection before every step.
pub(super) fn collecting(image: &[u8], expected: &str) {
    let collect = |vm: &mut Vm<'_>| {
        for _ in 0..100_000 {
            vm.start_collection().unwrap();
            while vm.collection != Collection::Off {
                if vm.run(1) != Status::Spent {
                    return;
                }
            }
            if vm.run(1) != Status::Spent {
                return;
            }
        }
        panic!("the program does not end");
    };
    run_with(Room::default(), image, collect, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), expected.as_bytes());
    });
}

/// ```python
/// for x in range(200):
///     s = str([1, 2]); t = str(ValueError([1])); u = "{}".format([1])
/// print(s); print(t); print(u)
/// ```
/// A step of `str` that finds no room runs again as it was. The arena is so
/// small that allocations fail on the way.
#[test]
fn str_of_a_container_waits_for_room() {
    let mut image = Image::new();
    let [print, str_, range, value_error] =
        ["print", "str", "range", "ValueError"].map(|name| image.name(name));
    let [x, s, t, u, braces, format] =
        ["x", "s", "t", "u", "{}", "format"].map(|name| image.name(name));
    let code = for_loop(
        0,
        a(),
        |c| c.with(LOAD_NAME, range).int(200).with(CALL_FUNCTION, 1),
        x,
        |c| {
            let c = list(c.with(LOAD_NAME, str_), &[1, 2])
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, s)
                .with(LOAD_NAME, str_)
                .with(LOAD_NAME, value_error);
            let c = list(c, &[1])
                .with(CALL_FUNCTION, 1)
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, t)
                .with(LOAD_CONST_STRING, braces)
                .with(LOAD_METHOD, format);
            list(c, &[1]).with(CALL_METHOD, 1).with(STORE_NAME, u)
        },
    );
    let code = [s, t, u]
        .into_iter()
        .fold(code, |c, name| show(c, print, |c| c.with(LOAD_NAME, name)));
    let image = image.build(Image::module(16, code.end()));
    let expected = "[1, 2]\n[1]\n[1]\n";
    prints(8 * 1024, &image, expected);
    let room = Room {
        arena: 8 * 1024,
        ..Room::default()
    };
    let mut collected = false;
    let watch = |vm: &mut Vm<'_>| {
        while vm.run(1) == Status::Spent {
            // A collection starts when an allocation has failed.
            collected |= vm.collection != Collection::Off;
        }
    };
    run_with(room, &image, watch, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), expected.as_bytes());
    });
    assert!(collected, "no allocation failed");
}

/// ```python
/// def drop():
///     a.pop(0); print("d")
/// a = [[1], [2], [3]]
/// a.remove([3])
/// ```
/// `drop` is called from outside after every number of steps, also between the
/// answer of `==` and the removal. A call that moves `[3]` back while another
/// item is compared makes the search miss it, which is `ValueError`. One that
/// runs after `[3]` matched leaves its position past the end, which is
/// `IndexError`. Either way `remove` has taken nothing away.
#[test]
fn remove_in_a_list_that_a_call_changed() {
    let mut image = Image::new();
    let [drop, v, d] = ["drop", "a", "d"].map(|name| image.name(name));
    let [print, pop, remove] = ["print", "pop", "remove"].map(|name| image.name(name));
    let dropping = Func {
        name: drop,
        n_state: 8,
        code: a()
            .with(LOAD_GLOBAL, v)
            .with(LOAD_METHOD, pop)
            .small(0)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
            .with(LOAD_GLOBAL, print)
            .with(LOAD_CONST_STRING, d)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .op(LOAD_CONST_NONE)
            .op(RETURN_VALUE),
        ..Func::default()
    };
    let code = [1, 2, 3]
        .into_iter()
        .fold(a(), |c, n| list(c, &[n]))
        .with(BUILD_LIST, 3)
        .with(STORE_NAME, v);
    let code = code
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, drop)
        .with(LOAD_NAME, v)
        .with(LOAD_METHOD, remove);
    let code = list(code, &[3]).with(CALL_METHOD, 1).op(POP_TOP);
    let image = image.build(module(0, std::vec![dropping], code.end()));
    for steps in 0..300 {
        let ask = |vm: &mut Vm<'_>| {
            for _ in 0..steps {
                if vm.run(1) != Status::Spent {
                    return;
                }
            }
            // Before the first step there is no module and no globals.
            if vm.depth == 0 {
                return;
            }
            let globals = vm.globals;
            if let Some(drop) = vm.global(globals, "drop") {
                vm.interrupt(drop, &[]);
            }
        };
        run_with(Room::default(), &image, ask, |vm, status| {
            let dropped = output(vm) == b"d\n";
            let globals = vm.globals;
            let v = vm.global(globals, "a").unwrap();
            let at = |list, at| crate::list::get(&vm.heap, list, at).unwrap().unwrap();
            let left: Vec<i32> = (0..crate::list::len(&vm.heap, v).unwrap())
                .map(|n| at(at(v, n), 0).as_int().unwrap())
                .collect();
            let expected: &[i32] = match (status, dropped) {
                (Status::Finished, true) => &[2],
                (Status::Finished, false) => &[1, 2],
                _ => {
                    assert_eq!(status, Status::Failed, "{steps}");
                    // The item was passed over, or it matched and then moved.
                    assert!(
                        matches!(
                            vm.error(),
                            Some(Error::NotInSequence | Error::IndexRange(names::LIST))
                        ),
                        "{steps}"
                    );
                    assert!(dropped, "{steps}");
                    &[2, 3]
                }
            };
            assert_eq!(left, expected, "{steps}");
        });
    }
}

/// ```python
/// def shrink(x):
///     a.pop()
///     return x
/// a = [3, 1, 2]
/// print(max(a, key=shrink)); print(a)
/// b = [2, 1]
/// print(sorted(b, key=shrink)); print(a)
/// ```
/// Then `max` and `sorted` with a key that raises:
///
/// ```python
/// def missing(x):
///     return {}[x]
/// max([5], key=missing)
/// sorted([5, 6], key=missing)
/// ```
#[test]
fn a_key_function_of_max_may_change_the_list_or_raise() {
    let mut image = Image::new();
    let [shrink, missing, x, v, w] =
        ["shrink", "missing", "x", "a", "b"].map(|name| image.name(name));
    let [print, max, sorted, key, pop] =
        ["print", "max", "sorted", "key", "pop"].map(|name| image.name(name));
    let shrinking = a()
        .with(LOAD_GLOBAL, v)
        .with(LOAD_METHOD, pop)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let keyed = |c: Asm, function: u32, argument: u32| {
        c.with(LOAD_NAME, argument)
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, function)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    };
    let code = list(define(&[shrink]), &[3, 1, 2]).with(STORE_NAME, v);
    let code = show(code, print, |c| keyed(c.with(LOAD_NAME, max), shrink, v));
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let code = list(code, &[3, 1, 2]).with(STORE_NAME, v);
    let code = list(code, &[2, 1]).with(STORE_NAME, w);
    let code = show(code, print, |c| keyed(c.with(LOAD_NAME, sorted), shrink, w));
    let code = show(code, print, |c| c.with(LOAD_NAME, v));
    let built = image.build(module(
        0,
        std::vec![taking(shrink, x, shrinking)],
        code.end(),
    ));
    let expected = "3\n[3]\n[1, 2]\n[3]\n";
    prints(16 * 1024, &built, expected);
    collecting(&built, expected);
    for (function, items) in [(max, &[5][..]), (sorted, &[5, 6][..])] {
        let code = list(define(&[missing]).with(LOAD_NAME, function), items)
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, missing)
            .with(CALL_FUNCTION, 1 | 1 << 8)
            .op(POP_TOP);
        let raising = a().with(BUILD_MAP, 0).load(0).op(LOAD_SUBSCR).op(POP_TOP);
        let built = image.build(module(
            0,
            std::vec![taking(missing, x, raising)],
            code.end(),
        ));
        fails_built(&built, Error::Key(Value::int(5).unwrap()));
    }
}

fn fails_built(image: &[u8], error: Error) {
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(error));
        });
    }
}
