extern crate std;

use std::format;
use std::string::{String, ToString};
use std::vec::Vec;

use super::dump::dump;
use super::{Input, ParseError, Parsed, new_parser, parse_step};
use crate::Fault;
use crate::heap::{Heap, Progress};
use crate::names::Names;
use crate::string::new_bytes;

const WORDS: usize = 1 << 15;

/// Parses with `fuel` for each step. It collects whenever memory runs out, and
/// with a fuel of 1 or less also after every step.
fn parse_in(
    words: usize,
    input: Input,
    source: &[u8],
    fuel: u32,
) -> Result<String, (ParseError, u32)> {
    let mut memory = std::vec![0; words];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let source = new_bytes(&mut heap, source).unwrap();
    let parser = new_parser(&mut heap, source, input).unwrap();
    let mut failures = 0;
    for _ in 0..1_000_000 {
        let mut left = fuel;
        match parse_step(&mut heap, &mut names, parser, &mut left) {
            Ok(Parsed::More) => {
                failures = 0;
                if fuel <= 1 {
                    collect(&mut heap, &mut names, parser);
                }
            }
            Ok(Parsed::Done(root)) => return Ok(dump(&mut heap, root)),
            Ok(Parsed::Failed { error, line }) => return Err((error, line)),
            Err(Fault::NoSpace) => {
                failures += 1;
                assert!(failures < 2, "the arena is full");
                collect(&mut heap, &mut names, parser);
            }
            Err(fault) => panic!("{fault:?}"),
        }
    }
    panic!("the parser does not end");
}

fn collect(heap: &mut Heap<'_>, names: &mut Names, parser: crate::Value) {
    heap.gc_start().unwrap();
    names.mark_roots(heap).unwrap();
    heap.mark_root(parser).unwrap();
    loop {
        match heap.gc_step(1, |_| {}).unwrap() {
            Progress::More => {}
            Progress::Marked => while !names.sweep_step(heap, 1).unwrap() {},
            Progress::Done => return,
        }
    }
}

fn parse(source: &str) -> Result<String, (ParseError, u32)> {
    parse_in(WORDS, Input::File, source.as_bytes(), 1000)
}

/// The dump without the lines in front.
fn tree(source: &str) -> String {
    let dump = parse(source).unwrap_or_else(|error| panic!("{source:?}: {error:?}"));
    strip(&dump)
}

fn strip(dump: &str) -> String {
    dump.lines()
        .map(|line| format!("{}\n", &line[7..]))
        .collect()
}

fn check(source: &str, expected: &[&str]) {
    let expected: String = expected.iter().map(|line| format!("{line}\n")).collect();
    assert_eq!(tree(source), expected, "{source:?}");
}

/// Checks the tree of one expression, which is a statement of its own. It is
/// read as an interactive one, which keeps a statement that is a constant.
fn expr(source: &str, expected: &[&str]) {
    let mut lines = std::vec!["expr_stmt(5) (n=2)".to_string()];
    lines.extend(expected.iter().map(|line| format!("  {line}")));
    lines.push("  NULL".to_string());
    let expected: String = lines.iter().map(|line| format!("{line}\n")).collect();
    let dump = parse_in(WORDS, Input::Single, source.as_bytes(), 1000);
    let dump = dump.unwrap_or_else(|error| panic!("{source:?}: {error:?}"));
    assert_eq!(strip(&dump), expected, "{source:?}");
}

fn error(source: &str) -> (ParseError, u32) {
    parse(source).expect_err(source)
}

#[test]
fn modules_and_simple_statements() {
    check("x = 1", &["expr_stmt(5) (n=2)", "  id(x)", "  int(1)"]);
    check(
        "a\nb\n",
        &[
            "file_input_2(1) (n=2)",
            "  expr_stmt(5) (n=2)",
            "    id(a)",
            "    NULL",
            "  expr_stmt(5) (n=2)",
            "    id(b)",
            "    NULL",
        ],
    );
    check(
        "pass; break; continue",
        &[
            "simple_stmt_2(4) (n=3)",
            "  pass_stmt(8) (n=0)",
            "  break_stmt(9) (n=0)",
            "  continue_stmt(10) (n=0)",
        ],
    );
    check("pass;", &["simple_stmt_2(4) (n=1)", "  pass_stmt(8) (n=0)"]);
    check(
        "del a, b",
        &[
            "del_stmt(7) (n=1)",
            "  exprlist(157) (n=2)",
            "    id(a)",
            "    id(b)",
        ],
    );
    check("return", &["return_stmt(11) (n=1)", "  NULL"]);
    check(
        "return a, b",
        &[
            "return_stmt(11) (n=1)",
            "  testlist(54) (n=2)",
            "    id(a)",
            "    id(b)",
        ],
    );
    check(
        "yield",
        &["yield_stmt(12) (n=1)", "  yield_expr(57) (n=1)", "    NULL"],
    );
    check(
        "yield from a",
        &[
            "yield_stmt(12) (n=1)",
            "  yield_expr(57) (n=1)",
            "    yield_arg_from(175) (n=1)",
            "      id(a)",
        ],
    );
    check("raise", &["raise_stmt(13) (n=1)", "  NULL"]);
    check(
        "raise a from b",
        &[
            "raise_stmt(13) (n=1)",
            "  raise_stmt_arg(94) (n=2)",
            "    id(a)",
            "    id(b)",
        ],
    );
    check(
        "global a, b",
        &[
            "global_stmt(16) (n=1)",
            "  name_list(109) (n=2)",
            "    id(a)",
            "    id(b)",
        ],
    );
    check("nonlocal a", &["nonlocal_stmt(17) (n=1)", "  id(a)"]);
    check("assert a", &["assert_stmt(18) (n=2)", "  id(a)", "  NULL"]);
    check(
        "assert a, b",
        &["assert_stmt(18) (n=2)", "  id(a)", "  id(b)"],
    );
}

#[test]
fn imports() {
    check(
        "import a.b as c",
        &[
            "import_name(14) (n=1)",
            "  dotted_as_name(104) (n=2)",
            "    dotted_name(108) (n=2)",
            "      id(a)",
            "      id(b)",
            "    id(c)",
        ],
    );
    check(
        "import a, b",
        &[
            "import_name(14) (n=1)",
            "  dotted_as_names(107) (n=2)",
            "    id(a)",
            "    id(b)",
        ],
    );
    check(
        "from a import b",
        &[
            "import_from(15) (n=2)",
            "  id(a)",
            "  import_as_name(103) (n=2)",
            "    id(b)",
            "    NULL",
        ],
    );
    check(
        "from .. import *",
        &[
            "import_from(15) (n=2)",
            "  one_or_more_period_or_ellipsis(101) (n=2)",
            "    tok(92)",
            "    tok(92)",
            "  tok(65)",
        ],
    );
    check(
        "from .a import (b as c, d,)",
        &[
            "import_from(15) (n=2)",
            "  import_from_2b(98) (n=2)",
            "    tok(92)",
            "    id(a)",
            "  import_as_names(106) (n=2)",
            "    import_as_name(103) (n=2)",
            "      id(b)",
            "      id(c)",
            "    import_as_name(103) (n=2)",
            "      id(d)",
            "      NULL",
        ],
    );
}

#[test]
fn assignments() {
    check(
        "a: b = c",
        &[
            "expr_stmt(5) (n=2)",
            "  id(a)",
            "  annassign(91) (n=2)",
            "    id(b)",
            "    id(c)",
        ],
    );
    check(
        "a += 1",
        &[
            "expr_stmt(5) (n=2)",
            "  id(a)",
            "  expr_stmt_augassign(86) (n=2)",
            "    tok(76)",
            "    int(1)",
        ],
    );
    check(
        "a = b = c",
        &[
            "expr_stmt(5) (n=2)",
            "  id(a)",
            "  expr_stmt_assign_list(87) (n=2)",
            "    id(b)",
            "    id(c)",
        ],
    );
    check(
        "a, *b = c",
        &[
            "expr_stmt(5) (n=2)",
            "  testlist_star_expr(6) (n=2)",
            "    id(a)",
            "    star_expr(34) (n=1)",
            "      id(b)",
            "  id(c)",
        ],
    );
}

#[test]
fn compound_statements() {
    check(
        "if a:\n b\nelif c:\n d\nelse:\n e\n",
        &[
            "if_stmt(20) (n=4)",
            "  id(a)",
            "  expr_stmt(5) (n=2)",
            "    id(b)",
            "    NULL",
            "  if_stmt_elif(114) (n=2)",
            "    id(c)",
            "    expr_stmt(5) (n=2)",
            "      id(d)",
            "      NULL",
            "  expr_stmt(5) (n=2)",
            "    id(e)",
            "    NULL",
        ],
    );
    check(
        "while a: pass",
        &[
            "while_stmt(21) (n=3)",
            "  id(a)",
            "  pass_stmt(8) (n=0)",
            "  NULL",
        ],
    );
    check(
        "for x in y:\n pass\n pass\n",
        &[
            "for_stmt(22) (n=4)",
            "  id(x)",
            "  id(y)",
            "  suite_block_stmts(25) (n=2)",
            "    pass_stmt(8) (n=0)",
            "    pass_stmt(8) (n=0)",
            "  NULL",
        ],
    );
    check(
        "try: pass\nexcept A as b: pass\nfinally: pass\n",
        &[
            "try_stmt(23) (n=2)",
            "  pass_stmt(8) (n=0)",
            "  try_stmt_except_and_more(116) (n=3)",
            "    try_stmt_except(117) (n=2)",
            "      try_stmt_as_name(118) (n=2)",
            "        id(A)",
            "        id(b)",
            "      pass_stmt(8) (n=0)",
            "    NULL",
            "    try_stmt_finally(120) (n=1)",
            "      pass_stmt(8) (n=0)",
        ],
    );
    check(
        "with a as b, c: pass",
        &[
            "with_stmt(24) (n=2)",
            "  with_stmt_list(122) (n=2)",
            "    with_item(123) (n=2)",
            "      id(a)",
            "      id(b)",
            "    id(c)",
            "  pass_stmt(8) (n=0)",
        ],
    );
}

#[test]
fn functions_and_classes() {
    check(
        "def f(a, b=1, *c, **d) -> e: pass",
        &[
            "funcdef(3) (n=5)",
            "  id(f)",
            "  typedargslist(70) (n=4)",
            "    id(a)",
            "    typedargslist_name(72) (n=3)",
            "      id(b)",
            "      NULL",
            "      int(1)",
            "    typedargslist_star(73) (n=1)",
            "      tfpdef(75) (n=2)",
            "        id(c)",
            "        NULL",
            "    typedargslist_dbl_star(74) (n=2)",
            "      id(d)",
            "      NULL",
            "  id(e)",
            "  pass_stmt(8) (n=0)",
            "  NULL",
        ],
    );
    expr(
        "lambda a, b=1: 2",
        &[
            "lambdef(28) (n=3)",
            "  varargslist(76) (n=2)",
            "    id(a)",
            "    varargslist_name(78) (n=2)",
            "      id(b)",
            "      int(1)",
            "  int(2)",
            "  NULL",
        ],
    );
    expr(
        "lambda *a, **b: c",
        &[
            "lambdef(28) (n=3)",
            "  varargslist(76) (n=2)",
            "    varargslist_star(79) (n=1)",
            "      id(a)",
            "    varargslist_dbl_star(80) (n=1)",
            "      id(b)",
            "  id(c)",
            "  NULL",
        ],
    );
    check(
        "class A(B): pass",
        &[
            "classdef(56) (n=4)",
            "  id(A)",
            "  id(B)",
            "  pass_stmt(8) (n=0)",
            "  NULL",
        ],
    );
    check(
        "@a.b(c)\ndef f(): pass\n",
        &[
            "decorated(2) (n=2)",
            "  decorator(65) (n=2)",
            "    dotted_name(108) (n=2)",
            "      id(a)",
            "      id(b)",
            "    trailer_paren(48) (n=1)",
            "      id(c)",
            "  funcdef(3) (n=5)",
            "    id(f)",
            "    NULL",
            "    NULL",
            "    pass_stmt(8) (n=0)",
            "    NULL",
        ],
    );
}

#[test]
fn operators() {
    expr(
        "a or b or c",
        &["or_test(30) (n=3)", "  id(a)", "  id(b)", "  id(c)"],
    );
    expr("a and b", &["and_test(31) (n=2)", "  id(a)", "  id(b)"]);
    expr("not a", &["not_test_2(32) (n=1)", "  id(a)"]);
    expr(
        "a < b",
        &["comparison(33) (n=3)", "  id(a)", "  tok(52)", "  id(b)"],
    );
    expr(
        "a in b",
        &["comparison(33) (n=3)", "  id(a)", "  tok(37)", "  id(b)"],
    );
    expr(
        "a not in b",
        &[
            "comparison(33) (n=3)",
            "  id(a)",
            "  comp_op_not_in(133) (n=0)",
            "  id(b)",
        ],
    );
    expr(
        "a is not b",
        &[
            "comparison(33) (n=3)",
            "  id(a)",
            "  comp_op_is(134) (n=1)",
            "    comp_op_is_not(135) (n=0)",
            "  id(b)",
        ],
    );
    expr("a | b", &["expr(35) (n=2)", "  id(a)", "  id(b)"]);
    expr("a ^ b", &["xor_expr(36) (n=2)", "  id(a)", "  id(b)"]);
    expr("a & b", &["and_expr(37) (n=2)", "  id(a)", "  id(b)"]);
    expr(
        "a << b",
        &["shift_expr(38) (n=3)", "  id(a)", "  tok(61)", "  id(b)"],
    );
    expr(
        "a + b - c",
        &[
            "arith_expr(39) (n=5)",
            "  id(a)",
            "  tok(63)",
            "  id(b)",
            "  tok(64)",
            "  id(c)",
        ],
    );
    expr(
        "a * b",
        &["term(40) (n=3)", "  id(a)", "  tok(65)", "  id(b)"],
    );
    expr("-a", &["factor_2(41) (n=2)", "  tok(64)", "  id(a)"]);
    expr("a ** b", &["power(42) (n=2)", "  id(a)", "  id(b)"]);
    expr(
        "a if b else c",
        &[
            "test_if_expr(27) (n=2)",
            "  id(a)",
            "  test_if_else(129) (n=2)",
            "    id(b)",
            "    id(c)",
        ],
    );
}

#[test]
fn trailers_and_arguments() {
    expr(
        "a.b",
        &[
            "atom_expr_normal(44) (n=2)",
            "  id(a)",
            "  trailer_period(50) (n=1)",
            "    id(b)",
        ],
    );
    expr(
        "f()",
        &[
            "atom_expr_normal(44) (n=2)",
            "  id(f)",
            "  trailer_paren(48) (n=1)",
            "    NULL",
        ],
    );
    expr(
        "f(a)[c].b",
        &[
            "atom_expr_normal(44) (n=2)",
            "  id(f)",
            "  atom_expr_trailers(142) (n=3)",
            "    trailer_paren(48) (n=1)",
            "      id(a)",
            "    trailer_bracket(49) (n=1)",
            "      id(c)",
            "    trailer_period(50) (n=1)",
            "      id(b)",
        ],
    );
    expr(
        "f(a, b=1, *c, **d)",
        &[
            "atom_expr_normal(44) (n=2)",
            "  id(f)",
            "  trailer_paren(48) (n=1)",
            "    arglist(164) (n=4)",
            "      id(a)",
            "      argument(168) (n=2)",
            "        id(b)",
            "        int(1)",
            "      arglist_star(166) (n=1)",
            "        id(c)",
            "      arglist_dbl_star(167) (n=1)",
            "        id(d)",
        ],
    );
    expr(
        "f(a for b in c)",
        &[
            "atom_expr_normal(44) (n=2)",
            "  id(f)",
            "  trailer_paren(48) (n=1)",
            "    argument(168) (n=2)",
            "      id(a)",
            "      comp_for(172) (n=4)",
            "        id(b)",
            "        id(c)",
            "        NULL",
            "        NULL",
        ],
    );
}

#[test]
fn subscripts() {
    let subscript = |inner: &[&str]| -> Vec<String> {
        let mut lines: Vec<String> = [
            "atom_expr_normal(44) (n=2)",
            "  id(a)",
            "  trailer_bracket(49) (n=1)",
        ]
        .map(String::from)
        .to_vec();
        lines.extend(inner.iter().map(|line| format!("    {line}")));
        lines
    };
    let run = |source: &str, inner: &[&str]| {
        let lines = subscript(inner);
        let lines: Vec<_> = lines.iter().map(String::as_str).collect();
        expr(source, &lines);
    };
    run(
        "a[b, c]",
        &["subscriptlist(51) (n=2)", "  id(b)", "  id(c)"],
    );
    run("a[:]", &["subscript_3(53) (n=1)", "  NULL"]);
    run(
        "a[::]",
        &[
            "subscript_3(53) (n=1)",
            "  subscript_3c(154) (n=1)",
            "    NULL",
        ],
    );
    run(
        "a[b:c:d]",
        &[
            "subscript_2(52) (n=2)",
            "  id(b)",
            "  subscript_3(53) (n=1)",
            "    subscript_3d(155) (n=2)",
            "      id(c)",
            "      sliceop(156) (n=1)",
            "        id(d)",
        ],
    );
}

#[test]
fn atoms() {
    expr("()", &["atom_paren(45) (n=1)", "  NULL"]);
    expr("(a)", &["id(a)"]);
    expr(
        "(a := b)",
        &["namedexpr_test(26) (n=2)", "  id(a)", "  id(b)"],
    );
    expr(
        "(a,)",
        &[
            "atom_paren(45) (n=1)",
            "  testlist_comp(146) (n=1)",
            "    id(a)",
        ],
    );
    for source in ["(a, b)", "(a, b,)"] {
        expr(
            source,
            &[
                "atom_paren(45) (n=1)",
                "  testlist_comp(146) (n=2)",
                "    id(a)",
                "    id(b)",
            ],
        );
    }
    expr(
        "(a, b, c)",
        &[
            "atom_paren(45) (n=1)",
            "  testlist_comp(146) (n=3)",
            "    id(a)",
            "    id(b)",
            "    id(c)",
        ],
    );
    expr("[]", &["atom_bracket(46) (n=1)", "  NULL"]);
    expr("[a]", &["atom_bracket(46) (n=1)", "  id(a)"]);
    expr(
        "[a for b in c if d]",
        &[
            "atom_bracket(46) (n=1)",
            "  testlist_comp(146) (n=2)",
            "    id(a)",
            "    comp_for(172) (n=4)",
            "      id(b)",
            "      id(c)",
            "      comp_if(173) (n=2)",
            "        id(d)",
            "        NULL",
            "      NULL",
        ],
    );
    expr(
        "[a for b in c if lambda: d]",
        &[
            "atom_bracket(46) (n=1)",
            "  testlist_comp(146) (n=2)",
            "    id(a)",
            "    comp_for(172) (n=4)",
            "      id(b)",
            "      id(c)",
            "      comp_if(173) (n=2)",
            "        lambdef_nocond(29) (n=3)",
            "          NULL",
            "          id(d)",
            "          NULL",
            "        NULL",
            "      NULL",
        ],
    );
    expr("{}", &["atom_brace(47) (n=1)", "  NULL"]);
    expr("{a}", &["atom_brace(47) (n=1)", "  id(a)"]);
    expr(
        "{a: b, c: d}",
        &[
            "atom_brace(47) (n=1)",
            "  dictorsetmaker(159) (n=2)",
            "    dictorsetmaker_item(55) (n=2)",
            "      id(a)",
            "      id(b)",
            "    dictorsetmaker_list(161) (n=1)",
            "      dictorsetmaker_item(55) (n=2)",
            "        id(c)",
            "        id(d)",
        ],
    );
}

#[test]
fn literals() {
    expr("None", &["tok(15)"]);
    expr("True", &["tok(16)"]);
    expr("__debug__", &["tok(16)"]);
    expr("False", &["tok(14)"]);
    expr("...", &["tok(13)"]);
    expr("'ab' 'cd'", &["str(abcd)"]);
    // A `str` of up to 10 bytes becomes a name, and a longer one does not.
    expr("'abcdefghij'", &["str(abcdefghij)"]);
    let dump = parse("x = 'abcdefghijk'").unwrap();
    assert!(dump.contains("literal const='abcdefghijk'"), "{dump}");
    let dump = parse("x = b'x'").unwrap();
    assert!(dump.contains("literal const=b'x'"), "{dump}");
    let dump = parse("x = 123456789012345678901").unwrap();
    assert!(
        dump.contains("literal const=123456789012345678901"),
        "{dump}"
    );
    // Long enough for a job of several steps.
    let digits = "7".repeat(400);
    let source = format!("x = {digits}");
    let dump = parse_in(WORDS, Input::File, source.as_bytes(), 1).unwrap();
    assert!(dump.contains(&format!("literal const={digits}")));
}

#[test]
fn inputs_and_lines() {
    let eval = parse_in(WORDS, Input::Eval, b"a", 1000).unwrap();
    assert_eq!(
        eval,
        "[   1] eval_input(63) (n=2)\n         id(a)\n[   1]   eval_input_2(64) (n=0)\n"
    );
    let single = parse_in(WORDS, Input::Single, b"pass\n", 1000).unwrap();
    assert_eq!(single, "[   1] pass_stmt(8) (n=0)\n");
    let dump = parse("a = 1\nif a:\n    a += 2\n").unwrap();
    let lines: Vec<_> = dump.lines().filter(|l| l.starts_with('[')).collect();
    assert_eq!(
        lines,
        [
            "[   1] file_input_2(1) (n=2)",
            "[   1]   expr_stmt(5) (n=2)",
            "[   2]   if_stmt(20) (n=4)",
            "[   3]     expr_stmt(5) (n=2)",
            "[   3]       expr_stmt_augassign(86) (n=2)",
        ]
    );
}

#[test]
fn errors() {
    use ParseError::*;
    assert_eq!(error("a b"), (InvalidSyntax, 1));
    assert_eq!(error("x\ny z"), (InvalidSyntax, 2));
    assert_eq!(error("a ="), (InvalidSyntax, 1));
    assert_eq!(error("f(a))"), (InvalidSyntax, 1));
    assert_eq!(error("$"), (InvalidSyntax, 1));
    assert_eq!(error("'abc"), (InvalidSyntax, 1));
    assert_eq!(error(" a"), (UnexpectedIndent, 1));
    assert_eq!(error("if a:\n  b\n c\n"), (Unindent, 2));
    assert_eq!(error("if a:\nb\n").0, InvalidSyntax);
    assert_eq!(error("x = f'{'").0, InvalidSyntax);
    assert_eq!(error("x = f'{}'").0, MalformedFString);
    for source in [
        "async def f(): pass",
        "async",
        "x = await y",
        "async with a: pass",
    ] {
        assert_eq!(error(source), (Async, 1), "{source}");
    }
    assert_eq!(error("'\\ud800'"), (NotUtf8, 1));
    assert_eq!(error("'\\N{DASH}'").0, UnicodeName);
    assert_eq!(error("1j"), (Complex, 1));
    assert_eq!(error("0x1j"), (Number, 1));
    assert!(matches!(error("1a").0, Integer(_)));
    assert_eq!(error(&"a".repeat(256)).0, NameTooLong);
    assert_eq!(error(&"(".repeat(201)).0, BracketsTooDeep);
    // The source takes 8,200 words. The rule stack grows from 8,194 words to
    // 16,386 while both are there, which is 32,780 words. The smaller stacks
    // before them are 8,142 words, and the lexer, the parser and the arena's
    // own tables are under 3,000. So 1 << 16 words are enough, even if nothing
    // freed is used again.
    let deep = format!("{}a", "not ".repeat(MANY));
    let result = parse_in(1 << 16, Input::File, deep.as_bytes(), 1000);
    assert_eq!(result.unwrap_err().0, TooDeep);
}

/// More than the depth of the rule stack.
const MANY: usize = super::MAX_DEPTH;

#[test]
fn brackets_up_to_the_lexers_limit() {
    let source = format!("{}a{}", "(".repeat(200), ")".repeat(200));
    expr(&source, &["id(a)"]);
}

#[test]
fn fuel_and_collections_change_nothing() {
    let source = "def f(a, b=2):\n    return [c for c in a if c < b] + ['a long string here']\n";
    let whole = parse(source).unwrap();
    for fuel in [0, 1, 7] {
        assert_eq!(
            parse_in(WORDS, Input::File, source.as_bytes(), fuel).unwrap(),
            whole
        );
    }
    // A small arena, in which the garbage of the stacks has to go.
    let long = "x = a + b\n".repeat(100);
    let whole = parse(&long).unwrap();
    assert_eq!(
        parse_in(1 << 13, Input::File, long.as_bytes(), 1000).unwrap(),
        whole
    );
}

#[test]
fn folded_integers() {
    expr("1 + 2 * 3", &["int(7)"]);
    expr("1 << 4 | 3", &["int(19)"]);
    expr("7 // 2 - 7 % 2", &["int(2)"]);
    expr("6 ^ 5 & 3", &["int(7)"]);
    expr("2 ** 10", &["int(1024)"]);
    expr("-5", &["int(-5)"]);
    expr("~5", &["int(-6)"]);
    expr("+5", &["int(5)"]);
    let big = parse("x = 1 << 100").unwrap();
    assert!(
        big.contains("literal const=1267650600228229401496703205376"),
        "{big}"
    );
    assert!(big.contains("[   0]   literal"), "{big}");
}

#[test]
fn folded_floats() {
    for (source, value) in [
        ("x = 1.5", "1.5"),
        ("x = 1 / 2", "0.5"),
        ("x = 2 ** -1", "0.5"),
        ("x = 1 + 2.5 * 2", "6.0"),
        ("x = -1.5", "-1.5"),
        ("x = 7.5 // 2 - 7.5 % 2", "1.5"),
    ] {
        let dump = parse(source).unwrap();
        assert!(
            dump.contains(&format!("literal const={value}\n")),
            "{source}: {dump}"
        );
    }
    // A float that is zero is false.
    let dump = parse("x = 0.0 or y").unwrap();
    assert!(!dump.contains("literal"), "{dump}");
}

#[test]
fn the_limit_of_a_folded_integer() {
    // 3**2584 has 4,096 bits and 3**2585 has 4,098.
    for source in [
        "x = 2 ** 3000",
        "x = 2 ** 4095",
        "x = 1 << 4095",
        "x = 3 ** 2584",
        "x = 10 ** 1100",
        "X = const(2 ** 3000)",
    ] {
        let dump = parse(source).unwrap();
        assert!(dump.contains("literal const="), "{source}: {dump}");
        assert!(!dump.contains("power("), "{source}: {dump}");
        assert!(!dump.contains("shift_expr("), "{source}: {dump}");
    }
    for (source, rule) in [
        ("x = 2 ** 4096", "power("),
        ("x = 1 << 4096", "shift_expr("),
        ("x = 3 ** 2585", "power("),
    ] {
        let dump = parse(source).unwrap();
        assert!(dump.contains(rule), "{source}: {dump}");
    }
    // 0, 1 and -1 stay small.
    expr("0 << 5000", &["int(0)"]);
    expr("0 ** 5000", &["int(0)"]);
    expr("1 ** 5000", &["int(1)"]);
    expr("(-1) ** 5001", &["int(-1)"]);
}

#[test]
fn what_is_not_folded() {
    // MicroPython gives a float or an error for these when it runs them.
    expr(
        "1.0 / 0",
        &[
            "term(40) (n=3)",
            "  literal const=1.0",
            "  tok(68)",
            "  int(0)",
        ],
    );
    expr(
        "1 // 0",
        &["term(40) (n=3)", "  int(1)", "  tok(67)", "  int(0)"],
    );
    expr(
        "1 << -1",
        &["shift_expr(38) (n=3)", "  int(1)", "  tok(61)", "  int(-1)"],
    );
    expr(
        "1 + a",
        &["arith_expr(39) (n=3)", "  int(1)", "  tok(63)", "  id(a)"],
    );
    // Larger than the limit.
    expr(
        "1 << 5000",
        &[
            "shift_expr(38) (n=3)",
            "  int(1)",
            "  tok(61)",
            "  int(5000)",
        ],
    );
    expr("3 ** 5000", &["power(42) (n=2)", "  int(3)", "  int(5000)"]);
    expr("1 ** 5000", &["int(1)"]);
}

#[test]
fn folded_logic() {
    expr("not 0", &["tok(16)"]);
    expr("not 'x'", &["tok(14)"]);
    expr("0 or a", &["id(a)"]);
    expr("1 or a", &["int(1)"]);
    expr("1 and a", &["id(a)"]);
    expr("0 and a", &["int(0)"]);
    expr("a or 0 or b", &["or_test(30) (n=2)", "  id(a)", "  id(b)"]);
    expr("a or 1 or b", &["or_test(30) (n=2)", "  id(a)", "  int(1)"]);
    expr("() or a", &["id(a)"]);
}

#[test]
fn tuples_of_constants() {
    for (source, repr) in [
        ("x = 1, 2", "(1, 2)"),
        ("x = (1,)", "(1,)"),
        ("x = (1, 'a', None)", "(1, 'a', None)"),
        ("x = (1, (2, ()), ...)", "(1, (2, ()), Ellipsis)"),
        ("for a in 1, 2: pass", "(1, 2)"),
        ("a[1, 2]", "(1, 2)"),
    ] {
        let dump = parse(source).unwrap();
        let wanted = format!("literal const={repr}");
        assert!(dump.contains(&wanted), "{source:?}: {dump}");
    }
    // A list is not a tuple, and a name is no constant.
    let dump = parse("[1, 2]").unwrap();
    assert!(dump.contains("testlist_comp(146) (n=2)"), "{dump}");
    let dump = parse("x = (a, 2)").unwrap();
    assert!(dump.contains("testlist_comp(146) (n=2)"), "{dump}");
}

#[test]
fn consts_and_docstrings() {
    check(
        "A = const(1 + 1)\nB = const(A << 2)\nB",
        &[
            "file_input_2(1) (n=3)",
            "  expr_stmt(5) (n=2)",
            "    id(A)",
            "    int(2)",
            "  expr_stmt(5) (n=2)",
            "    id(B)",
            "    int(8)",
            "  pass_stmt(8) (n=0)",
        ],
    );
    // A name that starts with `_` is not stored.
    check(
        "_A = const('x')\ny = _A",
        &[
            "file_input_2(1) (n=2)",
            "  pass_stmt(8) (n=0)",
            "  expr_stmt(5) (n=2)",
            "    id(y)",
            "    str(x)",
        ],
    );
    // Statements that are only a constant.
    check("'''doc'''", &["pass_stmt(8) (n=0)"]);
    check("1", &["pass_stmt(8) (n=0)"]);
    let single = parse_in(WORDS, Input::Single, b"1\n", 1000).unwrap();
    assert!(single.contains("expr_stmt"), "{single}");
    assert_eq!(error("x = const(a)"), (ParseError::NotConstant, 1));
    assert_eq!(error("\nx = const()"), (ParseError::NotConstant, 2));
}

/// 65,536 hex digits are the 262,144 bits of the cap, and one more is beyond
/// it.
#[test]
fn an_integer_literal_beyond_the_cap_is_refused() {
    let source = format!("x = 0x1{}", "0".repeat(65_536));
    let found = parse_in(1 << 17, Input::File, source.as_bytes(), 1000);
    assert_eq!(found, Err((ParseError::IntegerTooLarge, 1)));
}

/// The most words that one step of the parser copies and charges.
fn longest_step(source: &str) -> usize {
    let mut memory = std::vec![0; 1 << 17];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let source = new_bytes(&mut heap, source.as_bytes()).unwrap();
    let parser = new_parser(&mut heap, source, Input::File).unwrap();
    crate::host::largest::end_step();
    crate::host::largest::take();
    loop {
        // One piece of work for each call.
        let found = parse_step(&mut heap, &mut names, parser, &mut 1).unwrap();
        crate::host::largest::end_step();
        match found {
            Parsed::More => {}
            Parsed::Done(_) => return crate::host::largest::take(),
            Parsed::Failed { error, .. } => panic!("{error}"),
        }
    }
}

#[test]
fn a_long_literal_is_copied_in_pieces() {
    let text = "a".repeat(40_000);
    let digits = "0".repeat(40_000);
    for literal in [
        std::format!("b'{text}'"),
        std::format!("'{text}'"),
        std::format!("'{}' '{}'", &text[..20_000], &text[..20_000]),
        std::format!("'''{text}'''"),
        digits,
    ] {
        let words = longest_step(&std::format!("x = {literal}\n"));
        assert!((256..=512).contains(&words), "{words}");
    }
}

/// Bytes of a literal that the parser copies in one step.
const PIECE: usize = 1024;

/// `x = '<head><tail>'`, whose second part starts `back` bytes before the end of
/// the first piece of the literal.
fn across_a_border(back: usize, tail: &[u8]) -> Vec<u8> {
    let mut source = b"x = '".to_vec();
    source.resize(source.len() + PIECE - back, b'a');
    source.extend_from_slice(tail);
    source.extend_from_slice(b"'\n");
    source
}

fn parsed(source: &[u8]) -> Result<(), ParseError> {
    parse_in(1 << 16, Input::File, source, 1)
        .map(drop)
        .map_err(|(error, _)| error)
}

#[test]
fn a_damaged_character_at_the_border_of_a_piece_is_found() {
    for character in ["é", "€", "𝄞"] {
        let bytes = character.as_bytes();
        // A lead byte with fewer bytes behind it than it says.
        for there in 1..bytes.len() {
            let stray = &bytes[..there];
            let followed = [stray, b"aaaa"].concat();
            for back in there..=bytes.len() {
                let source = across_a_border(back, &followed);
                assert_eq!(
                    parsed(&source),
                    Err(ParseError::NotUtf8),
                    "{character} {back}"
                );
            }
            // As the last bytes of a literal of two pieces.
            let source = across_a_border(there, &[&[b'a'; PIECE][..], stray].concat());
            assert_eq!(
                parsed(&source),
                Err(ParseError::NotUtf8),
                "{character} at the end"
            );
        }
    }
    // A literal that the compiler would drop.
    let mut dropped = b"'".to_vec();
    dropped.resize(PIECE, b'a');
    dropped.extend_from_slice(b"\xe2aaaa'\n");
    assert_eq!(parsed(&dropped), Err(ParseError::NotUtf8));
}

#[test]
fn characters_over_the_borders_of_pieces_are_whole() {
    for character in ["é", "€", "𝄞"] {
        for back in 0..=character.len() {
            let tail = std::format!("{character}aaaa");
            let source = across_a_border(back, tail.as_bytes());
            assert_eq!(parsed(&source), Ok(()), "{character} {back}");
        }
        // Every border cuts a character, and each piece still gets on.
        for shift in 0..character.len() {
            let text = std::format!("x = '{}{}'\n", "a".repeat(shift), character.repeat(2000));
            assert_eq!(parsed(text.as_bytes()), Ok(()), "{character} {shift}");
        }
    }
}
