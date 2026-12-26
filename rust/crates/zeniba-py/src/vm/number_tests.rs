//! Operators on numbers of every kind, in programs. The expected values are
//! worked out by hand, mostly from powers of 2.

extern crate std;

use std::format;

use super::exception_tests::prints;
use super::generator_tests::{for_loop, module};
use super::stepped_tests::{catching, show};
use super::testing::{Asm, Image, Room, run, run_with};
use super::*;
use crate::BinaryOp::{self, *};
use crate::UnaryOp;
use crate::opcode::*;

/// Pushes any integer, which a large one is put together for from three parts
/// of 30 bits.
fn push(code: Asm, n: i64) -> Asm {
    let small = i64::from(Value::INT_MIN)..=i64::from(Value::INT_MAX);
    if small.contains(&n) {
        return code.int(n as i32);
    }
    let part = |shift: u32| ((n >> shift) & 0x3fff_ffff) as i32;
    code.int((n >> 60) as i32)
        .small(30)
        .binary(Lshift)
        .int(part(30))
        .binary(Or)
        .small(30)
        .binary(Lshift)
        .int(part(0))
        .binary(Or)
}

/// What an operand of a case is.
#[derive(Clone, Copy)]
enum Operand {
    I(i64),
    /// `a / b`, which is a float.
    Half(i64, i64),
    True,
}

fn load(code: Asm, arg: Operand) -> Asm {
    match arg {
        Operand::I(n) => push(code, n),
        Operand::Half(a, b) => push(push(code, a), b).binary(TrueDivide),
        Operand::True => code.op(LOAD_CONST_TRUE),
    }
}

#[derive(Clone, Copy)]
enum Expect {
    Int(i64),
    Float(f32),
    Bool(bool),
}

/// Stores `a op b` as `r0`, `r1`, … and looks at them.
fn check(cases: &[(Operand, BinaryOp, Operand, Expect)]) {
    let mut image = Image::new();
    let mut code = Asm::default();
    for (at, &(a, op, b, _)) in cases.iter().enumerate() {
        let result = image.name(&format!("r{at}"));
        code = load(load(code, a), b).binary(op).with(STORE_NAME, result);
    }
    let image = image.build(Image::module(8, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let globals = vm.globals;
            for (at, &(_, _, _, expected)) in cases.iter().enumerate() {
                let result = vm.global(globals, &format!("r{at}")).unwrap();
                match expected {
                    Expect::Int(n) => {
                        let found = crate::int::to_i64(&vm.heap, result);
                        assert_eq!(found, Ok(Some(n)), "case {at}");
                    }
                    Expect::Float(x) => {
                        let found = crate::float::get(&vm.heap, result);
                        assert_eq!(found, Ok(x), "case {at}");
                    }
                    Expect::Bool(b) => assert_eq!(result, Value::bool(b), "case {at}"),
                }
            }
        });
    }
}

#[test]
fn integers_cross_the_borders_of_the_small_ones() {
    use Expect::Int;
    use Operand::I;
    let top = i64::from(Value::INT_MAX);
    let bottom = i64::from(Value::INT_MIN);
    check(&[
        (I(top), Add, I(1), Int(1 << 30)),
        (I(bottom), Subtract, I(1), Int(-(1 << 30) - 1)),
        (I(top), InplaceAdd, I(1), Int(1 << 30)),
        (I(1 << 31), Subtract, I(1 << 31), Int(0)),
        (I(1 << 31), Multiply, I(1 << 31), Int(1 << 62)),
        (I(1 << 16), Multiply, I(1 << 16), Int(1 << 32)),
        (I(1), Lshift, I(40), Int(1 << 40)),
        (I(2), Power, I(62), Int(1 << 62)),
        // 7 * 157073089682 is 2 less than 2^40.
        (I(1 << 40), FloorDivide, I(7), Int(157_073_089_682)),
        (I(1 << 40), Modulo, I(7), Int(2)),
        (I(-(1 << 40)), FloorDivide, I(7), Int(-157_073_089_683)),
        (I(-(1 << 40)), Modulo, I(7), Int(5)),
        (I(-7), FloorDivide, I(2), Int(-4)),
        (I(-7), Modulo, I(2), Int(1)),
        (I((1 << 40) + 5), And, I(7), Int(5)),
        (I(1 << 40), Or, I(1), Int((1 << 40) + 1)),
        (I(1 << 40), Xor, I(1 << 40), Int(0)),
        (I(1 << 40), Rshift, I(38), Int(4)),
        (I(-5), Rshift, I(1), Int(-3)),
        (I(3), Power, I(30), Int(205_891_132_094_649)),
        // Two `bool`s give an `int`.
        (Operand::True, And, Operand::True, Int(1)),
        (Operand::True, Add, Operand::True, Int(2)),
    ]);
}

#[test]
fn floats_and_comparisons_mix_with_integers() {
    use Expect::{Bool, Float};
    use Operand::{Half, I};
    check(&[
        (I(1), TrueDivide, I(2), Float(0.5)),
        (I(2), Power, I(-1), Float(0.5)),
        (I(1 << 40), TrueDivide, I(1 << 39), Float(2.0)),
        (Half(7, 1), FloorDivide, I(2), Float(3.0)),
        (Half(15, 2), Modulo, I(2), Float(1.5)),
        // The fraction is below the last bit of the float.
        (I(1 << 31), Add, Half(1, 2), Float(2_147_483_648.0)),
        (I(1 << 31), Less, I((1 << 31) + 1), Bool(true)),
        (I(-(1 << 31)), More, I(5), Bool(false)),
        (I(1 << 31), MoreEqual, Half(2, 1), Bool(true)),
        (I(5), Less, I(1 << 61), Bool(true)),
        (I(1 << 62), Equal, Half(1 << 62, 1), Bool(true)),
    ]);
}

/// ```python
/// print(-(-(1 << 30)) == (1 << 30))
/// print(~(1 << 31) == -(1 << 31) - 1)
/// print(1 < 2 < (1 << 40) > 3)
/// ```
#[test]
fn unary_operators_and_chains() {
    let mut image = Image::new();
    let print = image.name("print");
    let mut code = show(Asm::default(), print, |code| {
        let code = push(code, -(1 << 30)).unary(UnaryOp::Negative);
        push(code, 1 << 30).binary(Equal)
    });
    code = show(code, print, |code| {
        let code = push(code, 1 << 31).unary(UnaryOp::Invert);
        push(code, -(1 << 31) - 1).binary(Equal)
    });
    code = show(code, print, |code| {
        let code = code.small(1).small(2).op(DUP_TOP).op(ROT_THREE);
        let code = code.binary(Less).forward(JUMP_IF_FALSE_OR_POP, 0);
        let code = push(code, 1 << 40).op(DUP_TOP).op(ROT_THREE);
        let code = code.binary(Less).forward(JUMP_IF_FALSE_OR_POP, 0);
        let code = code.small(3).binary(More).forward(JUMP, 1);
        code.label(0).op(ROT_TWO).op(POP_TOP).label(1)
    });
    let image = image.build(Image::module(8, code.end()));
    prints(16 * 1024, &image, "True\nTrue\nTrue\n");
}

/// Ten times a power that takes a job of many steps, in an arena that the
/// garbage fills.
///
/// ```python
/// for x in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
///     a = 3 ** 3000
///     b = 3 ** 1500
///     r = a == b * b
///     print(r)
/// ```
#[test]
fn a_long_job_goes_on_after_a_collection() {
    let mut image = Image::new();
    let [x, a, b, print] = ["x", "a", "b", "print"].map(|name| image.name(name));
    let code = for_loop(
        0,
        Asm::default(),
        |code| {
            (0..10)
                .fold(code, |code, n| code.small(n))
                .with(BUILD_TUPLE, 10)
        },
        x,
        |code| {
            let code = code.small(3).int(3000).binary(Power).with(STORE_NAME, a);
            let code = code.small(3).int(1500).binary(Power).with(STORE_NAME, b);
            show(code, print, |code| {
                code.with(LOAD_NAME, a)
                    .with(LOAD_NAME, b)
                    .with(LOAD_NAME, b)
                    .binary(Multiply)
                    .binary(Equal)
            })
        },
    );
    let image = image.build(module(0, std::vec![], code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 3 * 1024,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(
                super::exception_tests::output(vm),
                "True\n".repeat(10).as_bytes()
            );
            assert!(vm.heap.stats().collections > 0);
        });
    }
}

/// Each of these ends the program with its error.
#[test]
fn operators_raise_the_errors_of_micropython() {
    use Operand::{Half, I};
    let cases = [
        (I(1), TrueDivide, I(0), Error::ZeroDivision),
        (I(1 << 40), TrueDivide, I(0), Error::ZeroDivision),
        (I(1 << 40), FloorDivide, I(0), Error::ZeroDivision),
        (Half(1, 2), Modulo, I(0), Error::ZeroDivision),
        (I(0), Power, I(-1), Error::ZeroDivision),
        (I(1), Lshift, I(-1), Error::NegativeShift),
        (I(1 << 40), Rshift, I(-1), Error::NegativeShift),
        (I(1), Lshift, I(1 << 20), Error::IntTooLarge),
        (I(3), Power, I(1 << 20), Error::IntTooLarge),
        (I(1 << 40), Power, I(1 << 40), Error::IntTooLarge),
        (I(1), Lshift, I(1 << 40), Error::IntOverflow),
        (I(-1), Power, Half(1, 2), Error::Complex),
        // A count has to fit a machine word without its lowest number, as
        // `mpz_as_int_checked` of MicroPython.
        (I(1), Lshift, I(-(1 << 31)), Error::IntOverflow),
        (I(1), Rshift, I(-(1 << 31)), Error::IntOverflow),
        (I(1), Lshift, I(1 - (1 << 31)), Error::NegativeShift),
        (I(1), Rshift, I(1 - (1 << 31)), Error::NegativeShift),
        // The operator in place keeps its name before a float only.
        (
            I(1),
            InplaceAnd,
            Half(1, 2),
            Error::UnsupportedBinary {
                op: InplaceAnd,
                left: crate::names::INT,
                right: crate::names::FLOAT,
            },
        ),
        (
            I(1 << 40),
            InplaceAnd,
            Half(1, 2),
            Error::UnsupportedBinary {
                op: And,
                left: crate::names::INT,
                right: crate::names::FLOAT,
            },
        ),
    ];
    for (a, op, b, expected) in cases {
        let code = load(load(Asm::default(), a), b).binary(op).op(POP_TOP);
        let image = Image::new().build(Image::module(8, code.end()));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(expected), "{op:?}");
        });
    }
}

/// A power that passes the check before it and is too large when it is done,
/// so the job raises in its frame.
///
/// ```python
/// def f():
///     try:
///         3 ** 180000
///     except MemoryError:
///         print(1)
/// ```
#[test]
fn an_error_of_a_job_reaches_the_handler_around_the_operator() {
    let mut image = Image::new();
    let [print, error] = ["print", "MemoryError"].map(|name| image.name(name));
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        error,
        |code| push(code.small(3), 180_000).binary(Power).op(POP_TOP),
        |code| show(code, print, |code| code.small(1)),
    );
    let mut module = Image::module(8, code.end());
    module.n_exc_stack = 1;
    let image = image.build(module);
    let room = Room {
        arena: 256 * 1024,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(super::exception_tests::output(vm), b"1\n");
    });
}

/// `sum` adds in a frame of its own: `sum((2**30 - 1, 2**30 - 1, 2**30 - 1))`.
#[test]
fn a_native_frame_asks_for_an_operator() {
    let mut image = Image::new();
    let [sum, r] = ["sum", "r"].map(|name| image.name(name));
    let top = i64::from(Value::INT_MAX);
    let code = push(
        push(push(Asm::default().with(LOAD_NAME, sum), top), top),
        top,
    )
    .with(BUILD_TUPLE, 3)
    .with(CALL_FUNCTION, 1)
    .with(STORE_NAME, r)
    .end();
    let image = image.build(Image::module(8, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        let globals = vm.globals;
        let r = vm.global(globals, "r").unwrap();
        assert_eq!(crate::int::to_i64(&vm.heap, r), Ok(Some(3 * top)));
    });
}

/// `sum` over twenty large numbers in an arena that their sums fill, so that
/// an addition that a native frame asks for is repeated after a collection.
///
/// ```python
/// a = 1 << 4000
/// print(sum((a, a, ..., a)) == a * 20)
/// ```
#[test]
fn an_operator_of_a_native_frame_is_repeated_after_a_collection() {
    let mut image = Image::new();
    let [a, sum, print] = ["a", "sum", "print"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .int(4000)
        .binary(Lshift)
        .with(STORE_NAME, a);
    let code = show(code, print, |code| {
        let code = code.with(LOAD_NAME, sum);
        let code = (0..20).fold(code, |code, _| code.with(LOAD_NAME, a));
        code.with(BUILD_TUPLE, 20)
            .with(CALL_FUNCTION, 1)
            .with(LOAD_NAME, a)
            .small(20)
            .binary(Multiply)
            .binary(Equal)
    });
    let image = image.build(Image::module(32, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 2 * 1024,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(super::exception_tests::output(vm), b"True\n");
            assert!(vm.heap.stats().collections > 0);
        });
    }
}

/// With a frame table that the module fills, a job gets no frame.
#[test]
fn a_job_without_room_for_its_frame_is_a_recursion_error() {
    let code = push(Asm::default().small(3), 3000).binary(Power);
    let image = Image::new().build(Image::module(8, code.op(POP_TOP).end()));
    let room = Room {
        frames: 1,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::Recursion));
    });
}

/// `x = 3 ** 3000`, `x *= x`, which stores the result of a job.
#[test]
fn an_operator_in_place_stores_what_its_job_gives() {
    let mut image = Image::new();
    let [x, print] = ["x", "print"].map(|name| image.name(name));
    let code = push(Asm::default().small(3), 3000)
        .binary(Power)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, x)
        .with(LOAD_NAME, x)
        .binary(InplaceMultiply)
        .with(STORE_NAME, x);
    let code = show(code, print, |code| {
        let code = code.with(LOAD_NAME, x);
        push(code.small(3), 6000).binary(Power).binary(Equal)
    });
    let image = image.build(Image::module(8, code.end()));
    prints(32 * 1024, &image, "True\n");
}

/// An exception from outside drops the job and is raised at its operator.
///
/// ```python
/// try:
///     x = 3 ** 3000
///     print(2)
/// except KeyboardInterrupt:
///     print(1)
/// ```
#[test]
fn an_exception_from_outside_during_a_job_is_raised_at_its_operator() {
    let mut image = Image::new();
    let [x, print, stop] = ["x", "print", "KeyboardInterrupt"].map(|name| image.name(name));
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        stop,
        |code| {
            let code = push(code.small(3), 3000).binary(Power).with(STORE_NAME, x);
            show(code, print, |code| code.small(2))
        },
        |code| show(code, print, |code| code.small(1)),
    );
    let mut module = Image::module(8, code.end());
    module.n_exc_stack = 1;
    let image = image.build(module);
    let raise = |vm: &mut Vm<'_>| {
        for _ in 0..1000 {
            vm.run(1);
            if vm.depth == 2 {
                break;
            }
        }
        assert_eq!(vm.frame().unwrap().function, crate::object::LONG_JOB);
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
    };
    run_with(Room::default(), &image, raise, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(super::exception_tests::output(vm), b"1\n");
        let globals = vm.globals;
        assert_eq!(vm.global(globals, "x"), None);
    });
}
