//! `str` and `bytes` in programs.

extern crate std;

use std::boxed::Box;
use std::string::String;
use std::vec::Vec;

use super::exception_tests::prints;
use super::generator_tests::module;
use super::stepped_tests::show;
use super::testing::{Asm, Image, Room, run};
use super::*;
use crate::BinaryOp;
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
    Method(Box<E>, &'static str, Vec<E>),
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

#[test]
fn an_item_of_bytes_beyond_a_word_overflows() {
    let large = op(BinaryOp::Lshift, I(1), I(40));
    fails(call("bytes", &[E::List([large].to_vec())]), |e| {
        e == Error::IntOverflow
    });
}
