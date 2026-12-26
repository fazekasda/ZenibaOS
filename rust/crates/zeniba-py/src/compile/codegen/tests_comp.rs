//! `lambda`, comprehensions, `yield` and the walrus. The bytes are traced by
//! hand from `py/compile.c` and `py/emitbc.c`.

extern crate std;

use super::CompileError;
use super::tests::{WORDS, body, compile, compile_in, compile_short_of_memory};

// The name of a scope is registered in its scope pass, so before the names that
// the module only loads or stores.

/// Whether the image of `source` has these bytes, such as the code of a
/// function inside.
fn has(source: &str, code: &[u8]) -> bool {
    let image = compile(source).unwrap();
    image.windows(code.len()).any(|at| at == code)
}

#[test]
fn a_list_comprehension() {
    // The function is made, then called with the iterable.
    assert_eq!(
        body("x = [a for a in b]\n"),
        [0x32, 0, 0x11, 3, 0x34, 1, 0x16, 4, 0x51, 0x63]
    );
    // The list, the iterator from the parameter, and the loop.
    assert!(has(
        "x = [a for a in b]\n",
        &[
            0x2b, 0, 0xb0, 0x5f, 0x4b, 6, 0xc1, 0xb1, 0x2f, 20, 0x42, 0x38, 0x63
        ]
    ));
    // A false condition jumps to the next item.
    assert!(has(
        "x = [a for a in b if a]\n",
        &[
            0x2b, 0, 0xb0, 0x5f, 0x4b, 9, 0xc1, 0xb1, 0x44, 0x3a, 0xb1, 0x2f, 20, 0x42, 0x35, 0x63
        ]
    ));
}

#[test]
fn dictionaries_sets_and_generators() {
    // The value comes before the key.
    assert!(has(
        "x = {a: 1 for a in b}\n",
        &[
            0x2c, 0, 0xb0, 0x5f, 0x4b, 7, 0xc1, 0x81, 0xb1, 0x2f, 25, 0x42, 0x37, 0x63
        ]
    ));
    assert!(has(
        "x = {a for a in b}\n",
        &[
            0x2d, 0, 0xb0, 0x5f, 0x4b, 6, 0xc1, 0xb1, 0x2f, 22, 0x42, 0x38, 0x63
        ]
    ));
    // A generator takes the iterator, not the iterable.
    assert_eq!(
        body("f(a for a in b)\n"),
        [
            0x11, 3, 0x32, 0, 0x11, 4, 0x5e, 0x34, 1, 0x34, 1, 0x59, 0x51, 0x63
        ]
    );
    assert!(has(
        "f(a for a in b)\n",
        &[
            0x53, 0xb0, 0x53, 0x53, 0x4b, 6, 0xc1, 0xb1, 0x67, 0x59, 0x42, 0x38, 0x51, 0x63
        ]
    ));
}

#[test]
fn lambdas_and_their_defaults() {
    assert_eq!(body("f = lambda a: a\n"), [0x32, 0, 0x16, 3, 0x51, 0x63]);
    assert!(has("f = lambda a: a\n", &[0xb0, 0x63]));
    assert_eq!(
        body("f = lambda a, b=c: a\n"),
        [0x11, 3, 0x2a, 1, 0x53, 0x33, 0, 0x16, 4, 0x51, 0x63]
    );
    // No positional defaults, so NULL comes before the map.
    assert_eq!(
        body("f = lambda *, k=c: 0\n"),
        [
            0x53, 0x2c, 0, 0x11, 4, 0x10, 2, 0x62, 0x33, 0, 0x16, 5, 0x51, 0x63
        ]
    );
    // More scopes than there is room for at first.
    let five = "x = [lambda: 0, lambda: 1, lambda: 2, lambda: 3, lambda: 4]\n";
    assert_eq!(
        body(five),
        [
            0x32, 0, 0x32, 1, 0x32, 2, 0x32, 3, 0x32, 4, 0x2b, 5, 0x16, 3, 0x51, 0x63
        ]
    );
}

#[test]
fn a_lambda_closes_over_a_parameter_of_the_one_around_it() {
    let source = "f = lambda a: lambda: a\n";
    assert!(has(source, &[0xb0, 0x20, 0, 1, 0x63]));
    assert!(has(source, &[0x25, 0, 0x63]));
}

#[test]
fn yield_makes_a_generator_of_a_lambda() {
    assert!(has(
        "f = lambda: (yield 1)\n",
        &[0x81, 0x67, 0x59, 0x51, 0x63]
    ));
    assert!(has(
        "f = lambda: (yield from a)\n",
        &[0x5e, 0x51, 0x68, 0x59, 0x51, 0x63]
    ));
}

#[test]
fn the_walrus() {
    assert_eq!(
        body("x = (a := 1)\n"),
        [0x81, 0x57, 0x16, 2, 0x16, 3, 0x51, 0x63]
    );
    // In a comprehension of the module the name is a global one.
    assert!(has(
        "[y := a for a in b]\n",
        &[
            0x2b, 0, 0xb0, 0x5f, 0x4b, 9, 0xc1, 0xb1, 0x57, 0x17, 5, 0x2f, 20, 0x42, 0x35, 0x63
        ]
    ));
    // In one of a function it is a cell of the function, which the
    // comprehension takes before the iterator.
    let source = "f = lambda: [y := a for a in b]\n";
    assert!(has(source, &[0xb0, 0x20, 0, 1, 0x12]));
    assert!(has(
        source,
        &[
            0x2b, 0, 0xb1, 0x5f, 0x4b, 9, 0xc2, 0xb2, 0x57, 0x27, 0, 0x2f, 20, 0x42, 0x35, 0x63
        ]
    ));
}

#[test]
fn errors_of_the_scopes_of_expressions() {
    use CompileError as E;
    let cases = [
        ("yield\n", E::YieldOutside),
        ("x = [(yield a) for a in b]\n", E::YieldOutside),
        ("f = lambda a=1, b: 0\n", E::NonDefaultAfterDefault),
        ("f = lambda a, a: 0\n", E::ArgumentReused),
        ("f = lambda **k, a: 0\n", E::InvalidSyntax),
        ("f = lambda *a, *b: 0\n", E::InvalidSyntax),
        ("x = (a.b := 1)\n", E::CantAssign),
        ("x = [a := 1 for a in b]\n", E::RedefinedGlobal),
        // `/` needs a parameter before it, comes once and not after a star.
        ("f = lambda /: 0\n", E::InvalidSyntax),
        ("f = lambda a, /, b, /: 0\n", E::InvalidSyntax),
        ("f = lambda *, a, /: 0\n", E::InvalidSyntax),
        ("f = lambda a, *b, /: 0\n", E::InvalidSyntax),
    ];
    for (source, error) in cases {
        let failed = compile(&std::format!("pass\n{source}"));
        assert_eq!(failed.unwrap_err(), (error, 2), "{source:?}");
    }
}

#[test]
fn the_scopes_stop_and_start_anywhere() {
    let source = "x = [a for b in c if b for a in b]\n\
                  y = {k: (m := v) for k, v in (lambda p, q=1, /, *r, s=2, **t: (yield p))(n)}\n\
                  z = f(a for a in (lambda: x)(), k=1)\n";
    let expected = compile(source).unwrap();
    assert_eq!(compile_in(WORDS, source, 1).unwrap(), expected);
    let mut enough = false;
    for free in 1..8000 {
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
fn two_loops_in_one_comprehension() {
    let source = "x = [a for b in c for a in b]\n";
    assert_eq!(
        body(source),
        [0x32, 0, 0x11, 3, 0x34, 1, 0x16, 4, 0x51, 0x63]
    );
    // The list is 9 below the element of the inner loop.
    assert!(has(
        source,
        &[
            0x2b, 0, 0xb0, 0x5f, 0x4b, 13, 0xc1, 0xb1, 0x5f, 0x4b, 6, 0xc2, 0xb2, 0x2f, 36, 0x42,
            0x38, 0x42, 0x31, 0x63
        ]
    ));
}

/// A walrus and a generator expression are positional arguments.
#[test]
fn a_walrus_and_a_generator_as_arguments() {
    assert_eq!(
        body("f(a := 1)\n"),
        [0x11, 2, 0x81, 0x57, 0x16, 3, 0x34, 1, 0x59, 0x51, 0x63]
    );
    assert_eq!(
        body("f(b, a for a in c)\n"),
        [
            0x11, 3, 0x11, 4, 0x32, 0, 0x11, 5, 0x5e, 0x34, 1, 0x34, 2, 0x59, 0x51, 0x63
        ]
    );
}

#[test]
fn a_closure_with_defaults_and_every_kind_of_parameter() {
    // The tuple of the defaults comes before the cell that is closed over.
    assert!(has(
        "f = lambda a: lambda b=1: a\n",
        &[0x81, 0x2a, 1, 0x53, 0xb0, 0x21, 0, 1, 0x63]
    ));
    // The prelude of 8 slots, the flags of `*c` and `**d` and 2 positional
    // parameters, then its sizes, the name `<lambda>`, the null name of the
    // positional-only `a` and `b`. After it the whole body.
    assert!(has(
        "f = lambda a, /, b, *c, **d: (a, b, c, d)\n",
        &[
            0xba, 0x80, 0xc0, 0x40, 6, 2, 4, 5, 0xb0, 0xb1, 0xb2, 0xb3, 0x2a, 4, 0x63
        ]
    ));
}

#[test]
fn a_yield_without_a_value_and_a_walrus_on_a_global() {
    assert!(has(
        "f = lambda: (yield)\n",
        &[0x51, 0x67, 0x59, 0x51, 0x63]
    ));
    assert!(has(
        "global y\nx = [y := a for a in b]\n",
        &[
            0x2b, 0, 0xb0, 0x5f, 0x4b, 9, 0xc1, 0xb1, 0x57, 0x17, 5, 0x2f, 20, 0x42, 0x35, 0x63
        ]
    ));
}
