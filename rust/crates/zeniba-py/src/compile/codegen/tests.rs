extern crate std;

use std::string::String;
use std::vec::Vec;

use super::block::{get, set, set_number};
use super::comp::NAMES_PIECE;
use super::driver::Task;
use super::emit::{Pass, encode_uint};
use super::scope::{self, IS_PARAM, IS_STAR_PARAM, Id, IdKind, ScopeKind};
use super::tables::Tables;
use super::{
    CompileError, Compiled, MAX_TASKS, State, Stop, TASK_VALUES, compile_step, new_compiler,
};
use crate::compile::parser::{Input, Parsed, new_parser, parse_step};
use crate::heap::{Heap, Kind, Progress};
use crate::loader::{Load, load_step, new_loader};
use crate::names::Names;
use crate::string::{self, new_bytes, new_str};
use crate::{Fault, Value, code};

pub(super) const WORDS: usize = 1 << 16;

fn collect(heap: &mut Heap<'_>, names: &mut Names, roots: &[Value]) {
    heap.gc_start().unwrap();
    names.mark_roots(heap).unwrap();
    for &root in roots {
        heap.mark_root(root).unwrap();
    }
    loop {
        match heap.gc_step(1, |_| {}).unwrap() {
            Progress::More => {}
            Progress::Marked => while !names.sweep_step(heap, 1).unwrap() {},
            Progress::Done => return,
        }
    }
}

pub(super) fn name(heap: &mut Heap<'_>, names: &mut Names, text: &str) -> Value {
    names.intern(heap, text.as_bytes()).unwrap().unwrap()
}

/// A compiler of the tree of `source`, from a file with the name `t.py`.
pub(super) fn compiler(heap: &mut Heap<'_>, names: &mut Names, source: &str) -> Value {
    compiler_of(heap, names, source, Input::File)
}

fn compiler_of(heap: &mut Heap<'_>, names: &mut Names, source: &str, input: Input) -> Value {
    let source = new_bytes(heap, source.as_bytes()).unwrap();
    let parser = new_parser(heap, source, input).unwrap();
    let root = loop {
        let mut fuel = 1000;
        match parse_step(heap, names, parser, &mut fuel).unwrap() {
            Parsed::More => {}
            Parsed::Done(root) => break root,
            failed => panic!("{failed:?}"),
        }
    };
    let file = name(heap, names, "t.py");
    new_compiler(heap, root, file, input).unwrap()
}

/// Runs a compiler with `fuel` for each step, collecting when memory runs out,
/// and with a fuel of 1 or less also after every step.
fn run(heap: &mut Heap<'_>, names: &mut Names, compiler: Value, fuel: u32) -> Compiled {
    let mut failures = 0;
    for _ in 0..1_000_000 {
        let mut left = fuel;
        match compile_step(heap, compiler, &mut left) {
            Ok(Compiled::More) => {
                failures = 0;
                if fuel <= 1 {
                    collect(heap, names, &[compiler]);
                }
            }
            Ok(done) => return done,
            Err(Fault::NoSpace) => {
                failures += 1;
                assert!(failures < 2, "the arena is full");
                collect(heap, names, &[compiler]);
            }
            Err(fault) => panic!("{fault:?}"),
        }
    }
    panic!("the compiler does not end");
}

/// The bytes of an image, which the loader must take.
fn loaded(heap: &mut Heap<'_>, names: &mut Names, image: Value) -> Vec<u8> {
    let bytes = heap.bytes(image).unwrap().to_vec();
    let loader = new_loader(heap, image).unwrap();
    loop {
        match load_step(heap, names, loader, 1000).unwrap() {
            Load::More => {}
            Load::Done(code) => {
                code::read(heap, code).unwrap();
                return bytes;
            }
            Load::Failed(error) => panic!("{error:?} in {bytes:02x?}"),
        }
    }
}

/// The image of an interactive statement.
pub(super) fn single_image(source: &str) -> Vec<u8> {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler_of(&mut heap, &mut names, source, Input::Single);
    let Compiled::Done(image) = run(&mut heap, &mut names, compiler, 1000) else {
        panic!("{source:?}");
    };
    loaded(&mut heap, &mut names, image)
}

pub(super) fn compile_in(
    words: usize,
    source: &str,
    fuel: u32,
) -> Result<Vec<u8>, (CompileError, u32)> {
    compile_block(words, source, fuel).map_err(|(error, line, _)| (error, line))
}

/// The image, or the error with its line and the name of its block.
pub(super) fn compile_block(
    words: usize,
    source: &str,
    fuel: u32,
) -> Result<Vec<u8>, (CompileError, u32, String)> {
    let mut memory = std::vec![0; words];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, source);
    match run(&mut heap, &mut names, compiler, fuel) {
        Compiled::Done(image) => Ok(loaded(&mut heap, &mut names, image)),
        Compiled::Failed { error, line, block } => {
            let block = string::str_bytes(&heap, block).unwrap();
            Err((error, line, String::from_utf8_lossy(block).into_owned()))
        }
        Compiled::More => panic!("not done"),
    }
}

pub(super) fn compile(source: &str) -> Result<Vec<u8>, (CompileError, u32)> {
    compile_in(WORDS, source, 1000)
}

/// The head, the counts of names and constants, and the name `t.py`, which is
/// in every image, followed by `<module>`, static name 7.
fn image(names: u8, rest: &[&[u8]]) -> Vec<u8> {
    let mut image = std::vec![b'M', 6, 0, 31, names, 0, 8, b't', b'.', b'p', b'y', 0, 15];
    for part in rest {
        image.extend_from_slice(part);
    }
    image
}

#[test]
fn an_assignment_in_a_module() {
    // The prelude: one slot of state, 1 byte of names, and the name of
    // `<module>`. Then `x = 1`, and `None` returned.
    let expected = image(
        3,
        &[
            &[2, b'x', 0],
            &[8 << 3],
            &[0x00, 0x02, 0x01],
            &[0x81, 0x16, 0x02, 0x51, 0x63],
        ],
    );
    assert_eq!(compile("x = 1\n").unwrap(), expected);
}

#[test]
fn the_lines_of_two_statements() {
    // Line 2 starts 3 bytes on: the byte 3 | 1 << 5.
    let expected = image(
        4,
        &[
            &[2, b'x', 0, 2, b'y', 0],
            &[12 << 3],
            &[0x00, 0x04, 0x01, 0x23],
            &[0x81, 0x16, 0x02, 0x82, 0x16, 0x03, 0x51, 0x63],
        ],
    );
    assert_eq!(compile("x = 1\ny = 2\n").unwrap(), expected);
}

#[test]
fn an_if_with_an_else_has_short_jumps() {
    // LOAD_NAME x, POP_JUMP_IF_FALSE over the JUMP to the `else` at 6, JUMP to
    // the end at 9, `y = 1`, and `None` returned. Line 2 starts at 4, line 4
    // two bytes and two lines on.
    let expected = image(
        4,
        &[
            &[2, b'x', 0, 2, b'y', 0],
            &[0x81, 0x00],
            &[0x00, 0x06, 0x01, 0x24, 0x42],
            &[0x11, 0x02, 0x44, 0x42, 0x42, 0x43],
            &[0x81, 0x16, 0x03, 0x51, 0x63],
        ],
    );
    assert_eq!(
        compile("if x:\n    pass\nelse:\n    y = 1\n").unwrap(),
        expected
    );
}

/// The bytecode of the module of an image: what follows its prelude.
pub(super) fn body(source: &str) -> Vec<u8> {
    body_of(source, Input::File)
}

/// The bytecode of the module.
pub(super) fn body_of(source: &str, input: Input) -> Vec<u8> {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler_of(&mut heap, &mut names, source, input);
    let Compiled::Done(image) = run(&mut heap, &mut names, compiler, 1000) else {
        panic!("{source:?}");
    };
    let loader = new_loader(&mut heap, image).unwrap();
    loop {
        match load_step(&mut heap, &mut names, loader, 1000).unwrap() {
            Load::More => {}
            Load::Done(code) => {
                let code = code::read(&heap, code).unwrap();
                return code.bytecode(&heap).unwrap().to_vec();
            }
            Load::Failed(error) => panic!("{error:?}"),
        }
    }
}

#[test]
fn small_integers_and_constant_conditions() {
    // -16 to 47 are in the opcode, others follow it with their sign.
    assert_eq!(body("x = -16\n"), [0x70, 0x16, 0x02, 0x51, 0x63]);
    assert_eq!(body("x = 48\n"), [0x22, 0x30, 0x16, 0x02, 0x51, 0x63]);
    assert_eq!(
        body("x = 100\n"),
        [0x22, 0x80, 0x64, 0x16, 0x02, 0x51, 0x63]
    );
    assert_eq!(body("x = -17\n"), [0x22, 0x6f, 0x16, 0x02, 0x51, 0x63]);
    // A lonely constant and `if 0:` leave nothing.
    assert_eq!(body("1\n"), [0x51, 0x63]);
    assert_eq!(body("if 0:\n    x = 1\n"), [0x51, 0x63]);
    assert_eq!(body("if '':\n    x = 1\n"), [0x51, 0x63]);
    // `if 1:` has no test and no jump.
    assert_eq!(body("if 1:\n    x = 1\n"), [0x81, 0x16, 0x02, 0x51, 0x63]);
}

#[test]
fn or_and_and_not_in_a_condition() {
    // `a or b` false: a true jumps over b to the block, at 10.
    assert_eq!(
        body("if a or b:\n    pass\n"),
        [0x11, 0x02, 0x43, 0x44, 0x11, 0x03, 0x44, 0x40, 0x51, 0x63],
    );
    // `a and not b`: both jump past the block.
    assert_eq!(
        body("if a and not b:\n    x = 1\n"),
        [
            0x11, 0x02, 0x44, 0x47, 0x11, 0x03, 0x43, 0x43, 0x81, 0x16, 0x04, 0x51, 0x63
        ],
    );
}

#[test]
fn constants_and_strings() {
    let got = compile("x = 'ab'\ny = 'a longer text'\nz = 1.5\n").unwrap();
    // The short `str` is a name, the others are constants.
    assert_eq!(&got[4..6], &[6, 2]);
    let text = |bytes: &[u8]| got.windows(bytes.len()).any(|at| at == bytes);
    assert!(text(b"\x05\x0da longer text\x00"));
    assert!(text(b"\x08\x031.5"));
    assert!(text(b"\x04ab\x00"));
}

#[test]
fn errors() {
    let failed = |source| compile(source).unwrap_err();
    assert_eq!(failed("nonlocal x\n"), (CompileError::NonlocalInModule, 1));
    assert_eq!(failed("pass\n1 = x\n"), (CompileError::CantAssign, 2));
    assert_eq!(
        failed("x = 1\nraise x from y\ndel 1\n"),
        (CompileError::CantDelete, 3)
    );
    assert!(compile("x = 1\nglobal x\n").is_err());
    assert!(compile("global x\nx = 1\n").is_ok());
    // The `1` has no line, so it is that of the statement of the module.
    assert_eq!(
        failed("x = 1\nif x:\n    1 = x\n"),
        (CompileError::CantAssign, 2)
    );
    assert_eq!(
        failed("x = 1\nif x:\n    x = 2\n    1 = x\n"),
        (CompileError::CantAssign, 4)
    );
    // The error of a name of a statement has the line of the statement.
    assert_eq!(
        failed("x = 1\nif x:\n    global x\n"),
        (CompileError::RedefinedGlobal, 3)
    );
}

#[test]
fn every_constant_that_const_can_give_is_a_condition() {
    let cases = [
        ("True", true),
        ("False", false),
        ("None", false),
        ("...", true),
        ("()", false),
        ("(1, 2)", true),
        ("0", false),
        ("7", true),
        ("''", false),
        ("'a'", true),
        ("'a longer text'", true),
        ("b''", false),
        ("0.0", false),
        ("100000000000000000000", true),
    ];
    for (constant, truth) in cases {
        let source = std::format!("A = const({constant})\nif A:\n    y = 1\n");
        // It ends with `y = 1` and the return, or with the store of `A`. The
        // number of `y` depends on whether the constant is a name.
        let got = body(&source);
        let stored = matches!(got[..], [.., 0x81, 0x16, _, 0x51, 0x63]);
        assert_eq!(stored, truth, "{constant}");
    }
}

#[test]
fn a_file_name_that_no_image_can_hold() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let source = new_bytes(&mut heap, b"pass\n").unwrap();
    let parser = new_parser(&mut heap, source, Input::File).unwrap();
    let mut fuel = 1000;
    let Parsed::Done(root) = parse_step(&mut heap, &mut names, parser, &mut fuel).unwrap() else {
        panic!("not parsed");
    };
    let file = new_str(&mut heap, &[b'a'; 256]).unwrap().unwrap();
    let compiler = new_compiler(&mut heap, root, file, Input::File).unwrap();
    let got = run(&mut heap, &mut names, compiler, 1000);
    assert!(matches!(
        got,
        Compiled::Failed {
            error: CompileError::NameTooLong,
            ..
        }
    ));
}

#[test]
fn more_state_than_a_function_can_have() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "pass\n");
    let mut state = State::load(&heap, compiler).unwrap();
    let module = state.scope(&heap, 0).unwrap();
    set_number(&mut heap, module, scope::LOCALS, 0x1_0000).unwrap();
    let started = state.emit.start_pass(&mut heap, Pass::StackSize, module);
    assert!(matches!(
        started,
        Err(Stop::Error(CompileError::TooMuchState))
    ));
}

#[test]
fn a_long_jump() {
    // 25 statements of 3 bytes are more than a short jump goes over.
    let source = std::format!("if x:\n{}", "    y = 1\n".repeat(25));
    let mut expected = std::vec![0x11, 0x02, 0x44, 0xcb, 0x80];
    for _ in 0..25 {
        expected.extend_from_slice(&[0x81, 0x16, 0x03]);
    }
    expected.extend_from_slice(&[0x51, 0x63]);
    assert_eq!(body(&source), expected);
}

#[test]
fn a_jump_that_gets_short_takes_a_second_pass_that_writes() {
    // The offset of the outer jump is found short only when the inner ones are,
    // in the first pass that writes, so the code is written twice.
    let source = std::format!("if a:\n{}", "    if b:\n        pass\n".repeat(13));
    let mut expected = std::vec![0x11, 0x02, 0x44, 0x40 + 52];
    for _ in 0..13 {
        expected.extend_from_slice(&[0x11, 0x03, 0x44, 0x40]);
    }
    expected.extend_from_slice(&[0x51, 0x63]);
    assert_eq!(body(&source), expected);
}

#[test]
fn a_line_entry_of_two_bytes() {
    // Line 9 starts 3 bytes on, 8 lines down.
    let expected = image(
        4,
        &[
            &[2, b'x', 0, 2, b'y', 0],
            &[13 << 3],
            &[0x00, 0x06, 0x01, 0x83, 0x08],
            &[0x81, 0x16, 0x02, 0x82, 0x16, 0x03, 0x51, 0x63],
        ],
    );
    assert_eq!(compile("x = 1\n\n\n\n\n\n\n\ny = 2\n").unwrap(), expected);
}

#[test]
fn a_tuple_and_a_large_integer_as_constants() {
    let got = compile("x = (1, 'a', None)\ny = 100000000000000000000\n").unwrap();
    let text = |bytes: &[u8]| got.windows(bytes.len()).any(|at| at == bytes);
    // A tuple of 3: the integer as text, the `str` and `None`.
    assert!(text(b"\x0a\x03\x07\x011\x05\x01a\x00\x01"));
    assert!(text(b"\x07\x15100000000000000000000"));
}

/// Runs a compiler that has a hole of `free` words left, so that one of its
/// allocations fails, after which the collection takes the ballast away. It
/// gives the image and whether an allocation failed.
pub(super) fn compile_short_of_memory(source: &str, free: usize) -> (Vec<u8>, bool) {
    let mut memory = std::vec![0; 1 << 14];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, source);
    collect(&mut heap, &mut names, &[compiler]);
    // All but one hole of `free` words is taken by ballast. It is one block,
    // as freed blocks are not joined before a collection.
    let hole = heap.alloc(Kind::Raw, free).unwrap();
    for words in [1024, 256, 64, 16, 4, 1, 0] {
        while heap.alloc(Kind::Raw, words).is_ok() {}
    }
    heap.free(hole).unwrap();
    let mut failed = false;
    loop {
        let mut fuel = 3;
        match compile_step(&mut heap, compiler, &mut fuel) {
            Ok(Compiled::More) => {}
            Ok(Compiled::Done(image)) => {
                // The ballast is in the way of the loader.
                collect(&mut heap, &mut names, &[compiler]);
                return (loaded(&mut heap, &mut names, image), failed);
            }
            Err(Fault::NoSpace) => {
                assert!(!failed, "the arena is full");
                failed = true;
                collect(&mut heap, &mut names, &[compiler]);
            }
            other => panic!("{other:?}"),
        }
    }
}

#[test]
fn every_allocation_that_fails_can_be_repeated() {
    let source = "global g\nif a or b:\n    c = 'a longer text'\n    d = 1.5\n\
                  elif not c:\n    e = 100000000000000000000\nelse:\n    f = (1, 'x')\n\
                  g = -100000\nh = b'bytes'\ni = 'another longer text'\nj = 2.5\n\
                  k = 3.5\nl = 4.5\nm = 5.5\nn = 6.5\no = 7.5\np = 8.5\n";
    let expected = compile(source).unwrap();
    let mut failures = 0;
    let mut finished = false;
    for free in 1..8000 {
        let (image, failed) = compile_short_of_memory(source, free);
        assert_eq!(image, expected, "{free}");
        if !failed {
            finished = true;
            break;
        }
        failures += 1;
    }
    assert!(finished && failures > 0);
}

#[test]
fn fuel_of_1_and_a_collection_after_every_step_change_nothing() {
    let source = "global a\nif a or b:\n    c = 'a longer text'\nelif c:\n    d = -100000\n\
                  else:\n    e = None\n";
    let expected = compile(source).unwrap();
    assert_eq!(compile_in(WORDS, source, 1).unwrap(), expected);
}

#[test]
fn small_arenas_end_in_the_image_or_in_no_space() {
    // Many names, so the dictionaries and the tables grow.
    let source: std::string::String = (0..40)
        .map(|i| std::format!("name{i} = 'a constant text {i}'\n"))
        .collect();
    let expected = compile(&source).unwrap();
    assert_eq!(compile_in(1 << 14, &source, 7).unwrap(), expected);
}

#[test]
fn the_work_stack_has_a_limit() {
    let mut memory = std::vec![0; 1 << 20];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "pass\n");
    let mut state = State::load(&heap, compiler).unwrap();
    state.next = 0;
    for _ in 0..MAX_TASKS {
        state
            .push(&mut heap, Task::Return, Value::NULL, 0, 0)
            .unwrap();
    }
    let full = state.push(&mut heap, Task::Return, Value::NULL, 0, 0);
    assert!(matches!(full, Err(Stop::Error(CompileError::TooDeep))));
}

#[test]
fn a_nonlocal_name_stays_as_it_was_until_all_its_tasks_are_there() {
    let mut memory = std::vec![0; 1 << 20];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "nonlocal a, b\n");
    let mut state = State::load(&heap, compiler).unwrap();
    let statement = state.root;
    let [a, b, f] = ["a", "b", "f"].map(|n| name(&mut heap, &mut names, n));
    let outer = add_scope(&mut heap, &mut state, 0, f);
    let inner = add_scope(&mut heap, &mut state, 1, f);
    put(&mut heap, outer, a, IdKind::Local, 0);
    put(&mut heap, outer, b, IdKind::Local, 0);
    state.scope_index = 2;
    let full = heap.alloc(Kind::Values, MAX_TASKS * TASK_VALUES).unwrap();
    set(&mut heap, state.tasks, 0, full).unwrap();
    // Room for the two tasks of `a`, not for the task of `b`.
    state.next = MAX_TASKS - 2;
    let stopped = state.declare(&mut heap, statement, 0, false);
    assert!(matches!(stopped, Err(Stop::Error(CompileError::TooDeep))));
    let id = scope::find(&heap, inner, a).unwrap().unwrap();
    assert_eq!(id.kind, IdKind::Undecided);
    state.next = 0;
    assert!(state.declare(&mut heap, statement, 0, false).is_ok());
    assert_eq!(state.next, 3);
}

#[test]
fn numbers_of_the_image() {
    let encoded = |n| {
        let (bytes, at) = encode_uint(n);
        bytes[at..].to_vec()
    };
    assert_eq!(encoded(0), [0]);
    assert_eq!(encoded(127), [127]);
    assert_eq!(encoded(128), [0x81, 0x00]);
    assert_eq!(encoded(0x4000), [0x81, 0x80, 0x00]);
}

/// Adds a scope to a compiler.
fn add_scope(heap: &mut Heap<'_>, state: &mut State, parent: usize, name: Value) -> Value {
    let new = scope::new_scope(heap, ScopeKind::Function, Some(parent), Value::NULL, name).unwrap();
    let array = get(heap, state.scopes, 0).unwrap();
    set(heap, array, state.scope_count, new).unwrap();
    state.scope_count += 1;
    new
}

pub(super) fn put(heap: &mut Heap<'_>, scope: Value, name: Value, kind: IdKind, flags: u8) {
    let id = Id {
        kind,
        flags,
        local: 0,
    };
    while !scope::put(heap, scope, name, id).unwrap() {}
}

/// Runs tasks until none are left.
fn drain(heap: &mut Heap<'_>, state: &mut State) {
    while state.top > 0 {
        state.piece(heap).unwrap();
    }
}

/// A module that makes a function `def f(a): return a`, by calls of the emitter
/// and the writer.
#[test]
fn a_function_put_together_by_hand() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "pass\n");
    let mut state = State::load(&heap, compiler).unwrap();
    let f = name(&mut heap, &mut names, "f");
    let a = name(&mut heap, &mut names, "a");
    let module = state.scope(&heap, 0).unwrap();
    let function = add_scope(&mut heap, &mut state, 0, f);
    put(&mut heap, function, a, IdKind::Local, IS_PARAM);

    let module_body = |heap: &mut Heap<'_>, state: &mut State| {
        state.emit.make_function(heap, 1, 0, false).unwrap();
        state.emit.store_id(heap, f).unwrap();
        state.emit.load_none(heap).unwrap();
        state.emit.return_value(heap).unwrap();
    };
    let function_body = |heap: &mut Heap<'_>, state: &mut State| {
        state.emit.load_id(heap, a).unwrap();
        state.emit.return_value(heap).unwrap();
    };
    for (scope, body) in [
        (module, &module_body as &dyn Fn(&mut Heap<'_>, &mut State)),
        (function, &function_body),
    ] {
        state
            .emit
            .start_pass(&mut heap, Pass::Scope, scope)
            .unwrap();
        body(&mut heap, &mut state);
        assert!(state.emit.end_pass(&mut heap).unwrap());
    }
    set_number(&mut heap, function, scope::POS, 1).unwrap();
    assert!(numbered(&mut heap, module, None));
    assert!(numbered(&mut heap, function, Some(module)));
    state.emit.labels = heap.alloc(Kind::Raw, 1).unwrap();
    for (scope, body) in [
        (module, &module_body as &dyn Fn(&mut Heap<'_>, &mut State)),
        (function, &function_body),
    ] {
        for pass in [Pass::StackSize, Pass::CodeSize, Pass::Emit] {
            state.emit.start_pass(&mut heap, pass, scope).unwrap();
            for i in 0..state.emit.argument_count(&heap).unwrap() {
                state.emit.argument_name(&mut heap, i).unwrap();
            }
            body(&mut heap, &mut state);
            state.emit.cells(&mut heap, 0, NAMES_PIECE).unwrap();
            assert!(state.emit.end_pass(&mut heap).unwrap());
        }
    }
    state.top = 0;
    state.next = 0;
    state
        .push(&mut heap, Task::WriteHead, Value::NULL, 0, 0)
        .unwrap();
    state.top = 1;
    drain(&mut heap, &mut state);
    let bytes = loaded(&mut heap, &mut names, state.result);

    let expected = image(
        4,
        &[
            &[2, b'f', 0, 2, b'a', 0],
            // The module has one function inside.
            &[
                9 << 3 | 4,
                0x00,
                0x02,
                0x01,
                0x32,
                0x00,
                0x16,
                0x02,
                0x51,
                0x63,
                1,
            ],
            // Two slots of state, one argument, the names `f` and `a`.
            &[6 << 3, 0x09, 0x04, 0x02, 0x03, 0xb0, 0x63],
        ],
    );
    assert_eq!(bytes, expected);
}

#[test]
fn a_name_of_an_outer_function_is_closed_over() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "pass\n");
    let mut state = State::load(&heap, compiler).unwrap();
    let x = name(&mut heap, &mut names, "x");
    let f = name(&mut heap, &mut names, "f");
    let outer = add_scope(&mut heap, &mut state, 0, f);
    let middle = add_scope(&mut heap, &mut state, 1, f);
    let inner = add_scope(&mut heap, &mut state, 2, f);
    put(&mut heap, outer, x, IdKind::Local, 0);
    put(&mut heap, inner, x, IdKind::GlobalImplicit, 0);
    state.top = 0;
    state.next = 0;
    state.push(&mut heap, Task::CloseSearch, x, 2, 3).unwrap();
    state.top = 1;
    drain(&mut heap, &mut state);
    for (scope, parent, kind) in [
        (outer, None, IdKind::Cell),
        (middle, Some(outer), IdKind::Free),
        (inner, Some(middle), IdKind::Free),
    ] {
        assert!(numbered(&mut heap, scope, parent));
        let id = scope::find(&heap, scope, x).unwrap().unwrap();
        assert_eq!((id.kind, id.local), (kind, 0));
    }
}

#[test]
fn locals_are_numbered_with_the_star_parameter_after_the_keyword_ones() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let [a, rest, k, local] = ["a", "rest", "k", "v"].map(|n| name(&mut heap, &mut names, n));
    let scope = scope::new_scope(&mut heap, ScopeKind::Function, None, Value::NULL, a).unwrap();
    put(&mut heap, scope, a, IdKind::Local, IS_PARAM);
    put(
        &mut heap,
        scope,
        rest,
        IdKind::Local,
        IS_PARAM | IS_STAR_PARAM,
    );
    put(&mut heap, scope, k, IdKind::Local, IS_PARAM);
    put(&mut heap, scope, local, IdKind::Cell, 0);
    // As the parameter pass leaves it: the parameters first, and their counts.
    set_number(&mut heap, scope, scope::POS, 1).unwrap();
    set_number(&mut heap, scope, scope::KWONLY, 1).unwrap();
    set_number(&mut heap, scope, scope::FLAGS, usize::from(code::VARARGS)).unwrap();
    assert!(numbered(&mut heap, scope, None));
    let numbers = [a, k, rest, local].map(|n| scope::find(&heap, scope, n).unwrap().unwrap().local);
    assert_eq!(numbers, [0, 1, 2, 3]);
}

/// The index of a constant, with the calls and the fuel that it takes. No call
/// does more than a piece.
fn constant(heap: &mut Heap<'_>, tables: &mut Tables, value: Value) -> (usize, u32, u32) {
    let (mut calls, mut total) = (0, 0);
    loop {
        let mut cost = 0;
        let found = tables.constant(heap, value, &mut cost);
        calls += 1;
        total += cost;
        // A piece of the search, and the hash of these constants.
        assert!(cost <= 4096 / 64 + 8, "{cost}");
        match found {
            Ok(index) => return (index, calls, total),
            Err(Stop::More | Stop::Again) => {}
            Err(_) => panic!("no index"),
        }
    }
}

#[test]
fn long_constants_are_compared_in_pieces_and_charged() {
    let mut memory = std::vec![0; 1 << 18];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let file = name(&mut heap, &mut names, "t.py");
    let mut tables = Tables::new(&mut heap, file).unwrap();
    let mut long = std::vec![b'a'; 100_000];
    let text = new_str(&mut heap, &long).unwrap().unwrap();
    let same = new_str(&mut heap, &long).unwrap().unwrap();
    // It differs from the others in the middle, which the hash does not see.
    long[50_000] = b'b';
    let other = new_str(&mut heap, &long).unwrap().unwrap();
    // Two equal tuples with a long text far inside, and many items.
    let [tuple, twin] = [(); 2].map(|()| {
        let inner = heap.alloc(Kind::Tuple, 2).unwrap();
        set(&mut heap, inner, 0, Value::TRUE).unwrap();
        let copy = new_str(&mut heap, &long).unwrap().unwrap();
        set(&mut heap, inner, 1, copy).unwrap();
        let tuple = heap.alloc(Kind::Tuple, 3200).unwrap();
        for at in 0..3200 {
            set(&mut heap, tuple, at, Value::int(at as i32).unwrap()).unwrap();
        }
        set(&mut heap, tuple, 1600, inner).unwrap();
        tuple
    });
    assert_eq!(constant(&mut heap, &mut tables, text).0, 0);
    let (index, calls, cost) = constant(&mut heap, &mut tables, same);
    assert_eq!(index, 0);
    assert!(calls >= 24 && cost >= 100_000 / 64, "{calls} {cost}");
    assert_eq!(constant(&mut heap, &mut tables, other).0, 1);
    assert_eq!(constant(&mut heap, &mut tables, tuple).0, 2);
    let (index, calls, cost) = constant(&mut heap, &mut tables, twin);
    assert_eq!(index, 2);
    assert!(calls >= 60 && cost >= 3200 + 100_000 / 64, "{calls} {cost}");
    assert_eq!(tables.const_count, 3);
}

/// A step that fails after it has made a scope leaves it in its place, where
/// the next try takes it. A new one beside it would need room while the
/// collector still finds the old one.
#[test]
fn a_scope_that_a_failed_step_made_is_used_again() {
    let source = "class C: pass\ndef f(): pass\ng = lambda: [a for a in b]\n";
    let expected = compile(source).unwrap();
    let mut taken_again = 0;
    for free in 1..3000 {
        let mut memory = std::vec![0; 1 << 14];
        let mut heap = Heap::new(&mut memory).unwrap();
        let mut names = Names::new();
        let compiler = compiler(&mut heap, &mut names, source);
        collect(&mut heap, &mut names, &[compiler]);
        let hole = heap.alloc(Kind::Raw, free).unwrap();
        for words in [1024, 256, 64, 16, 4, 1, 0] {
            while heap.alloc(Kind::Raw, words).is_ok() {}
        }
        heap.free(hole).unwrap();
        // The place and the value of a scope that a failed step left.
        let mut left = None;
        let mut failed = false;
        let image = loop {
            let mut fuel = 1;
            match compile_step(&mut heap, compiler, &mut fuel) {
                Ok(Compiled::More) => {}
                Ok(Compiled::Done(image)) => break image,
                Err(Fault::NoSpace) => {
                    assert!(!failed, "the arena is full");
                    failed = true;
                    let state = State::load(&heap, compiler).unwrap();
                    let scopes = get(&heap, state.scopes, 0).unwrap();
                    if state.scope_count < heap.values(scopes).unwrap().len() {
                        let scope = get(&heap, scopes, state.scope_count).unwrap();
                        left = (!scope.is_null()).then_some((state.scope_count, scope));
                    }
                    collect(&mut heap, &mut names, &[compiler]);
                }
                other => panic!("{other:?}"),
            }
            if let Some((at, scope)) = left {
                let state = State::load(&heap, compiler).unwrap();
                if state.scope_count > at {
                    assert_eq!(state.scope(&heap, at).unwrap(), scope, "{free}");
                    taken_again += 1;
                    left = None;
                }
            }
        };
        collect(&mut heap, &mut names, &[compiler]);
        assert_eq!(loaded(&mut heap, &mut names, image), expected, "{free}");
        if !failed {
            break;
        }
    }
    assert!(taken_again > 0);
}

/// All pieces of the numbers of the locals.
fn numbered(heap: &mut Heap<'_>, scope: Value, outer: Option<Value>) -> bool {
    let mut done = scope::Numbering {
        walk: 0,
        at: 0,
        free: 0,
        locals: 0,
    };
    while done.walk < scope::NUMBERED {
        done = scope::compute_things(heap, scope, outer, done, &mut 0)
            .unwrap()
            .unwrap();
    }
    scope::set_numbers(heap, scope, done).unwrap()
}

/// The fuel of the step that ends a program in an error.
fn fuel_of_the_last_step(source: &str) -> u32 {
    let count = |last: Option<usize>| {
        let mut memory = std::vec![0; 1 << 18];
        let mut heap = Heap::new(&mut memory).unwrap();
        let mut names = Names::new();
        let compiler = compiler(&mut heap, &mut names, source);
        let mut steps = 0;
        loop {
            let given = if last == Some(steps) { 1000 } else { 1 };
            let mut fuel = given;
            let end = compile_step(&mut heap, compiler, &mut fuel).unwrap();
            if !matches!(end, Compiled::More) {
                return (steps, given - fuel);
            }
            steps += 1;
        }
    };
    let (steps, _) = count(None);
    count(Some(steps)).1
}

/// The work of a step is charged also when it ends in an error or for want of
/// memory.
#[test]
fn a_step_that_fails_is_charged() {
    let parameters: String = (0..300).map(|i| std::format!("p{i},")).collect();
    let uses: String = (0..300).map(|i| std::format!("        p{i}\n")).collect();
    // The step that finds the 256th name has read a piece of them.
    let source = std::format!("def f({parameters}):\n    def g():\n{uses}");
    assert!(fuel_of_the_last_step(&source) > 1);

    let mut memory = std::vec![0; 1 << 14];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let compiler = compiler(&mut heap, &mut names, "x = 'a longer text'\n");
    while heap.alloc(Kind::Raw, 1).is_ok() {}
    let mut fuel = 1000;
    let failed = compile_step(&mut heap, compiler, &mut fuel);
    assert_eq!(failed, Err(Fault::NoSpace));
    assert!(fuel < 1000);
}

#[test]
fn an_empty_file() {
    // The module returns `None`.
    assert_eq!(body(""), [0x51, 0x63]);
}

/// `__class__` takes no local of a class, but its number follows the free
/// variables, for what stores to it all the same.
#[test]
fn class_in_a_class_is_numbered_after_the_free_variables() {
    let mut memory = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let [f, a] = ["f", "a"].map(|n| name(&mut heap, &mut names, n));
    let outer = scope::new_scope(&mut heap, ScopeKind::Function, None, Value::NULL, f).unwrap();
    put(&mut heap, outer, a, IdKind::Cell, 0);
    let class = scope::new_scope(&mut heap, ScopeKind::Class, None, Value::NULL, f).unwrap();
    put(&mut heap, class, crate::names::__CLASS__, IdKind::Local, 0);
    put(&mut heap, class, a, IdKind::Free, 0);
    assert!(numbered(&mut heap, class, Some(outer)));
    let found = scope::find(&heap, class, crate::names::__CLASS__);
    assert_eq!(found.unwrap().unwrap().local, 1);
}

/// What a comparison did before it was too deep is charged.
#[test]
fn a_comparison_that_is_too_deep_is_charged() {
    let mut memory = std::vec![0; 1 << 16];
    let mut heap = Heap::new(&mut memory).unwrap();
    let mut names = Names::new();
    let file = name(&mut heap, &mut names, "t.py");
    let mut tables = Tables::new(&mut heap, file).unwrap();
    let [first, second] = [(); 2].map(|()| {
        let mut tuple = Value::TRUE;
        for _ in 0..40 {
            let outer = heap.alloc(Kind::Tuple, 1).unwrap();
            set(&mut heap, outer, 0, tuple).unwrap();
            tuple = outer;
        }
        tuple
    });
    let mut cost = 0;
    assert!(tables.constant(&mut heap, first, &mut cost).is_ok());
    cost = 0;
    let found = tables.constant(&mut heap, second, &mut cost);
    assert!(matches!(found, Err(Stop::Error(CompileError::TooDeep))));
    assert!(cost >= 32, "{cost}");
}
