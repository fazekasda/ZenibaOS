extern crate std;

use std::vec::Vec;

use super::container_tests::{collecting, fails, list, tuple};
use super::exception_tests::{output, prints};
use super::generator_tests::{define, generator, module};
use super::stepped_tests::show;
use super::testing::{Asm, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;
use crate::{Error, names};

fn a() -> Asm {
    Asm::default()
}

/// A set of small numbers.
fn set(code: Asm, items: &[i32]) -> Asm {
    let code = items.iter().fold(code, |code, &n| code.int(n));
    code.with(BUILD_SET, items.len() as u32)
}

/// `object.name(...)`, with `count` arguments.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
}

/// `object.name(n)` as a statement.
fn told(code: Asm, object: u32, name: u32, n: i32) -> Asm {
    method(code, object, name, 1, |c| c.small(n)).op(POP_TOP)
}

/// `print(name)`.
fn said(code: Asm, print: u32, name: u32) -> Asm {
    show(code, print, |c| c.with(LOAD_NAME, name))
}

/// ```python
/// s = {1, 2}
/// s.add(3); s.add(1); print(s)
/// s.discard(9); s.discard(2); print(s)
/// s.remove(1); print(s)
/// s.add(4); print(s.pop()); print(s)
/// c = s.copy(); c.add(5); print(s); print(c)
/// s.clear(); print(s); print(len(c))
/// print(4 in c); print(s.__contains__(4))
/// ```
#[test]
fn the_methods_of_one_key() {
    let mut image = Image::new();
    let [print, len, s, c] = ["print", "len", "s", "c"].map(|n| image.name(n));
    let [add, discard, remove, pop] = ["add", "discard", "remove", "pop"].map(|n| image.name(n));
    let [copy, clear, contains] = ["copy", "clear", "__contains__"].map(|n| image.name(n));
    let code = set(a(), &[1, 2]).with(STORE_NAME, s);
    let code = told(told(code, s, add, 3), s, add, 1);
    let code = said(code, print, s);
    let code = told(told(code, s, discard, 9), s, discard, 2);
    let code = said(code, print, s);
    let code = said(told(code, s, remove, 1), print, s);
    let code = told(code, s, add, 4);
    let code = show(code, print, |x| method(x, s, pop, 0, |x| x));
    let code = said(code, print, s);
    let code = method(code, s, copy, 0, |x| x).with(STORE_NAME, c);
    let code = told(code, c, add, 5);
    let code = said(said(code, print, s), print, c);
    let code = method(code, s, clear, 0, |x| x).op(POP_TOP);
    let code = said(code, print, s);
    let code = show(code, print, |x| {
        x.with(LOAD_NAME, len)
            .with(LOAD_NAME, c)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |x| {
        x.small(4).with(LOAD_NAME, c).binary(BinaryOp::In)
    });
    let code = show(code, print, |x| method(x, s, contains, 1, |x| x.small(4)));
    let image = image.build(Image::module(16, code.end()));
    let expected = "{1, 2, 3}\n{1, 3}\n{3}\n3\n{4}\n{4}\n{4, 5}\nset()\n2\nTrue\nFalse\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// s = {1, 2, 3}; t = {2, 3, 4}
/// print(s | t); print(s & t); print(s - t); print(s ^ t)
/// print(s < t); print(s <= s); print(s < s); print({1} < s)
/// print(s > {1}); print(s >= t)
/// print(s == {3, 2, 1}); print(s != t)
/// u = s
/// s |= t; print(u)
/// s -= {1}; print(u)
/// s &= {4, 2, 9}; print(u)
/// s ^= {2, 7}; print(u)
/// ```
#[test]
fn the_operators_of_sets() {
    let mut image = Image::new();
    let [print, s, t, u] = ["print", "s", "t", "u"].map(|n| image.name(n));
    let code = set(a(), &[1, 2, 3]).with(STORE_NAME, s);
    let mut code = set(code, &[2, 3, 4]).with(STORE_NAME, t);
    let both = |c: Asm, op| c.with(LOAD_NAME, s).with(LOAD_NAME, t).binary(op);
    for op in [
        BinaryOp::Or,
        BinaryOp::And,
        BinaryOp::Subtract,
        BinaryOp::Xor,
        BinaryOp::Less,
    ] {
        code = show(code, print, |c| both(c, op));
    }
    for op in [BinaryOp::LessEqual, BinaryOp::Less] {
        code = show(code, print, |c| {
            c.with(LOAD_NAME, s).with(LOAD_NAME, s).binary(op)
        });
    }
    let code = show(code, print, |c| {
        set(c, &[1]).with(LOAD_NAME, s).binary(BinaryOp::Less)
    });
    let code = show(code, print, |c| {
        set(c.with(LOAD_NAME, s), &[1]).binary(BinaryOp::More)
    });
    let code = show(code, print, |c| both(c, BinaryOp::MoreEqual));
    let code = show(code, print, |c| {
        set(c.with(LOAD_NAME, s), &[3, 2, 1]).binary(BinaryOp::Equal)
    });
    let code = show(code, print, |c| both(c, BinaryOp::NotEqual));
    let mut code = code.with(LOAD_NAME, s).with(STORE_NAME, u);
    let in_place: [(BinaryOp, &[i32]); 4] = [
        (BinaryOp::InplaceOr, &[2, 3, 4]),
        (BinaryOp::InplaceSubtract, &[1]),
        (BinaryOp::InplaceAnd, &[4, 2, 9]),
        (BinaryOp::InplaceXor, &[2, 7]),
    ];
    for (op, right) in in_place {
        code = set(code.with(LOAD_NAME, s), right)
            .binary(op)
            .with(STORE_NAME, s);
        code = said(code, print, u);
    }
    let image = image.build(Image::module(16, code.end()));
    let expected = "{1, 2, 3, 4}\n{2, 3}\n{1}\n{1, 4}\nFalse\nTrue\nFalse\nTrue\nTrue\nFalse\n\
                    True\nTrue\n{1, 2, 3, 4}\n{2, 3, 4}\n{4, 2}\n{4, 7}\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// s = {1, 2}
/// print(s.union([3, 1])); print(s.intersection([2, 2, 5]))
/// print(s.difference([1], [9])); print(s.symmetric_difference([2, 3, 3]))
/// print(s.isdisjoint([3])); print(s.isdisjoint((2,)))
/// print(s.issubset([1, 2, 3])); print(s.issubset([1])); print(s.issubset(s))
/// print(s.issuperset([1])); print(s.issuperset([1, 3])); print(s.issuperset(s))
/// s.update([4], (5,)); print(s)
/// s.difference_update([1], [4]); print(s)
/// s.intersection_update([5, 2, 7], [5]); print(s)
/// s.symmetric_difference_update([5, 6]); print(s)
/// print(s.intersection_update()); print(s.intersection() == s)
/// s.difference_update(s); print(s)
/// ```
#[test]
fn the_methods_take_any_iterable() {
    let mut image = Image::new();
    let [print, s] = ["print", "s"].map(|n| image.name(n));
    let [union, intersection, difference] =
        ["union", "intersection", "difference"].map(|n| image.name(n));
    let [symmetric, isdisjoint, issubset, issuperset] = [
        "symmetric_difference",
        "isdisjoint",
        "issubset",
        "issuperset",
    ]
    .map(|n| image.name(n));
    let [update, difference_update] = ["update", "difference_update"].map(|n| image.name(n));
    let [intersection_update, symmetric_update] =
        ["intersection_update", "symmetric_difference_update"].map(|n| image.name(n));
    let one = |code: Asm, name: u32, items: &[i32]| {
        show(code, print, |c| method(c, s, name, 1, |c| list(c, items)))
    };
    let code = set(a(), &[1, 2]).with(STORE_NAME, s);
    let code = one(code, union, &[3, 1]);
    let code = one(code, intersection, &[2, 2, 5]);
    let code = show(code, print, |c| {
        method(c, s, difference, 2, |c| list(list(c, &[1]), &[9]))
    });
    let code = one(code, symmetric, &[2, 3, 3]);
    let code = one(code, isdisjoint, &[3]);
    let code = show(code, print, |c| {
        method(c, s, isdisjoint, 1, |c| tuple(c, &[2]))
    });
    let code = one(code, issubset, &[1, 2, 3]);
    let code = one(code, issubset, &[1]);
    let own = |code: Asm, name: u32| {
        show(code, print, |c| {
            method(c, s, name, 1, |c| c.with(LOAD_NAME, s))
        })
    };
    let code = own(code, issubset);
    let code = one(code, issuperset, &[1]);
    let code = one(code, issuperset, &[1, 3]);
    let code = own(code, issuperset);
    let code = method(code, s, update, 2, |c| tuple(list(c, &[4]), &[5])).op(POP_TOP);
    let code = said(code, print, s);
    let code = method(code, s, difference_update, 2, |c| list(list(c, &[1]), &[4])).op(POP_TOP);
    let code = said(code, print, s);
    let code = method(code, s, intersection_update, 2, |c| {
        list(list(c, &[5, 2, 7]), &[5])
    })
    .op(POP_TOP);
    let code = said(code, print, s);
    let code = method(code, s, symmetric_update, 1, |c| list(c, &[5, 6])).op(POP_TOP);
    let code = said(code, print, s);
    let code = show(code, print, |c| method(c, s, intersection_update, 0, |c| c));
    let code = show(code, print, |c| {
        method(c, s, intersection, 0, |c| c)
            .with(LOAD_NAME, s)
            .binary(BinaryOp::Equal)
    });
    let code = method(code, s, difference_update, 1, |c| c.with(LOAD_NAME, s)).op(POP_TOP);
    let code = said(code, print, s);
    let image = image.build(Image::module(16, code.end()));
    let expected = "{1, 2, 3}\n{2}\n{2}\n{1}\nTrue\nFalse\nTrue\nFalse\nTrue\nTrue\nFalse\nTrue\n\
                    {1, 2, 4, 5}\n{2, 5}\n{5}\n{6}\nNone\nTrue\nset()\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// print(set()); print(set([2, 1, 2])); print(set("aba")); print(set({5: 6}))
/// print(frozenset()); print(frozenset([1, 1]))
/// f = frozenset([1, 2])
/// print(f | {3}); print({3} | f); print(f & {1}); print(f.intersection())
/// print(f == {1, 2}); print({1, 2} == f)
/// g = f; f |= {3}; print(f); print(g); print(len(f))
/// ```
#[test]
fn the_two_types_and_their_text() {
    let mut image = Image::new();
    let [print, set_, frozen, len] = ["print", "set", "frozenset", "len"].map(|n| image.name(n));
    let [f, g, aba, intersection] = ["f", "g", "aba", "intersection"].map(|n| image.name(n));
    let made = |code: Asm, kind: u32, args: fn(Asm) -> Asm, count: u32| {
        args(code.with(LOAD_NAME, kind)).with(CALL_FUNCTION, count)
    };
    let code = show(a(), print, |c| made(c, set_, |c| c, 0));
    let code = show(code, print, |c| made(c, set_, |c| list(c, &[2, 1, 2]), 1));
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, set_)
            .with(LOAD_CONST_STRING, aba)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, set_)
            .with(BUILD_MAP, 1)
            .small(6)
            .small(5)
            .op(STORE_MAP)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| made(c, frozen, |c| c, 0));
    let code = show(code, print, |c| made(c, frozen, |c| list(c, &[1, 1]), 1));
    let code = made(code, frozen, |c| list(c, &[1, 2]), 1).with(STORE_NAME, f);
    let code = show(code, print, |c| {
        set(c.with(LOAD_NAME, f), &[3]).binary(BinaryOp::Or)
    });
    let code = show(code, print, |c| {
        set(c, &[3]).with(LOAD_NAME, f).binary(BinaryOp::Or)
    });
    let code = show(code, print, |c| {
        set(c.with(LOAD_NAME, f), &[1]).binary(BinaryOp::And)
    });
    let code = show(code, print, |c| method(c, f, intersection, 0, |c| c));
    let code = show(code, print, |c| {
        set(c.with(LOAD_NAME, f), &[1, 2]).binary(BinaryOp::Equal)
    });
    let code = show(code, print, |c| {
        set(c, &[1, 2]).with(LOAD_NAME, f).binary(BinaryOp::Equal)
    });
    let code = code.with(LOAD_NAME, f).with(STORE_NAME, g);
    let code = set(code.with(LOAD_NAME, f), &[3])
        .binary(BinaryOp::InplaceOr)
        .with(STORE_NAME, f);
    let code = said(said(code, print, f), print, g);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, len)
            .with(LOAD_NAME, f)
            .with(CALL_FUNCTION, 1)
    });
    let image = image.build(Image::module(16, code.end()));
    let expected = "set()\n{2, 1}\n{'a', 'b'}\n{5}\nfrozenset()\nfrozenset({1})\n\
                    frozenset({1, 2, 3})\n{3, 1, 2}\n{1}\nfrozenset({1, 2})\nTrue\nTrue\n\
                    frozenset({1, 2, 3})\nfrozenset({1, 2})\n3\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// d = {frozenset([1, 2]): 3}
/// print(d[frozenset([2, 1])])
/// s = {frozenset([1]), (1, 2)}
/// print(len(s)); print(frozenset([1]) in s); print((1, 2) in s)
/// print(frozenset() in s)
/// s.add(frozenset([1])); print(s)
/// print(s == {(1, 2), frozenset([1])})
/// print(s ^ {(1, 2), (3,)})
/// s.remove(frozenset([1])); print(s)
/// print(hash(frozenset([1, 2])) == hash(frozenset([2, 1])))
/// print((frozenset([1]),) == (frozenset([1]),))
/// ```
#[test]
fn keys_that_are_tuples_and_frozensets() {
    let mut image = Image::new();
    let [print, frozen, len, hash] = ["print", "frozenset", "len", "hash"].map(|n| image.name(n));
    let [d, s, add, remove] = ["d", "s", "add", "remove"].map(|n| image.name(n));
    let of =
        |code: Asm, items: &[i32]| list(code.with(LOAD_NAME, frozen), items).with(CALL_FUNCTION, 1);
    let code = a().with(BUILD_MAP, 1).small(3);
    let code = of(code, &[1, 2]).op(STORE_MAP).with(STORE_NAME, d);
    let code = show(code, print, |c| {
        of(c.with(LOAD_NAME, d), &[2, 1]).op(LOAD_SUBSCR)
    });
    let code = tuple(of(code, &[1]), &[1, 2])
        .with(BUILD_SET, 2)
        .with(STORE_NAME, s);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, len)
            .with(LOAD_NAME, s)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        of(c, &[1]).with(LOAD_NAME, s).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        tuple(c, &[1, 2]).with(LOAD_NAME, s).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        of(c, &[]).with(LOAD_NAME, s).binary(BinaryOp::In)
    });
    let code = method(code, s, add, 1, |c| of(c, &[1])).op(POP_TOP);
    let code = said(code, print, s);
    let code = show(code, print, |c| {
        of(tuple(c.with(LOAD_NAME, s), &[1, 2]), &[1])
            .with(BUILD_SET, 2)
            .binary(BinaryOp::Equal)
    });
    let code = show(code, print, |c| {
        tuple(tuple(c.with(LOAD_NAME, s), &[1, 2]), &[3])
            .with(BUILD_SET, 2)
            .binary(BinaryOp::Xor)
    });
    let code = method(code, s, remove, 1, |c| of(c, &[1])).op(POP_TOP);
    let code = said(code, print, s);
    let hashed =
        |code: Asm, items: &[i32]| of(code.with(LOAD_NAME, hash), items).with(CALL_FUNCTION, 1);
    let code = show(code, print, |c| {
        hashed(hashed(c, &[1, 2]), &[2, 1]).binary(BinaryOp::Equal)
    });
    let code = show(code, print, |c| {
        let c = of(c, &[1]).with(BUILD_TUPLE, 1);
        of(c, &[1]).with(BUILD_TUPLE, 1).binary(BinaryOp::Equal)
    });
    let image = image.build(Image::module(16, code.end()));
    let expected = "3\n2\nTrue\nTrue\nFalse\n{frozenset({1}), (1, 2)}\nTrue\n\
                    {frozenset({1}), (3,)}\n{(1, 2)}\nTrue\nTrue\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

#[test]
fn sets_refuse_what_micropython_refuses() {
    let mut image = Image::new();
    let [set_, frozen, hash] = ["set", "frozenset", "hash"].map(|n| image.name(n));
    let [pop, remove, add, update, issubset, union] =
        ["pop", "remove", "add", "update", "issubset", "union"].map(|n| image.name(n));
    let made = |kind: u32| a().with(LOAD_NAME, kind).with(CALL_FUNCTION, 0);
    let one = || set(a(), &[1]);
    let unsupported = |op, left, right| Error::UnsupportedBinary { op, left, right };
    let cases: Vec<(Asm, Error)> = std::vec![
        (
            made(set_).with(LOAD_METHOD, pop).with(CALL_METHOD, 0),
            Error::SetEmpty,
        ),
        (
            made(set_)
                .with(LOAD_METHOD, remove)
                .small(1)
                .with(CALL_METHOD, 1),
            Error::Key(Value::int(1).unwrap()),
        ),
        (
            one()
                .with(LOAD_METHOD, add)
                .with(BUILD_LIST, 0)
                .with(CALL_METHOD, 1),
            Error::Unhashable(names::LIST),
        ),
        (
            a().with(BUILD_SET, 0).with(BUILD_SET, 1),
            Error::Unhashable(names::SET),
        ),
        (
            a().with(LOAD_NAME, set_).small(1).with(CALL_FUNCTION, 1),
            Error::NotIterable(names::INT),
        ),
        (
            one()
                .with(LOAD_METHOD, update)
                .small(1)
                .with(CALL_METHOD, 1),
            Error::NotIterable(names::INT),
        ),
        (
            one()
                .with(LOAD_METHOD, issubset)
                .small(1)
                .with(CALL_METHOD, 1),
            Error::NotIterable(names::INT),
        ),
        (
            list(one(), &[1]).binary(BinaryOp::Or),
            unsupported(BinaryOp::Or, names::SET, names::LIST),
        ),
        (
            made(frozen).small(1).binary(BinaryOp::InplaceOr),
            unsupported(BinaryOp::Or, names::FROZENSET, names::INT),
        ),
        (
            made(frozen).with(LOAD_METHOD, add),
            Error::NoAttribute {
                class: names::FROZENSET,
                name: names::ADD,
            },
        ),
        (
            a().with(LOAD_NAME, hash)
                .with(BUILD_SET, 0)
                .with(CALL_FUNCTION, 1),
            Error::Unhashable(names::SET),
        ),
        (
            list(list(one().with(LOAD_METHOD, union), &[1]), &[2],).with(CALL_METHOD, 2),
            Error::ArgumentCount {
                expected: 2,
                given: 3,
            },
        ),
    ];
    fails(&mut image, cases);
}

/// ```python
/// def g():
///     yield 1
///     s.add(9)
///     yield 2
///
/// def k():
///     yield 1
///     s.clear()
///     yield 2
///
/// def h():
///     yield 3
///     {}[9]
///
/// s = {5}
/// s.update(g()); print(s)
/// s.intersection_update(g()); print(s)
/// s.intersection_update(k()); print(s)
/// s.update(h())
/// ```
/// The iterator may change the set, also one whose dictionary is replaced at
/// the end. What it gave before it raised stays in the set.
#[test]
fn a_generator_may_change_the_set_that_takes_its_items_or_raise() {
    let mut image = Image::new();
    let [g, k, h, s, print] = ["g", "k", "h", "s", "print"].map(|n| image.name(n));
    let [add, clear, update, intersection_update] =
        ["add", "clear", "update", "intersection_update"].map(|n| image.name(n));
    let yielding = |code: Asm, n: i32| code.small(n).op(YIELD_VALUE).op(POP_TOP);
    let adding = yielding(a(), 1)
        .with(LOAD_GLOBAL, s)
        .with(LOAD_METHOD, add)
        .small(9)
        .with(CALL_METHOD, 1)
        .op(POP_TOP);
    let adding = yielding(adding, 2).end();
    let clearing = yielding(a(), 1)
        .with(LOAD_GLOBAL, s)
        .with(LOAD_METHOD, clear)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let clearing = yielding(clearing, 2).end();
    let raising = yielding(a(), 3)
        .with(BUILD_MAP, 0)
        .small(9)
        .op(LOAD_SUBSCR)
        .op(POP_TOP)
        .end();
    let taking = |code: Asm, name: u32, from: u32| {
        method(code, s, name, 1, |c| {
            c.with(LOAD_NAME, from).with(CALL_FUNCTION, 0)
        })
        .op(POP_TOP)
    };
    let code = set(define(&[g, k, h]), &[5]).with(STORE_NAME, s);
    let code = said(taking(code, update, g), print, s);
    let code = said(taking(code, intersection_update, g), print, s);
    let code = said(taking(code, intersection_update, k), print, s);
    let code = taking(code, update, h);
    let children = std::vec![
        generator(g, Vec::new(), 8, adding),
        generator(k, Vec::new(), 8, clearing),
        generator(h, Vec::new(), 8, raising),
    ];
    let image = image.build(module(0, children, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(Error::Key(Value::int(9).unwrap())));
            assert_eq!(output(vm), b"{5, 1, 9, 2}\n{1, 2}\n{1}\n");
        });
    }
}

/// ```python
/// for x in range(200):
///     s = set([1, 2]).symmetric_difference([2, 3]).union(frozenset((4,)))
///     f = frozenset([(1, 2)])
/// print(s); print(f)
/// ```
/// A step that finds no room runs again as it was.
#[test]
fn sets_are_made_in_a_heap_that_is_often_full() {
    let mut image = Image::new();
    let [print, set_, frozen, range] =
        ["print", "set", "frozenset", "range"].map(|n| image.name(n));
    let [x, s, f] = ["x", "s", "f"].map(|n| image.name(n));
    let [symmetric, union] = ["symmetric_difference", "union"].map(|n| image.name(n));
    let code = super::generator_tests::for_loop(
        0,
        a(),
        |c| c.with(LOAD_NAME, range).int(200).with(CALL_FUNCTION, 1),
        x,
        |c| {
            let c = list(c.with(LOAD_NAME, set_), &[1, 2]).with(CALL_FUNCTION, 1);
            let c = list(c.with(LOAD_METHOD, symmetric), &[2, 3]).with(CALL_METHOD, 1);
            let c = c.with(LOAD_METHOD, union).with(LOAD_NAME, frozen);
            let c = tuple(c, &[4])
                .with(CALL_FUNCTION, 1)
                .with(CALL_METHOD, 1)
                .with(STORE_NAME, s);
            let c = tuple(c.with(LOAD_NAME, frozen), &[1, 2]).with(BUILD_LIST, 1);
            c.with(CALL_FUNCTION, 1).with(STORE_NAME, f)
        },
    );
    let code = said(said(code, print, s), print, f);
    let image = image.build(Image::module(16, code.end()));
    prints(8 * 1024, &image, "{1, 3, 4}\nfrozenset({(1, 2)})\n");
}
