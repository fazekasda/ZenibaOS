//! Handles, run by Python code. The
//! module is written with the macro, as the modules of the badge are.

extern crate std;

use core::any::Any;
use core::num::NonZeroU64;
use std::string::String;
use std::vec::Vec;

use super::testing::*;
use super::*;
use crate::module::{ModuleList, Modules};
use crate::opcode::*;
use crate::ops::BinaryOp;

/// The owner's host: the numbers that it gave, the ones that were closed, the
/// handles.
#[derive(Default)]
struct Board {
    written: Vec<u8>,
    opened: u64,
    closed: Vec<(u16, u64)>,
}

impl Board {
    fn open(&mut self) -> Result<NonZeroU64, Error> {
        self.opened += 1;
        NonZeroU64::new(self.opened).ok_or(Error::IntOverflow)
    }
}

impl Host for Board {
    fn write(&mut self, bytes: &[u8]) {
        self.written.extend_from_slice(bytes);
    }

    fn close_handle(&mut self, kind: u16, number: NonZeroU64) {
        self.closed.push((kind, number.get()));
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

#[zeniba_macros::py_module(name = "micropython")]
mod sample {
    use super::Board;
    use crate::Fault;
    use crate::bind::Py;
    use crate::handle::NewHandle;

    #[py_class(kind = 1, name = "file")]
    pub struct File;

    /// A second type of handles.
    #[py_class(kind = 2, name = "map")]
    pub struct Other;

    #[py_fn]
    pub fn open(mut py: Py) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())
    }

    #[py_fn]
    pub fn start(mut py: Py) -> Result<NewHandle<Other>, Fault> {
        let handle = py.new_handle::<Other>()?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())
    }
}

static MODULES: ModuleList = ModuleList::new(&[&sample::MODULE]);

/// The host after `drive` has had the VM with the program.
fn board(
    arena: usize,
    image: &[u8],
    drive: impl FnOnce(&mut Vm<'_>, &mut dyn FnMut(&mut Vm<'_>) -> Status),
) -> Board {
    let mut memory = std::vec![0; arena];
    let mut stack = std::vec![Value::NULL; 256];
    let mut frames = std::vec![Frame::EMPTY; 16];
    let mut board = Board::default();
    let mut vm = Vm::new(&mut memory, &mut stack, &mut frames, &mut board).unwrap();
    vm.modules = Modules::new(&MODULES);
    vm.start(image).unwrap();
    drive(&mut vm, &mut |vm| {
        for _ in 0..1_000_000 {
            let status = vm.run(1000);
            if status != Status::Spent {
                return status;
            }
        }
        panic!("the program does not end");
    });
    board
}

/// Runs a program that does not wait.
fn ran(arena: usize, image: &[u8], status: Status) -> (Board, Option<Error>) {
    let mut error = None;
    let board = board(arena, image, |vm, run| {
        assert_eq!(run(vm), status, "{:?}", vm.error());
        error = vm.error();
    });
    (board, error)
}

/// `import micropython` and then `code`.
fn imported(image: &mut Image) -> Asm {
    let micropython = image.name("micropython");
    Asm::default()
        .small(0)
        .op(LOAD_CONST_NONE)
        .with(IMPORT_NAME, micropython)
        .with(STORE_NAME, micropython)
}

/// Pushes `micropython.name()`.
fn made(image: &mut Image, code: Asm, name: &str) -> Asm {
    let [micropython, name] = ["micropython", name].map(|name| image.name(name));
    code.with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, name)
        .with(CALL_METHOD, 0)
}

/// `with micropython.open() as f:` around the `body`.
fn with_file(image: &mut Image, body: impl FnOnce(&mut Image, Asm) -> Asm) -> Vec<u8> {
    let f = image.name("f");
    let code = imported(image);
    let code = made(image, code, "open")
        .forward(SETUP_WITH, 0)
        .with(STORE_NAME, f);
    let code = body(image, code)
        .op(LOAD_CONST_NONE)
        .label(0)
        .op(WITH_CLEANUP)
        .op(END_FINALLY);
    image.build(module_with_handlers(code.end()))
}

#[test]
fn a_with_closes_its_handle() {
    let mut image = Image::new();
    let image_bytes = with_file(&mut image, |_, code| code);
    let (board, _) = ran(8 * 1024, &image_bytes, Status::Finished);
    assert_eq!(board.closed, [(1, 1)]);
}

#[test]
fn a_with_closes_its_handle_when_the_body_raises() {
    let mut image = Image::new();
    let image_bytes = with_file(&mut image, |image, code| {
        let value_error = image.name("ValueError");
        code.with(LOAD_NAME, value_error)
            .with(CALL_FUNCTION, 0)
            .op(RAISE_OBJ)
    });
    let (board, _) = ran(8 * 1024, &image_bytes, Status::Failed);
    assert_eq!(board.closed, [(1, 1)]);
}

#[test]
fn a_close_in_the_body_is_the_only_one() {
    let mut image = Image::new();
    let image_bytes = with_file(&mut image, |image, code| {
        let [f, close] = ["f", "close"].map(|name| image.name(name));
        code.with(LOAD_NAME, f)
            .with(LOAD_METHOD, close)
            .with(CALL_METHOD, 0)
            .op(POP_TOP)
    });
    let (board, _) = ran(8 * 1024, &image_bytes, Status::Finished);
    assert_eq!(board.closed, [(1, 1)]);
}

#[test]
fn a_handle_has_a_repr_and_a_str() {
    let mut image = Image::new();
    let [print, repr, str] = ["print", "repr", "str"].map(|name| image.name(name));
    let mut code = imported(&mut image);
    for how in [repr, str] {
        code = code.with(LOAD_NAME, print).with(LOAD_NAME, how);
        code = made(&mut image, code, "open")
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
    }
    let image = image.build(Image::module(8, code.end()));
    let (board, _) = ran(8 * 1024, &image, Status::Finished);
    assert_eq!(
        String::from_utf8(board.written).unwrap(),
        "<file>\n<file>\n"
    );
}

/// The method taken from the type refuses a handle of another type.
#[test]
fn a_method_of_a_type_refuses_another_handle() {
    for method in ["close", "__enter__", "__exit__"] {
        let mut image = Image::new();
        let [micropython, file, method] =
            ["micropython", "file", method].map(|name| image.name(name));
        let code = imported(&mut image)
            .with(LOAD_NAME, micropython)
            .with(LOAD_ATTR, file)
            .with(LOAD_ATTR, method);
        let code = made(&mut image, code, "start")
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
        let image = image.build(Image::module(8, code.end()));
        let (board, error) = ran(8 * 1024, &image, Status::Failed);
        assert_eq!(error, Some(Error::WrongArgumentType));
        assert_eq!(board.closed, []);
    }
}

/// Handles that nothing refers to are closed by collections, and a step that
/// runs again after one opens nothing twice.
///
/// ```python
/// n = 1000
/// while n:
///     micropython.open()
///     n -= 1
/// ```
#[test]
fn collections_close_dead_handles() {
    let mut image = Image::new();
    let n = image.name("n");
    let code = imported(&mut image).int(1000).with(STORE_NAME, n).label(0);
    let code = made(&mut image, code, "open")
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    let image = image.build(Image::module(8, code.end()));
    let (board, _) = ran(4 * 1024, &image, Status::Finished);
    assert_eq!(board.opened, 1000);
    assert!(!board.closed.is_empty());
    let mut numbers: Vec<_> = board.closed.iter().map(|c| c.1).collect();
    numbers.sort_unstable();
    numbers.dedup();
    assert_eq!(numbers.len(), board.closed.len());
}

#[test]
fn a_type_of_handles_cannot_be_called() {
    let mut image = Image::new();
    let [micropython, file] = ["micropython", "file"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, file)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let (_, error) = ran(8 * 1024, &image, Status::Failed);
    assert!(matches!(error, Some(Error::CannotCreate(_))));
}

fn module_with_handlers(code: Asm) -> Func {
    Func {
        n_exc_stack: 2,
        ..Image::module(16, code)
    }
}
