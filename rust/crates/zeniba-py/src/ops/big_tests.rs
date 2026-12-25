//! What a program gets for a large integer before RS12d connects the
//! operators: equality and truth, and else an error that Python can catch.

extern crate std;

use core::any::Any;

use super::*;
use crate::dict::new_dict;
use crate::heap::Heap;
use crate::int::from_i64;
use crate::list::new_list;
use crate::names::Names;
use crate::string::new_str;
use crate::{Host, object};

struct Silent;

impl Host for Silent {
    fn write(&mut self, _: &[u8]) {}

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }
}

/// Runs `check` with a context and the number 10000000000 in two blocks.
fn with(check: impl FnOnce(&mut Context<'_, '_>, Value, Value)) {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    let mut host = Silent;
    let mut fuel = u32::MAX;
    let mut error = None;
    let x = from_i64(&mut heap, 10_000_000_000).unwrap();
    let twin = from_i64(&mut heap, 10_000_000_000).unwrap();
    assert_ne!(x, twin);
    let mut cx = Context {
        heap: &mut heap,
        names: &mut names,
        host: &mut host,
        fuel: &mut fuel,
        error: &mut error,
    };
    check(&mut cx, x, twin);
}

/// The error that a failed operation has raised.
fn raised<T: core::fmt::Debug>(cx: &mut Context<'_, '_>, result: Result<T, Fault>) -> Error {
    assert_eq!(result.unwrap_err(), Fault::Raise);
    cx.error.take().unwrap()
}

const LATER: Error = Error::NotImplemented(Later::Rs12);

#[test]
fn large_integers_in_two_blocks_compare_by_their_numbers() {
    with(|cx, x, twin| {
        let other = from_i64(cx.heap, 10_000_000_001).unwrap();
        let negative = from_i64(cx.heap, -10_000_000_000).unwrap();
        let small = Value::int(5).unwrap();
        for (a, b, same) in [
            (x, x, true),
            (x, twin, true),
            (twin, x, true),
            (x, other, false),
            (x, negative, false),
            (x, small, false),
            (small, x, false),
            (x, Value::TRUE, false),
            (Value::FALSE, x, false),
            (x, Value::NONE, false),
        ] {
            assert_eq!(binary(cx, BinaryOp::Equal, a, b), Ok(Value::bool(same)));
            assert_eq!(binary(cx, BinaryOp::NotEqual, a, b), Ok(Value::bool(!same)));
        }
    });
}

#[test]
fn a_large_integer_is_an_int_that_is_true() {
    with(|cx, x, _| {
        assert_eq!(type_of(cx, x).unwrap().object, object::INT_TYPE);
        assert_eq!(truth(cx, x), Ok(true));
        assert_eq!(unary(cx, UnaryOp::Not, x), Ok(Value::FALSE));
    });
}

#[test]
fn operators_on_a_large_integer_are_not_made_yet() {
    with(|cx, x, twin| {
        let one = Value::int(1).unwrap();
        for op in [UnaryOp::Positive, UnaryOp::Negative, UnaryOp::Invert] {
            let result = unary(cx, op, x);
            assert_eq!(raised(cx, result), LATER, "{op:?}");
        }
        let text = new_str(cx.heap, b"a").unwrap().unwrap();
        for op in [
            BinaryOp::Add,
            BinaryOp::InplaceAdd,
            BinaryOp::Multiply,
            BinaryOp::Less,
        ] {
            for (a, b) in [
                (x, twin),
                (x, one),
                (one, x),
                (x, Value::TRUE),
                (Value::TRUE, x),
            ] {
                let result = binary(cx, op, a, b);
                assert_eq!(raised(cx, result), LATER, "{op:?}");
            }
        }
        for (a, b) in [(text, x), (x, text)] {
            let result = binary(cx, BinaryOp::Multiply, a, b);
            assert_eq!(raised(cx, result), LATER);
        }
    });
}

#[test]
fn other_uses_of_a_large_integer_fail_as_python_can_catch() {
    with(|cx, x, _| {
        let one = Value::int(1).unwrap();
        let list = new_list(cx.heap, &[one]).unwrap();
        let dict = new_dict(cx.heap).unwrap();

        // `x in [1]`.
        let result = binary(cx, BinaryOp::In, x, list);
        assert_eq!(raised(cx, result), Error::NotImplemented(Later::Rs13));
        // `1 in x`.
        let result = binary(cx, BinaryOp::In, one, x);
        assert_eq!(raised(cx, result), Error::NotIterable(crate::names::INT));
        // `x in {}`.
        let result = binary(cx, BinaryOp::In, x, dict);
        assert_eq!(raised(cx, result), LATER);
        // `[1] + x`.
        let result = binary(cx, BinaryOp::Add, list, x);
        assert_eq!(
            raised(cx, result),
            Error::UnsupportedBinary {
                op: BinaryOp::Add,
                left: crate::names::LIST,
                right: crate::names::INT,
            }
        );
        // `[1] * x`.
        let result = binary(cx, BinaryOp::Multiply, list, x);
        assert_eq!(raised(cx, result), Error::NotImplemented(Later::Rs13));
        // `[1][x]`.
        let result = item(cx, list, x, Item::Load);
        assert_eq!(raised(cx, result), LATER);
        // `x[1]`.
        let result = item(cx, x, one, Item::Load);
        assert_eq!(
            raised(cx, result),
            Error::NotSubscriptable(crate::names::INT)
        );
        // `except x:`.
        let result = binary(cx, BinaryOp::ExceptionMatch, object::VALUE_ERROR, x);
        assert!(matches!(
            raised(cx, result),
            Error::UnsupportedBinary {
                op: BinaryOp::ExceptionMatch,
                right: crate::names::INT,
                ..
            }
        ));
        // `x.real`.
        let name = cx.names.intern(cx.heap, b"real").unwrap().unwrap();
        let result = attribute(cx, x, name);
        assert_eq!(raised(cx, result), LATER);
        // `x()`.
        let result = callee(cx, x).map(|_| ());
        assert_eq!(raised(cx, result), Error::NotCallable(crate::names::INT));
        // `for _ in x`.
        let result = check_iterable(cx, x);
        assert_eq!(raised(cx, result), Error::NotIterable(crate::names::INT));
        // `len(x)`.
        let result = length(cx, x);
        assert_eq!(raised(cx, result), Error::NoLen(crate::names::INT));
        // `print(x)`.
        let slot = type_of(cx, x).unwrap().print.unwrap();
        let result = slot(cx, x);
        assert_eq!(raised(cx, result), LATER);
    });
}
