//! Loops, `class` and `import`. The bytes are those of `mpy-cross`, checked by
//! hand against `py/compile.c` and `py/emitbc.c`.

extern crate std;

use std::format;
use std::string::String;

use super::CompileError;
use super::tests::{WORDS, body, compile, compile_in, compile_short_of_memory};
use super::tests_func::{assert_bounded, has, largest_steps};

#[test]
fn a_while_loop_tests_its_condition_at_the_end() {
    // A jump to the condition, the `break` as a jump past it, then the
    // condition and the jump back.
    let expected = [0x42, 0x42, 0x42, 0x44, 0x11, 2, 0x43, 0x3a, 0x51, 0x63];
    assert_eq!(body("while a:\n    break\n"), expected);
}

#[test]
fn a_break_from_for_drops_the_iterator() {
    let source = "for a in b:\n    break\n";
    // `GET_ITER_STACK`, `FOR_ITER`, the store, then four `POP_TOP` for the
    // slots of the iterator before the jump.
    let expected = [
        0x11, 2, 0x5f, 0x4b, 8, 0x16, 3, 0x59, 0x59, 0x59, 0x59, 0x42, 0x40, 0x51, 0x63,
    ];
    assert_eq!(body(source), expected);
}

#[test]
fn a_for_over_a_range_counts_on_the_stack() {
    // The end is a small integer, so only the number is on the stack.
    let expected = [
        0x80, 0x42, 0x45, 0x57, 0x16, 2, 0x81, 0xe5, 0x57, 0x83, 0xd7, 0x43, 0x36, 0x59, 0x51, 0x63,
    ];
    assert_eq!(body("for i in range(3):\n    pass\n"), expected);
    // Here the end is below it, and both go before `else`.
    let expected = [
        0x11, 2, 0x80, 0x42, 0x45, 0x57, 0x16, 3, 0x81, 0xe5, 0x58, 0x5a, 0xd7, 0x43, 0x36, 0x59,
        0x59, 0x11, 4, 0x59, 0x42, 0x42, 0x59, 0x59, 0x51, 0x63,
    ];
    assert_eq!(
        body("for i in range(a):\n    pass\nelse:\n    b\n"),
        expected
    );
}

#[test]
fn an_inner_loop_gives_its_labels_back() {
    let source =
        "def f():\n    for a in b:\n        while c:\n            break\n        continue\n";
    // The `continue` after the `while` goes back to the `FOR_ITER`.
    assert!(has(
        source,
        &[
            0x12, 3, 0x5f, 0x4b, 0x0b, 0xc0, 0x42, 0x42, 0x42, 0x44, 0x12, 4, 0x43, 0x3a, 0x42,
            0x33, 0x51, 0x63
        ]
    ));
}

#[test]
fn a_class_is_built_from_its_scope() {
    let source = "class C(A):\n    pass\n";
    // `LOAD_BUILD_CLASS`, the function, its name and the base, called with 3.
    let expected = [
        0x54, 0x32, 0, 0x10, 2, 0x11, 3, 0x34, 3, 0x16, 2, 0x51, 0x63,
    ];
    assert_eq!(body(source), expected);
    // `__module__ = __name__` and `__qualname__ = 'C'`.
    assert!(has(
        source,
        &[0x11, 4, 0x16, 5, 0x10, 2, 0x16, 6, 0x51, 0x63]
    ));
}

#[test]
fn imports() {
    let expected = [0x80, 0x51, 0x1b, 2, 0x13, 3, 0x16, 4, 0x51, 0x63];
    assert_eq!(body("import a.b as c\n"), expected);
    let expected = [
        0x82, 0x10, 2, 0x2a, 1, 0x1b, 3, 0x1c, 2, 0x16, 2, 0x59, 0x51, 0x63,
    ];
    assert_eq!(body("from ..d import e\n"), expected);
}

#[test]
fn errors() {
    let failed = |source| compile(source).unwrap_err();
    assert_eq!(failed("pass\nbreak\n"), (CompileError::OutsideLoop, 2));
    // `else` is outside its loop, and a function inside a loop is too.
    let source = "while a:\n    pass\nelse:\n    continue\n";
    assert_eq!(failed(source), (CompileError::OutsideLoop, 4));
    let source = "for a in b:\n    def f():\n        break\n";
    assert_eq!(failed(source), (CompileError::OutsideLoop, 3));
    let source = "def f():\n    from a import *\n";
    assert_eq!(failed(source), (CompileError::ImportStarInside, 2));
}

/// The dots of a `from` import and the parts of a module name may be many.
#[test]
fn a_long_import_is_done_in_steps() {
    let source = format!("from {} import a\n", ".".repeat(3000));
    // The level is 3,000.
    let image = compile_in(1 << 20, &source, 1000).unwrap();
    assert!(image.windows(3).any(|at| at == [0x22, 0x97, 0x38]));
    // The dots come in threes, of which the lexer makes one token each.
    assert_bounded(&largest_steps(&source));
    let source = format!("import a{} as b\n", ".a".repeat(100));
    assert_bounded(&largest_steps(&source));
}

#[test]
fn a_module_name_that_is_too_long() {
    let source = format!("import a{}\n", ".bbbbbbbbb".repeat(40));
    assert_eq!(
        compile(&source).unwrap_err(),
        (CompileError::NameTooLong, 1)
    );
}

#[test]
fn statements_survive_one_step_at_a_time_and_a_full_arena() {
    let source = String::from(
        "import a.b as c, d\nfrom ...e import f as g, h\nclass C(B):\n    def m(self):\n        \
         for i in range(self.n):\n            if i:\n                break\n        else:\n            \
         super().m()\n        while i:\n            continue\nfor x in y:\n    break\n",
    );
    let expected = compile(&source).unwrap();
    assert_eq!(compile_in(WORDS, &source, 1).unwrap(), expected);
    let mut enough = false;
    for free in 1..8000 {
        let (image, failed) = compile_short_of_memory(&source, free);
        assert_eq!(image, expected, "{free}");
        if !failed {
            enough = true;
            break;
        }
    }
    assert!(enough);
}

/// Many names in one `from` import and many modules in one `import`.
#[test]
fn long_lists_of_imports_are_done_in_steps() {
    let names: String = (0..3000).map(|i| format!("n{i},")).collect();
    assert_bounded(&largest_steps(&format!("from a import ({names})\n")));
    assert_bounded(&largest_steps(&format!("import {names}b\n")));
}

/// A function and a class that close over names of a scope with many. The
/// names are parameters, because other cells come after all the locals.
#[test]
fn closing_over_is_done_in_steps() {
    let locals: String = (0..2000).map(|i| format!("    a{i} = 0\n")).collect();
    let source = format!(
        "def f(c, d, e):\n{locals}    def g(b=1):\n        return c, d, x\n    \
         class C:\n        x = e\n        y = [d for i in x]\n"
    );
    assert_bounded(&largest_steps(&source));
}

/// The bases of a class beyond those that a call takes are not counted.
#[test]
fn too_many_bases_are_refused() {
    let source = format!("class C({}): pass\n", "a,".repeat(3000));
    let error = compile(&source).unwrap_err().0;
    assert_eq!(error, CompileError::TooManyArguments);
}
