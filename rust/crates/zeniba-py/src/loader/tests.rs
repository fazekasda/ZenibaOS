extern crate std;

use std::vec::Vec;

use super::*;
use crate::heap::Progress;
use crate::string::{new_bytes, str_bytes};

/// ```python
/// x = 1
/// ```
#[rustfmt::skip]
const ASSIGN: &[u8] = &[
    b'M', 6, 0x00, 31,
    3, 0, // names, constants
    0x08, b't', b'.', b'p', b'y', 0,
    0x0f, // <module>
    0x02, b'x', 0,
    0x40, // 8 bytes of bytecode, no children
    0x00, 0x02, 0x01, // n_state 1; name <module>
    0x81, // LOAD_CONST_SMALL_INT 1
    0x16, 0x02, // STORE_NAME x
    0x51, 0x63, // LOAD_CONST_NONE, RETURN_VALUE
];

/// ```python
/// def f(a, b=2):
///     while a:
///         a = a - 1
///     return ("ab", -5), "long text"
/// ```
#[rustfmt::skip]
const FUNCTION: &[u8] = &[
    b'M', 6, 0x00, 31,
    5, 1, // names, constants
    0x08, b't', b'.', b'p', b'y', 0,
    0x0f, // <module>
    0x02, b'f', 0,
    0x02, b'a', 0,
    0x02, b'b', 0,
    // The one constant: (("ab", -5), "long text")
    10, 2,
    10, 2,
    5, 2, b'a', b'b', 0,
    7, 2, b'-', b'5',
    5, 9, b'l', b'o', b'n', b'g', b' ', b't', b'e', b'x', b't', 0,
    // The module: 13 bytes and children
    0x6c,
    0x08, 0x02, 0x01, // n_state 2; name <module>
    0x82, // LOAD_CONST_SMALL_INT 2
    0x2a, 0x01, // BUILD_TUPLE 1
    0x53, // LOAD_NULL
    0x33, 0x00, // MAKE_FUNCTION_DEFARGS 0
    0x16, 0x02, // STORE_NAME f
    0x51, 0x63,
    1, // one child
    0x81, 0x28, // 21 bytes, no children
    0x9a, 0x01, // n_state 4, 2 positional parameters, 1 default
    0x0c, // 6 bytes of names and lines
    0x02, 0x03, 0x04, // f, a, b
    0x20, 0x22, 0x27, // lines 2 at 0, 3 at 2, 4 at 9
    0x42, 0x44, // 0: JUMP 6
    0xb0, 0x81, 0xf3, 0xc0, // 2: a = a - 1
    0xb0, // 6: LOAD_FAST a
    0x43, 0x39, // 7: POP_JUMP_IF_TRUE 2
    0x23, 0x00, // 9: LOAD_CONST_OBJ 0
    0x63,
];

struct Vm<'m> {
    heap: Heap<'m>,
    names: Names,
}

impl<'m> Vm<'m> {
    fn new(words: &'m mut [u32]) -> Self {
        Self {
            heap: Heap::new(words).unwrap(),
            names: Names::new(),
        }
    }

    fn collect(&mut self, roots: &[Value]) {
        self.heap.gc_start().unwrap();
        self.names.mark_roots(&mut self.heap).unwrap();
        for &root in roots {
            self.heap.mark_root(root).unwrap();
        }
        loop {
            match self.heap.gc_step(1, |_| {}).unwrap() {
                Progress::More => {}
                Progress::Marked => while !self.names.sweep_step(&mut self.heap, 1).unwrap() {},
                Progress::Done => return,
            }
        }
    }

    /// Loads one piece at a time, with a collection after each. Returns the
    /// loader too, which keeps the code alive.
    fn load(&mut self, image: &[u8]) -> (Value, Load) {
        let image = new_bytes(&mut self.heap, image).unwrap();
        let loader = new_loader(&mut self.heap, image).unwrap();
        for _ in 0..100_000 {
            match load_step(&mut self.heap, &mut self.names, loader, 1).unwrap() {
                Load::More => self.collect(&[loader]),
                end => return (loader, end),
            }
        }
        panic!("the loader does not end");
    }

    fn code(&mut self, image: &[u8]) -> code::Code {
        match self.load(image).1 {
            Load::Done(code) => code::read(&self.heap, code).unwrap(),
            other => panic!("{other:?}"),
        }
    }

    fn text(&self, value: Value) -> &[u8] {
        str_bytes(&self.heap, value).unwrap()
    }
}

#[test]
fn a_module_without_functions() {
    let mut words = std::vec![0; 8192];
    let mut vm = Vm::new(&mut words);
    let code = vm.code(ASSIGN);
    assert_eq!(code.prelude.n_state, 1);
    assert_eq!(
        code.bytecode(&vm.heap).unwrap(),
        &[0x81, 0x16, 0x02, 0x51, 0x63]
    );
    let name = code.name(&vm.heap).unwrap();
    assert_eq!(vm.text(name), b"<module>");
    let file = code.file(&vm.heap).unwrap();
    assert_eq!(vm.text(file), b"t.py");
    assert_eq!(code.source_line(&vm.heap, 0), Ok(1));
    let context = code::context(&vm.heap, code.context).unwrap();
    let x = vm.heap.values(context.names).unwrap().get(2).unwrap();
    assert_eq!(vm.names.intern(&mut vm.heap, b"x"), Ok(Ok(x)));
    assert_eq!(dict::len(&vm.heap, context.globals), Ok(0));
}

#[test]
fn a_function_with_constants_and_line_numbers() {
    let mut words = std::vec![0; 8192];
    let mut vm = Vm::new(&mut words);
    let module = vm.code(FUNCTION);
    let child = module.child(&vm.heap, 0).unwrap();
    let f = code::read(&vm.heap, child).unwrap();
    assert_eq!(
        f.prelude,
        code::Prelude {
            n_state: 4,
            n_exc_stack: 0,
            scope_flags: 0,
            n_pos_args: 2,
            n_kwonly_args: 0,
            n_def_pos_args: 1,
        }
    );
    assert_eq!(f.context, module.context);
    assert_eq!(f.bytecode(&vm.heap).unwrap().len(), 12);
    assert_eq!(f.cells(&vm.heap).unwrap(), &[] as &[u8]);
    for (n, text) in [(0, b"a"), (1, b"b")] {
        let name = f.parameter(&vm.heap, n).unwrap();
        assert_eq!(vm.text(name), text);
    }
    assert_eq!(f.parameter(&vm.heap, 2), Err(Fault::Corrupt));
    for (offset, line) in [(0, 2), (2, 3), (6, 3), (9, 4), (11, 4)] {
        assert_eq!(f.source_line(&vm.heap, offset), Ok(line), "{offset}");
    }

    let context = code::context(&vm.heap, f.context).unwrap();
    let constants = vm.heap.values(context.constants).unwrap();
    assert_eq!(constants.len(), 1);
    let outer = constants.get(0).unwrap();
    assert_eq!(vm.heap.kind(outer), Ok(Kind::Tuple));
    let inner = vm.heap.values(outer).unwrap().get(0).unwrap();
    let text = vm.heap.values(outer).unwrap().get(1).unwrap();
    assert_eq!(vm.text(text), b"long text");
    let ab = vm.heap.values(inner).unwrap().get(0).unwrap();
    assert_eq!(vm.text(ab), b"ab");
    assert_eq!(vm.heap.values(inner).unwrap().get(1), Value::int(-5));
}

#[test]
fn no_space_is_repeated_after_a_collection() {
    // Smaller and smaller room beside the image and the loader, down to too
    // little for the first piece.
    let mut repeated = 0_u32;
    for garbage in 0..2048 {
        let mut words = [0; 2048];
        let mut vm = Vm::new(&mut words);
        let image = new_bytes(&mut vm.heap, FUNCTION).unwrap();
        let loader = new_loader(&mut vm.heap, image).unwrap();
        if vm.heap.alloc(Kind::Raw, garbage).is_err() {
            break;
        }
        let mut collected = false;
        let code = loop {
            match load_step(&mut vm.heap, &mut vm.names, loader, 100) {
                Ok(Load::Done(code)) => break code,
                Ok(Load::More) => collected = false,
                Err(Fault::NoSpace) if !collected => {
                    vm.collect(&[loader]);
                    collected = true;
                    repeated |= 1 << number(&vm.heap, loader, Field::Phase).unwrap();
                }
                other => panic!("{other:?}"),
            }
        };
        let module = code::read(&vm.heap, code).unwrap();
        assert!(module.child(&vm.heap, 0).is_ok());
    }
    for phase in [Phase::Header, Phase::Names] {
        assert_ne!(repeated & (1 << phase as u32), 0);
    }
}

#[test]
fn large_constants_are_copied_in_pieces() {
    // A str of 700 bytes, whose two-byte characters lie across the pieces of
    // 256 bytes. With the last byte changed, a character is cut off.
    let text = ["a", &"\u{e9}".repeat(349), "b"].concat();
    let mut bytes = text.into_bytes();
    assert_eq!(bytes.len(), 700);
    for good in [true, false] {
        let mut image = std::vec![b'M', 6, 0, 31, 1, 1, 0x02, b'f', 0, 5, 0x85, 0x3c];
        image.extend_from_slice(&bytes);
        // The end of the str, then a function of 4 bytes.
        image.extend_from_slice(&[0, 0x20, 0x00, 0x02, 0x00, 0x63]);
        if good {
            loads(&image);
        } else {
            fails(&image, LoadError::NotUtf8);
        }
        if let Some(last) = bytes.last_mut() {
            *last = 0xc3;
        }
    }
}

/// A number as the file writes it.
fn uint(out: &mut Vec<u8>, n: usize) {
    if n >= 0x80 {
        uint(out, n >> 7);
        if let Some(last) = out.last_mut() {
            *last |= 0x80;
        }
    }
    out.push((n & 0x7f) as u8);
}

/// An image with the names `t.py`, `<module>` and `x`, the given constants and
/// one function without children, prelude and bytecode in `function`.
fn image(constant_count: u8, constants: &[u8], function: &[u8]) -> Vec<u8> {
    let mut image = std::vec![b'M', 6, 0, 31, 3, constant_count];
    image.extend_from_slice(&ASSIGN[6..16]);
    image.extend_from_slice(constants);
    uint(&mut image, function.len() << 3);
    image.extend_from_slice(function);
    image
}

/// A module with 2 slots of state and this bytecode.
fn module(bytecode: &[u8]) -> Vec<u8> {
    image(0, &[], &[&[0x08, 0x02, 0x01], bytecode].concat())
}

fn constant(constant: &[u8]) -> Vec<u8> {
    image(1, constant, &[0x08, 0x02, 0x01, 0x51, 0x63])
}

#[track_caller]
fn fails(image: &[u8], error: LoadError) {
    let mut words = std::vec![0; 8192];
    assert_eq!(Vm::new(&mut words).load(image).1, Load::Failed(error));
}

#[track_caller]
fn loads(image: &[u8]) {
    let mut words = std::vec![0; 8192];
    Vm::new(&mut words).code(image);
}

#[test]
fn the_header() {
    let mut header = ASSIGN.to_vec();
    header[0] = b'm';
    fails(&header, LoadError::NotMpy);
    let mut header = ASSIGN.to_vec();
    header[1] = 5;
    fails(&header, LoadError::Version);
    // The sub-version does not matter without native code.
    let mut header = ASSIGN.to_vec();
    header[2] = 0x03;
    loads(&header);
    for feature in [0x04, 0x40, 0x80] {
        let mut header = ASSIGN.to_vec();
        header[2] = feature;
        fails(&header, LoadError::NativeCode);
    }
    let mut header = ASSIGN.to_vec();
    header[3] = 32;
    fails(&header, LoadError::SmallIntegerSize);
}

#[test]
fn names_and_constants() {
    let bad_names: [(&[u8], LoadError); 5] = [
        // A null or unknown name of the file.
        (&[0x01], LoadError::BadName),
        (&[0xcd, 0x01], LoadError::BadName),
        (&[0x82, 0x2c, 0x00], LoadError::Truncated),
        (&[0x84, 0x00], LoadError::NameTooLong),
        (&[0x02, 0xff, 0x00], LoadError::NotUtf8),
    ];
    for (name, error) in bad_names {
        let mut image = std::vec![b'M', 6, 0, 31, 1, 0];
        image.extend_from_slice(name);
        image.resize(image.len() + 8, 0);
        if error == LoadError::Truncated {
            image.truncate(6 + name.len());
        }
        fails(&image, error);
    }
    fails(&[b'M', 6, 0, 31, 0, 0], LoadError::BadName);
    fails(
        &[b'M', 6, 0, 31, 50, 0, 0x02, b'x', 0],
        LoadError::Truncated,
    );

    loads(&constant(&[1]));
    loads(&constant(&[6, 0, 0]));
    loads(&constant(&[10, 0]));
    // The largest small integer, and one more.
    loads(&constant(&[
        7, 10, b'1', b'0', b'7', b'3', b'7', b'4', b'1', b'8', b'2', b'3',
    ]));
    loads(&constant(&[
        7, 10, b'1', b'0', b'7', b'3', b'7', b'4', b'1', b'8', b'2', b'4',
    ]));
    // A long text is read in pieces, which also check it.
    loads(&constant(&[&[7, 100][..], &[b'1'; 100]].concat()));
    for wrong in *b"x_ +" {
        let long = [&[7, 100][..], &[b'1'; 99], &[wrong]].concat();
        fails(&constant(&long), LoadError::BadConstant);
    }
    fails(&constant(&[7, 2, b'1', b'x']), LoadError::BadConstant);
    fails(&constant(&[7, 0]), LoadError::BadConstant);
    fails(&constant(&[11, 0]), LoadError::BadConstant);
    fails(&constant(&[0]), LoadError::NativeCode);
    fails(&constant(&[5, 1, 0xff, 0]), LoadError::NotUtf8);
    loads(&constant(&[8, 3, b'1', b'.', b'5']));
    fails(&constant(&[8, 2, b'1', b'x']), LoadError::BadConstant);
    fails(&constant(&[8, 0]), LoadError::BadConstant);
    let float = |len: u8| {
        [
            &[8, len, b'1', b'.'][..],
            &std::vec![b'0'; usize::from(len) - 2],
        ]
        .concat()
    };
    loads(&constant(&float(64)));
    fails(&constant(&float(65)), LoadError::BadConstant);
    fails(&constant(&[9, 2, b'1', b'j']), LoadError::Complex);
}

#[test]
fn nesting_has_a_limit() {
    let tuples = |depth: usize| {
        let mut nested = [10, 1].repeat(depth);
        nested.push(1);
        constant(&nested)
    };
    loads(&tuples(MAX_DEPTH - 1));
    fails(&tuples(MAX_DEPTH), LoadError::TooDeep);

    // Functions in functions, each `RETURN_VALUE` of `None`.
    let functions = |depth: usize| {
        let mut image = std::vec![b'M', 6, 0, 31, 1, 0, 0x02, b'f', 0];
        for _ in 0..depth {
            image.extend_from_slice(&[0x2c, 0x00, 0x02, 0x00, 0x51, 0x63, 1]);
        }
        image.extend_from_slice(&[0x28, 0x00, 0x02, 0x00, 0x51, 0x63]);
        image
    };
    loads(&functions(MAX_DEPTH));
    fails(&functions(MAX_DEPTH + 1), LoadError::TooDeep);
}

#[test]
fn preludes() {
    let none: &[u8] = &[0x51, 0x63];
    let function = |prelude: &[u8]| image(0, &[], &[prelude, none].concat());
    fails(&image(0, &[], &[0x08, 0x02, 0x01]), LoadError::BadPrelude);
    fails(&image(0, &[], &[0x08]), LoadError::Truncated);
    fails(&image(0, &[], &[0x08, 0x40, 0x01]), LoadError::Truncated);
    // A default parameter, but no positional one.
    fails(&function(&[0x88, 0x01, 0x02, 0x01]), LoadError::BadPrelude);
    // Three parameters in two slots.
    fails(
        &function(&[0x0b, 0x08, 0x01, 0x02, 0x02, 0x02]),
        LoadError::BadPrelude,
    );
    // Three cells in two slots.
    fails(
        &function(&[0x08, 0x83, 0x01, 0x01, 0x00, 0x00, 0x00]),
        LoadError::BadPrelude,
    );
    // A signature that does not end.
    fails(&function(&[0x80; 20]), LoadError::BadPrelude);
    // No name, a name that does not exist and a null name.
    fails(&function(&[0x08, 0x00]), LoadError::BadPrelude);
    fails(&function(&[0x08, 0x02, 0x07]), LoadError::BadIndex);
    let mut unnamed = std::vec![b'M', 6, 0, 31, 2, 0, 0x02, b'f', 0, 0x01];
    unnamed.extend_from_slice(&[0x28, 0x08, 0x02, 0x01, 0x51, 0x63]);
    fails(&unnamed, LoadError::BadName);
    // A parameter that the list of names does not reach.
    fails(&function(&[0x09, 0x02, 0x01]), LoadError::BadPrelude);
    fails(&function(&[0x09, 0x04, 0x01, 0x07]), LoadError::BadIndex);
    // Half a line number.
    fails(
        &function(&[0x08, 0x04, 0x01, 0x80]),
        LoadError::BadLineNumbers,
    );
    // A cell of local 1, then of local 2.
    loads(&function(&[0x08, 0x03, 0x01, 0x01]));
    fails(&function(&[0x08, 0x03, 0x01, 0x02]), LoadError::BadLocal);
    // Native code.
    fails(
        &[&ASSIGN[..16], &[0x09, 0x00]].concat(),
        LoadError::NativeCode,
    );
}

#[test]
fn instructions() {
    loads(&module(&[0x51, 0x63]));
    fails(&module(&[0x00, 0x63]), LoadError::BadOpcode);
    fails(&module(&[0x63, 0x11]), LoadError::Truncated);
    fails(&module(&[0x11, 0x03, 0x63]), LoadError::BadIndex);
    fails(&module(&[0x23, 0x00, 0x63]), LoadError::BadIndex);
    fails(&module(&[0x32, 0x00, 0x63]), LoadError::BadIndex);
    loads(&module(&[0xb1, 0x63]));
    fails(&module(&[0xb2, 0x63]), LoadError::BadLocal);
    fails(&module(&[0x24, 0x02, 0x63]), LoadError::BadLocal);
    fails(&module(&[0x2e, 0x04, 0x63]), LoadError::BadArgument);
    fails(&module(&[0x2f, 0x03, 0x63]), LoadError::BadArgument);
    fails(&module(&[0x67, 0x63]), LoadError::BadArgument);
    loads(&image(0, &[], &[0x88, 0x40, 0x02, 0x01, 0x67, 0x63]));
    fails(&module(&[0x51]), LoadError::RunsOffEnd);
    fails(&module(&[0x51, 0x43, 0x3d]), LoadError::RunsOffEnd);
    // To the start, into the middle of an instruction and behind the end.
    loads(&module(&[0x42, 0x3e]));
    fails(&module(&[0x11, 0x02, 0x42, 0x3d]), LoadError::BadJump);
    fails(&module(&[0x42, 0x40]), LoadError::BadJump);
    fails(&module(&[0x48, 0x05, 0x63]), LoadError::BadJump);
    fails(&module(&[0x42, 0x3d]), LoadError::BadNumber);
}

#[test]
fn jumps_of_a_long_function() {
    // Instructions of 3 bytes, so that they start in every place of a word.
    let mut bytecode = [0x11, 0x80, 0x02].repeat(100);
    let end = bytecode.len();
    // JUMP back to the instruction at `target`.
    let jump = |bytecode: &mut Vec<u8>, target: usize| {
        let offset = 0x4000 + target - (end + 3);
        bytecode.extend_from_slice(&[0x42, 0x80 | (offset & 0x7f) as u8, (offset >> 7) as u8]);
    };
    for target in [0, 33, 297, end] {
        let mut code = bytecode.clone();
        jump(&mut code, target);
        loads(&module(&code));
    }
    jump(&mut bytecode, 32);
    fails(&module(&bytecode), LoadError::BadJump);
}

#[test]
fn every_shortened_or_changed_image_ends_in_an_answer() {
    let mut words = std::vec![0; 16 * 1024];
    let mut load = |image: &[u8]| Vm::new(&mut words).load(image).1;
    for len in 0..FUNCTION.len() {
        assert!(
            matches!(load(&FUNCTION[..len]), Load::Failed(_)),
            "{len} bytes"
        );
    }
    for at in 0..FUNCTION.len() {
        for byte in [0x00, 0x01, 0x02, 0x3f, 0x40, 0x7f, 0x80, 0xff] {
            let mut image = FUNCTION.to_vec();
            image[at] = byte;
            assert!(!matches!(load(&image), Load::More));
        }
    }
}

#[test]
fn line_numbers_of_two_bytes() {
    // One entry: after 0 bytes, 300 lines further, 0x100 of them from the
    // first byte.
    let image = image(0, &[], &[0x08, 0x06, 0x01, 0x90, 0x2c, 0x51, 0x63]);
    let mut words = std::vec![0; 8192];
    let mut vm = Vm::new(&mut words);
    let code = vm.code(&image);
    assert_eq!(code.source_line(&vm.heap, 0), Ok(301));
    assert_eq!(code.source_line(&vm.heap, 1), Ok(301));
}

#[test]
fn a_large_prelude() {
    // n_state 20, 2 handlers, `*args` and `**kwargs`, 1 positional and 2
    // keyword-only parameters, 70 bytes of names and line numbers.
    let mut function = std::vec![0x99, 0x92, 0xc8, 0x40, 0x8c, 0x02];
    // Its name, then those of the parameters.
    function.extend_from_slice(&[0x01, 0x02, 0x02, 0x02]);
    // 66 times one line further.
    function.extend_from_slice(&[0x20; 66]);
    function.extend_from_slice(&[0x51, 0x63]);
    let image = image(0, &[], &function);
    let mut words = std::vec![0; 8192];
    let mut vm = Vm::new(&mut words);
    let code = vm.code(&image);
    assert_eq!(
        code.prelude,
        code::Prelude {
            n_state: 20,
            n_exc_stack: 2,
            scope_flags: code::VARARGS | code::VARKEYWORDS,
            n_pos_args: 1,
            n_kwonly_args: 2,
            n_def_pos_args: 0,
        }
    );
    for n in 0..3 {
        let name = code.parameter(&vm.heap, n).unwrap();
        assert_eq!(vm.text(name), b"x");
    }
    assert_eq!(code.source_line(&vm.heap, 0), Ok(67));
    assert_eq!(code.bytecode(&vm.heap).unwrap(), &[0x51, 0x63]);
}

#[test]
fn scope_flags_above_15() {
    // Flag 16 is in the fifth byte after the first.
    let function = [0x88, 0x80, 0x80, 0x80, 0x80, 0x40, 0x02, 0x01, 0x51, 0x63];
    fails(&image(0, &[], &function), LoadError::BadPrelude);
}

#[test]
fn the_null_name_as_an_operand() {
    // The names `f` and number 0; a function `f` that loads the latter.
    #[rustfmt::skip]
    let image = [
        b'M', 6, 0, 31, 2, 0,
        0x02, b'f', 0,
        0x01,
        0x30, 0x08, 0x02, 0x00, 0x11, 0x01, 0x63,
    ];
    fails(&image, LoadError::BadIndex);
}

/// An integer constant beyond the cap: by the length of its text, and by its
/// number when the text is just short enough to be read. 2^262144 has 78,914
/// decimal digits.
#[test]
fn an_integer_constant_beyond_the_cap_is_refused() {
    for digits in [80_000, 78_914] {
        let mut text = std::vec![7];
        uint(&mut text, digits);
        text.resize(text.len() + digits, b'9');
        let mut words = std::vec![0; 1 << 17];
        let found = Vm::new(&mut words).load(&constant(&text)).1;
        assert_eq!(found, Load::Failed(LoadError::BadConstant), "{digits}");
    }
}
