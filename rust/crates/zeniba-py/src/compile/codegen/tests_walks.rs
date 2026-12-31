//! Scopes and targets with more names than one step looks at.

extern crate std;

use std::format;
use std::io::Write as _;
use std::string::String;

use super::tests::compiler;
use super::tests::{compile, compile_in};
use super::tests_func::{assert_bounded, has, largest_steps, steps_to_the_end};
use super::tests_mpy::mpy_cross;
use super::{CompileError, compile_step};
use crate::compile::codegen::Compiled;
use crate::dict;
use crate::heap::Heap;
use crate::names::Names;
use crate::string::hash_bytes;
use std::vec::Vec;

/// `count` names with a number each, after `prefix` and followed by `end`.
fn list(prefix: &str, end: &str, count: usize) -> String {
    (0..count).map(|i| format!("{prefix}{i}{end}")).collect()
}

fn large_has(source: &str, data: &[u8]) -> bool {
    let image = compile_in(1 << 20, source, 1000).unwrap();
    image.windows(data.len()).any(|at| at == data)
}

/// `compute_things`: locals, a cell and a free variable.
#[test]
fn the_locals_of_a_large_scope_are_numbered_in_steps() {
    let locals = list("    a", " = 0\n", 2000);
    let inner = list("        a", " = 0\n", 2000);
    let source = format!(
        "def f(c):\n{locals}    def g(d):\n{inner}        def h():\n            \
         return c, d\n        return h\n    return g\n"
    );
    assert_bounded(&largest_steps(&source));
}

/// The cells of `end_pass`, which come among all the names of the scope.
#[test]
fn the_cells_of_a_large_scope_are_written_in_steps() {
    let locals = list("    a", " = 0\n", 2000);
    let source = format!("def f(c, d):\n{locals}    return lambda: (c, d)\n");
    assert_bounded(&largest_steps(&source));
}

/// `swap_star`: the `*x` comes after the keyword parameters, without a walk.
#[test]
fn the_star_parameter_of_many_is_numbered() {
    let source = format!(
        "def f({} *s, {}): return s\n",
        list("p", ",", 1000),
        list("k", ",", 1000)
    );
    assert_bounded(&largest_steps(&source));
    // `LOAD_FAST_N` 2,000 and the return.
    assert!(has(&source, &[0x24, 0x8f, 0x50, 0x63]));
}

/// `super_call` looks at the first name, which is the only one that can be the
/// first parameter.
#[test]
fn super_without_a_parameter_does_not_walk_the_names() {
    let locals = list("    a", " = 0\n", 2000);
    let (steps, end) = steps_to_the_end(&format!("def f():\n{locals}    super()\n"));
    assert_bounded(&steps);
    let Compiled::Failed { error, .. } = end else {
        panic!("{end:?}");
    };
    assert_eq!(error, CompileError::NoSelf);
}

/// The defaults are counted as they are compiled.
#[test]
fn many_defaults_are_counted_without_a_walk() {
    let parameters = list("p", "=0,", 2000);
    let source = format!("def f({parameters} *, k=1): pass\n");
    assert_bounded(&largest_steps(&source));
    // `BUILD_TUPLE` 2,000 and `BUILD_MAP` 0.
    assert!(large_has(&source, &[0x2a, 0x8f, 0x50, 0x2c, 0]));
}

/// The search for the starred target.
#[test]
fn the_starred_target_of_many_is_found_in_steps() {
    let targets = list("a", ",", 3000);
    let source = format!("{targets} c = d\n");
    assert_bounded(&largest_steps(&source));
    // `UNPACK_SEQUENCE` 3,001.
    assert!(large_has(&source, &[0x30, 0x97, 0x39]));
    let two = format!("pass\n*a, {targets} *b = c\n");
    assert_eq!(compile(&two).unwrap_err(), (CompileError::MultipleStar, 2));
}

/// A function cannot take more than 255 cells: the error has its line.
#[test]
fn too_many_closed_over_has_the_line_of_the_function() {
    let parameters = list("p", ",", 300);
    let uses = list("        p", "\n", 300);
    let source = format!("def f({parameters}):\n    pass\n    def g():\n{uses}");
    assert_eq!(
        compile(&source).unwrap_err(),
        (CompileError::TooManyClosedOver, 3)
    );
}

/// The images of scopes and targets that take several pieces.
#[test]
fn the_images_are_those_of_mpy_cross() {
    let Ok(program) = std::env::var("MICROPY_MPYCROSS") else {
        // Not through `eprintln`, which the test harness holds back.
        let _ = std::io::stderr()
            .write_all(b"SKIPPED: MICROPY_MPYCROSS is not set, nothing was compared\n");
        return;
    };
    // Names of all kinds, mixed, so that each walk has some in each piece.
    let body: String = (0..70)
        .map(|i| format!("    a{i} = b{i}\n    global g{i}\n    g{i} = a{i}\n"))
        .collect();
    let used: String = (0..70)
        .map(|i| format!("        x = a{i}, p{i}\n"))
        .collect();
    let sources = [
        format!(
            "def f({} q=1, *s, {} r=2, **t):\n{body}    def g({} *u, k):\n{used}        \
             return s, t, lambda: (x, u, k)\n    return g\n",
            list("p", ",", 70),
            list("k", ",", 70),
            list("v", ",", 70),
        ),
        format!(
            "def f(*s, {}):\n    return lambda: (s, k0, k69)\n",
            list("k", ",", 70)
        ),
        format!(
            "def f({} {} *, {}): pass\n",
            list("p", ",", 100),
            list("d", "=1,", 100),
            list("k", "=2,", 100)
        ),
        format!(
            "class C:\n    def m(self):\n{body}        return super().m()\n",
            body = list("        a", " = 0\n", 70)
        ),
        format!("{} c = d\n", list("a", ",", 700)),
        format!("{} *b, {} = d\n", list("a", ",", 255), list("c", ",", 255)),
    ];
    for (at, source) in sources.iter().enumerate() {
        let theirs = mpy_cross(&program, 10_000 + at, source).unwrap();
        let ours = compile_in(1 << 20, source, 1000).unwrap();
        assert!(ours == theirs, "{source}\n{ours:02x?}\n{theirs:02x?}");
    }
}

/// `count` names whose places in a dictionary all begin at one slot, or
/// spread over it.
fn hashed(count: usize, one_place: bool) -> Vec<String> {
    (0..)
        .map(|i| format!("n{i}"))
        .filter(|n| !one_place || dict::home_slot(hash_bytes(n.as_bytes()), 1024) == 0)
        .take(count)
        .collect()
}

/// The fuel of the compilation of a source, without that of the parse.
fn fuel_of(source: &str) -> u32 {
    let mut memory = std::vec![0; 1 << 20];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, source);
    let mut fuel = u32::MAX;
    let end = compile_step(&mut heap, compiler, &mut fuel).unwrap();
    assert!(matches!(end, Compiled::Done(_)), "{end:?}");
    u32::MAX - fuel
}

/// Names whose look-ups begin at the same slot make each other long to find,
/// and every look-up is charged by the places that it reads: of parameters,
/// of `global`, and in the tables of the image.
#[test]
fn names_that_collide_are_charged_by_the_places_read() {
    for (before, after) in [
        ("def f(", "):\n    pass\n"),
        ("def f():\n    global ", "\n"),
    ] {
        let [spread, colliding] = [false, true].map(|one_place| {
            fuel_of(&format!(
                "{before}{}{after}",
                hashed(500, one_place).join(",")
            ))
        });
        // The n-th of 500 names in one run reads n places of 4 words, at
        // least once each.
        let places = 500 * 500 / 2;
        assert!(
            colliding > spread + places * 4 / 16,
            "{before}: {spread} {colliding}"
        );
    }
}

/// The writer lets go of the tree, a part of the scopes in a task.
#[test]
fn the_tree_of_many_scopes_is_dropped_in_tasks() {
    let source = "lambda: 0\n".repeat(700);
    let steps = largest_steps(&source);
    assert_bounded(&steps);
}
