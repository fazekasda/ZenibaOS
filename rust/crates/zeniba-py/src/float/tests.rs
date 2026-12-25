//! Expected results are worked out by hand from the layout of `f32`, from
//! Python's rules for `//` and `%`, or from `py/objfloat.c`. Bits are compared
//! where the sign of zero or the last bit matters.

extern crate std;

use super::*;
use crate::int::IntError;

const WORDS: usize = 1 << 12;
const INF: f32 = f32::INFINITY;

fn bits(result: Result<f32, FloatError>) -> u32 {
    result.unwrap().to_bits()
}

#[test]
fn floor_division_and_modulo() {
    for (x, y, quotient, rest) in [
        (7.0_f32, 2.0_f32, 3.0_f32, 1.0_f32),
        (-7.0, 2.0, -4.0, 1.0),
        (7.0, -2.0, -4.0, -1.0),
        (-7.0, -2.0, 3.0, -1.0),
        // The sign of a zero rest is that of the divisor, the sign of a zero
        // quotient that of the true quotient.
        (0.0, 2.0, 0.0, 0.0),
        (0.0, -2.0, -0.0, -0.0),
        (-0.0, 2.0, -0.0, 0.0),
        (1.0, INF, 0.0, 1.0),
        (-1.0, INF, -1.0, INF),
        (1.0, -INF, -1.0, -INF),
    ] {
        assert_eq!(bits(floor_div(x, y)), quotient.to_bits(), "{x} // {y}");
        assert_eq!(bits(modulo(x, y)), rest.to_bits(), "{x} % {y}");
        let (q, r) = divmod(x, y).unwrap();
        assert_eq!(
            (q.to_bits(), r.to_bits()),
            (quotient.to_bits(), rest.to_bits())
        );
    }
    assert!(divmod(INF, 2.0).unwrap().1.is_nan());
    for zero in [0.0, -0.0] {
        for result in [true_div(1.0, zero), floor_div(1.0, zero), modulo(1.0, zero)] {
            assert_eq!(result, Err(FloatError::ZeroDivision));
        }
    }
}

#[test]
fn powers() {
    assert_eq!(bits(pow(2.0, -1.0)), 0.5_f32.to_bits());
    assert_eq!(bits(pow(-2.0, 3.0)), (-8.0_f32).to_bits());
    assert_eq!(bits(pow(f32::NAN, 0.0)), 1.0_f32.to_bits());
    assert_eq!(bits(pow(1.0, f32::NAN)), 1.0_f32.to_bits());
    assert_eq!(pow(0.0, -1.0), Err(FloatError::ZeroDivision));
    assert_eq!(pow(-0.0, -2.0), Err(FloatError::ZeroDivision));
    assert_eq!(bits(pow(0.0, -INF)), INF.to_bits());
    assert_eq!(pow(-8.0, 0.5), Err(FloatError::Complex));
    assert_eq!(bits(pow(-8.0, INF)), INF.to_bits());
}

#[test]
fn comparison_and_truth() {
    assert_eq!(compare(1.0, 2.0), Some(Ordering::Less));
    assert_eq!(compare(0.0, -0.0), Some(Ordering::Equal));
    assert_eq!(compare(f32::NAN, f32::NAN), None);
    assert!(!eq(f32::NAN, f32::NAN));
    assert!(truth(f32::NAN) && !truth(-0.0));
}

#[test]
fn integers_as_operands() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    assert_eq!(operand(&heap, Value::TRUE), Ok(Some(1.0)));
    assert_eq!(operand(&heap, Value::NONE), Ok(None));
    // 2^24 + 1 is halfway and goes to the even 2^24.
    let n = Value::int((1 << 24) + 1).unwrap();
    assert_eq!(operand(&heap, n), Ok(Some(16_777_216.0)));
    let big = int::from_u64(&mut heap, (1 << 31) + 1).unwrap();
    assert_eq!(operand(&heap, big), Ok(Some(2_147_483_648.0)));
    let x = new(&mut heap, -0.0).unwrap();
    assert_eq!(
        operand(&heap, x).unwrap().unwrap().to_bits(),
        (-0.0_f32).to_bits()
    );
}

#[test]
fn equal_numbers_have_equal_hashes() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for x in [
        0.0,
        -0.0,
        1.0,
        -1.0,
        16_777_216.0,
        1_073_741_824.0,
        -1_073_741_824.0,
        2_147_483_648.0,
        -2_147_483_648.0,
        4_294_967_296.0,
        -1.5e20,
        f32::MAX,
    ] {
        let n = int::from_f32(&mut heap, x).unwrap();
        assert_eq!(hash(x), int::hash(&heap, n).unwrap(), "{x}");
    }
    // The integer part, and the fixed answers.
    assert_eq!((hash(1.5), hash(-1.5), hash(0.5)), (1, -1, 0));
    assert_eq!((hash(INF), hash(-INF), hash(f32::NAN)), (-1, 0, 0));
}

#[test]
fn rounding_to_integers() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for (x, even, below, above) in [
        (0.5, 0, 0, 1),
        (1.5, 2, 1, 2),
        (2.5, 2, 2, 3),
        (-0.5, 0, -1, 0),
        (-1.5, -2, -2, -1),
    ] {
        assert_eq!(round(&mut heap, x).unwrap().as_int(), Some(even), "{x}");
        assert_eq!(floor(&mut heap, x).unwrap().as_int(), Some(below), "{x}");
        assert_eq!(ceil(&mut heap, x).unwrap().as_int(), Some(above), "{x}");
    }
    assert_eq!(round(&mut heap, INF), Err(IntError::InfinityToInt.into()));
    assert_eq!(floor(&mut heap, f32::NAN), Err(IntError::NanToInt.into()));
    assert_eq!(round_to(2.5, 0).to_bits(), 2.0_f32.to_bits());
    assert_eq!(round_to(1250.0, -2).to_bits(), 1200.0_f32.to_bits());
}

#[test]
fn a_full_arena_is_no_space() {
    let mut words = std::vec![0; 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    while new(&mut heap, 1.0).is_ok() {}
    assert_eq!(new(&mut heap, 1.0), Err(Fault::NoSpace));
}

#[track_caller]
fn parses(text: &str, expected: u32) {
    let found = parse(text.as_bytes()).map(f32::to_bits);
    assert_eq!(found, Ok(expected), "{text}");
}

#[test]
fn text_that_is_taken() {
    for (text, x) in [
        ("1.5", 1.5),
        (" \t\n\x0b\x0c\r-2.5e1 ", -25.0),
        ("+.5", 0.5),
        ("5.", 5.0),
        ("1_000.0_1", 1000.01),
        ("_1", 1.0),
        ("InF", INF),
        ("-infinity", -INF),
        ("-0", -0.0),
        ("0e999999999999", 0.0),
        ("1e999999999999", INF),
        ("1e-999999999999", 0.0),
        // Quirks of MicroPython.
        (".", 0.0),
        ("_", 0.0),
        ("e5", 0.0),
        ("1e ", 1.0),
        ("1e_2", 100.0),
    ] {
        parses(text, x.to_bits());
    }
    assert!(parse(b"nan").unwrap().is_nan());
    assert!(parse(b"-NaN").unwrap().is_sign_negative());
}

#[test]
fn text_that_is_refused() {
    for text in [
        "", " ", "+", "- 1", "1x", "1 2", "1e", "1e+", "1.2.3", "1e1.0", "1ex", "infinit", "nanx",
        "1j", "j", "0x10", "1\0",
    ] {
        assert_eq!(parse(text.as_bytes()), Err(FloatError::Syntax), "{text:?}");
    }
}

#[test]
fn the_nearest_float_and_ties_to_even() {
    // 2^24 + 1 and 2^24 + 3 are halfway.
    parses("16777217", 0x4b80_0000);
    parses("16777219", 0x4b80_0002);
    parses("16777217.0000000000000000000001", 0x4b80_0001);
    // 2^-149 is the smallest subnormal, 1.4012984643248170709e-45, and half
    // of it goes to 0.
    parses("1.4012984643248170709e-45", 1);
    parses("7.0064923216240853546e-46", 0);
    parses("7.0064923216240862e-46", 1);
    // The largest float is (2 - 2^-23) * 2^127. Halfway to 2^128 is
    // 340282356779733661637539395458142568448, which goes to infinity.
    parses("340282346638528859811704183484516925440", 0x7f7f_ffff);
    parses("340282356779733661637539395458142568447", 0x7f7f_ffff);
    parses("340282356779733661637539395458142568448", 0x7f80_0000);
}

#[test]
fn digits_beyond_the_kept_ones_still_count() {
    // 16777217 is halfway. A 1 far behind it rounds up, zeros do not.
    let zeros = "0".repeat(500);
    parses(&std::format!("16777217.{zeros}"), 0x4b80_0000);
    parses(&std::format!("16777217.{zeros}1"), 0x4b80_0001);
    parses(&std::format!("16777217{zeros}e-500"), 0x4b80_0000);
    parses(&std::format!("0.{zeros}16777217e508"), 0x4b80_0000);
}
