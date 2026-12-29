extern crate std;

use std::vec::Vec;

use super::container_tests::{collecting, fails, list, tuple};
use super::exception_tests::{output, prints};
use super::generator_tests::{define, for_loop, generator, module};
use super::stepped_tests::show;
use super::testing::{Asm, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;
use crate::{Error, names};

fn a() -> Asm {
    Asm::default()
}

/// A dictionary of small numbers.
fn dict(code: Asm, pairs: &[(i32, i32)]) -> Asm {
    let code = code.with(BUILD_MAP, pairs.len() as u32);
    pairs.iter().fold(code, |code, &(key, value)| {
        code.int(value).int(key).op(STORE_MAP)
    })
}

/// `object.name(...)`, with `count` arguments.
fn method(code: Asm, object: u32, name: u32, count: u32, args: impl FnOnce(Asm) -> Asm) -> Asm {
    args(code.with(LOAD_NAME, object).with(LOAD_METHOD, name)).with(CALL_METHOD, count)
}

fn said(code: Asm, print: u32, name: u32) -> Asm {
    show(code, print, |c| c.with(LOAD_NAME, name))
}

/// ```python
/// d = {1: 2}
/// print(d.get(1)); print(d.get(3)); print(d.get(3, 4))
/// print(d.setdefault(5)); print(d.setdefault(1, 9)); print(d)
/// print(d.pop(5)); print(d.pop(5, 6)); print(d)
/// d.update([(3, 4)], k=5); print(d)
/// print(d.popitem()); print(d)
/// c = d.copy(); c[7] = 8; print(d); print(c)
/// d.clear(); print(d); print(len(d))
/// ```
#[test]
fn the_methods_of_a_dictionary() {
    let mut image = Image::new();
    let [print, len, d, c, k] = ["print", "len", "d", "c", "k"].map(|n| image.name(n));
    let [get, setdefault, pop, update] =
        ["get", "setdefault", "pop", "update"].map(|n| image.name(n));
    let [popitem, copy, clear] = ["popitem", "copy", "clear"].map(|n| image.name(n));
    let said_of = |code: Asm, name: u32, count: u32, items: &[i32]| {
        show(code, print, |c| {
            method(c, d, name, count, |c| {
                items.iter().fold(c, |c, &n| c.int(n))
            })
        })
    };
    let code = dict(a(), &[(1, 2)]).with(STORE_NAME, d);
    let code = said_of(code, get, 1, &[1]);
    let code = said_of(code, get, 1, &[3]);
    let code = said_of(code, get, 2, &[3, 4]);
    let code = said_of(code, setdefault, 1, &[5]);
    let code = said_of(code, setdefault, 2, &[1, 9]);
    let code = said(code, print, d);
    let code = said_of(code, pop, 1, &[5]);
    let code = said_of(code, pop, 2, &[5, 6]);
    let code = said(code, print, d);
    let code = method(code, d, update, 1 | 1 << 8, |c| {
        tuple(c, &[3, 4])
            .with(BUILD_LIST, 1)
            .with(LOAD_CONST_STRING, k)
            .small(5)
    })
    .op(POP_TOP);
    let code = said(code, print, d);
    let code = said_of(code, popitem, 0, &[]);
    let code = said(code, print, d);
    let code = method(code, d, copy, 0, |c| c)
        .with(STORE_NAME, c)
        .small(8)
        .with(LOAD_NAME, c)
        .small(7)
        .op(STORE_SUBSCR);
    let code = said(said(code, print, d), print, c);
    let code = method(code, d, clear, 0, |c| c).op(POP_TOP);
    let code = said(code, print, d);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, len)
            .with(LOAD_NAME, d)
            .with(CALL_FUNCTION, 1)
    });
    let image = image.build(Image::module(16, code.end()));
    let expected = "2\nNone\n4\nNone\n2\n{1: 2, 5: None}\nNone\n6\n{1: 2}\n\
                    {1: 2, 3: 4, 'k': 5}\n('k', 5)\n{1: 2, 3: 4}\n\
                    {1: 2, 3: 4}\n{1: 2, 3: 4, 7: 8}\n{}\n0\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// print(dict())
/// print(dict([(1, 2), [3, 4]]))
/// print(dict({1: 2}, a=3))
/// print(dict.fromkeys((1, 2)))
/// print(dict.fromkeys("ab", 0))
/// d = {1: 2}
/// print(d | {3: 4}); print(d)
/// d |= [(5, 6)]; print(d)
/// d |= d; print(d)
/// ```
#[test]
fn dictionaries_from_pairs_keywords_and_other_dictionaries() {
    let mut image = Image::new();
    let [print, dict_, d, x] = ["print", "dict", "d", "a"].map(|n| image.name(n));
    let [fromkeys, ab] = ["fromkeys", "ab"].map(|n| image.name(n));
    let made = |code: Asm| code.with(LOAD_NAME, dict_);
    let code = show(a(), print, |c| made(c).with(CALL_FUNCTION, 0));
    let code = show(code, print, |c| {
        list(tuple(made(c), &[1, 2]), &[3, 4])
            .with(BUILD_LIST, 2)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| {
        dict(made(c), &[(1, 2)])
            .with(LOAD_CONST_STRING, x)
            .small(3)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = show(code, print, |c| {
        tuple(made(c).with(LOAD_METHOD, fromkeys), &[1, 2]).with(CALL_METHOD, 1)
    });
    let code = show(code, print, |c| {
        made(c)
            .with(LOAD_METHOD, fromkeys)
            .with(LOAD_CONST_STRING, ab)
            .small(0)
            .with(CALL_METHOD, 2)
    });
    let code = dict(code, &[(1, 2)]).with(STORE_NAME, d);
    let code = show(code, print, |c| {
        dict(c.with(LOAD_NAME, d), &[(3, 4)]).binary(BinaryOp::Or)
    });
    let code = said(code, print, d);
    let code = tuple(code.with(LOAD_NAME, d), &[5, 6])
        .with(BUILD_LIST, 1)
        .binary(BinaryOp::InplaceOr)
        .with(STORE_NAME, d);
    let code = said(code, print, d);
    let code = code
        .with(LOAD_NAME, d)
        .with(LOAD_NAME, d)
        .binary(BinaryOp::InplaceOr)
        .with(STORE_NAME, d);
    let code = said(code, print, d);
    let image = image.build(Image::module(16, code.end()));
    let expected = "{}\n{1: 2, 3: 4}\n{1: 2, 'a': 3}\n{1: None, 2: None}\n\
                    {'a': 0, 'b': 0}\n{1: 2, 3: 4}\n{1: 2}\n{1: 2, 5: 6}\n{1: 2, 5: 6}\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// d = {1: 2, 3: 4}
/// print(d.keys()); print(d.values()); print(d.items())
/// print(len(d.keys())); print(1 in d.keys()); print(5 in d.keys())
/// print(2 in d.values()); print((3, 4) in d.items())
/// for x in d.keys():
///     print(x)
/// print(*d.items())
/// ```
#[test]
fn the_views_of_a_dictionary() {
    let mut image = Image::new();
    let [print, len, d, x] = ["print", "len", "d", "x"].map(|n| image.name(n));
    let [keys, values, items] = ["keys", "values", "items"].map(|n| image.name(n));
    let view = |code: Asm, name: u32| method(code, d, name, 0, |c| c);
    let code = dict(a(), &[(1, 2), (3, 4)]).with(STORE_NAME, d);
    let code = [keys, values, items]
        .into_iter()
        .fold(code, |code, name| show(code, print, |c| view(c, name)));
    let code = show(code, print, |c| {
        view(c.with(LOAD_NAME, len), keys).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |c| view(c.small(1), keys).binary(BinaryOp::In));
    let code = show(code, print, |c| view(c.small(5), keys).binary(BinaryOp::In));
    let code = show(code, print, |c| {
        view(c.small(2), values).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        view(tuple(c, &[3, 4]), items).binary(BinaryOp::In)
    });
    let code = for_loop(0, code, |c| view(c, keys), x, |c| said(c, print, x));
    let code = view(code.with(LOAD_NAME, print), items)
        .small(1)
        .with(CALL_FUNCTION_VAR_KW, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(16, code.end()));
    let expected = "dict_keys([1, 3])\ndict_values([2, 4])\ndict_items([(1, 2), (3, 4)])\n\
                    2\nTrue\nFalse\nTrue\nTrue\n1\n3\n(1, 2) (3, 4)\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// d = {(1, 2): 3}
/// print(d.get((1, 2))); print((1, 2) in d.keys())
/// print(d.setdefault((4,), 5)); print(d.pop((4,))); print(d.pop((4,), 0))
/// d.update([((1, 2), 6)]); print(d)
/// print(dict.fromkeys(((1,),)))
/// ```
#[test]
fn keys_that_are_tuples_go_through_the_frame_for_them() {
    let mut image = Image::new();
    let [print, dict_, d] = ["print", "dict", "d"].map(|n| image.name(n));
    let [get, keys, setdefault] = ["get", "keys", "setdefault"].map(|n| image.name(n));
    let [pop, update, fromkeys] = ["pop", "update", "fromkeys"].map(|n| image.name(n));
    let code = a().with(BUILD_MAP, 1).small(3);
    let code = tuple(code, &[1, 2]).op(STORE_MAP).with(STORE_NAME, d);
    let code = show(code, print, |c| method(c, d, get, 1, |c| tuple(c, &[1, 2])));
    let code = show(code, print, |c| {
        method(tuple(c, &[1, 2]), d, keys, 0, |c| c).binary(BinaryOp::In)
    });
    let code = show(code, print, |c| {
        method(c, d, setdefault, 2, |c| tuple(c, &[4]).small(5))
    });
    let code = show(code, print, |c| method(c, d, pop, 1, |c| tuple(c, &[4])));
    let code = show(code, print, |c| {
        method(c, d, pop, 2, |c| tuple(c, &[4]).small(0))
    });
    let code = method(code, d, update, 1, |c| {
        tuple(c, &[1, 2])
            .small(6)
            .with(BUILD_TUPLE, 2)
            .with(BUILD_LIST, 1)
    })
    .op(POP_TOP);
    let code = said(code, print, d);
    let code = show(code, print, |c| {
        let c = c.with(LOAD_NAME, dict_).with(LOAD_METHOD, fromkeys);
        tuple(c, &[1]).with(BUILD_TUPLE, 1).with(CALL_METHOD, 1)
    });
    let image = image.build(Image::module(16, code.end()));
    let expected = "3\nTrue\n5\n5\n0\n{(1, 2): 6}\n{(1,): None}\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

#[test]
fn dictionaries_refuse_what_micropython_refuses() {
    let mut image = Image::new();
    let [dict_, popitem, pop, get, keys] =
        ["dict", "popitem", "pop", "get", "keys"].map(|n| image.name(n));
    let empty = || a().with(BUILD_MAP, 0);
    let made = |arguments: fn(Asm) -> Asm, count: u32| {
        arguments(a().with(LOAD_NAME, dict_)).with(CALL_FUNCTION, count)
    };
    let cases: Vec<(Asm, Error)> = std::vec![
        (
            empty().with(LOAD_METHOD, popitem).with(CALL_METHOD, 0),
            Error::DictEmpty,
        ),
        (
            empty().with(LOAD_METHOD, pop).small(1).with(CALL_METHOD, 1),
            Error::Key(Value::int(1).unwrap()),
        ),
        (
            made(|c| tuple(c, &[1]).with(BUILD_LIST, 1), 1),
            Error::PairLength,
        ),
        (made(|c| c.small(1), 1), Error::NotIterable(names::INT)),
        (made(|c| list(c, &[1]), 1), Error::NotIterable(names::INT),),
        (
            made(|c| c.small(1).small(2), 2),
            Error::ArgumentsExcess { max: 2, given: 3 },
        ),
        (
            empty()
                .with(LOAD_METHOD, get)
                .with(BUILD_LIST, 0)
                .with(CALL_METHOD, 1),
            Error::Unhashable(names::LIST),
        ),
        (
            empty()
                .with(BUILD_MAP, 0)
                .with(LOAD_METHOD, keys)
                .with(CALL_METHOD, 0)
                .op(LOAD_SUBSCR),
            Error::Unhashable(names::DICT_VIEW),
        ),
    ];
    fails(&mut image, cases);
}

/// ```python
/// def g():
///     yield (1, 2)
///     d[3] = 4
///     yield [5, 6]
///
/// def h():
///     yield (7, 8)
///     {}[9]
///
/// d = {}
/// print(dict(g()))
/// d.update(g()); print(d)
/// d.update(h())
/// ```
/// The iterator may change the dictionary that is filled. What it gave before
/// it raised stays there.
#[test]
fn update_takes_the_items_of_a_generator_that_may_change_the_target_or_raise() {
    let mut image = Image::new();
    let [g, h, d] = ["g", "h", "d"].map(|n| image.name(n));
    let [print, dict_, update] = ["print", "dict", "update"].map(|n| image.name(n));
    let yielding = |code: Asm| code.op(YIELD_VALUE).op(POP_TOP);
    let changing = yielding(tuple(a(), &[1, 2]))
        .small(4)
        .with(LOAD_GLOBAL, d)
        .small(3)
        .op(STORE_SUBSCR);
    let changing = yielding(list(changing, &[5, 6])).end();
    let raising = yielding(tuple(a(), &[7, 8]))
        .with(BUILD_MAP, 0)
        .small(9)
        .op(LOAD_SUBSCR)
        .op(POP_TOP)
        .end();
    let code = dict(define(&[g, h]), &[]).with(STORE_NAME, d);
    let code = show(code, print, |c| {
        c.with(LOAD_NAME, dict_)
            .with(LOAD_NAME, g)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    });
    let code = method(code, d, update, 1, |c| {
        c.with(LOAD_NAME, g).with(CALL_FUNCTION, 0)
    })
    .op(POP_TOP);
    let code = said(code, print, d);
    let code = method(code, d, update, 1, |c| {
        c.with(LOAD_NAME, h).with(CALL_FUNCTION, 0)
    })
    .op(POP_TOP);
    let children = std::vec![
        generator(g, Vec::new(), 8, changing),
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
            assert_eq!(output(vm), b"{1: 2, 5: 6}\n{3: 4, 1: 2, 5: 6}\n");
            let globals = vm.globals;
            let d = vm.global(globals, "d").unwrap();
            assert_eq!(crate::dict::len(&vm.heap, d).unwrap(), 4);
        });
    }
}

/// ```python
/// for x in range(200):
///     d = dict([(1, 2)], a=3).items()
/// print(d)
/// ```
/// A step that finds no room runs again as it was.
#[test]
fn a_dictionary_is_made_in_a_heap_that_is_often_full() {
    let mut image = Image::new();
    let [print, dict_, range, items] = ["print", "dict", "range", "items"].map(|n| image.name(n));
    let [x, d, k] = ["x", "d", "a"].map(|n| image.name(n));
    let code = for_loop(
        0,
        a(),
        |c| c.with(LOAD_NAME, range).int(200).with(CALL_FUNCTION, 1),
        x,
        |c| {
            tuple(c.with(LOAD_NAME, dict_), &[1, 2])
                .with(BUILD_LIST, 1)
                .with(LOAD_CONST_STRING, k)
                .small(3)
                .with(CALL_FUNCTION, 1 | 1 << 8)
                .with(LOAD_METHOD, items)
                .with(CALL_METHOD, 0)
                .with(STORE_NAME, d)
        },
    );
    let code = said(code, print, d);
    let image = image.build(Image::module(16, code.end()));
    prints(8 * 1024, &image, "dict_items([(1, 2), ('a', 3)])\n");
}

/// ```python
/// d = {1: 2, 3: 4}
/// for x in d.keys():
///     print(x); d.pop(x)
/// print(d)
/// d = {1: 2, 3: 4}
/// for x in d.keys():
///     print(x); d[5] = 6
/// ```
/// A walk of a view goes by position, so it sees a key that was added and
/// goes on past one that was removed.
#[test]
fn a_dictionary_may_change_while_a_view_of_it_is_walked() {
    let mut image = Image::new();
    let [print, d, x, keys, pop] = ["print", "d", "x", "keys", "pop"].map(|n| image.name(n));
    let view = |c: Asm| method(c, d, keys, 0, |c| c);
    let code = dict(a(), &[(1, 2), (3, 4)]).with(STORE_NAME, d);
    let code = for_loop(0, code, view, x, |c| {
        method(said(c, print, x), d, pop, 1, |c| c.with(LOAD_NAME, x)).op(POP_TOP)
    });
    let code = said(code, print, d);
    let code = dict(code, &[(1, 2), (3, 4)]).with(STORE_NAME, d);
    let code = for_loop(2, code, view, x, |c| {
        said(c, print, x)
            .small(6)
            .with(LOAD_NAME, d)
            .small(5)
            .op(STORE_SUBSCR)
    });
    let image = image.build(Image::module(16, code.end()));
    let expected = "1\n3\n{}\n1\n3\n5\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// d = {1: 2, 3: 4, 5: 6}
/// print(d.__getitem__(1)); print(d.__setitem__(7, 8)); print(d.__delitem__(1))
/// print(d)
/// del d[7]
/// print(d.popitem()); print(d)
/// ```
#[test]
fn the_item_methods_and_popitem_after_deletions() {
    let mut image = Image::new();
    let [print, d, popitem] = ["print", "d", "popitem"].map(|n| image.name(n));
    let [getitem, setitem, delitem] =
        ["__getitem__", "__setitem__", "__delitem__"].map(|n| image.name(n));
    let code = dict(a(), &[(1, 2), (3, 4), (5, 6)]).with(STORE_NAME, d);
    let code = show(code, print, |c| method(c, d, getitem, 1, |c| c.small(1)));
    let code = show(code, print, |c| {
        method(c, d, setitem, 2, |c| c.small(7).small(8))
    });
    let code = show(code, print, |c| method(c, d, delitem, 1, |c| c.small(1)));
    let code = said(code, print, d)
        .op(LOAD_NULL)
        .with(LOAD_NAME, d)
        .small(7)
        .op(STORE_SUBSCR);
    let code = show(code, print, |c| method(c, d, popitem, 0, |c| c));
    let code = said(code, print, d);
    let image = image.build(Image::module(16, code.end()));
    let expected = "2\nNone\nNone\n{3: 4, 5: 6, 7: 8}\n(5, 6)\n{3: 4}\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// `{}.pop((1,))` and `del {}[(1,)]` go through the frame for such a key,
/// which raises `KeyError` with it.
#[test]
fn a_missing_key_that_is_a_tuple_is_a_key_error() {
    let mut image = Image::new();
    let pop = image.name("pop");
    let cases = [
        tuple(a().with(BUILD_MAP, 0).with(LOAD_METHOD, pop), &[1]).with(CALL_METHOD, 1),
        tuple(a().op(LOAD_NULL).with(BUILD_MAP, 0), &[1])
            .op(STORE_SUBSCR)
            .op(LOAD_CONST_NONE),
    ];
    for code in cases {
        let image = image.build(Image::module(16, code.op(POP_TOP).end()));
        for fuel in [u32::MAX, 1] {
            let room = Room {
                fuel,
                ..Room::default()
            };
            run(room, &image, |vm, status| {
                assert_eq!(status, Status::Failed);
                assert!(
                    matches!(vm.error(), Some(Error::Key(_))),
                    "{:?}",
                    vm.error()
                );
            });
        }
    }
}

/// ```python
/// def g():
///     yield 1
///     yield 2
///
/// print(dict.fromkeys(g(), 0))
/// d = dict.fromkeys(range(12))
/// c = d.copy()
/// d.clear()
/// print(len(c)); print(11 in c); print(c[7])
/// ```
/// Twelve keys are more than a dictionary searches without an index.
#[test]
fn keys_from_a_generator_and_a_copy_with_an_index() {
    let mut image = Image::new();
    let [print, dict_, len, range] = ["print", "dict", "len", "range"].map(|n| image.name(n));
    let [g, d, c] = ["g", "d", "c"].map(|n| image.name(n));
    let [fromkeys, copy, clear] = ["fromkeys", "copy", "clear"].map(|n| image.name(n));
    let yielding = |code: Asm, n: i32| code.small(n).op(YIELD_VALUE).op(POP_TOP);
    let items = yielding(yielding(a(), 1), 2).end();
    let made = |c: Asm| c.with(LOAD_NAME, dict_).with(LOAD_METHOD, fromkeys);
    let code = show(define(&[g]), print, |c| {
        made(c)
            .with(LOAD_NAME, g)
            .with(CALL_FUNCTION, 0)
            .small(0)
            .with(CALL_METHOD, 2)
    });
    let code = made(code)
        .with(LOAD_NAME, range)
        .small(12)
        .with(CALL_FUNCTION, 1)
        .with(CALL_METHOD, 1)
        .with(STORE_NAME, d);
    let code = method(code, d, copy, 0, |c| c).with(STORE_NAME, c);
    let code = method(code, d, clear, 0, |c| c).op(POP_TOP);
    let code = show(code, print, |x| {
        x.with(LOAD_NAME, len)
            .with(LOAD_NAME, c)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |x| {
        x.small(11).with(LOAD_NAME, c).binary(BinaryOp::In)
    });
    let code = show(code, print, |x| {
        x.with(LOAD_NAME, c).small(7).op(LOAD_SUBSCR)
    });
    let children = std::vec![generator(g, Vec::new(), 8, items)];
    let image = image.build(module(0, children, code.end()));
    let expected = "{1: 0, 2: 0}\n12\nTrue\nNone\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}
