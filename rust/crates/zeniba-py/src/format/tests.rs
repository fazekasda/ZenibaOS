//! Expected texts are worked out by hand from `py/formatfloat.c`,
//! `py/mpprint.c` and the exact values of the floats, which were computed with
//! CPython's `decimal`.

extern crate std;

use std::string::String;
use std::vec::Vec;

use super::*;
use crate::heap::{Heap, Kind};
use crate::int::{self, Begun};
use crate::string::{new_bytes, new_str};
use crate::{Fault, Value};

const WORDS: usize = 1 << 14;

/// The whole text of a field, read in small pieces.
fn read(heap: &Heap<'_>, field: &Field) -> String {
    let mut text = Vec::new();
    loop {
        let mut piece = [0; 7];
        let count = field.read(heap, text.len(), &mut piece).unwrap();
        text.extend_from_slice(&piece[..count]);
        if count < piece.len() {
            assert_eq!(text.len(), field.len());
            return String::from_utf8(text).unwrap();
        }
    }
}

#[track_caller]
fn repr(x: f32, expected: &str) {
    assert_eq!(float_repr(x).as_bytes(), expected.as_bytes(), "{x:e}");
}

#[test]
fn repr_of_floats() {
    repr(0.0, "0.0");
    repr(-0.0, "-0.0");
    repr(1.0, "1.0");
    repr(-2.5, "-2.5");
    repr(0.1, "0.1");
    repr(100.0, "100.0");
    repr(16_777_216.0, "16777216.0");
    repr(1e15, "1000000000000000.0");
    repr(1e16, "1e+16");
    repr(1e-4, "0.0001");
    repr(1.5e-4, "0.00015");
    repr(1e-5, "1e-05");
    repr(1.0 / 3.0, "0.33333334");
    repr(f32::from_bits(1), "1e-45");
    repr(f32::MAX, "3.4028235e+38");
    repr(f32::INFINITY, "inf");
    repr(f32::NEG_INFINITY, "-inf");
    repr(f32::NAN, "nan");
    repr(-f32::NAN, "nan");
}

/// The text of a float with a specification of `format`.
#[track_caller]
fn float(x: f32, spec: &str, expected: &str) {
    let mut words = std::vec![0; WORDS];
    let heap = Heap::new(&mut words).unwrap();
    let parsed = Spec::parse(spec.as_bytes(), true).unwrap();
    let field = float_field(x, &parsed).unwrap();
    assert_eq!(read(&heap, &field), expected, "{x:e} with {spec}");
}

#[test]
fn types_of_floats() {
    float(1.5, "e", "1.500000e+00");
    float(1.5, "E", "1.500000E+00");
    float(1.5, "f", "1.500000");
    float(1.5, "g", "1.5");
    float(1.5, "10", "       1.5");
    float(1.0, "n", "1");
    float(0.0, ".2f", "0.00");
    float(0.0, "e", "0.000000e+00");
    float(1234567.0, "g", "1.23457e+06");
    float(0.000012345, "g", "1.2345e-05");
    float(0.5, "%", "50.000000%");
    float(f32::INFINITY, "F", "INF");
    float(f32::NAN, "+.3f", "+nan");
    float(1e30, "f", "1e+30");
}

#[test]
fn precision_and_ties() {
    float(2.5, ".0f", "2");
    float(3.5, ".0f", "4");
    float(0.125, ".2f", "0.12");
    float(0.375, ".2f", "0.38");
    float(9.999, ".1f", "10.0");
    float(9.5, ".0e", "1e+01");
    float(0.0, ".0e", "0e+00");
    // 0.1 is 0.100000001490116..., and 9 digits are written at most.
    float(0.1, ".8f", "0.10000000");
    float(0.1, ".9f", "0.100000001");
    float(0.012, ".12f", "0.012000000100");
    float(0.1, ".15f", "0.100000001000000");
    float(0.1, ".9g", "0.100000001");
    // The 0 before the point is not one of the 9 digits.
    float(0.001, ".12f", "0.001000000050");
    float(0.0001, ".15f", "0.000099999997500");
    float(1e-10, ".20f", "0.00000000010000000100");
    // 1e-5 is a little below 10^-5.
    float(1e-5, ".5f", "0.00001");
    float(1e-5, "g", "1e-05");
    float(1e-4, "g", "0.0001");
    float(-0.001, ".1f", "-0.0");
    float(16_777_216.0, ".3f", "16777216.000");
}

#[test]
fn width_sign_and_fill() {
    float(1.5, "+08.2f", "+0001.50");
    float(-1.5, "08.2f", "-0001.50");
    float(1.5, " .1f", " 1.5");
    float(1.5, "<8.1f", "1.5     ");
    float(1.5, "^8.1f", "  1.5   ");
    float(1.5, "*>6.1f", "***1.5");
    // MicroPython groups the zeros of the padding, never the value of a
    // float, so the separators need not fall in thirds.
    float(1234.5, ",.1f", "1234.5");
    float(1.5, "09,.1f", "0,000,1.5");
    // A width that is a multiple of 4 gets one zero more.
    float(1.5, "08,.1f", "0,000,1.5");
}

/// An integer through `int::to_str` and the field, for both kinds of
/// specification.
fn integer(n: i32, spec: &Spec) -> String {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let Ok(Integer::Digits(style)) = spec.integer() else {
        panic!("no digits");
    };
    let value = Value::int(n).unwrap();
    let Ok(Begun::Done(digits)) = int::to_str(&mut heap, value, style) else {
        panic!("a short number is done at once");
    };
    let field = integer_field(&heap, digits, n < 0, spec).unwrap();
    read(&heap, &field)
}

#[test]
fn integers_of_format() {
    for (n, spec, expected) in [
        (42, "", "42"),
        (-42, "d", "-42"),
        (42, "+6", "   +42"),
        (-42, "06", "-00042"),
        (42, "<6", "42    "),
        (255, "#x", "0xff"),
        (-255, "#08X", "-0X000FF"),
        (8, "#o", "0o10"),
        (5, "#b", "0b101"),
        (1234567, ",", "1,234,567"),
        (1234567, "012,", "0,001,234,567"),
        (42, ".5", "42"),
    ] {
        let parsed = Spec::parse(spec.as_bytes(), true).unwrap();
        assert_eq!(integer(n, &parsed), expected, "{n} with {spec}");
    }
}

#[test]
fn integers_of_percent() {
    for (n, flags, width, precision, expected) in [
        (42, "", None, Some(5), "00042"),
        (-42, "", Some(8), Some(5), "  -00042"),
        (42, "-", Some(8), Some(5), "00042   "),
        (-7, "0", Some(5), None, "-0007"),
        (7, "+", None, None, "+7"),
        (255, "#", Some(6), None, "  0xff"),
    ] {
        let mut spec = Spec::PERCENT;
        for flag in flags.bytes() {
            assert!(spec.percent_flag(flag));
        }
        assert!(!spec.percent_flag(b'5'));
        spec.width = width;
        spec.precision = precision;
        spec.kind = Some(if flags == "#" { b'x' } else { b'd' });
        assert_eq!(integer(n, &spec), expected, "{n} with {flags}");
    }
}

#[test]
fn specifications_that_are_refused() {
    for (text, numeric, error) in [
        ("q", true, FormatError::Invalid),
        (".2fx", true, FormatError::Invalid),
        ("+s", false, FormatError::SignInString),
        ("+c", true, FormatError::SignWithChar),
    ] {
        assert_eq!(Spec::parse(text.as_bytes(), numeric), Err(error), "{text}");
    }
    let spec = Spec::parse(b"=5", false).unwrap();
    assert_eq!(spec.check_text(), Err(FormatError::EqualsInString));
    let spec = Spec::parse(b"d", true).unwrap();
    assert_eq!(
        float_field(1.0, &spec).err(),
        Some(FormatError::UnknownCode(b'd'))
    );
    let spec = Spec::parse(b"s", true).unwrap();
    assert_eq!(spec.integer(), Err(FormatError::UnknownCode(b's')));
}

#[test]
fn text_in_a_field_and_a_copy_in_steps() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let value = new_str(&mut heap, b"abc").unwrap().unwrap();
    let spec = Spec::parse(b"-^200", false).unwrap();
    let field = text_field(value, 3, &spec);
    assert_eq!(field.len(), 200);
    let out = heap.alloc_bytes_uninit(Kind::Str, 202).unwrap();
    let mut done = 0;
    let mut steps = 0;
    loop {
        let mut budget = 50;
        steps += 1;
        if field
            .copy_step(&mut heap, out, 1, &mut done, &mut budget)
            .unwrap()
        {
            break;
        }
    }
    assert_eq!(steps, 4);
    let text = &heap.bytes(out).unwrap()[1..201];
    assert_eq!(text, read(&heap, &field).as_bytes());
    assert_eq!(&text[97..103], b"-abc--");
}

#[test]
fn bytes_in_a_field() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let value = new_bytes(&mut heap, b"abc").unwrap();
    let spec = Spec::parse(b">5", false).unwrap();
    assert_eq!(read(&heap, &text_field(value, 3, &spec)), "  abc");
}

#[test]
fn a_width_beyond_the_arena() {
    let mut words = std::vec![0; 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let spec = Spec::parse(b"99999999999", true).unwrap();
    let field = float_field(1.0, &spec).unwrap();
    assert_eq!(field.len(), 1 << 30);
    assert_eq!(
        heap.alloc_bytes_uninit(Kind::Str, field.len()),
        Err(Fault::NoSpace)
    );
}

#[test]
fn pieces_of_a_format_string() {
    use crate::error::FormatText;
    let field = |name, conversion, spec, next| {
        Ok(Item::Field {
            name,
            conversion,
            spec,
            next,
        })
    };
    let range = |from, to| Some(Range { from, to });
    let literal = |from, len, next| Ok(Item::Literal { from, len, next });
    let at = |text: &[u8]| item(text, 0, text.len());
    assert_eq!(at(b"ab{}"), literal(0, 2, 2));
    assert_eq!(at(b"{{x"), literal(1, 1, 2));
    assert_eq!(at(b"}}"), literal(1, 1, 2));
    assert_eq!(at(b"}x"), Err(FormatText::SingleBrace));
    assert_eq!(at(b"{}"), field(None, None, None, 2));
    assert_eq!(
        at(b"{a!r:>4}"),
        field(range(1, 2), Some(b'r'), range(5, 7), 8)
    );
    assert_eq!(at(b"{:}"), field(None, None, None, 3));
    assert_eq!(at(b"{:{}}x"), field(None, None, range(2, 4), 5));
    assert_eq!(at(b"{"), Err(FormatText::Unmatched));
    assert_eq!(at(b"{:{}"), Err(FormatText::Unmatched));
    assert_eq!(at(b"{!q}"), Err(FormatText::BadConversion));
    assert_eq!(at(b"{!r x}"), Err(FormatText::ExpectedColon));
    // A nested specification ends where its field does.
    assert_eq!(item(b"{:ab}", 2, 4), literal(2, 2, 4));
}

#[test]
fn conversions_of_percent() {
    let found = conversion(b"-05.2f", 0);
    assert_eq!(found.width, Amount::Given(5));
    assert_eq!(found.precision, Amount::Given(2));
    assert_eq!((found.code, found.at), (Some(b'f'), 5));
    let found = conversion(b"*.*s", 0);
    assert_eq!((found.width, found.precision), (Amount::Star, Amount::Star));
    assert_eq!(conversion(b".s", 0).precision, Amount::Given(0));
    // A `.` at the end sets nothing, and the code is missing.
    let found = conversion(b".", 0);
    assert_eq!((found.precision, found.code), (Amount::None, None));
    assert_eq!(
        percent(b"%%", 0),
        Ok(Percent::Literal {
            from: 1,
            len: 1,
            next: 2
        })
    );
    assert_eq!(
        percent(b"%(ab)s", 0),
        Ok(Percent::Key {
            key: Some(Range { from: 2, to: 4 })
        })
    );
    assert_eq!(percent(b"%(ab", 0), Ok(Percent::Key { key: None }));
}

#[test]
fn a_specification_comes_back_from_its_three_numbers() {
    for text in [&b"*^+#010,.3x"[..], b"=_f", b"<999999999999", b""] {
        let mut spec = Spec::parse(text, true).unwrap();
        // Widths and precisions beyond any text are cut.
        spec.width = spec.width.map(|w| w.min(1 << 24));
        assert_eq!(Spec::unpack(spec.pack()), spec);
        assert!(spec.pack().iter().all(|&n| n <= Value::INT_MAX as u32));
    }
}
