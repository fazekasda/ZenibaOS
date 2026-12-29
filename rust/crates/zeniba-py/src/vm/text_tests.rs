//! `str` and `bytes` in programs.

extern crate std;

use std::boxed::Box;
use std::string::String;
use std::vec;
use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::module;
use super::stepped_tests::{catching, finally, say, show};
use super::testing::{Asm, Image, Output, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::bind::{self, Arg};
use crate::heap::Kind;
use crate::memoryview;
use crate::opcode::*;

/// An expression, which pushes one value.
#[derive(Clone)]
enum E {
    S(String),
    /// `bytes(text, "utf-8")`.
    B(&'static str),
    I(i32),
    List(Vec<E>),
    Op(BinaryOp, Box<E>, Box<E>),
    Item(Box<E>, Box<E>),
    Slice(Option<i32>, Option<i32>, Option<i32>),
    Call(&'static str, Vec<E>),
    Name(&'static str),
    Nil,
    Tuple(Vec<E>),
    Method(Box<E>, &'static str, Vec<E>),
    /// A method call with keyword arguments.
    Keywords(Box<E>, &'static str, Vec<E>, Vec<(&'static str, E)>),
    Dict(Vec<(E, E)>),
    /// Binds the value to `x`, runs the statements and gives `x`.
    Bind(Box<E>, Vec<E>),
    /// The statement `x[index] = value`.
    Put(Box<E>, Box<E>),
    /// The statement `x += value`.
    Augment(Box<E>),
    /// The statement `target[index] = value`.
    Store(Box<E>, Box<E>, Box<E>),
    /// The statement `name = value`.
    Let(&'static str, Box<E>),
    /// `value.name`.
    Attr(Box<E>, &'static str),
}

use E::I;

fn s(text: &str) -> E {
    E::S(text.into())
}

fn b(text: &'static str) -> E {
    E::B(text)
}

fn op(operator: BinaryOp, left: E, right: E) -> E {
    E::Op(operator, Box::new(left), Box::new(right))
}

fn at(value: E, index: E) -> E {
    E::Item(Box::new(value), Box::new(index))
}

fn slice(value: E, start: Option<i32>, stop: Option<i32>) -> E {
    at(value, E::Slice(start, stop, Option::None))
}

fn call(name: &'static str, args: &[E]) -> E {
    E::Call(name, args.to_vec())
}

fn method(value: E, name: &'static str, args: &[E]) -> E {
    E::Method(Box::new(value), name, args.to_vec())
}

fn push(image: &mut Image, code: Asm, value: &E) -> Asm {
    match value {
        E::S(text) => {
            let name = image.name(text);
            code.with(LOAD_CONST_STRING, name)
        }
        E::B(text) => {
            let value = call("bytes", &[s(text), s("utf-8")]);
            push(image, code, &value)
        }
        E::I(n) => code.int(*n),
        E::Nil => code.op(LOAD_CONST_NONE),
        // A constant, which the compiler never loads by its name.
        E::Name("True") => code.op(LOAD_CONST_TRUE),
        E::Name(name) => {
            let name = image.name(name);
            code.with(LOAD_NAME, name)
        }
        E::Tuple(items) => {
            let code = push_all(image, code, items);
            code.with(BUILD_TUPLE, items.len() as u32)
        }
        E::List(items) => {
            let code = push_all(image, code, items);
            code.with(BUILD_LIST, items.len() as u32)
        }
        E::Op(operator, left, right) => {
            let code = push(image, code, left);
            push(image, code, right).binary(*operator)
        }
        E::Item(value, index) => {
            let code = push(image, code, value);
            push(image, code, index).op(LOAD_SUBSCR)
        }
        E::Slice(start, stop, step) => {
            let part = |code: Asm, n: &Option<i32>| match n {
                Some(n) => code.int(*n),
                Option::None => code.op(LOAD_CONST_NONE),
            };
            let code = part(part(code, start), stop);
            match step {
                Some(_) => part(code, step).with(BUILD_SLICE, 3),
                Option::None => code.with(BUILD_SLICE, 2),
            }
        }
        E::Call(name, args) => {
            let name = image.name(name);
            let code = push_all(image, code.with(LOAD_NAME, name), args);
            code.with(CALL_FUNCTION, args.len() as u32)
        }
        E::Method(value, name, args) => {
            let name = image.name(name);
            let code = push(image, code, value).with(LOAD_METHOD, name);
            push_all(image, code, args).with(CALL_METHOD, args.len() as u32)
        }
        E::Keywords(value, name, args, keywords) => {
            let name = image.name(name);
            let code = push(image, code, value).with(LOAD_METHOD, name);
            let mut code = push_all(image, code, args);
            for (key, value) in keywords {
                let key = image.name(key);
                code = push(image, code.with(LOAD_CONST_STRING, key), value);
            }
            let count = args.len() + (keywords.len() << 8);
            code.with(CALL_METHOD, count as u32)
        }
        E::Bind(value, statements) => {
            let x = image.name("x");
            let mut code = push(image, code, value).with(STORE_NAME, x);
            for statement in statements {
                code = push(image, code, statement);
                if !matches!(
                    statement,
                    E::Put(..) | E::Augment(_) | E::Store(..) | E::Let(..)
                ) {
                    code = code.op(POP_TOP);
                }
            }
            code.with(LOAD_NAME, x)
        }
        E::Put(index, value) => {
            let x = image.name("x");
            let code = push(image, code, value).with(LOAD_NAME, x);
            push(image, code, index).op(STORE_SUBSCR)
        }
        E::Store(target, index, value) => {
            let code = push(image, code, value);
            let code = push(image, code, target);
            push(image, code, index).op(STORE_SUBSCR)
        }
        E::Let(name, value) => {
            let name = image.name(name);
            push(image, code, value).with(STORE_NAME, name)
        }
        E::Attr(value, name) => {
            let name = image.name(name);
            push(image, code, value).with(LOAD_ATTR, name)
        }
        E::Augment(value) => {
            let x = image.name("x");
            let code = push(image, code.with(LOAD_NAME, x), value);
            code.binary(BinaryOp::InplaceAdd).with(STORE_NAME, x)
        }
        E::Dict(pairs) => {
            let mut code = code.with(BUILD_MAP, pairs.len() as u32);
            for (key, value) in pairs {
                code = push(image, code, value);
                code = push(image, code, key).op(STORE_MAP);
            }
            code
        }
    }
}

fn push_all(image: &mut Image, code: Asm, values: &[E]) -> Asm {
    values
        .iter()
        .fold(code, |code, value| push(image, code, value))
}

/// Prints each value and expects its line, with all the fuel at once and with
/// 1 at a time.
fn check(arena: usize, cases: &[(E, &str)]) {
    let mut image = Image::new();
    let print = image.name("print");
    let mut code = Asm::default();
    let mut expected = String::new();
    for (value, line) in cases {
        code = show(code, print, |code| push(&mut image, code, value));
        expected.push_str(line);
        expected.push('\n');
    }
    let image = image.build(Image::module(16, code.end()));
    prints(arena, &image, &expected);
}

/// Runs the value and expects it to raise.
fn fails(value: E, expected: fn(Error) -> bool) {
    let mut image = Image::new();
    let code = push(&mut image, Asm::default(), &value);
    let image = image.build(Image::module(16, code.op(POP_TOP).end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        let error = vm.error().unwrap();
        assert!(expected(error), "{error:?}");
    });
}

#[test]
fn texts_are_joined_and_repeated() {
    use BinaryOp::{Add, Multiply};
    check(
        32 * 1024,
        &[
            (op(Add, s("a"), s("b")), "ab"),
            (op(Add, s(""), s("b")), "b"),
            (op(Add, b("a"), s("b")), "b'ab'"),
            (op(Add, b("a"), b("")), "b'a'"),
            (op(Multiply, s("ab"), I(3)), "ababab"),
            (op(Multiply, I(3), s("ab")), "ababab"),
            (op(Multiply, s("ab"), I(-1)), ""),
            (op(Multiply, b("ab"), I(2)), "b'abab'"),
            (op(Multiply, b("ab"), I(0)), "b''"),
        ],
    );
}

#[test]
fn texts_are_searched_and_compared() {
    use BinaryOp::{Equal, In, Less, More, MoreEqual, NotEqual};
    check(
        32 * 1024,
        &[
            (op(In, s("bc"), s("abcd")), "True"),
            (op(In, s(""), s("")), "True"),
            (op(In, s("abcd"), s("bc")), "False"),
            (op(In, s("aab"), s("aaab")), "True"),
            (op(In, I(97), b("abc")), "True"),
            (op(In, I(256), b("a")), "False"),
            (op(In, b("b"), b("abc")), "True"),
            (op(In, s("b"), b("abc")), "True"),
            (op(Less, s("a"), s("b")), "True"),
            (op(Less, s("ab"), s("a")), "False"),
            (op(More, s("\u{e9}"), s("z")), "True"),
            (op(MoreEqual, b("abc"), b("abc")), "True"),
            (op(Equal, s("a"), b("a")), "False"),
            (op(NotEqual, s("a"), b("a")), "True"),
            (op(Equal, b("ab"), b("ab")), "True"),
        ],
    );
}

#[test]
fn a_str_is_indexed_by_characters_and_bytes_by_bytes() {
    // Characters of 1, 2, 3 and 4 bytes.
    let text = || s("a\u{e9}\u{20ac}\u{1f600}");
    let bytes = || b("abcd");
    check(
        32 * 1024,
        &[
            (at(text(), I(1)), "\u{e9}"),
            (at(text(), I(-1)), "\u{1f600}"),
            (at(text(), I(-4)), "a"),
            (slice(text(), Some(1), Some(3)), "\u{e9}\u{20ac}"),
            (slice(text(), Some(-2), Option::None), "\u{20ac}\u{1f600}"),
            (slice(text(), Option::None, Some(-3)), "a"),
            (slice(text(), Some(3), Some(1)), ""),
            (slice(text(), Some(10), Option::None), ""),
            (slice(text(), Some(-10), Some(2)), "a\u{e9}"),
            (at(text(), E::Slice(Option::None, Some(1), Some(1))), "a"),
            (at(bytes(), I(1)), "98"),
            (at(bytes(), I(-1)), "100"),
            (slice(bytes(), Some(1), Some(3)), "b'bc'"),
            (slice(bytes(), Some(-100), Some(100)), "b'abcd'"),
            (slice(bytes(), Some(3), Some(1)), "b''"),
        ],
    );
}

#[test]
fn texts_and_bytes_are_made_from_each_other() {
    let bad = || call("bytes", &[E::List([I(97), I(255), I(98)].to_vec())]);
    let decoded = |how| call("str", &[bad(), s("utf-8"), s(how)]);
    check(
        32 * 1024,
        &[
            (call("bytes", &[]), "b''"),
            (call("bytes", &[I(3)]), "b'\\x00\\x00\\x00'"),
            (call("bytes", &[s("\u{e9}"), s("utf-8")]), "b'\\xc3\\xa9'"),
            (call("bytes", &[E::List([I(65), I(66)].to_vec())]), "b'AB'"),
            (call("str", &[b("ab"), s("utf-8")]), "ab"),
            (method(b("ab"), "decode", &[]), "ab"),
            (method(s("\u{e9}"), "encode", &[]), "b'\\xc3\\xa9'"),
            (method(s("a"), "encode", &[s("ascii")]), "b'a'"),
            (decoded("ignore"), "ab"),
            (decoded("replace"), "a\u{fffd}b"),
            (call("str", &[b("a'")]), "b\"a'\""),
            (call("repr", &[s("a'\n")]), "\"a'\\n\""),
            (call("len", &[s("a\u{e9}")]), "2"),
            (call("len", &[b("a\u{e9}")]), "3"),
            (call("ord", &[s("\u{20ac}")]), "8364"),
            (call("ord", &[b("a")]), "97"),
            (call("chr", &[I(8364)]), "\u{20ac}"),
            (
                op(
                    BinaryOp::Equal,
                    call("hash", &[s("abc")]),
                    call("hash", &[op(BinaryOp::Add, s("a"), s("bc"))]),
                ),
                "True",
            ),
        ],
    );
}

#[test]
fn wrong_texts_and_indexes_raise() {
    use BinaryOp::{Add, In};
    fails(op(Add, s("a"), b("b")), |e| {
        matches!(e, Error::UnsupportedBinary { .. })
    });
    fails(op(In, I(1), s("a")), |e| {
        matches!(e, Error::KeywordNotStr(_))
    });
    fails(at(s("a"), I(1)), |e| e == Error::StringIndexRange);
    fails(at(s("a"), I(-2)), |e| e == Error::StringIndexRange);
    fails(at(s("a"), s("a")), |e| matches!(e, Error::StringIndex(_)));
    fails(
        at(s("a"), E::Slice(Option::None, Option::None, Some(2))),
        |e| e == Error::SliceStep,
    );
    fails(
        at(b("a"), E::Slice(Option::None, Option::None, Some(0))),
        |e| e == Error::SliceStepZero,
    );
    fails(call("bytes", &[s("a")]), |e| e == Error::NoEncoding);
    fails(call("bytes", &[I(1), s("utf-8")]), |e| {
        e == Error::WrongArguments
    });
    fails(call("bytes", &[E::List([I(256)].to_vec())]), |e| {
        e == Error::ByteRange
    });
    fails(call("bytes", &[s("a"), s("latin-1")]), |e| {
        matches!(e, Error::UnknownEncoding(_))
    });
    fails(
        call(
            "str",
            &[call("bytes", &[E::List([I(255)].to_vec())]), s("utf-8")],
        ),
        |e| e == Error::Raised(crate::object::UNICODE_ERROR),
    );
    fails(call("chr", &[I(0x11_0000)]), |e| e == Error::CharRange);
    fails(call("chr", &[I(0xd800)]), |e| {
        e == Error::Raised(crate::object::UNICODE_ERROR)
    });
    fails(call("ord", &[s("ab")]), |e| e == Error::OrdLength(2));
    fails(call("ord", &[s("abcdef")]), |e| e == Error::OrdLength(6));
}

/// Texts of 40 and 48 KB, far above one step. The results that are dropped
/// fill the arena, so it is collected while the jobs go on.
#[test]
fn long_texts_are_worked_on_in_steps() {
    use BinaryOp::{Add, Equal, In, Less, Multiply};
    let long = || op(Multiply, s("ab"), I(20_000));
    let wide = || op(Multiply, s("a\u{e9}\u{20ac}"), I(8_000));
    let twice = || op(Add, long(), long());
    check(
        320 * 1024,
        &[
            (call("len", &[twice()]), "80000"),
            (call("len", &[twice()]), "80000"),
            (op(Equal, twice(), op(Multiply, long(), I(2))), "True"),
            (op(Less, long(), op(Add, long(), s("a"))), "True"),
            (op(In, s("ba\u{e9}"), long()), "False"),
            (op(In, s("bab"), long()), "True"),
            (call("len", &[wide()]), "24000"),
            (at(wide(), I(-1)), "\u{20ac}"),
            (at(wide(), I(10_000)), "\u{e9}"),
            (call("len", &[slice(wide(), Some(1), Some(-1))]), "23998"),
            (
                call(
                    "len",
                    &[method(method(wide(), "encode", &[]), "decode", &[])],
                ),
                "24000",
            ),
            (call("len", &[call("repr", &[long()])]), "40002"),
            (
                op(
                    Equal,
                    call("hash", &[twice()]),
                    call("hash", &[op(Multiply, long(), I(2))]),
                ),
                "True",
            ),
            (call("len", &[call("bytes", &[I(50_000)])]), "50000"),
        ],
    );
}

/// ```python
/// try:
///     value
/// except Exception as e:
///     print(e)
/// ```
#[test]
fn the_errors_have_their_texts() {
    let cases = [
        (at(s("a"), I(5)), "string index out of range"),
        (
            at(s("a"), s("a")),
            "string indices must be integers, not str",
        ),
        (
            at(s("a"), E::Slice(Option::None, Option::None, Some(2))),
            "only slices with step=1 (aka None) are supported",
        ),
        (call("bytes", &[s("a"), s("x")]), "unknown encoding: x"),
        (
            method(b("ab"), "find", &[s("a")]),
            "can't convert 'str' object to bytes implicitly",
        ),
        (
            method(
                b("abc"),
                "find",
                &[b("a"), op(BinaryOp::TrueDivide, I(1), I(1))],
            ),
            "bytes indices must be integers, not float",
        ),
        (call("chr", &[I(-1)]), "char not in range(0x110000)"),
        (
            call("ord", &[s("ab")]),
            "ord() expected a character, but string of length 2 found",
        ),
    ];
    for (value, text) in cases {
        let mut image = Image::new();
        let [print, class, error] = ["print", "Exception", "e"].map(|name| image.name(name));
        let code = push(&mut image, Asm::default().forward(SETUP_EXCEPT, 0), &value)
            .op(POP_TOP)
            .forward(POP_EXCEPT_JUMP, 2)
            .label(0)
            .op(DUP_TOP)
            .with(LOAD_NAME, class)
            .binary(BinaryOp::ExceptionMatch)
            .jump(POP_JUMP_IF_FALSE, 1)
            .with(STORE_NAME, error)
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, error)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .forward(POP_EXCEPT_JUMP, 2)
            .label(1)
            .op(END_FINALLY)
            .label(2);
        let image = image.build(module(1, Vec::new(), code.end()));
        let mut expected = String::from(text);
        expected.push('\n');
        prints(32 * 1024, &image, &expected);
    }
}

/// `"|".join(value)`, which shows the items of a list or tuple.
fn joined(value: E) -> E {
    method(s("|"), "join", &[value])
}

fn list(items: &[E]) -> E {
    E::List(items.to_vec())
}

fn tuple(items: &[E]) -> E {
    E::Tuple(items.to_vec())
}

fn repr(value: E) -> E {
    call("repr", &[value])
}

#[test]
fn a_needle_is_found_and_counted() {
    let hello = |name, args: &[E]| method(s("hello"), name, args);
    // Characters of 1 and 3 bytes.
    let euro = |name, args: &[E]| method(s("a\u{20ac}b\u{20ac}"), name, args);
    check(
        32 * 1024,
        &[
            (hello("find", &[s("l")]), "2"),
            (hello("rfind", &[s("l")]), "3"),
            (hello("index", &[s("lo")]), "3"),
            (hello("rindex", &[s("h")]), "0"),
            (hello("find", &[s("z")]), "-1"),
            (hello("find", &[s("")]), "0"),
            (hello("rfind", &[s("")]), "5"),
            (hello("find", &[s(""), I(10)]), "5"),
            (hello("find", &[s("l"), I(3)]), "3"),
            (hello("find", &[s("l"), I(0), I(2)]), "-1"),
            (hello("find", &[s("l"), I(-2), E::Nil]), "3"),
            (hello("find", &[s("hello!")]), "-1"),
            (euro("find", &[s("\u{20ac}")]), "1"),
            (euro("rfind", &[s("\u{20ac}")]), "3"),
            (euro("find", &[s("b"), I(2)]), "2"),
            (method(b("hello"), "find", &[I(108)]), "2"),
            (method(s("aaaa"), "count", &[s("aa")]), "2"),
            (hello("count", &[s("")]), "6"),
            (euro("count", &[s("")]), "5"),
            (hello("count", &[s("l"), I(3)]), "1"),
            (hello("count", &[s("l"), I(4), I(2)]), "0"),
            (hello("count", &[s("hello!")]), "0"),
            (hello("startswith", &[s("he")]), "True"),
            (hello("endswith", &[s("lo")]), "True"),
            (hello("startswith", &[tuple(&[s("x"), s("h")])]), "True"),
            (hello("endswith", &[tuple(&[])]), "False"),
            (hello("startswith", &[s("l"), I(2)]), "True"),
            (hello("endswith", &[s("l"), I(0), I(4)]), "True"),
            (hello("startswith", &[s("hello!")]), "False"),
            (method(s("abc"), "startswith", &[s(""), I(2), I(1)]), "True"),
        ],
    );
}

#[test]
fn ends_are_stripped_and_case_is_changed() {
    let of = |text: &str, name, args: &[E]| repr(method(s(text), name, args));
    check(
        32 * 1024,
        &[
            (of("  a b \t\n", "strip", &[]), "'a b'"),
            (of("  a b \t\n", "lstrip", &[]), "'a b \\t\\n'"),
            (of("xxaxx", "rstrip", &[s("x")]), "'xxa'"),
            (
                of("\u{e9}\u{20ac}\u{e9}", "strip", &[s("\u{e9}")]),
                "'\u{20ac}'",
            ),
            (of("aaa", "strip", &[s("a")]), "''"),
            (of("abc", "strip", &[s("")]), "'abc'"),
            (of("", "strip", &[]), "''"),
            (repr(method(b("  a "), "strip", &[])), "b'a'"),
            (of("Ab\u{c9}", "lower", &[]), "'ab\u{c9}'"),
            (of("aB\u{e9}", "upper", &[]), "'AB\u{e9}'"),
            (repr(method(E::Name("str"), "upper", &[s("a")])), "'A'"),
            (repr(method(b("aB"), "upper", &[])), "b'AB'"),
            (of("ab", "center", &[I(5)]), "' ab  '"),
            (of("ab", "center", &[I(1)]), "'ab'"),
            (of("\u{e9}", "center", &[I(3)]), "' \u{e9} '"),
            (method(s("  \t"), "isspace", &[]), "True"),
            (method(s(""), "isspace", &[]), "False"),
            (method(s("ab"), "isalpha", &[]), "True"),
            (method(s("a1"), "isalpha", &[]), "False"),
            (method(s("12"), "isdigit", &[]), "True"),
            (method(s("A1"), "isupper", &[]), "True"),
            (method(s("1"), "isupper", &[]), "False"),
            (method(s("aB"), "islower", &[]), "False"),
            (method(s("a1"), "islower", &[]), "True"),
        ],
    );
}

#[test]
fn texts_are_split_and_joined() {
    let split = |text: &str, args: &[E]| joined(method(s(text), "split", args));
    let rsplit = |text: &str, args: &[E]| joined(method(s(text), "rsplit", args));
    let count = |text: &str, args: &[E]| call("len", &[method(s(text), "split", args)]);
    check(
        32 * 1024,
        &[
            (split("a b  c ", &[]), "a|b|c"),
            (split("a b  c ", &[E::Nil, I(1)]), "a|b  c "),
            (split(" a ", &[E::Nil, I(0)]), "a "),
            (split("a,b,,c", &[s(",")]), "a|b||c"),
            (split("a,b,,c", &[s(","), I(1)]), "a|b,,c"),
            (split("abc", &[s(",")]), "abc"),
            (split(",a,", &[s(",")]), "|a|"),
            (split("aaa", &[s("aa")]), "|a"),
            (split("abcdefgh ij", &[]), "abcdefgh|ij"),
            (count("", &[]), "0"),
            (count("   ", &[]), "0"),
            (count("", &[s(",")]), "1"),
            (rsplit("a,b,,c", &[s(","), I(1)]), "a,b,|c"),
            (rsplit("a,b,c", &[s(","), I(-1)]), "a|b|c"),
            (rsplit("a,b,c", &[s(","), I(9)]), "a|b|c"),
            (rsplit("a,b", &[s(","), I(0)]), "a,b"),
            (rsplit("aaa", &[s("aa"), I(1)]), "a|"),
            (rsplit("", &[s(","), I(1)]), ""),
            (rsplit("a b", &[]), "a|b"),
            (
                joined(method(s("a\nb\r\nc\rd"), "splitlines", &[])),
                "a|b|c|d",
            ),
            (
                repr(joined(method(s("a\nb\r\nc\rd"), "splitlines", &[I(1)]))),
                "'a\\n|b\\r\\n|c\\r|d'",
            ),
            (call("len", &[method(s("\n\n"), "splitlines", &[])]), "2"),
            (
                joined(method(s("a=b=c"), "partition", &[s("=")])),
                "a|=|b=c",
            ),
            (
                joined(method(s("a=b=c"), "rpartition", &[s("=")])),
                "a=b|=|c",
            ),
            (joined(method(s("abc"), "partition", &[s("x")])), "abc||"),
            (joined(method(s("abc"), "rpartition", &[s("x")])), "||abc"),
            (joined(list(&[s("a"), s("bb"), s("c")])), "a|bb|c"),
            (joined(list(&[])), ""),
            (method(s(", "), "join", &[s("abc")]), "a, b, c"),
            (method(b("-"), "join", &[list(&[b("a"), b("b")])]), "b'a-b'"),
        ],
    );
}

#[test]
fn texts_are_replaced_and_written_as_hex() {
    let replace = |text: &str, args: &[E]| repr(method(s(text), "replace", args));
    let raw = || call("bytes", &[list(&[I(0), I(255), I(16)])]);
    check(
        32 * 1024,
        &[
            (replace("aaa", &[s("a"), s("bb")]), "'bbbbbb'"),
            (replace("aaa", &[s("a"), s("b"), I(2)]), "'bba'"),
            (replace("aaa", &[s("a"), s("b"), I(0)]), "'aaa'"),
            (replace("abc", &[s(""), s("-")]), "'-a-b-c-'"),
            (
                replace("\u{e9}\u{20ac}", &[s(""), s(".")]),
                "'.\u{e9}.\u{20ac}.'",
            ),
            (replace("abc", &[s(""), s("-"), I(2)]), "'-a-bc'"),
            (replace("", &[s(""), s("x")]), "'x'"),
            (replace("abc", &[s("x"), s("y")]), "'abc'"),
            (replace("abc", &[s("abcd"), s("")]), "'abc'"),
            (replace("hello", &[s("l"), s("")]), "'heo'"),
            (method(raw(), "hex", &[]), "00ff10"),
            (method(raw(), "hex", &[s(":")]), "00:ff:10"),
            (
                method(E::Name("bytes"), "fromhex", &[s("00 FF10")]),
                "b'\\x00\\xff\\x10'",
            ),
            (method(b(""), "fromhex", &[s("41")]), "b'A'"),
            (method(E::Name("bytes"), "fromhex", &[s("")]), "b''"),
        ],
    );
}

#[test]
fn methods_refuse_wrong_arguments() {
    fails(method(E::Name("str"), "upper", &[b("a")]), |e| {
        e == Error::WrongArgumentType
    });
    fails(method(s("a"), "find", &[I(1)]), |e| {
        matches!(e, Error::KeywordNotStr(_))
    });
    fails(method(b("a"), "find", &[I(256)]), |e| e == Error::ByteRange);
    fails(method(s("a"), "index", &[s("z")]), |e| {
        e == Error::SubstringNotFound
    });
    fails(method(s("a"), "split", &[s("")]), |e| {
        e == Error::EmptySeparator
    });
    fails(method(s("a"), "partition", &[s("")]), |e| {
        e == Error::EmptySeparator
    });
    fails(method(s("a"), "rsplit", &[E::Nil, I(1)]), |e| {
        e == Error::RsplitNone
    });
    fails(joined(list(&[I(1)])), |e| e == Error::JoinItem);
    fails(method(E::Name("bytes"), "fromhex", &[s("0g")]), |e| {
        e == Error::NonHexDigit
    });
}

/// Methods on texts of tens of KB, whose pieces are longer than one step.
#[test]
fn long_texts_go_through_the_methods_in_steps() {
    use BinaryOp::{Add, Multiply};
    let many = |text, n| op(Multiply, s(text), I(n));
    let words = || op(Add, op(Add, many("x", 20_000), s(" ")), many("y", 20_000));
    let spaced = || op(Add, op(Add, many(" ", 20_000), s("a")), many(" ", 20_000));
    let len = |value| call("len", &[value]);
    check(
        400 * 1024,
        &[
            (len(at(method(words(), "split", &[]), I(1))), "20000"),
            (
                len(at(method(words(), "rsplit", &[s(" "), I(1)]), I(0))),
                "20000",
            ),
            (
                len(at(method(words(), "partition", &[s(" ")]), I(2))),
                "20000",
            ),
            (method(words(), "find", &[s("y")]), "20001"),
            (method(words(), "rfind", &[s("x")]), "19999"),
            (method(words(), "count", &[s("y")]), "20000"),
            (len(method(words(), "upper", &[])), "40001"),
            (len(method(spaced(), "strip", &[])), "1"),
            (len(method(words(), "replace", &[s("x"), s("zz")])), "60001"),
            (len(method(s("a"), "center", &[I(50_000)])), "50000"),
            (
                len(method(
                    s(","),
                    "join",
                    &[method(many("a ", 3_000), "split", &[])],
                )),
                "5999",
            ),
            (
                len(method(E::Name("bytes"), "fromhex", &[many("ab", 20_000)])),
                "20000",
            ),
            (
                len(method(call("bytes", &[I(20_000)]), "hex", &[])),
                "40000",
            ),
            (method(words(), "startswith", &[many("x", 20_000)]), "True"),
        ],
    );
}

/// `"a\nb".splitlines(keepends=True)`.
#[test]
fn splitlines_takes_keepends_by_name() {
    let mut image = Image::new();
    let [print, len, name, keepends, text] =
        ["print", "len", "splitlines", "keepends", "a\nb"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, len)
        .with(LOAD_CONST_STRING, text)
        .with(LOAD_METHOD, name)
        .with(LOAD_CONST_STRING, keepends)
        .op(LOAD_CONST_TRUE)
        .with(CALL_METHOD, 1 << 8)
        .small(0)
        .op(LOAD_SUBSCR)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    prints(32 * 1024, &image, "2\n");
}
#[test]
fn an_item_of_bytes_beyond_a_word_overflows() {
    let large = op(BinaryOp::Lshift, I(1), I(40));
    fails(call("bytes", &[E::List([large].to_vec())]), |e| {
        e == Error::IntOverflow
    });
}

#[test]
fn a_bound_far_beyond_a_long_text_is_cut_to_it() {
    let (low, high) = (I(-1_000_000_000), I(1_000_000_000));
    for long in [
        op(BinaryOp::Multiply, s("a"), I(20_000)),
        op(BinaryOp::Multiply, b("a"), I(20_000)),
    ] {
        let needle = slice(long.clone(), Some(0), Some(1));
        let of = |name, args: [E; 2]| {
            let [start, end] = args;
            method(long.clone(), name, &[needle.clone(), start, end])
        };
        check(
            200 * 1024,
            &[
                (of("find", [I(0), high.clone()]), "0"),
                (of("rfind", [low.clone(), high.clone()]), "19999"),
                (of("find", [high.clone(), high.clone()]), "-1"),
                (of("count", [low.clone(), high.clone()]), "20000"),
                (of("count", [low.clone(), low.clone()]), "0"),
                (of("endswith", [low.clone(), high.clone()]), "True"),
            ],
        );
    }
}

/// 6000 items with a separator of 200,000 bytes between them are more than
/// 2^30 bytes, which no arena holds.
#[test]
fn a_join_that_no_arena_holds_is_a_memory_error() {
    let many = op(BinaryOp::Multiply, s("a "), I(6_000));
    let value = method(
        op(BinaryOp::Multiply, s("-"), I(200_000)),
        "join",
        &[method(many, "split", &[])],
    );
    let mut image = Image::new();
    let code = push(&mut image, Asm::default(), &value);
    let image = image.build(Image::module(16, code.op(POP_TOP).end()));
    let room = Room {
        arena: 600 * 1024,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::MemoryError));
    });
}

/// A short `split` costs what its five bytes and three items do, not a step
/// for each item.
#[test]
fn a_short_split_uses_little_fuel() {
    let value = call("len", &[method(s("a,b,c"), "split", &[s(",")])]);
    let mut image = Image::new();
    let print = image.name("print");
    let code = show(Asm::default(), print, |code| push(&mut image, code, &value));
    let image = image.build(Image::module(16, code.end()));
    run_with(
        Room::default(),
        &image,
        |vm| assert_eq!(vm.run(200), Status::Finished),
        |_, status| assert_eq!(status, Status::Finished),
    );
}

fn keywords(value: E, args: &[E], pairs: &[(&'static str, E)]) -> E {
    E::Keywords(Box::new(value), "format", args.to_vec(), pairs.to_vec())
}

fn format(pattern: &str, args: &[E]) -> E {
    method(s(pattern), "format", args)
}

fn modulo(pattern: E, argument: E) -> E {
    op(BinaryOp::Modulo, pattern, argument)
}

/// The expected lines follow `mp_obj_str_format_helper`. An f-string is a
/// call of `format` after the lexer, so `f"{x:>4}"` is `"{:>4}".format(x)`.
#[test]
fn fields_of_format() {
    check(
        64 * 1024,
        &[
            (format("{} {}", &[I(1), s("a")]), "1 a"),
            (format("{1}{0}", &[s("a"), s("b")]), "ba"),
            (
                keywords(s("{x}-{y}"), &[], &[("x", I(1)), ("y", I(2))]),
                "1-2",
            ),
            (keywords(s("{}{w}"), &[I(1)], &[("w", I(2))]), "12"),
            (format("{{}}", &[]), "{}"),
            (format("{!r}", &[s("a")]), "'a'"),
            (format("{:>4}|", &[s("ab")]), "  ab|"),
            (format("{:^5}|", &[s("ab")]), " ab  |"),
            (format("{:<4}|", &[I(7)]), "7   |"),
            (format("{:05}", &[I(-3)]), "-0003"),
            (format("{:05}", &[s("ab")]), "ab000"),
            (format("{:{}}|", &[s("a"), I(4)]), "a   |"),
            (
                format("{:x} {:X} {:#o} {:#b}", &[I(255), I(255), I(8), I(5)]),
                "ff FF 0o10 0b101",
            ),
            (format("{:,}", &[I(1_234_567)]), "1,234,567"),
            (format("{:+} {: }", &[I(3), I(3)]), "+3  3"),
            (format("{:c}{:c}", &[I(65), I(0x20ac)]), "A\u{20ac}"),
            (
                format("{:d} {}", &[E::Name("True"), E::Name("True")]),
                "1 True",
            ),
            (format("{:e}", &[I(1)]), "1.000000e+00"),
            (
                format(
                    "{:.2}|{:.3}|{:.1}|",
                    &[s("\u{e9}\u{20ac}"), s("\u{e9}\u{20ac}"), s("\u{e9}")],
                ),
                "\u{e9}|\u{e9}||",
            ),
            (format("{:5}|", &[b("ab")]), "ab   |"),
            (method(b("{}-{}"), "format", &[I(1), s("a")]), "b'1-a'"),
            (format("{}", &[b("a")]), "b'a'"),
            (
                format("{}", &[op(BinaryOp::Power, I(10), I(20))]),
                "100000000000000000000",
            ),
            (
                format("{:,}", &[op(BinaryOp::Power, I(10), I(12))]),
                "1,000,000,000,000",
            ),
            (call("len", &[format("{:>20000}", &[s("a")])]), "20000"),
        ],
    );
}

/// The expected lines follow `str_modulo_format` and `mp_print_mp_int`.
#[test]
fn conversions_of_modulo() {
    let dict = E::Dict(Vec::from([(s("a"), s("x")), (s("b"), I(2))]));
    check(
        64 * 1024,
        &[
            (modulo(s("%s-%s"), tuple(&[s("a"), I(1)])), "a-1"),
            (modulo(s("%r"), s("a")), "'a'"),
            (modulo(s("%d%%"), I(5)), "5%"),
            (modulo(s("%05d"), I(-3)), "-0003"),
            (modulo(s("%-05d|"), I(3)), "30000|"),
            (modulo(s("%05s|"), s("ab")), "   ab|"),
            (
                modulo(s("%x %#X %#o %o"), tuple(&[I(255), I(255), I(8), I(8)])),
                "ff 0XFF 0o10 10",
            ),
            (modulo(s("%.3d"), I(5)), "005"),
            (modulo(s("%*d|"), tuple(&[I(4), I(7)])), "   7|"),
            (modulo(s("%-*d|"), tuple(&[I(4), I(7)])), "7   |"),
            (modulo(s("%.*s"), tuple(&[I(2), s("abc")])), "ab"),
            (modulo(s("%c%c"), tuple(&[I(65), s("b")])), "Ab"),
            (modulo(s("%(a)s/%(b)d"), dict), "x/2"),
            (modulo(b("%s-%d"), tuple(&[b("ab"), I(3)])), "b'ab-3'"),
            (modulo(s("%s"), b("ab")), "b'ab'"),
            (
                modulo(s("%s %s"), tuple(&[E::Nil, E::Name("True")])),
                "None True",
            ),
            (modulo(s("no conversion"), tuple(&[])), "no conversion"),
            (
                modulo(s("%d"), op(BinaryOp::Power, I(10), I(20))),
                "100000000000000000000",
            ),
        ],
    );
}

#[test]
fn wrong_format_strings() {
    use crate::FormatText;
    let text = |pattern: &str, args: &[E]| format(pattern, args);
    fails(text("{", &[]), |e| {
        e == Error::Format(FormatText::Unmatched)
    });
    fails(text("}", &[]), |e| {
        e == Error::Format(FormatText::SingleBrace)
    });
    fails(text("{!x}", &[I(1)]), |e| {
        e == Error::Format(FormatText::BadConversion)
    });
    fails(text("{0}{}", &[I(1)]), |e| {
        e == Error::Format(FormatText::ToAutomatic)
    });
    fails(text("{}{0}", &[I(1)]), |e| {
        e == Error::Format(FormatText::ToManual)
    });
    fails(text("{}", &[]), |e| matches!(e, Error::IndexRange(_)));
    fails(text("{x}", &[]), |e| matches!(e, Error::Key(_)));
    fails(text("{0.a}", &[I(1)]), |e| {
        e == Error::AttributesUnsupported
    });
    fails(text("{:q}", &[I(1)]), |e| {
        e == Error::Format(FormatText::Invalid)
    });
    fails(text("{:s}", &[I(1)]), |e| {
        matches!(e, Error::UnknownFormat { code: b's', .. })
    });
    fails(text("{:d}", &[s("a")]), |e| {
        matches!(e, Error::UnknownFormat { code: b'd', .. })
    });
    fails(text("{:=5}", &[s("a")]), |e| {
        e == Error::Format(FormatText::EqualsInString)
    });
    fails(text("{:+s}", &[s("a")]), |e| {
        e == Error::Format(FormatText::SignInString)
    });
    fails(text("{:5}", &[E::Nil]), |e| {
        matches!(e, Error::KeywordNotStr(_))
    });
    // The fifth specification inside the first is one too many.
    fails(
        text("{:{:{:{:{:{}}}}}}", &[I(1), I(1), I(1), I(1), I(1), I(1)]),
        |e| e == Error::Recursion,
    );
}

#[test]
fn wrong_conversions_of_modulo() {
    use crate::FormatText;
    let text = |pattern: &str, argument: E| modulo(s(pattern), argument);
    fails(text("%y", I(1)), |e| {
        e == Error::UnsupportedFormat {
            code: b'y',
            index: 1,
        }
    });
    fails(text("%", I(1)), |e| {
        e == Error::Format(FormatText::Incomplete)
    });
    fails(text("%(a", E::Dict(Vec::new())), |e| {
        e == Error::Format(FormatText::IncompleteKey)
    });
    fails(text("%(a)s", I(1)), |e| e == Error::FormatNeedsDict);
    fails(text("%s", tuple(&[])), |e| e == Error::NotEnoughArguments);
    fails(text("%s", tuple(&[I(1), I(2)])), |e| {
        e == Error::NotAllConverted
    });
    fails(text("%d", s("a")), |e| {
        matches!(e, Error::CannotConvertInt(_))
    });
    fails(text("%x", s("a")), |e| {
        matches!(e, Error::CannotConvertInt(_))
    });
    fails(text("%f", s("a")), |e| {
        matches!(e, Error::CannotConvertFloat(_))
    });
    fails(text("%c", s("ab")), |e| e == Error::CharNeeded);
    fails(text("%c", E::Nil), |e| e == Error::IntegerNeeded);
    fails(text("%c", I(-1)), |e| e == Error::CharOverflow);
}

fn array(text: &'static str) -> E {
    call("bytearray", &[b(text)])
}

fn bind(value: E, statements: &[E]) -> E {
    E::Bind(Box::new(value), statements.to_vec())
}

fn put(index: E, value: E) -> E {
    E::Put(Box::new(index), Box::new(value))
}

fn augment(value: E) -> E {
    E::Augment(Box::new(value))
}

fn x() -> E {
    E::Name("x")
}

/// The expected lines follow `py/objarray.c` and, for the methods,
/// `py/objstr.c`.
#[test]
fn a_bytearray_is_made_and_read() {
    let abc = || array("abc");
    check(
        64 * 1024,
        &[
            (call("bytearray", &[]), "bytearray(b'')"),
            (call("bytearray", &[I(3)]), "bytearray(b'\\x00\\x00\\x00')"),
            (abc(), "bytearray(b'abc')"),
            (
                call("bytearray", &[s("\u{e9}"), s("utf-8")]),
                "bytearray(b'\\xc3\\xa9')",
            ),
            // Only the low 8 bits of an item are kept.
            (
                call("bytearray", &[E::List(vec![I(65), I(321), I(-1)])]),
                "bytearray(b'AA\\xff')",
            ),
            (call("len", &[abc()]), "3"),
            (at(abc(), I(1)), "98"),
            (at(abc(), I(-1)), "99"),
            (slice(abc(), Some(1), Option::None), "bytearray(b'bc')"),
            (slice(abc(), Some(5), Option::None), "bytearray(b'')"),
            (slice(abc(), Some(2), Some(1)), "bytearray(b'')"),
            (call("str", &[abc()]), "bytearray(b'abc')"),
            (call("str", &[abc(), s("utf-8")]), "abc"),
            (call("bytes", &[abc()]), "b'abc'"),
            (call("int", &[array("12")]), "12"),
            (call("float", &[array("1.5")]), "1.5"),
        ],
    );
}

#[test]
fn a_bytearray_is_compared_and_joined() {
    let abc = || array("abc");
    let is = |op_: BinaryOp, left: E, right: E| op(op_, left, right);
    check(
        64 * 1024,
        &[
            (is(BinaryOp::Equal, abc(), b("abc")), "True"),
            (is(BinaryOp::Equal, b("abc"), abc()), "True"),
            (is(BinaryOp::Equal, abc(), s("abc")), "True"),
            (is(BinaryOp::Equal, s("abc"), abc()), "True"),
            (is(BinaryOp::NotEqual, abc(), I(5)), "True"),
            // What has no bytes is in no order either.
            (is(BinaryOp::Less, abc(), I(5)), "False"),
            (is(BinaryOp::Less, abc(), b("abd")), "True"),
            (is(BinaryOp::Less, b("abb"), abc()), "True"),
            (is(BinaryOp::In, s("b"), abc()), "True"),
            (is(BinaryOp::In, E::Nil, abc()), "False"),
            (is(BinaryOp::In, abc(), b("xabcx")), "True"),
            (is(BinaryOp::Add, abc(), s("d")), "bytearray(b'abcd')"),
            (is(BinaryOp::Add, b("d"), abc()), "b'dabc'"),
            (is(BinaryOp::Add, b(""), abc()), "b'abc'"),
            (
                is(
                    BinaryOp::Add,
                    call("bytearray", &[]),
                    call("bytearray", &[]),
                ),
                "bytearray(b'')",
            ),
        ],
    );
}

#[test]
fn methods_of_a_bytearray() {
    let abc = || array("abc");
    check(
        64 * 1024,
        &[
            (method(abc(), "upper", &[]), "bytearray(b'ABC')"),
            (method(abc(), "find", &[b("b")]), "1"),
            (method(abc(), "find", &[I(99)]), "2"),
            (
                method(abc(), "replace", &[b("a"), b("x")]),
                "bytearray(b'xbc')",
            ),
            (method(abc(), "strip", &[]), "bytearray(b'abc')"),
            (method(array("  "), "strip", &[]), "bytearray(b'')"),
            (
                at(method(abc(), "partition", &[b("b")]), I(1)),
                "bytearray(b'b')",
            ),
            (
                at(method(array("a b"), "split", &[]), I(1)),
                "bytearray(b'b')",
            ),
            (
                method(array(","), "join", &[E::List(vec![b("a"), array("b")])]),
                "bytearray(b'a,b')",
            ),
            (method(b(","), "join", &[E::List(vec![abc()])]), "b'abc'"),
            (
                method(array("{}-{}"), "format", &[I(1), I(2)]),
                "bytearray(b'1-2')",
            ),
            (modulo(b("%s"), abc()), "b\"bytearray(b'abc')\""),
            (method(abc(), "hex", &[]), "616263"),
            (method(abc(), "decode", &[]), "abc"),
            (
                method(E::Name("bytearray"), "fromhex", &[s("41 42")]),
                "bytearray(b'AB')",
            ),
            (method(E::Name("bytes"), "fromhex", &[array("41")]), "b'A'"),
        ],
    );
}

#[test]
fn a_bytearray_is_changed() {
    let ab = || array("ab");
    let append = |n| method(x(), "append", &[I(n)]);
    let extend = |value: E| method(x(), "extend", &[value]);
    let part = |start, stop| E::Slice(start, stop, Option::None);
    check(
        64 * 1024,
        &[
            (
                bind(ab(), &[append(99), append(-1)]),
                "bytearray(b'abc\\xff')",
            ),
            (bind(ab(), &[put(I(0), I(321))]), "bytearray(b'Ab')"),
            (bind(ab(), &[extend(b("cd"))]), "bytearray(b'abcd')"),
            (
                bind(ab(), &[extend(E::List(vec![I(99), I(100)]))]),
                "bytearray(b'abcd')",
            ),
            (bind(ab(), &[extend(x())]), "bytearray(b'abab')"),
            (bind(ab(), &[augment(s("c"))]), "bytearray(b'abc')"),
            (
                bind(ab(), &[augment(x()), augment(x())]),
                "bytearray(b'abababab')",
            ),
            (
                bind(ab(), &[put(part(Some(1), Some(1)), b("XY"))]),
                "bytearray(b'aXYb')",
            ),
            (
                bind(ab(), &[put(part(Some(0), Some(1)), b(""))]),
                "bytearray(b'b')",
            ),
            (
                bind(ab(), &[put(part(Some(2), Option::None), x())]),
                "bytearray(b'abab')",
            ),
            (
                bind(ab(), &[put(part(Some(0), Some(0)), x()), append(33)]),
                "bytearray(b'abab!')",
            ),
            // A slice is a copy.
            (slice(bind(ab(), &[]), Some(0), Some(1)), "bytearray(b'a')"),
        ],
    );
}

#[test]
fn a_long_bytearray_takes_steps() {
    let long = || call("bytearray", &[I(40_000)]);
    let part = E::Slice(Some(1), Some(2), Option::None);
    check(
        512 * 1024,
        &[
            (call("len", &[bind(long(), &[augment(x())])]), "80000"),
            (call("len", &[bind(long(), &[put(part, x())])]), "79999"),
        ],
    );
}

#[test]
fn what_a_bytearray_refuses() {
    fails(method(array("a"), "__none__", &[]), |e| {
        matches!(e, Error::NoAttribute { .. })
    });
    fails(call("hash", &[array("a")]), |e| {
        matches!(e, Error::Unhashable(_))
    });
    fails(at(array("a"), I(1)), |e| matches!(e, Error::IndexRange(_)));
    fails(bind(array("a"), &[put(I(0), s("a"))]), |e| {
        matches!(e, Error::CannotConvertInt(_))
    });
    let all = E::Slice(Option::None, Option::None, Option::None);
    fails(bind(array("a"), &[put(all, s("a"))]), |e| {
        e == Error::ArrayRequired
    });
    fails(op(BinaryOp::In, I(97), array("a")), |e| {
        matches!(e, Error::Raised(_))
    });
    fails(op(BinaryOp::Multiply, array("a"), I(2)), |e| {
        matches!(e, Error::UnsupportedBinary { .. })
    });
    fails(call("bytearray", &[s("a")]), |e| e == Error::NoEncoding);
    fails(op(BinaryOp::Add, array("a"), I(1)), |e| {
        e == Error::BufferRequired
    });
    fails(method(s("a"), "find", &[array("a")]), |e| {
        matches!(e, Error::KeywordNotStr(_))
    });
}

fn view(value: E) -> E {
    call("memoryview", &[value])
}

fn store(target: E, index: E, value: E) -> E {
    E::Store(Box::new(target), Box::new(index), Box::new(value))
}

fn let_(name: &'static str, value: E) -> E {
    E::Let(name, Box::new(value))
}

#[test]
fn a_memoryview_is_made_and_read() {
    use BinaryOp::{Add, Equal, In, Less, NotEqual};
    let abc = || view(b("abc"));
    check(
        64 * 1024,
        &[
            (abc(), "<memoryview>"),
            (call("str", &[abc()]), "<memoryview>"),
            (call("repr", &[abc()]), "<memoryview>"),
            (E::List(vec![abc()]), "[<memoryview>]"),
            (call("len", &[abc()]), "3"),
            (call("len", &[view(s("\u{e9}"))]), "2"),
            (E::Attr(Box::new(abc()), "itemsize"), "1"),
            (at(abc(), I(1)), "98"),
            (at(abc(), I(-1)), "99"),
            (call("bytes", &[abc()]), "b'abc'"),
            (
                call("bytes", &[slice(abc(), Some(1), Option::None)]),
                "b'bc'",
            ),
            (
                call("bytes", &[view(slice(abc(), Some(1), Some(2)))]),
                "b'b'",
            ),
            (call("bytearray", &[abc()]), "bytearray(b'abc')"),
            (call("str", &[abc(), s("utf-8")]), "abc"),
            (call("int", &[view(b("12"))]), "12"),
            (method(abc(), "hex", &[]), "616263"),
            (op(Equal, abc(), b("abc")), "True"),
            (op(Equal, b("abc"), abc()), "True"),
            (op(Equal, abc(), abc()), "True"),
            (op(NotEqual, abc(), I(5)), "True"),
            (op(Less, abc(), b("abd")), "True"),
            (op(Less, b("abb"), abc()), "True"),
            // Only a `bytearray` is searched.
            (op(In, b("b"), abc()), "False"),
            (op(In, abc(), b("xabcx")), "True"),
            (op(Add, b("x"), abc()), "b'xabc'"),
            (op(Add, array("x"), abc()), "bytearray(b'xabc')"),
            (
                method(b(","), "join", &[E::List(vec![b("a"), b("b")])]),
                "b'a,b'",
            ),
        ],
    );
}

#[test]
fn a_memoryview_shares_its_bytes() {
    let x = || E::Name("x");
    let part = |start, stop| E::Slice(Some(start), Some(stop), Option::None);
    let abcd = || array("abcd");
    check(
        64 * 1024,
        &[
            (
                bind(
                    abcd(),
                    &[store(slice(view(x()), Some(1), Some(3)), I(0), I(66))],
                ),
                "bytearray(b'aBcd')",
            ),
            (
                bind(abcd(), &[store(view(x()), part(0, 2), b("XY"))]),
                "bytearray(b'XYcd')",
            ),
            // The source and the target overlap.
            (
                bind(
                    abcd(),
                    &[store(
                        view(x()),
                        part(1, 4),
                        slice(view(x()), Some(0), Some(3)),
                    )],
                ),
                "bytearray(b'aabc')",
            ),
            (
                bind(abcd(), &[augment(view(x()))]),
                "bytearray(b'abcdabcd')",
            ),
        ],
    );
}

/// A view of `abcd` in `v`, then the statements, then `x = value`.
fn after(statements: &[E], value: E) -> E {
    let mut all = vec![let_("v", view(E::Name("x")))];
    all.extend_from_slice(statements);
    all.push(let_("x", value));
    bind(array("abcd"), &all)
}

fn all_of_v() -> E {
    call("bytes", &[E::Name("v")])
}

/// Each way of changing the length of a `bytearray`, under a view of it.
#[test]
fn a_view_stays_inside_a_bytearray_that_grows() {
    let part = |start, stop| E::Slice(Some(start), Some(stop), Option::None);
    let append = method(x(), "append", &[I(101)]);
    let extend = |value| method(x(), "extend", &[value]);
    check(
        64 * 1024,
        &[
            (after(&[append], all_of_v()), "b'abcd'"),
            (after(&[extend(b("ef"))], all_of_v()), "b'abcd'"),
            (
                after(&[extend(E::List(vec![I(101)]))], all_of_v()),
                "b'abcd'",
            ),
            (after(&[augment(b("ef"))], all_of_v()), "b'abcd'"),
            // The data moved, and the view shows what is at its positions.
            (after(&[put(part(0, 0), b("XY"))], all_of_v()), "b'XYab'"),
        ],
    );
}

#[test]
fn a_view_stays_inside_a_bytearray_that_shrinks() {
    let part = |start, stop| E::Slice(Some(start), Some(stop), Option::None);
    let v = || E::Name("v");
    let cut = || put(part(1, 3), b(""));
    check(
        64 * 1024,
        &[
            (after(&[cut()], call("len", &[v()])), "4"),
            (after(&[cut()], at(v(), I(1))), "100"),
            // Long enough again.
            (after(&[cut(), augment(b("xyz"))], all_of_v()), "b'adxy'"),
        ],
    );
    fails(after(&[cut()], at(v(), I(2))), |e| e == Error::ViewGone);
    fails(after(&[cut()], all_of_v()), |e| e == Error::ViewGone);
    fails(after(&[cut()], op(BinaryOp::Equal, v(), b("ad"))), |e| {
        e == Error::ViewGone
    });
    fails(after(&[cut()], method(v(), "hex", &[])), |e| {
        e == Error::ViewGone
    });
    fails(after(&[cut(), store(v(), I(3), I(1))], I(0)), |e| {
        e == Error::ViewGone
    });
    fails(
        after(&[cut(), store(v(), part(1, 3), b("XY"))], I(0)),
        |e| e == Error::ViewGone,
    );
    // A view that starts beyond the new end.
    let tail = slice(v(), Some(2), Some(4));
    fails(after(&[cut()], at(tail, I(0))), |e| e == Error::ViewGone);
}

#[test]
fn a_long_memoryview_takes_steps() {
    let long = || call("bytearray", &[I(40_000)]);
    check(
        512 * 1024,
        &[
            (call("len", &[call("bytes", &[view(long())])]), "40000"),
            (call("len", &[bind(long(), &[augment(view(x()))])]), "80000"),
        ],
    );
}

#[test]
fn what_a_memoryview_refuses() {
    let abc = || view(array("abc"));
    let part = E::Slice(Some(0), Some(1), Option::None);
    fails(call("memoryview", &[I(1)]), |e| e == Error::BufferRequired);
    fails(call("hash", &[abc()]), |e| {
        matches!(e, Error::Unhashable(_))
    });
    fails(at(abc(), I(3)), |e| matches!(e, Error::IndexRange(_)));
    fails(bind(view(b("a")), &[put(I(0), I(1))]), |e| {
        matches!(e, Error::NoItemAssignment(_))
    });
    fails(bind(abc(), &[put(part.clone(), b("xy"))]), |e| {
        e == Error::Incompatible
    });
    fails(bind(abc(), &[put(part, s("x"))]), |e| {
        e == Error::ArrayRequired
    });
    fails(op(BinaryOp::Add, abc(), b("a")), |e| {
        matches!(e, Error::UnsupportedBinary { .. })
    });
    fails(op(BinaryOp::In, I(97), abc()), |e| {
        matches!(e, Error::Raised(_))
    });
    fails(method(b("a"), "find", &[abc()]), |e| {
        matches!(e, Error::NotBytes(_))
    });
}

/// Names a view of the buffer 7 of the test host `shared`, one of a buffer that
/// the host does not have `gone`, and one of buffer 9 `torn`.
fn share(vm: &mut Vm<'_>) {
    while vm.depth == 0 {
        assert_eq!(vm.run(1), Status::Spent);
    }
    for (name, handle) in [("shared", 7), ("gone", 8), ("torn", 9)] {
        let block = crate::handle::for_tests(&mut vm.heap, 1, handle).unwrap();
        let made = crate::new_shared_view(&mut vm.heap, block, 5).unwrap();
        let name = vm.names.intern(&mut vm.heap, name.as_bytes());
        let name = name.unwrap().unwrap();
        while !dict::set_step(&mut vm.heap, vm.globals, name, made).unwrap() {}
    }
}

/// Runs the value with `shared` naming a view of the buffer 7 of the test host
/// and `gone` one of a buffer that the host does not have, and gives the check
/// the output and the error.
fn with_shared(value: E, check: impl Fn(&[u8], Option<Error>)) {
    let mut image = Image::new();
    let print = image.name("print");
    let code = show(Asm::default(), print, |code| push(&mut image, code, &value));
    let image = image.build(Image::module(16, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 64 * 1024,
            fuel,
            ..Room::default()
        };
        run_with(room, &image, share, |vm, _| {
            let error = vm.error();
            check(&output(vm), error);
        });
    }
}

/// ```python
/// try:
///     pass
/// finally:
///     s = "n=%d" % 1
///     "n={}".format(2)
///     print("cleanup")
/// while True:
///     pass
/// ```
#[test]
fn a_short_format_takes_no_exception_from_outside() {
    let mut image = Image::new();
    let [print, cleanup, text] = ["print", "cleanup", "s"].map(|name| image.name(name));
    let code = finally(
        0,
        Asm::default(),
        |code| code,
        |code| {
            let code = push(&mut image, code, &modulo(s("n=%d"), I(1)));
            let code = code.with(STORE_NAME, text);
            let code = push(&mut image, code, &format("n={}", &[I(2)]));
            say(code.op(POP_TOP), print, cleanup)
        },
    );
    let mut module = Image::module(8, code.label(1).jump(JUMP, 1).end());
    module.n_exc_stack = 1;
    let image = image.build(module);
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        let raise = |vm: &mut Vm<'_>| vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        run_with(room, &image, raise, |vm, status| {
            assert_eq!(status, Status::Failed);
            let interrupt = Error::Raised(object::KEYBOARD_INTERRUPT);
            assert_eq!(vm.error(), Some(interrupt));
            assert_eq!(output(vm), b"cleanup\n");
        });
    }
}

#[test]
fn a_shared_buffer_is_read_from_the_host() {
    let shared = || E::Name("shared");
    let prints = |value: E, expected: &'static str| {
        with_shared(value, |printed, error| {
            assert_eq!(error, Option::None);
            assert_eq!(printed, expected.as_bytes());
        });
    };
    prints(call("len", &[shared()]), "5\n");
    prints(at(shared(), I(1)), "101\n");
    prints(call("bytes", &[shared()]), "b'hello'\n");
    prints(
        call("bytearray", &[slice(shared(), Some(1), Some(4))]),
        "bytearray(b'ell')\n",
    );
    prints(
        bind(array(">"), &[augment(shared())]),
        "bytearray(b'>hello')\n",
    );
    with_shared(at(E::Name("gone"), I(0)), |_, error| {
        assert_eq!(error, Some(Error::StaleShared));
    });
    with_shared(call("bytes", &[E::Name("gone")]), |_, error| {
        assert_eq!(error, Some(Error::StaleShared));
    });
    with_shared(op(BinaryOp::Equal, shared(), b("hello")), |_, error| {
        assert_eq!(error, Some(Error::SharedView));
    });
}

#[test]
fn a_view_is_the_source_of_a_splice_of_its_own_owner() {
    let part = |start, stop| E::Slice(Some(start), Some(stop), Option::None);
    let inserted = bind(array("abcd"), &[put(part(1, 1), view(x()))]);
    check(64 * 1024, &[(inserted, "bytearray(b'aabcdbcd')")]);
    // Longer than a step, so it is built in a new block.
    let long = || call("bytearray", &[op(BinaryOp::Multiply, b("ab"), I(20_000))]);
    let moved = || {
        let source = slice(view(x()), Some(0), Some(30_000));
        bind(long(), &[put(part(1, 30_001), source)])
    };
    check(
        512 * 1024,
        &[
            (
                call("bytes", &[slice(moved(), Some(0), Some(4))]),
                "b'aaba'",
            ),
            (
                call("bytes", &[slice(moved(), Some(29_998), Some(30_003))]),
                "b'babba'",
            ),
        ],
    );
}

#[test]
fn a_view_that_is_too_short_is_no_source() {
    let part = |start, stop| E::Slice(Some(start), Some(stop), Option::None);
    let v = || E::Name("v");
    let cut = || put(part(1, 3), b(""));
    let extends = method(array("z"), "extend", &[v()]);
    fails(after(&[cut()], extends), |e| e == Error::ViewGone);
    let stores = [
        cut(),
        let_("y", array("zzzz")),
        store(E::Name("y"), part(0, 4), v()),
    ];
    fails(after(&stores, I(0)), |e| e == Error::ViewGone);
}

#[test]
fn what_reads_the_arena_refuses_a_shared_buffer() {
    let shared = || E::Name("shared");
    for value in [
        op(BinaryOp::Add, array("a"), shared()),
        op(BinaryOp::In, shared(), b("hello")),
    ] {
        with_shared(value, |_, error| {
            assert_eq!(error, Some(Error::SharedView));
        });
    }
}

/// The host has 2 of the 5 bytes: `x[0:5] = torn` raises and changes nothing.
#[test]
fn a_shared_source_that_ends_early_changes_nothing() {
    let mut image = Image::new();
    let [x, torn, bytearray] = ["x", "torn", "bytearray"].map(|name| image.name(name));
    let code = Asm::default().with(LOAD_NAME, bytearray);
    let code = push(&mut image, code, &b("abcdef"))
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, torn)
        .with(LOAD_NAME, x)
        .small(0)
        .small(5)
        .with(BUILD_SLICE, 2)
        .op(STORE_SUBSCR);
    let image = image.build(Image::module(16, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 64 * 1024,
            fuel,
            ..Room::default()
        };
        run_with(room, &image, share, |vm, _| {
            assert_eq!(vm.error(), Some(Error::StaleShared));
            let array = vm.global(vm.globals, "x").unwrap();
            let bytes = crate::bytearray::contents(&vm.heap, array).unwrap();
            assert_eq!(bytes, b"abcdef");
        });
    }
}

/// Runs `check` with what a built-in gets, on a VM of its own.
fn with_context(check: impl FnOnce(&mut Context<'_, '_>)) {
    let mut arena = std::vec![0; 4096];
    let mut stack = std::vec![Value::NULL; 64];
    let mut frames = std::vec![Frame::EMPTY; 8];
    let mut host = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
    check(&mut vm.context_for_tests());
}

/// A new `bytearray` of `abcd`, a view of its two middle bytes, and then only
/// two bytes of it left.
fn cut_under_a_view(cx: &mut Context<'_, '_>) -> (Value, Value) {
    let array = bind::new_bytearray(cx.heap, b"abcd").unwrap();
    let whole = memoryview::new(cx, array).unwrap();
    let middle = memoryview::slice(cx.heap, whole, (1, 3)).unwrap();
    (array, middle)
}

fn cut(cx: &mut Context<'_, '_>, array: Value) {
    let nothing = crate::string::new_bytes(cx.heap, b"").unwrap();
    let job = crate::bytearray::splice(array, nothing, (0, 2)).unwrap();
    crate::bytearray::begin(cx, job).unwrap();
}

#[test]
fn a_function_of_a_module_takes_a_view_as_a_buffer() {
    with_context(|cx| {
        let (array, middle) = cut_under_a_view(cx);
        let buffer = bind::Buffer::take(cx, middle).unwrap();
        assert_eq!(buffer.get(cx.heap).unwrap(), b"bc");
        let block = crate::handle::for_tests(cx.heap, 1, 7).unwrap();
        let shared = crate::new_shared_view(cx.heap, block, 5).unwrap();
        assert!(bind::Buffer::take(cx, shared).is_err());
        assert_eq!(cx.pending_error(), Some(Error::SharedView));
        cut(cx, array);
        assert!(bind::Buffer::take(cx, middle).is_err());
        assert_eq!(cx.pending_error(), Some(Error::ViewGone));
    });
}

#[test]
fn a_function_of_a_module_writes_through_a_view_of_a_bytearray() {
    with_context(|cx| {
        let (array, middle) = cut_under_a_view(cx);
        assert!(bind::Writable::take(cx, middle).is_ok());
        let target = memoryview::writable_contents(cx.heap, middle).unwrap();
        target.copy_from_slice(b"XY");
        let bytes = crate::bytearray::contents(cx.heap, array).unwrap();
        assert_eq!(bytes, b"aXYd");
        let text = crate::string::new_bytes(cx.heap, b"ab").unwrap();
        let fixed = memoryview::new(cx, text).unwrap();
        assert!(bind::Writable::take(cx, fixed).is_err());
        assert_eq!(cx.pending_error(), Some(Error::BufferRequired));
        cut(cx, array);
        assert!(bind::Writable::take(cx, middle).is_err());
        assert_eq!(cx.pending_error(), Some(Error::ViewGone));
    });
}

/// Runs until the format on top has used up a step.
fn until_a_long_format(vm: &mut Vm<'_>) {
    for _ in 0..10_000 {
        assert_eq!(vm.run(1), Status::Spent);
        let format = vm.frame().is_ok_and(|f| f.function == object::STR_FORMAT);
        if format && vm.format_is_long().unwrap() {
            return;
        }
    }
    panic!("no long format");
}

#[test]
fn a_long_format_is_stopped_from_outside() {
    let mut image = Image::new();
    let [x, print, stop] = ["x", "print", "KeyboardInterrupt"].map(|name| image.name(name));
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        stop,
        |code| {
            let code = push(&mut image, code, &format("{:>60000}", &[s("a")]));
            show(code.with(STORE_NAME, x), print, |code| code.small(2))
        },
        |code| show(code, print, |code| code.small(1)),
    );
    let mut module = Image::module(8, code.end());
    module.n_exc_stack = 1;
    let image = image.build(module);
    let room = Room {
        arena: 256 * 1024,
        ..Room::default()
    };
    let raise = |vm: &mut Vm<'_>| {
        until_a_long_format(vm);
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
    };
    run_with(room, &image, raise, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"1\n");
        let globals = vm.globals;
        assert_eq!(vm.global(globals, "x"), None);
    });
}

/// The heap is filled in the middle of a format whose later fields need a
/// larger block, so a collection falls between two of its steps.
#[test]
fn a_long_format_goes_on_after_a_collection() {
    let mut image = Image::new();
    let print = image.name("print");
    let fields = format("{:>60000}{:>60000}{:x>60000}", &[s("a"), s("b"), s("c")]);
    let code = show(Asm::default(), print, |code| {
        push(&mut image, code, &call("len", &[fields]))
    });
    let image = image.build(Image::module(16, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 512 * 1024,
            fuel,
            ..Room::default()
        };
        let fill = |vm: &mut Vm<'_>| {
            until_a_long_format(vm);
            assert_eq!(vm.heap.stats().collections, 0);
            while vm.heap.alloc(Kind::Raw, 4).is_ok() {}
        };
        run_with(room, &image, fill, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert!(vm.heap.stats().collections > 0);
            assert_eq!(output(vm), b"180000\n");
        });
    }
}
