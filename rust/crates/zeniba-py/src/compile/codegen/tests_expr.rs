//! Expressions, calls and targets. The bytes are traced by hand from
//! `py/emitbc.c`. The first name after those of the file and the module has
//! number 2. Attributes, methods and keywords get their numbers in the scope
//! pass, so before the names that are loaded or stored.

extern crate std;

use std::vec::Vec;

use super::CompileError;
use super::tests::{WORDS, body, compile, compile_in, compile_short_of_memory};

/// The bytecode of a module without what returns `None` at its end.
fn code(source: &str) -> Vec<u8> {
    let mut code = body(source);
    assert!(code.ends_with(&[0x51, 0x63]), "{source:?}: {code:02x?}");
    code.truncate(code.len() - 2);
    code
}

#[test]
fn operators() {
    let cases: &[(&str, &[u8])] = &[
        (
            "x = a + b * c\n",
            &[0x11, 2, 0x11, 3, 0x11, 4, 0xf4, 0xf2, 0x16, 5],
        ),
        ("x = a ** b\n", &[0x11, 2, 0x11, 3, 0xf9, 0x16, 4]),
        (
            "x = a | b ^ c & d\n",
            &[
                0x11, 2, 0x11, 3, 0x11, 4, 0x11, 5, 0xef, 0xee, 0xed, 0x16, 6,
            ],
        ),
        ("x = -a\n", &[0x11, 2, 0xd1, 0x16, 3]),
        ("x = ~a\n", &[0x11, 2, 0xd2, 0x16, 3]),
        ("x = not a\n", &[0x11, 2, 0xd3, 0x16, 3]),
        ("x = a < b\n", &[0x11, 2, 0x11, 3, 0xd7, 0x16, 4]),
        ("x = a != b\n", &[0x11, 2, 0x11, 3, 0xdc, 0x16, 4]),
        ("x = a in b\n", &[0x11, 2, 0x11, 3, 0xdd, 0x16, 4]),
        ("x = a not in b\n", &[0x11, 2, 0x11, 3, 0xdd, 0xd3, 0x16, 4]),
        ("x = a is b\n", &[0x11, 2, 0x11, 3, 0xde, 0x16, 4]),
        ("x = a is not b\n", &[0x11, 2, 0x11, 3, 0xde, 0xd3, 0x16, 4]),
        // `b` is kept for the second comparison. A false first one jumps to
        // where the copy is taken off.
        (
            "x = a < b < c\n",
            &[
                0x11, 2, 0x11, 3, 0x57, 0x5b, 0xd7, 0x46, 5, 0x11, 4, 0xd7, 0x42, 0x42, 0x5a, 0x59,
                0x16, 5,
            ],
        ),
        (
            "x = a or b and c\n",
            &[0x11, 2, 0x45, 6, 0x11, 3, 0x46, 2, 0x11, 4, 0x16, 5],
        ),
        // The condition comes first.
        (
            "x = a if b else c\n",
            &[0x11, 2, 0x44, 0x44, 0x11, 3, 0x42, 0x42, 0x11, 4, 0x16, 5],
        ),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

#[test]
fn calls_attributes_and_subscripts() {
    let cases: &[(&str, &[u8])] = &[
        ("f()\n", &[0x11, 2, 0x34, 0, 0x59]),
        ("f(a, b)\n", &[0x11, 2, 0x11, 3, 0x11, 4, 0x34, 2, 0x59]),
        (
            "f(k=a)\n",
            &[0x11, 3, 0x10, 2, 0x11, 4, 0x34, 0x82, 0, 0x59],
        ),
        // The map says that the first argument is a `*` one.
        (
            "f(*a, **b)\n",
            &[0x11, 2, 0x11, 3, 0x53, 0x11, 4, 0x81, 0x35, 0x82, 1, 0x59],
        ),
        ("a.f(b)\n", &[0x11, 3, 0x14, 2, 0x11, 4, 0x36, 1, 0x59]),
        ("a.b.c\n", &[0x11, 4, 0x13, 2, 0x13, 3, 0x59]),
        ("a[0]\n", &[0x11, 2, 0x80, 0x55, 0x59]),
        (
            "a[b:c]\n",
            &[0x11, 2, 0x11, 3, 0x11, 4, 0x2e, 2, 0x55, 0x59],
        ),
        ("a[:]\n", &[0x11, 2, 0x51, 0x51, 0x2e, 2, 0x55, 0x59]),
        (
            "a[::b]\n",
            &[0x11, 2, 0x51, 0x51, 0x11, 3, 0x2e, 3, 0x55, 0x59],
        ),
        // A module has no special `super()`.
        ("super()\n", &[0x11, 2, 0x34, 0, 0x59]),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

#[test]
fn displays() {
    let cases: &[(&str, &[u8])] = &[
        ("x = []\n", &[0x2b, 0, 0x16, 2]),
        ("x = [a]\n", &[0x11, 2, 0x2b, 1, 0x16, 3]),
        ("x = [a, b]\n", &[0x11, 2, 0x11, 3, 0x2b, 2, 0x16, 4]),
        ("x = (a, b)\n", &[0x11, 2, 0x11, 3, 0x2a, 2, 0x16, 4]),
        ("x = a, b\n", &[0x11, 2, 0x11, 3, 0x2a, 2, 0x16, 4]),
        ("x = {}\n", &[0x2c, 0, 0x16, 2]),
        // The value of a pair comes before its key.
        ("x = {a: b}\n", &[0x2c, 1, 0x11, 2, 0x11, 3, 0x62, 0x16, 4]),
        (
            "x = {a: b, c: d}\n",
            &[
                0x2c, 2, 0x11, 2, 0x11, 3, 0x62, 0x11, 4, 0x11, 5, 0x62, 0x16, 6,
            ],
        ),
        ("x = {a}\n", &[0x11, 2, 0x2d, 1, 0x16, 3]),
        ("x = {a, b}\n", &[0x11, 2, 0x11, 3, 0x2d, 2, 0x16, 4]),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

#[test]
fn targets() {
    let cases: &[(&str, &[u8])] = &[
        ("a.b = c\n", &[0x11, 3, 0x11, 4, 0x18, 2]),
        ("a[b] = c\n", &[0x11, 2, 0x11, 3, 0x11, 4, 0x56]),
        ("a, b = c\n", &[0x11, 2, 0x30, 2, 0x16, 3, 0x16, 4]),
        ("[a] = c\n", &[0x11, 2, 0x30, 1, 0x16, 3]),
        ("[] = c\n", &[0x11, 2, 0x30, 0]),
        ("a, *b = c\n", &[0x11, 2, 0x31, 1, 0x16, 3, 0x16, 4]),
        ("a = b = c\n", &[0x11, 2, 0x57, 0x16, 3, 0x16, 4]),
        // Two and three values are swapped without a tuple.
        ("a, b = c, d\n", &[0x11, 2, 0x11, 3, 0x5a, 0x16, 4, 0x16, 5]),
        (
            "a, b, c = d, e, f\n",
            &[
                0x11, 2, 0x11, 3, 0x11, 4, 0x5b, 0x5a, 0x16, 5, 0x16, 6, 0x16, 7,
            ],
        ),
        ("a += b\n", &[0x11, 2, 0x11, 3, 0xe5, 0x16, 2]),
        (
            "a.b -= c\n",
            &[0x11, 3, 0x57, 0x13, 2, 0x11, 4, 0xe6, 0x5a, 0x18, 2],
        ),
        (
            "a[b] += c\n",
            &[0x11, 2, 0x11, 3, 0x58, 0x55, 0x11, 4, 0xe5, 0x5b, 0x56],
        ),
        ("x: int = 1\n", &[0x81, 0x16, 2]),
        ("x: int\n", &[]),
        ("del a\n", &[0x19, 2]),
        ("del a, b\n", &[0x19, 2, 0x19, 3]),
        ("del (a, b)\n", &[0x19, 2, 0x19, 3]),
        ("del a.b\n", &[0x11, 3, 0x53, 0x5a, 0x18, 2]),
        ("del a[b]\n", &[0x11, 2, 0x11, 3, 0x53, 0x5b, 0x56]),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

#[test]
fn errors_of_expressions_and_targets() {
    use CompileError as E;
    let cases = [
        ("f() = 1\n", E::CantAssign),
        ("a, b += 1\n", E::CantAssign),
        ("a + b = 1\n", E::CantAssign),
        ("a, *b, *c = d\n", E::MultipleStar),
        ("x = *a\n", E::StarOutside),
        ("del f()\n", E::CantDelete),
        ("del 1\n", E::CantDelete),
        ("f(**a, *b)\n", E::StarAfterDoubleStar),
        ("f(a=1, *b)\n", E::StarAfterKeyword),
        ("f(a=1, b)\n", E::PositionalAfterKeyword),
        ("f(**a, b)\n", E::PositionalAfterDoubleStar),
        ("f(a.b=1)\n", E::KeywordNotName),
        ("x = {a: 1, b}\n", E::ExpectedPair),
        ("x = {a, b: 1}\n", E::ExpectedValue),
    ];
    for (source, error) in cases {
        let failed = compile(&std::format!("pass\n{source}"));
        assert_eq!(failed.unwrap_err(), (error, 2), "{source:?}");
    }
    let many = std::format!("f({}*a)\n", "b, ".repeat(30));
    assert_eq!(compile(&many).unwrap_err(), (E::TooManyArguments, 1));
}

#[test]
fn expressions_stop_and_start_anywhere() {
    let source = "x = a.b(c, *h, d=e[f:g]) < i < j or not k\n\
                  l, *m = [n, {o: p}, {q}]\n\
                  r.s[t] += -u ** 2 if v else w\n\
                  del x, y.z\n";
    let expected = compile(source).unwrap();
    assert_eq!(compile_in(WORDS, source, 1).unwrap(), expected);
    let mut enough = false;
    for free in 0..2000 {
        let (image, failed) = compile_short_of_memory(source, free);
        assert_eq!(image, expected, "{free}");
        if !failed {
            enough = true;
            break;
        }
    }
    assert!(enough);
}

#[test]
fn every_operator() {
    let binary = [
        ("<", 0xd7),
        (">", 0xd8),
        ("==", 0xd9),
        ("<=", 0xda),
        (">=", 0xdb),
        ("!=", 0xdc),
        ("in", 0xdd),
        ("is", 0xde),
        ("|", 0xed),
        ("^", 0xee),
        ("&", 0xef),
        ("<<", 0xf0),
        (">>", 0xf1),
        ("+", 0xf2),
        ("-", 0xf3),
        ("*", 0xf4),
        ("@", 0xf5),
        ("//", 0xf6),
        ("/", 0xf7),
        ("%", 0xf8),
        ("**", 0xf9),
    ];
    for (operator, byte) in binary {
        let source = std::format!("x = a {operator} b\n");
        assert_eq!(
            code(&source),
            [0x11, 2, 0x11, 3, byte, 0x16, 4],
            "{source:?}"
        );
    }
    let in_place = [
        ("|=", 0xe0),
        ("^=", 0xe1),
        ("&=", 0xe2),
        ("<<=", 0xe3),
        (">>=", 0xe4),
        ("+=", 0xe5),
        ("-=", 0xe6),
        ("*=", 0xe7),
        ("@=", 0xe8),
        ("//=", 0xe9),
        ("/=", 0xea),
        ("%=", 0xeb),
        ("**=", 0xec),
    ];
    for (operator, byte) in in_place {
        let source = std::format!("a {operator} b\n");
        assert_eq!(
            code(&source),
            [0x11, 2, 0x11, 3, byte, 0x16, 2],
            "{source:?}"
        );
    }
}

#[test]
fn more_calls_subscripts_and_targets() {
    let cases: &[(&str, &[u8])] = &[
        (
            "a.f(*b)\n",
            &[0x11, 3, 0x14, 2, 0x11, 4, 0x81, 0x37, 1, 0x59],
        ),
        (
            "a[b, c]\n",
            &[0x11, 2, 0x11, 3, 0x11, 4, 0x2a, 2, 0x55, 0x59],
        ),
        ("a[b:]\n", &[0x11, 2, 0x11, 3, 0x51, 0x2e, 2, 0x55, 0x59]),
        ("a[:c]\n", &[0x11, 2, 0x51, 0x11, 3, 0x2e, 2, 0x55, 0x59]),
        (
            "a[b:c:d]\n",
            &[0x11, 2, 0x11, 3, 0x11, 4, 0x11, 5, 0x2e, 3, 0x55, 0x59],
        ),
        (
            "a, (b, *c) = d\n",
            &[0x11, 2, 0x30, 2, 0x16, 3, 0x31, 1, 0x16, 4, 0x16, 5],
        ),
        // A star target that is itself an unpacking with a star.
        (
            "*(a, *b), c = d\n",
            &[0x11, 2, 0x31, 0x82, 0, 0x31, 1, 0x16, 3, 0x16, 4, 0x16, 5],
        ),
        (
            "a.b.c += 1\n",
            &[0x11, 4, 0x13, 2, 0x57, 0x13, 3, 0x81, 0xe5, 0x5a, 0x18, 3],
        ),
        ("a().b = c\n", &[0x11, 3, 0x11, 4, 0x34, 0, 0x18, 2]),
        // Each comparison but the last keeps its right side, and a false one
        // jumps to where that copy is taken off.
        (
            "x = a < b not in c is not d\n",
            &[
                0x11, 2, 0x11, 3, 0x57, 0x5b, 0xd7, 0x46, 14, 0x11, 4, 0x57, 0x5b, 0xdd, 0xd3,
                0x46, 6, 0x11, 5, 0xde, 0xd3, 0x42, 0x42, 0x5a, 0x59, 0x16, 6,
            ],
        ),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

/// The counts of a call and of a `*` target have a byte each.
#[test]
fn no_more_than_255_arguments_or_targets_around_a_star() {
    use CompileError as E;
    let call = |n: usize| std::format!("f({})\n", "a, ".repeat(n));
    let keywords = |n: usize| std::format!("f({})\n", "k=a, ".repeat(n));
    let before = |n: usize| std::format!("{}*b = c\n", "a, ".repeat(n));
    let after = |n: usize| std::format!("*b, {}= c\n", "a, ".repeat(n));
    for source in [call(255), keywords(255), before(255), after(255)] {
        assert!(compile(&source).is_ok(), "{source:?}");
    }
    let cases = [
        (call(256), E::TooManyArguments),
        (keywords(256), E::TooManyArguments),
        (before(256), E::TooManyTargets),
        (after(256), E::TooManyTargets),
    ];
    for (source, error) in cases {
        assert_eq!(compile(&source).unwrap_err(), (error, 1), "{source:?}");
    }
}

#[test]
fn errors_come_in_the_order_and_on_the_line_of_compile_c() {
    use CompileError as E;
    let cases = [
        // The subject is compiled before the trailer is found to be wrong.
        ("f(a=1, b)() = 1\n", E::PositionalAfterKeyword, 1),
        ("del f(a=1, b)()\n", E::PositionalAfterKeyword, 1),
        ("f(a=1, b)() += 1\n", E::PositionalAfterKeyword, 1),
        // A short `str` has no line.
        ("f(a=1,\n'x')\n", E::PositionalAfterKeyword, 1),
        ("del (\na for b in c)\n", E::CantDelete, 2),
    ];
    for (source, error, line) in cases {
        assert_eq!(compile(source).unwrap_err(), (error, line), "{source:?}");
    }
}

#[test]
fn slices_with_a_step() {
    let cases: &[(&str, &[u8])] = &[
        (
            "a[b::d]\n",
            &[0x11, 2, 0x11, 3, 0x51, 0x11, 4, 0x2e, 3, 0x55, 0x59],
        ),
        (
            "a[:c:d]\n",
            &[0x11, 2, 0x51, 0x11, 3, 0x11, 4, 0x2e, 3, 0x55, 0x59],
        ),
        // A step that is left out is not an argument of the slice.
        (
            "a[b:c:]\n",
            &[0x11, 2, 0x11, 3, 0x11, 4, 0x2e, 2, 0x55, 0x59],
        ),
    ];
    for &(source, expected) in cases {
        assert_eq!(code(source), expected, "{source:?}");
    }
}

/// `*x` is one positional argument and `**x` one keyword argument.
#[test]
fn star_arguments_and_method_calls_count_to_255() {
    let method = |n: usize| std::format!("a.f({})\n", "b, ".repeat(n));
    let star = |n: usize| std::format!("f(*x, {})\n", "b, ".repeat(n - 1));
    let double_star = |n: usize| std::format!("a.f({}**x)\n", "k=b, ".repeat(n - 1));
    for n in [255, 256] {
        for source in [method(n), star(n), double_star(n)] {
            let result = compile(&source).map(|_| ());
            let expected = match n {
                255 => Ok(()),
                _ => Err((CompileError::TooManyArguments, 1)),
            };
            assert_eq!(result, expected, "{source:?}");
        }
    }
}
