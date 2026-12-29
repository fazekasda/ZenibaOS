//! `try`, `with`, `raise`, `assert` and interactive statements.

extern crate std;

use std::format;
use std::string::String;

use super::CompileError;
use super::tests::{WORDS, body, body_of, compile, compile_in, compile_short_of_memory};
use super::tests_func::{assert_bounded, largest_steps};
use crate::compile::parser::Input;

#[test]
fn an_except_block_is_jumped_to() {
    // `SETUP_EXCEPT` to the handler, the body and `POP_EXCEPT_JUMP` past it.
    // The handler drops the exception and ends with a jump behind the
    // `END_FINALLY` that raises it again.
    let expected = [
        0x48, 5, 0x11, 2, 0x59, 0x4a, 7, 0x59, 0x11, 3, 0x59, 0x4a, 1, 0x5d, 0x51, 0x63,
    ];
    assert_eq!(body("try:\n    a\nexcept:\n    b\n"), expected);
}

#[test]
fn a_finally_block_is_run_into() {
    // `None` before the block says that nothing was raised.
    let expected = [
        0x49, 4, 0x11, 2, 0x59, 0x51, 0x11, 3, 0x59, 0x5d, 0x51, 0x63,
    ];
    assert_eq!(body("try:\n    a\nfinally:\n    b\n"), expected);
}

#[test]
fn a_with_block_cleans_up() {
    let expected = [
        0x11, 2, 0x47, 6, 0x16, 3, 0x11, 4, 0x59, 0x51, 0x5c, 0x5d, 0x51, 0x63,
    ];
    assert_eq!(body("with a as b:\n    c\n"), expected);
}

#[test]
fn a_break_unwinds_the_blocks_of_its_loop() {
    // `UNWIND_JUMP` behind the loop, with one block to leave.
    let expected = [
        0x42, 0x4a, 0x11, 2, 0x47, 4, 0x59, 0x40, 0x47, 1, 0x5c, 0x5d, 0x11, 3, 0x43, 0x32, 0x51,
        0x63,
    ];
    assert_eq!(body("while a:\n    with b:\n        break\n"), expected);
}

#[test]
fn raise_in_its_forms() {
    // Nothing follows: the code cannot be reached.
    assert_eq!(body("raise\n"), [0x64]);
    assert_eq!(body("raise a\n"), [0x11, 2, 0x65]);
    assert_eq!(body("raise a from b\n"), [0x11, 2, 0x11, 3, 0x66]);
}

#[test]
fn an_assert_calls_the_global_class() {
    // `AssertionError` has its number before `a`: the scope pass, which
    // loads no other name, already puts it in the table.
    let expected = [
        0x11, 3, 0x43, 0x47, 0x12, 2, 0x11, 4, 0x34, 1, 0x65, 0x51, 0x63,
    ];
    assert_eq!(body("assert a, b\n"), expected);
}

#[test]
fn an_interactive_statement_prints_its_value() {
    // `__repl_print__(x)` and the result dropped.
    let expected = [0x11, 2, 0x11, 3, 0x34, 1, 0x59, 0x51, 0x63];
    assert_eq!(body_of("x\n", Input::Single), expected);
    assert_eq!(body("x\n"), [0x11, 2, 0x59, 0x51, 0x63]);
    // In a function it is as in a file.
    let source = "def f():\n    x\n";
    assert_eq!(body_of(source, Input::Single), body(source));
}

#[test]
fn errors() {
    let source = "try:\n    pass\nexcept:\n    pass\nexcept A:\n    pass\n";
    assert_eq!(
        compile(source).unwrap_err(),
        (CompileError::DefaultExceptNotLast, 3)
    );
}

#[test]
fn blocks_survive_one_step_at_a_time_and_a_full_arena() {
    let source = String::from(
        "def f(a):\n    for x in a:\n        try:\n            with x as y, z:\n                \
         if y:\n                    continue\n                return z\n        \
         except E as e:\n            raise e from None\n        except:\n            break\n        \
         else:\n            assert x, 'no'\n        finally:\n            raise\n",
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

/// Many `except` blocks and many items of one `with`: one in a task, so a
/// step appends no more for a long list than for a short one.
#[test]
fn long_lists_are_done_in_steps() {
    let excepts = |count| {
        let handlers = "except A as e:\n    pass\n".repeat(count);
        largest_steps(&format!("try:\n    pass\n{handlers}"))
    };
    assert_eq!(excepts(300).tasks, excepts(2).tasks);
    let items = |count| {
        let items = "a as b, ".repeat(count);
        largest_steps(&format!("with {items}c:\n    pass\n"))
    };
    assert_bounded(&items(40));
}
