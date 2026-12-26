//! Handles, functions that wait and kept functions, run by Python code. The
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
/// operations that it started and the functions that it keeps.
#[derive(Default)]
struct Board {
    written: Vec<u8>,
    opened: u64,
    closed: Vec<(u16, u64)>,
    started: u32,
    kept: Vec<u32>,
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

    fn read_shared(
        &mut self,
        _: u16,
        _: NonZeroU64,
        offset: usize,
        into: &mut [u8],
    ) -> Option<usize> {
        let rest = b"hello".get(offset..)?;
        let count = rest.len().min(into.len());
        into.get_mut(..count)?.copy_from_slice(rest.get(..count)?);
        Some(count)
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
    use crate::Value;
    use crate::bind::{Callable, Count, Py, Waits};
    use crate::handle::{Handle, NewHandle};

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

    /// A view of the shared buffer of this handle.
    #[py_method(File, name = "write")]
    pub fn file_view(mut py: Py, this: Handle<File>) -> Result<Value, Fault> {
        py.shared_view(&this, 5)
    }

    /// A view of the shared buffer of a new handle, which nothing else holds.
    #[py_fn(name = "send")]
    pub fn share(mut py: Py) -> Result<Value, Fault> {
        let handle = py.new_handle::<File>()?;
        let view = py.shared_view(&handle, 5)?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())?;
        Ok(view)
    }

    #[py_method(File, name = "read", finish = read_done)]
    pub fn file_read(py: Py, this: Handle<File>) -> Result<Waits<(Handle<File>,)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (this,)))
    }

    #[py_finish]
    pub fn read_done(_py: Py, outcome: Value, _this: Handle<File>) -> Value {
        outcome
    }

    /// Keeps a function for the host, which gets its number.
    #[py_fn(name = "stop")]
    pub fn keep(py: Py, function: Callable) -> Result<Count, Fault> {
        let (host, number) = py.commit_callback::<Board>(function)?;
        host.kept.push(number);
        Ok(Count(number as usize))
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
    for method in ["read", "close", "__enter__"] {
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

/// ```python
/// print(micropython.open().read())
/// ```
/// Nothing but the frame of the wait holds the handle.
#[test]
fn a_function_that_waits_gives_the_outcome() {
    let mut image = Image::new();
    let [print, read] = ["print", "read"].map(|name| image.name(name));
    let code = imported(&mut image).with(LOAD_NAME, print);
    let code = made(&mut image, code, "open")
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.waits_for(1));
        assert!(vm.deliver(1, Value::int(5).unwrap()));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.written, b"5\n");
}

/// ```python
/// f = micropython.open()
/// def g():
///     f.close()
/// micropython.stop(g)
/// f.read()
/// ```
/// The kept function closes the handle while the program waits for it: the
/// call raises `OSError`.
#[test]
fn a_kept_function_can_close_a_handle_that_is_waited_for() {
    let mut image = Image::new();
    let [f, g, close, stop, read, micropython] =
        ["f", "g", "close", "stop", "read", "micropython"].map(|name| image.name(name));
    let child = Func {
        name: g,
        n_state: 8,
        code: Asm::default()
            .with(LOAD_GLOBAL, f)
            .with(LOAD_METHOD, close)
            .with(CALL_METHOD, 0)
            .op(POP_TOP)
            .end(),
        ..Func::default()
    };
    let code = imported(&mut image);
    let code = made(&mut image, code, "open")
        .with(STORE_NAME, f)
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, g)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, stop)
        .with(LOAD_NAME, g)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, f)
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let mut module = Image::module(8, code.end());
    module.children = std::vec![child];
    let image = image.build(module);
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        // The first number of the first place.
        let function = vm.callback(16).unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(!vm.call_pending());
        assert!(vm.release_callback(16));
        assert!(vm.callback(16).is_none());
        assert!(vm.deliver(1, Value::NONE));
        assert_eq!(run(vm), Status::Failed);
        assert_eq!(vm.error(), Some(Error::Raised(object::OS_ERROR)));
    });
    assert_eq!(board.kept, [16]);
    assert_eq!(board.closed, [(1, 1)]);
}

/// ```python
/// def g():
///     pass
/// micropython.stop(g)
/// micropython.open().read()
/// ```
/// Without a free frame the call stays pending, and the owner sees it.
#[test]
fn a_call_without_room_stays_pending() {
    let mut image = Image::new();
    let [g, stop, read, micropython] =
        ["g", "stop", "read", "micropython"].map(|name| image.name(name));
    let child = Func {
        name: g,
        n_state: 8,
        code: Asm::default().end(),
        ..Func::default()
    };
    let code = imported(&mut image)
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, g)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, stop)
        .with(LOAD_NAME, g)
        .with(CALL_METHOD, 1)
        .op(POP_TOP);
    let code = made(&mut image, code, "open")
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let mut module = Image::module(8, code.end());
    module.children = std::vec![child];
    let image = image.build(module);
    board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(!vm.call_pending());
        // The frames of the module and of the wait are all that are left.
        let frames = core::mem::take(&mut vm.frames);
        vm.frames = &mut frames[..2];
        let function = vm.callback(16).unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.call_pending());
    });
}

/// `v = micropython.send()`, maybe `v = None`, then enough dead handles for
/// collections, then maybe `print(bytes(v))`.
fn shared_view(dropped: bool) -> Board {
    let mut image = Image::new();
    let [v, n, send, micropython, print, bytes] =
        ["v", "n", "send", "micropython", "print", "bytes"].map(|name| image.name(name));
    let mut code = imported(&mut image)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, send)
        .with(CALL_METHOD, 0)
        .with(STORE_NAME, v);
    if dropped {
        code = code.op(LOAD_CONST_NONE).with(STORE_NAME, v);
    }
    let code = code.int(3000).with(STORE_NAME, n).label(0);
    let mut code = made(&mut image, code, "open")
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    if !dropped {
        code = code
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, bytes)
            .with(LOAD_NAME, v)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
    }
    let image = image.build(Image::module(8, code.end()));
    ran(8 * 1024, &image, Status::Finished).0
}

#[test]
fn a_view_keeps_its_handle_alive() {
    let board = shared_view(false);
    assert!(board.closed.iter().all(|closed| closed.1 != 1));
    assert_eq!(board.written, b"b'hello'\n");
    let board = shared_view(true);
    assert!(board.closed.contains(&(1, 1)));
}

/// ```python
/// f = micropython.open()
/// v = f.write()
/// f.close()
/// bytes(v)
/// ```
#[test]
fn a_view_of_a_closed_handle_is_gone() {
    let mut image = Image::new();
    let [f, v, close, write, bytes] =
        ["f", "v", "close", "write", "bytes"].map(|name| image.name(name));
    let code = imported(&mut image);
    let code = made(&mut image, code, "open")
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f)
        .with(LOAD_METHOD, write)
        .with(CALL_METHOD, 0)
        .with(STORE_NAME, v)
        .with(LOAD_NAME, f)
        .with(LOAD_METHOD, close)
        .with(CALL_METHOD, 0)
        .op(POP_TOP)
        .with(LOAD_NAME, bytes)
        .with(LOAD_NAME, v)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let (board, error) = ran(8 * 1024, &image, Status::Failed);
    assert_eq!(error, Some(Error::StaleShared));
    assert_eq!(board.closed, [(1, 1)]);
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
