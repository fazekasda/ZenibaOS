//! A large integer in the functions of `ops`, without a program: comparisons,
//! simple operators, what is not an index, and what is not made yet.

extern crate std;

use core::any::Any;

use super::*;
use crate::heap::Heap;
use crate::int::{from_i64, to_i64};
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
            assert_eq!(value(cx, BinaryOp::Equal, a, b), Value::bool(same));
            assert_eq!(value(cx, BinaryOp::NotEqual, a, b), Value::bool(!same));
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

/// The value of an operator that needs no frame.
fn value(cx: &mut Context<'_, '_>, op: BinaryOp, a: Value, b: Value) -> Value {
    match binary(cx, op, a, b) {
        Ok(Outcome::Value(value)) => value,
        other => panic!("{op:?}: {other:?}"),
    }
}

/// The sum, the difference and the comparisons of 10000000000 with itself and
/// with 1, by hand.
#[test]
fn operators_on_a_large_integer_give_numbers() {
    with(|cx, x, twin| {
        let one = Value::int(1).unwrap();
        for (op, a, b, expected) in [
            (BinaryOp::Add, x, twin, 20_000_000_000),
            (BinaryOp::InplaceAdd, x, one, 10_000_000_001),
            (BinaryOp::Add, one, x, 10_000_000_001),
            (BinaryOp::Subtract, one, x, -9_999_999_999),
            (BinaryOp::Add, x, Value::TRUE, 10_000_000_001),
            (BinaryOp::Multiply, x, one, 10_000_000_000),
        ] {
            let result = value(cx, op, a, b);
            assert_eq!(to_i64(cx.heap, result), Ok(Some(expected)), "{op:?}");
        }
        for (op, a, b, expected) in [
            (BinaryOp::Less, x, twin, false),
            (BinaryOp::LessEqual, x, twin, true),
            (BinaryOp::More, x, one, true),
            (BinaryOp::Less, x, one, false),
        ] {
            assert_eq!(value(cx, op, a, b), Value::bool(expected), "{op:?}");
        }
        let negated = unary(cx, UnaryOp::Negative, x).unwrap();
        assert_eq!(to_i64(cx.heap, negated), Ok(Some(-10_000_000_000)));
        let inverted = unary(cx, UnaryOp::Invert, x).unwrap();
        assert_eq!(to_i64(cx.heap, inverted), Ok(Some(-10_000_000_001)));
        assert_eq!(unary(cx, UnaryOp::Positive, x), Ok(x));
    });
}

#[test]
fn a_large_count_or_index_does_not_fit() {
    with(|cx, x, _| {
        let one = Value::int(1).unwrap();
        let list = new_list(cx.heap, &[one]).unwrap();
        let text = new_str(cx.heap, b"a").unwrap().unwrap();
        for (a, b) in [(text, x), (x, text), (list, x), (x, list)] {
            let result = binary(cx, BinaryOp::Multiply, a, b);
            assert_eq!(raised(cx, result), Error::IntOverflow);
        }
        // `[1][x]`.
        let result = item(cx, list, x, Item::Load);
        assert_eq!(raised(cx, result), Error::IntOverflow);
    });
}

#[test]
fn other_uses_of_a_large_integer_fail_as_python_can_catch() {
    with(|cx, x, _| {
        let one = Value::int(1).unwrap();
        let list = new_list(cx.heap, &[one]).unwrap();

        // `x in [1]`.
        let result = binary(cx, BinaryOp::In, x, list);
        assert_eq!(raised(cx, result), Error::NotImplemented(Later::Rs13));
        // `1 in x`.
        let result = binary(cx, BinaryOp::In, one, x);
        assert_eq!(raised(cx, result), Error::NotIterable(crate::names::INT));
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
        // `x.to_bytes`.
        let result = attribute(cx, x, crate::names::TO_BYTES);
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

/// An `int` in a block that fits a machine word is no overflow. The values are
/// at 2^30, below -2^30, at 2^31 and at -2^31.
#[test]
fn an_index_or_count_overflows_beyond_a_machine_word_only() {
    with(|cx, _, _| {
        let one = Value::int(1).unwrap();
        let list = new_list(cx.heap, &[one]).unwrap();
        let text = new_str(cx.heap, b"a").unwrap().unwrap();
        for (n, fits) in [
            (1_i64 << 30, true),
            (-(1 << 30) - 1, true),
            ((1 << 31) - 1, true),
            (1 << 31, false),
            (-(1 << 31), false),
        ] {
            let big = from_i64(cx.heap, n).unwrap();
            for action in [Item::Load, Item::Store(one), Item::Delete] {
                let expected = match fits {
                    true => Error::IndexRange(crate::names::LIST),
                    false => Error::IntOverflow,
                };
                let result = item(cx, list, big, action);
                assert_eq!(raised(cx, result), expected, "{n}");
            }
            for (sequence, later) in [(list, Later::Rs13), (text, Later::Rs12)] {
                let expected = match fits {
                    true => Error::NotImplemented(later),
                    false => Error::IntOverflow,
                };
                let result = binary(cx, BinaryOp::Multiply, sequence, big);
                assert_eq!(raised(cx, result), expected, "{n}");
            }
        }
    });
}
