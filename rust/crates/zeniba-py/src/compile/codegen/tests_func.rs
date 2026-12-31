//! `def`, decorators and `return`. The bytes are traced by hand from
//! `py/compile.c` and `py/emitbc.c`.

extern crate std;

use std::format;
use std::string::String;

/// With so many names in the module, the table grows at the name `x` below.
const NAMES_BEFORE: usize = 1020;

use super::assign::{ITEMS_PIECE, ITEMS_READ};
use super::block::{get, number};
use super::comp::NAMES_PIECE;
use super::driver::Task;
use super::scope::{BYTES_LOOKED_UP, NAMES_FUEL, NAMES_READ};
use super::tables::{COMPARED, COMPARED_PIECE};
use super::tests::{
    WORDS, body, compile, compile_block, compile_in, compile_short_of_memory, compiler,
};
use super::tests_mpy::OTHER_LINES;
use super::{CompileError, Compiled, State, TASK_VALUES, compile_step};
use crate::heap::Heap;
use crate::names::Names;

/// Whether the image of `source` has these bytes, such as the whole data of a
/// function inside: its prelude, then its bytecode.
pub(super) fn has(source: &str, data: &[u8]) -> bool {
    let image = compile(source).unwrap();
    image.windows(data.len()).any(|at| at == data)
}

#[test]
fn a_function_with_a_parameter() {
    let source = "def f(a): return a\n";
    assert_eq!(body(source), [0x32, 0, 0x16, 2, 0x51, 0x63]);
    // Two slots and one positional parameter, two bytes of names, `f` and `a`.
    // Nothing is left of the `return None` at the end.
    assert!(has(source, &[0x09, 0x04, 2, 3, 0xb0, 0x63]));
}

#[test]
fn defaults_before_and_after_a_star() {
    let source = "def f(a, b=c, *, d, e=g): pass\n";
    // The tuple of the positional defaults, then the map of the others.
    assert_eq!(
        body(source),
        [
            0x11, 4, 0x2a, 1, 0x2c, 0, 0x11, 5, 0x10, 2, 0x62, 0x33, 0, 0x16, 3, 0x51, 0x63
        ]
    );
    // Five slots, the flag of the map, two positional and two keyword-only
    // parameters and one positional default.
    assert!(has(
        source,
        &[
            0xa2, 0x81, 0x88, 0x80, 0x40, 0x0a, 3, 6, 7, 8, 2, 0x51, 0x63
        ]
    ));
}

#[test]
fn annotations_are_not_compiled() {
    let source = "def f(a: int, *b: x, c: y = 1, **d: z) -> r: pass\n";
    assert_eq!(
        body(source),
        [
            0x53, 0x2c, 0, 0x81, 0x10, 2, 0x62, 0x33, 0, 0x16, 3, 0x51, 0x63
        ]
    );
    // `*b` comes after the keyword-only `c`.
    assert!(has(
        source,
        &[0xa1, 0x88, 0xc0, 0xc0, 0x40, 0x06, 3, 4, 2, 0x51, 0x63]
    ));
}

#[test]
fn a_nonlocal_name_makes_a_closure() {
    let source = "def f():\n    x = 1\n    def g():\n        nonlocal x\n        x = 2\n    \
                  return g\n";
    assert_eq!(body(source), [0x32, 0, 0x16, 2, 0x51, 0x63]);
    // `x` is the cell 1, behind `g`. The lines 2, 3 and 6 start at 0, 3 and 8.
    assert!(has(
        source,
        &[
            0x10, 0x09, 2, 0x20, 0x23, 0x65, 1, 0x81, 0x27, 1, 0xb1, 0x20, 0, 1, 0xc0, 0xb0, 0x63
        ]
    ));
    // The cell comes in as a parameter without a name.
    assert!(has(
        source,
        &[0x09, 0x08, 3, 4, 0x60, 0x20, 0x82, 0x27, 0, 0x51, 0x63]
    ));
}

#[test]
fn decorators_are_called_from_the_last_to_the_first() {
    assert_eq!(
        body("@a\n@b.c(1)\ndef f(): pass\n"),
        [
            0x11, 4, 0x11, 5, 0x13, 2, 0x81, 0x34, 1, 0x32, 0, 0x34, 1, 0x34, 1, 0x16, 3, 0x51,
            0x63
        ]
    );
    // The built-in one leaves nothing and is not called.
    assert_eq!(
        body("@micropython.bytecode\n@a\ndef f(): pass\n"),
        [0x11, 3, 0x32, 0, 0x34, 1, 0x16, 2, 0x51, 0x63]
    );
}

#[test]
fn return_with_and_without_a_value() {
    assert!(has("def f(): return\n", &[0x51, 0x63]));
    // Both branches return, so there is no jump over the second one.
    assert!(has(
        "def f(a, b, c): return a if b else c\n",
        &[0xb1, 0x44, 0x42, 0xb0, 0x63, 0xb2, 0x63]
    ));
}

#[test]
fn names_of_a_function() {
    // `__class__` and the first parameter, then the method of the base.
    assert!(has(
        "def f(self): super().g()\n",
        &[0x12, 5, 0x12, 6, 0xb0, 0x15, 3, 0x36, 0, 0x59, 0x51, 0x63]
    ));
    assert!(has(
        "def f():\n    global y\n    (y := 1)\n",
        &[0x81, 0x57, 0x17, 3, 0x59, 0x51, 0x63]
    ));
}

#[test]
fn a_function_that_yields() {
    // The flag of a generator is in the signature.
    assert!(has(
        "def f():\n    yield 1\n",
        &[0x80, 0x40, 0x04, 2, 0x20, 0x81, 0x67, 0x59, 0x51, 0x63]
    ));
}

#[test]
fn errors_of_functions() {
    use CompileError as E;
    // Each has the line of the statement after `pass`.
    let cases = [
        ("return\n", E::ReturnOutside),
        ("def f(a=1, b): pass\n", E::NonDefaultAfterDefault),
        ("def f(a=1, b: c): pass\n", E::NonDefaultAfterDefault),
        ("def f(a, a): pass\n", E::ArgumentReused),
        ("def f(a, *a): pass\n", E::ArgumentReused),
        ("def f(**k, a): pass\n", E::InvalidSyntax),
        ("def f(*a, *b): pass\n", E::InvalidSyntax),
        ("def f(/): pass\n", E::InvalidSyntax),
        ("@micropython.native\ndef f(): pass\n", E::InvalidDecorator),
        ("@micropython.viper\ndef f(): pass\n", E::InvalidDecorator),
        (
            "@micropython.asm_thumb\ndef f(): pass\n",
            E::InvalidDecorator,
        ),
        ("@micropython\ndef f(): pass\n", E::InvalidDecorator),
    ];
    for (source, error) in cases {
        let failed = compile(&format!("pass\n{source}"));
        assert_eq!(failed.unwrap_err(), (error, 2), "{source:?}");
    }
    let inside = [
        ("def f():\n    nonlocal x\n", E::NoNonlocal),
        ("def f(a):\n    global a\n", E::RedefinedGlobal),
        ("def f():\n    super()\n", E::NoSelf),
    ];
    for (source, error) in inside {
        let failed = compile(&format!("pass\n{source}"));
        assert_eq!(failed.unwrap_err(), (error, 3), "{source:?}");
    }
}

#[test]
fn functions_stop_and_start_anywhere() {
    let source = "@d.e(f=1)\ndef g(a, b=c, /, h: i = 1, *j, k, l=m, **n) -> o:\n    \
                  p = 1\n    def q(r=p):\n        nonlocal p\n        p = r if a else b\n        \
                  return lambda: p\n    return q if h else super()\n";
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

/// The most that one step with a fuel of 1 does.
#[derive(Default, Debug)]
pub(super) struct Steps {
    /// Tasks added to the waiting ones.
    pub(super) tasks: usize,
    /// Bytes added to the prelude of the pass that it is in.
    info: usize,
    /// Names of the scope that the prelude of the arguments reads.
    names: usize,
    /// How often the name of a parameter is done again, while the table of
    /// names grows.
    repeated: usize,
    /// Constants that the search of one compares with.
    compared: usize,
    /// Names of a scope that are read at their place in the order.
    walked: usize,
    /// Targets that the search for the starred one looks at.
    items: usize,
    /// Bytes of the names that a walk looks up.
    looked_up: usize,
}

pub(super) fn largest_steps(source: &str) -> Steps {
    let (steps, end) = steps_to_the_end(source);
    assert!(matches!(end, Compiled::Done(_)), "{end:?}");
    steps
}

/// [`largest_steps`] and how the compiler ended.
pub(super) fn steps_to_the_end(source: &str) -> (Steps, Compiled) {
    let mut memory = std::vec![0; 1 << 20];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, source);
    let mut largest = Steps::default();
    let mut before = State::load(&heap, compiler).unwrap();
    loop {
        let tasks = get(&heap, before.tasks, 0).unwrap();
        let top = (before.top - 1) * TASK_VALUES;
        let position = [0, 2].map(|at| number(&heap, tasks, top + at).unwrap());
        let naming = position[0] == Task::ArgumentNames as usize;
        NAMES_READ.with(|read| read.set(0));
        COMPARED.with(|compared| compared.set(0));
        ITEMS_READ.with(|read| read.set(0));
        BYTES_LOOKED_UP.with(|bytes| bytes.set(0));
        let mut fuel = 1;
        let end = match compile_step(&mut heap, compiler, &mut fuel).unwrap() {
            Compiled::More => None,
            end => Some(end),
        };
        largest.walked = largest.walked.max(NAMES_READ.with(core::cell::Cell::get));
        largest.items = largest.items.max(ITEMS_READ.with(core::cell::Cell::get));
        let looked_up = BYTES_LOOKED_UP.with(core::cell::Cell::get);
        largest.looked_up = largest.looked_up.max(looked_up);
        if let Some(end) = end {
            return (largest, end);
        }
        let after = State::load(&heap, compiler).unwrap();
        largest.tasks = largest.tasks.max(after.top.saturating_sub(before.top));
        let info = after
            .emit
            .info_offset
            .saturating_sub(before.emit.info_offset);
        largest.info = largest.info.max(info);
        largest.compared = largest.compared.max(COMPARED.with(core::cell::Cell::get));
        if naming {
            largest.names = largest.names.max(NAMES_READ.with(core::cell::Cell::get));
            let tasks = get(&heap, after.tasks, 0).unwrap();
            let again = (after.top - 1) * TASK_VALUES;
            let same = [0, 2].map(|at| number(&heap, tasks, again + at).unwrap()) == position;
            largest.repeated += usize::from(same);
        }
        before = after;
    }
}

pub(super) fn assert_bounded(steps: &Steps) {
    assert!(
        steps.tasks <= 16
            && steps.info <= 16
            && steps.names <= 2
            && steps.compared <= COMPARED_PIECE
            && steps.walked <= NAMES_PIECE
            && steps.items <= ITEMS_PIECE,
        "{steps:?}"
    );
}

/// A step does not do more for a longer dotted name or parameter list.
#[test]
fn the_work_of_a_step_is_bounded() {
    let decorator = format!("@d{}\ndef f(): pass\n", ".a".repeat(3000));
    assert_bounded(&largest_steps(&decorator));
    let parameters: String = (0..3000).map(|i| format!("p{i},")).collect();
    assert_bounded(&largest_steps(&format!("def f({parameters}): pass\n")));
    // Positional-only parameters have no name in the image, and the table of
    // names grows at the name of the parameter after them.
    let globals: String = (0..NAMES_BEFORE).map(|i| format!("n{i}\n")).collect();
    let source = format!("{globals}def f({parameters}/, x): pass\n");
    let steps = largest_steps(&source);
    assert_bounded(&steps);
    assert!(steps.repeated > 0, "{steps:?}");
    // Closed-over names and no parameter of its own.
    let source = "def f():\n    a = 1\n    def g():\n        b = a\n        c = a\n    return g\n";
    assert_bounded(&largest_steps(source));
}

/// Names have up to 255 bytes, so a walk that looks them up ends its task by
/// their bytes and not only by their number.
#[test]
fn a_walk_over_long_names_is_done_in_steps() {
    let long = "n".repeat(250);
    let assigned: String = (0..200)
        .map(|i| format!("    {long}{i:03} = 0\n"))
        .collect();
    let used: String = (0..200)
        .map(|i| format!("        {long}{i:03}\n"))
        .collect();
    let source = format!("def f():\n{assigned}    def g():\n{used}    return g\n");
    let steps = largest_steps(&source);
    let most = NAMES_FUEL as usize * 32 + 2 * 255;
    assert!((1000..=most).contains(&steps.looked_up), "{steps:?}");
}

/// A constant is not compared with all those before it.
#[test]
fn the_search_for_a_constant_is_bounded() {
    let source: String = (0..2000)
        .map(|i| format!("a = 'a constant text {i}'\nb = (1, {i})\n"))
        .collect();
    let steps = largest_steps(&source);
    assert_bounded(&steps);
    assert_eq!(steps.compared, 1);
}

/// Constants with one hash, which differ only where it does not look, are
/// compared a few in a step, at a cost that grows with them.
#[test]
fn the_search_among_colliding_constants_is_done_in_steps() {
    let end = "a".repeat(32);
    let source: String = (0..300)
        .map(|i| format!("a = '{end}{i:03}{end}'\n"))
        .collect();
    let steps = largest_steps(&source);
    assert_bounded(&steps);
    assert!(steps.compared > 16, "{steps:?}");
}

/// The hash of a constant with many large integers costs as much as a whole
/// piece of the search, which compares something in each step all the same.
#[test]
fn a_constant_that_is_costly_to_hash_is_found() {
    let digits = "9f".repeat(31);
    let items: String = (10..41).map(|i| format!("0x{digits}{i}, ")).collect();
    let source = format!("a = ({items})\nb = ({items})\nc = ({items}0)\n");
    let mut memory = std::vec![0; 1 << 20];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, &source);
    let ended = (0..4000).any(|_| {
        let end = compile_step(&mut heap, compiler, &mut 1).unwrap();
        matches!(end, Compiled::Done(_))
    });
    assert!(ended);
}

/// An error has the line of its node, or of the statement around it, also
/// where `mpy-cross` has a later one.
#[test]
fn an_error_keeps_the_line_near_it() {
    for &(source, line) in OTHER_LINES {
        assert_eq!(compile(source).unwrap_err().1, line, "{source:?}");
    }
}

/// The writer refuses functions that nest too deep, and names the one.
#[test]
fn a_function_too_deep_has_its_name() {
    let mut source = String::from("def a():\n pass\n");
    for depth in 0..40 {
        source += &format!("{}def f{depth}():\n", " ".repeat(depth));
    }
    source += &format!("{}pass\ndef z():\n pass\n", " ".repeat(40));
    let (error, _, block) = compile_block(WORDS, &source, 1000).unwrap_err();
    assert_eq!(error, CompileError::TooDeep);
    assert_eq!(block, "f31");
}

/// Tuples that differ only in tuples inside them have their own hashes.
#[test]
fn nested_tuples_are_not_compared_with_each_other() {
    let source: String = (0..250)
        .map(|i| format!("a = ((1, {i}), (2, {i}))\n"))
        .collect();
    let steps = largest_steps(&source);
    assert_bounded(&steps);
    assert_eq!(steps.compared, 1);
}
