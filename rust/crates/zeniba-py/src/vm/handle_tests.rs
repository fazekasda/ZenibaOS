//! Handles, functions that wait and kept functions, run by Python code. The
//! module is written with the macro, as the modules of the badge are.

extern crate std;

use core::any::Any;
use core::cell::Cell;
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
    /// Added to the numbers that are given.
    base: u64,
    /// How often the parts of the large wait have run.
    starts: Cell<u32>,
    finishes: Cell<u32>,
}

impl Board {
    fn open(&mut self) -> Result<NonZeroU64, Error> {
        self.opened += 1;
        NonZeroU64::new(self.base + self.opened).ok_or(Error::IntOverflow)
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
    use crate::bind::{Callable, Count, NewBytes, Py, Str, Waits, Writable};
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
    #[py_fn(name = "slice")]
    pub fn share(mut py: Py) -> Result<Value, Fault> {
        let handle = py.new_handle::<File>()?;
        let view = py.shared_view(&handle, 5)?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())?;
        Ok(view)
    }

    /// Memory that nothing holds afterwards.
    #[py_fn(name = "sum")]
    pub fn garbage(mut py: Py) -> Result<Value, Fault> {
        py.zeroed_bytes(24_000)?;
        Ok(Value::NONE)
    }

    /// Both parts need a collection when [`garbage`] ran before.
    #[py_fn(name = "stop", finish = large_done)]
    pub fn large(mut py: Py) -> Result<Waits<(NewBytes,)>, Fault> {
        let tries = &py.ask_as::<Board>()?.starts;
        tries.set(tries.get() + 1);
        let kept = py.zeroed_bytes(12_000)?;
        py.zeroed_bytes(10_000)?;
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (kept,)))
    }

    #[py_finish]
    pub fn large_done(mut py: Py, outcome: Value, _kept: NewBytes) -> Result<Value, Fault> {
        let tries = &py.ask_as::<Board>()?.finishes;
        tries.set(tries.get() + 1);
        py.zeroed_bytes(12_000)?;
        Ok(outcome)
    }

    /// Keeps a `str` and a `bytearray`, and fills the second with the first
    /// byte of the first.
    #[py_fn(name = "send", finish = fill_done)]
    pub fn fill(py: Py, text: Str, into: Writable) -> Result<Waits<(Str, Writable)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (text, into)))
    }

    #[py_finish]
    pub fn fill_done(
        mut py: Py,
        _outcome: Value,
        text: Str,
        into: Writable,
    ) -> Result<Count, Fault> {
        py.zeroed_bytes(12_000)?;
        let byte = py.str(text)?.bytes().next().unwrap_or_default();
        let (_, target) = py.commit_into::<Board>(into)?;
        target.fill(byte);
        Ok(Count(target.len()))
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
    #[py_fn(name = "set")]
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
/// micropython.set(g)
/// f.read()
/// ```
/// The kept function closes the handle while the program waits for it: the
/// call raises `OSError`.
#[test]
fn a_kept_function_can_close_a_handle_that_is_waited_for() {
    let mut image = Image::new();
    let [f, g, close, set, read, micropython] =
        ["f", "g", "close", "set", "read", "micropython"].map(|name| image.name(name));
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
        .with(LOAD_METHOD, set)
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
/// micropython.set(g)
/// micropython.open().read()
/// ```
/// Without a free frame the call stays pending, and the owner sees it.
#[test]
fn a_call_without_room_stays_pending() {
    let mut image = Image::new();
    let [g, set, read, micropython] =
        ["g", "set", "read", "micropython"].map(|name| image.name(name));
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
        .with(LOAD_METHOD, set)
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

/// `v = micropython.slice()`, maybe `v = None`, then enough dead handles for
/// collections, then maybe `print(bytes(v))`.
fn shared_view(dropped: bool) -> Board {
    let mut image = Image::new();
    let [v, n, slice, micropython, print, bytes] =
        ["v", "n", "slice", "micropython", "print", "bytes"].map(|name| image.name(name));
    let mut code = imported(&mut image)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, slice)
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

/// `print(micropython.open().read())`, as above.
fn reading(image: &mut Image) -> Vec<u8> {
    let [print, read] = ["print", "read"].map(|name| image.name(name));
    let code = imported(image).with(LOAD_NAME, print);
    let code = made(image, code, "open")
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    image.build(Image::module(8, code.end()))
}

#[test]
fn a_raise_ends_a_wait() {
    let image = reading(&mut Image::new());
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        // The host sees that it has to cancel.
        assert!(!vm.waits_for(1));
        assert!(!vm.deliver(1, Value::NONE));
        assert_eq!(run(vm), Status::Failed);
        let interrupt = Error::Raised(object::KEYBOARD_INTERRUPT);
        assert_eq!(vm.error(), Some(interrupt));
    });
    assert!(board.written.is_empty());
}

/// The result is there, so the second part runs. The program has no jump behind
/// it, so it ends before the exception is taken.
#[test]
fn a_raise_after_the_result_leaves_it() {
    let image = reading(&mut Image::new());
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, Value::int(5).unwrap()));
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert!(!vm.waits_for(1));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.written, b"5\n");
}

/// ```python
/// micropython.sum()
/// micropython.stop()
/// ```
/// Each part runs out of memory once and runs again, and the host starts one
/// operation.
#[test]
fn both_parts_of_a_wait_run_again_after_a_collection() {
    let mut image = Image::new();
    let code = imported(&mut image);
    let code = made(&mut image, code, "sum").op(POP_TOP);
    let code = made(&mut image, code, "stop").op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, Value::NONE));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.starts.get(), 2);
    assert_eq!(board.finishes.get(), 2);
    assert_eq!(board.started, 1);
}

/// ```python
/// b = bytearray(3)
/// micropython.sum()
/// micropython.send("a" + "b", b)
/// print(b)
/// ```
/// Only the frame of the wait holds the new `str`, over a collection.
#[test]
fn a_str_and_a_bytearray_are_kept_over_a_wait() {
    let mut image = Image::new();
    let [b, a, second, bytearray, print, micropython, send] =
        ["b", "a", "bc", "bytearray", "print", "micropython", "send"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, bytearray)
        .small(3)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, b);
    let code = made(&mut image, code, "sum")
        .op(POP_TOP)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, send)
        .with(LOAD_CONST_STRING, a)
        .with(LOAD_CONST_STRING, second)
        .binary(BinaryOp::Add)
        .with(LOAD_NAME, b)
        .with(CALL_METHOD, 2)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, b)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, Value::NONE));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.written, b"bytearray(b'aaa')\n");
}

#[test]
fn a_number_above_32_bits_comes_back_whole() {
    let mut image = Image::new();
    let image_bytes = with_file(&mut image, |_, code| code);
    let board = board(8 * 1024, &image_bytes, |vm, run| {
        let host = vm.host.as_any().downcast_mut::<Board>().unwrap();
        host.base = 1 << 40;
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.closed, [(1, (1 << 40) + 1)]);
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
