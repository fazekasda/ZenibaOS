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
use crate::compile::parser::Input;
use crate::handle::Handle;
use crate::module::ModuleList;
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
    /// The number of the one handler.
    handler: Option<u32>,
    /// The handle that a wrong `__next__` keeps for every later one.
    stash: Option<Handle<sample::Wrong>>,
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

#[zeniba_macros::py_module(name = "sample")]
mod sample {
    use super::Board;
    use crate::Error;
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

    /// The other type is an iterator.
    #[py_method(Other, name = "__next__", finish = next_done)]
    pub fn map_next(py: Py, this: Handle<Other>) -> Result<Waits<(Handle<Other>,)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (this,)))
    }

    #[py_finish]
    pub fn next_done(_py: Py, outcome: Value, _this: Handle<Other>) -> Option<Value> {
        (outcome != Value::NONE).then_some(outcome)
    }

    /// A second iterator, whose second part can raise, and whose two parts
    /// take much memory.
    #[py_class(kind = 3, name = "zip")]
    pub struct Third;

    #[py_fn(name = "filter")]
    pub fn third(mut py: Py) -> Result<NewHandle<Third>, Fault> {
        let handle = py.new_handle::<Third>()?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())
    }

    #[py_method(Third, name = "__next__", finish = third_done)]
    pub fn third_next(mut py: Py, this: Handle<Third>) -> Result<Waits<(Handle<Third>,)>, Fault> {
        let tries = &py.ask_as::<Board>()?.starts;
        tries.set(tries.get() + 1);
        py.zeroed_bytes(12_000)?;
        py.zeroed_bytes(10_000)?;
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (this,)))
    }

    #[py_finish]
    pub fn third_done(
        mut py: Py,
        outcome: Value,
        _this: Handle<Third>,
    ) -> Result<Option<Value>, Fault> {
        let tries = &py.ask_as::<Board>()?.finishes;
        tries.set(tries.get() + 1);
        py.zeroed_bytes(12_000)?;
        Ok((outcome != Value::NONE).then_some(outcome))
    }

    /// A mistake of a module: `__next__` keeps another handle.
    #[py_class(kind = 4, name = "list")]
    pub struct Wrong;

    #[py_fn(name = "tuple")]
    pub fn wrong(mut py: Py) -> Result<NewHandle<Wrong>, Fault> {
        let handle = py.new_handle::<Wrong>()?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())
    }

    #[py_method(Wrong, name = "__next__", finish = wrong_done)]
    pub fn wrong_next(py: Py, this: Handle<Wrong>) -> Result<Waits<(Handle<Wrong>,)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        let kept = *host.stash.get_or_insert(this);
        Ok(Waits::new(host.started, (kept,)))
    }

    #[py_finish]
    pub fn wrong_done(_py: Py, outcome: Value, _this: Handle<Wrong>) -> Option<Value> {
        Some(outcome)
    }

    /// A wait and an iterator whose second parts take an `int`.
    #[py_method(File, name = "readinto", finish = count_done)]
    pub fn count(py: Py, this: Handle<File>) -> Result<Waits<(Handle<File>,)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (this,)))
    }

    #[py_finish]
    pub fn count_done(_py: Py, outcome: i32, _this: Handle<File>) -> Option<Value> {
        Value::int(outcome)
    }

    #[py_class(kind = 5, name = "dict")]
    pub struct Numbers;

    #[py_fn(name = "bool")]
    pub fn numbers(mut py: Py) -> Result<NewHandle<Numbers>, Fault> {
        let handle = py.new_handle::<Numbers>()?;
        py.commit_open(handle, (), |host: &mut Board, ()| host.open())
    }

    #[py_method(Numbers, name = "__next__", finish = number_done)]
    pub fn number_next(py: Py, this: Handle<Numbers>) -> Result<Waits<(Handle<Numbers>,)>, Fault> {
        let host = py.commit::<Board>()?;
        host.started += 1;
        Ok(Waits::new(host.started, (this,)))
    }

    #[py_finish]
    pub fn number_done(_py: Py, outcome: i32, _this: Handle<Numbers>) -> Option<Value> {
        Value::int(outcome)
    }

    /// No iterator: a function may have this name.
    #[py_fn(name = "__next__")]
    pub fn lone_next() -> Option<i32> {
        None
    }

    /// Keeps a function for the host, which gets its number.
    #[py_fn(name = "set")]
    pub fn keep(
        py: Py,
        function: Callable,
        #[py(default = false)] refuse: bool,
    ) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut Board, number, ()| {
            if refuse {
                return Err(Error::IntOverflow);
            }
            host.kept.push(number);
            Ok(None)
        })
    }

    /// Keeps the one handler of the host in place of the one before.
    #[py_fn(name = "split")]
    pub fn handler(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut Board, number, ()| {
            Ok(host.handler.replace(number))
        })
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
    vm.modules.give(&MODULES);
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

/// `import sample` and then `code`.
fn imported(image: &mut Image) -> Asm {
    let sample = image.name("sample");
    Asm::default()
        .small(0)
        .op(LOAD_CONST_NONE)
        .with(IMPORT_NAME, sample)
        .with(STORE_NAME, sample)
}

/// Pushes `sample.name()`.
fn made(image: &mut Image, code: Asm, name: &str) -> Asm {
    let [sample, name] = ["sample", name].map(|name| image.name(name));
    code.with(LOAD_NAME, sample)
        .with(LOAD_METHOD, name)
        .with(CALL_METHOD, 0)
}

/// `with sample.open() as f:` around the `body`.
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
        let [sample, file, method] = ["sample", "file", method].map(|name| image.name(name));
        let code = imported(&mut image)
            .with(LOAD_NAME, sample)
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
///     sample.open()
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
/// print(sample.open().read())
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
/// f = sample.open()
/// def g():
///     f.close()
/// sample.set(g)
/// f.read()
/// ```
/// The kept function closes the handle while the program waits for it: the
/// call raises `OSError`.
#[test]
fn a_kept_function_can_close_a_handle_that_is_waited_for() {
    let mut image = Image::new();
    let [f, g, close, set, read, sample] =
        ["f", "g", "close", "set", "read", "sample"].map(|name| image.name(name));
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
        .with(LOAD_NAME, sample)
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
/// sample.set(g)
/// sample.open().read()
/// ```
/// Without a free frame the call stays pending, and the owner sees it.
#[test]
fn a_call_without_room_stays_pending() {
    let mut image = Image::new();
    let [g, set, read, sample] = ["g", "set", "read", "sample"].map(|name| image.name(name));
    let child = Func {
        name: g,
        n_state: 8,
        code: Asm::default().end(),
        ..Func::default()
    };
    let code = imported(&mut image)
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, g)
        .with(LOAD_NAME, sample)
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

/// What the program does with the view `v` before the collections.
#[derive(Clone, Copy, PartialEq)]
enum View {
    Held,
    /// `v = None`
    Dropped,
    /// `v = v[1:4]`
    Sliced,
    /// `v = memoryview(v)`
    Viewed,
}

/// `v = sample.slice()`, then `how`, then enough dead handles for
/// collections, then `print(bytes(v))` when there is a view.
fn shared_view(how: View) -> Board {
    let mut image = Image::new();
    let [v, n, slice, sample, print, bytes, memoryview] =
        ["v", "n", "slice", "sample", "print", "bytes", "memoryview"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, slice)
        .with(CALL_METHOD, 0)
        .with(STORE_NAME, v);
    let code = match how {
        View::Held => code,
        View::Dropped => code.op(LOAD_CONST_NONE).with(STORE_NAME, v),
        View::Sliced => code
            .with(LOAD_NAME, v)
            .small(1)
            .small(4)
            .with(BUILD_SLICE, 2)
            .op(LOAD_SUBSCR)
            .with(STORE_NAME, v),
        View::Viewed => code
            .with(LOAD_NAME, memoryview)
            .with(LOAD_NAME, v)
            .with(CALL_FUNCTION, 1)
            .with(STORE_NAME, v),
    };
    let code = code.int(3000).with(STORE_NAME, n).label(0);
    let mut code = made(&mut image, code, "open")
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    if how != View::Dropped {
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
    for (how, printed) in [
        (View::Held, "b'hello'\n"),
        (View::Sliced, "b'ell'\n"),
        (View::Viewed, "b'hello'\n"),
    ] {
        let board = shared_view(how);
        assert!(board.closed.iter().all(|closed| closed.1 != 1));
        assert_eq!(board.written, printed.as_bytes());
    }
    let board = shared_view(View::Dropped);
    assert!(board.closed.contains(&(1, 1)));
}

/// ```python
/// sample.set(<a function that prints 1>)
/// n = 3000
/// while n:
///     sample.open()
///     n -= 1
/// sample.open().read()
/// ```
/// Only the table holds the function, over many collections.
#[test]
fn a_function_that_only_the_table_holds_stays() {
    let mut image = Image::new();
    let [g, n, set, read, sample, print] =
        ["g", "n", "set", "read", "sample", "print"].map(|name| image.name(name));
    let child = Func {
        name: g,
        n_state: 8,
        code: Asm::default()
            .with(LOAD_GLOBAL, print)
            .small(1)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .end(),
        ..Func::default()
    };
    let code = imported(&mut image)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, set)
        .with(MAKE_FUNCTION, 0)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .int(3000)
        .with(STORE_NAME, n)
        .label(0);
    let code = made(&mut image, code, "open")
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    let code = made(&mut image, code, "open")
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let mut module = Image::module(8, code.end());
    module.children = std::vec![child];
    let image = image.build(module);
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        let function = vm.callback(16).unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, Value::NONE));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(board.written, b"1\n");
}

/// `sample.set(1)`
#[test]
fn a_value_that_cannot_be_called_is_not_kept() {
    let mut image = Image::new();
    let [set, sample] = ["set", "sample"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, set)
        .small(1)
        .with(CALL_METHOD, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let (board, error) = ran(8 * 1024, &image, Status::Failed);
    assert!(matches!(error, Some(Error::NotCallable(_))), "{error:?}");
    assert!(board.kept.is_empty());
}

/// ```python
/// n = 17
/// while n:
///     sample.set(print)
///     n -= 1
/// ```
#[test]
fn the_table_refuses_the_seventeenth_function() {
    let mut image = Image::new();
    let [n, set, sample, print] = ["n", "set", "sample", "print"].map(|name| image.name(name));
    let code = imported(&mut image)
        .small(17)
        .with(STORE_NAME, n)
        .label(0)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, set)
        .with(LOAD_NAME, print)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    let image = image.build(Image::module(8, code.end()));
    let (board, error) = ran(8 * 1024, &image, Status::Failed);
    assert_eq!(error, Some(Error::Raised(object::RUNTIME_ERROR)));
    assert_eq!(board.kept.len(), 16);
}

/// `sample.set(print, True)`
#[test]
fn a_refused_function_leaves_its_place_free() {
    let mut image = Image::new();
    let [set, sample, print] = ["set", "sample", "print"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, set)
        .with(LOAD_NAME, print)
        .op(LOAD_CONST_TRUE)
        .with(CALL_METHOD, 2)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Failed);
        assert_eq!(vm.error(), Some(Error::IntOverflow));
        assert_eq!(vm.callbacks.roots().count(), 0);
    });
}

/// ```python
/// sample.split(print)
/// sample.split(print)
/// sample.open().read()
/// ```
#[test]
fn a_new_handler_takes_the_place_of_the_old_one() {
    let mut image = Image::new();
    let [split, read, sample, print] =
        ["split", "read", "sample", "print"].map(|name| image.name(name));
    let mut code = imported(&mut image);
    for _ in 0..2 {
        code = code
            .with(LOAD_NAME, sample)
            .with(LOAD_METHOD, split)
            .with(LOAD_NAME, print)
            .with(CALL_METHOD, 1)
            .op(POP_TOP);
    }
    let code = made(&mut image, code, "open")
        .with(LOAD_METHOD, read)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.callback(16).is_none());
        assert!(vm.callback(17).is_some());
    });
    assert_eq!(board.handler, Some(17));
}

/// ```python
/// f = sample.open()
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

/// `print(sample.open().read())`, as above.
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
/// sample.sum()
/// sample.stop()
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
/// sample.sum()
/// sample.send("a" + "b", b)
/// print(b)
/// ```
/// Only the frame of the wait holds the new `str`, over a collection.
#[test]
fn a_str_and_a_bytearray_are_kept_over_a_wait() {
    let mut image = Image::new();
    let [b, a, second, bytearray, print, sample, send] =
        ["b", "a", "bc", "bytearray", "print", "sample", "send"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, bytearray)
        .small(3)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, b);
    let code = made(&mut image, code, "sum")
        .op(POP_TOP)
        .with(LOAD_NAME, sample)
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
    let [sample, file] = ["sample", "file"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, file)
        .with(CALL_METHOD, 0)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let (_, error) = ran(8 * 1024, &image, Status::Failed);
    assert!(matches!(error, Some(Error::CannotCreate(_))));
}

/// `for x in <what the code pushed>:` with `print(x)` as the body, and the
/// labels `at` and `at + 1`.
fn printing_loop(image: &mut Image, code: Asm, at: u32) -> Asm {
    let [x, print] = ["x", "print"].map(|name| image.name(name));
    code.op(GET_ITER_STACK)
        .label(at)
        .forward(FOR_ITER, at + 1)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, x)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .jump(JUMP, at)
        .label(at + 1)
}

/// Runs a program and answers its waits with `results`, one for each. What it
/// printed, and its error.
fn answered(image: &[u8], results: &[Value]) -> (String, Option<Error>) {
    let mut error = None;
    let board = board(8 * 1024, image, |vm, run| {
        for (n, &result) in results.iter().enumerate() {
            let operation = u32::try_from(n).unwrap() + 1;
            assert_eq!(run(vm), Status::Waiting(operation), "{:?}", vm.error());
            assert!(vm.deliver(operation, result));
        }
        let status = run(vm);
        assert!(
            matches!(status, Status::Finished | Status::Failed),
            "{status:?}"
        );
        error = vm.error();
    });
    (String::from_utf8(board.written).unwrap(), error)
}

fn number(n: i32) -> Value {
    Value::int(n).unwrap()
}

/// ```python
/// f = sample.start()
/// for x in f:
///     print(x)
/// for x in iter(f):
///     print(x)
/// ```
/// `None` of `__next__` ends a loop, and the handle can be walked again.
#[test]
fn a_loop_over_an_iterable_handle_waits_for_each_item() {
    let mut image = Image::new();
    let [f, iter] = ["f", "iter"].map(|name| image.name(name));
    let code = imported(&mut image);
    let code = made(&mut image, code, "start")
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f);
    let code = printing_loop(&mut image, code, 0)
        .with(LOAD_NAME, iter)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 1);
    let code = printing_loop(&mut image, code, 2);
    let image = image.build(Image::module(16, code.end()));
    let none = Value::NONE;
    let results = [number(5), number(6), none, number(7), none];
    assert_eq!(answered(&image, &results), ("5\n6\n7\n".into(), None));
}

/// ```python
/// f = sample.start()
/// print(next(f))
/// print(f.__next__())
/// print(next(f, 'none'))
/// next(f)
/// ```
#[test]
fn next_asks_an_iterable_handle() {
    let mut image = Image::new();
    let [f, print, next, method, none] =
        ["f", "print", "next", "__next__", "none"].map(|name| image.name(name));
    let code = imported(&mut image);
    let code = made(&mut image, code, "start")
        .with(STORE_NAME, f)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, next)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, f)
        .with(LOAD_METHOD, method)
        .with(CALL_METHOD, 0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, next)
        .with(LOAD_NAME, f)
        .with(LOAD_CONST_STRING, none)
        .with(CALL_FUNCTION, 2)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, next)
        .with(LOAD_NAME, f)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(16, code.end()));
    let results = [number(1), number(2), Value::NONE, Value::NONE];
    let (printed, error) = answered(&image, &results);
    assert_eq!(printed, "1\n2\nnone\n");
    assert!(matches!(error, Some(Error::StopIteration(_))), "{error:?}");
}

/// `print(list(sample.start()))`
#[test]
fn a_list_takes_the_items_of_an_iterable_handle() {
    let mut image = Image::new();
    let [print, list] = ["print", "list"].map(|name| image.name(name));
    let code = imported(&mut image)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, list);
    let code = made(&mut image, code, "start")
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(8, code.end()));
    let results = [number(1), number(2), Value::NONE];
    assert_eq!(answered(&image, &results), ("[1, 2]\n".into(), None));
}

/// `for x in sample.open(): print(x)`: a type without `__next__`.
#[test]
fn a_handle_without_next_is_not_iterable() {
    let mut image = Image::new();
    let code = imported(&mut image);
    let code = made(&mut image, code, "open");
    let code = printing_loop(&mut image, code, 0);
    let image = image.build(Image::module(16, code.end()));
    let (_, error) = answered(&image, &[]);
    assert!(matches!(error, Some(Error::NotIterable(_))), "{error:?}");
}

/// ```python
/// f = sample.start()
/// f.close()
/// for x in f:
///     print(x)
/// ```
#[test]
fn a_loop_over_a_closed_handle_raises() {
    let mut image = Image::new();
    let [f, close] = ["f", "close"].map(|name| image.name(name));
    let code = imported(&mut image);
    let code = made(&mut image, code, "start")
        .with(STORE_NAME, f)
        .with(LOAD_NAME, f)
        .with(LOAD_METHOD, close)
        .with(CALL_METHOD, 0)
        .op(POP_TOP)
        .with(LOAD_NAME, f);
    let code = printing_loop(&mut image, code, 0);
    let image = image.build(Image::module(16, code.end()));
    let (_, error) = answered(&image, &[]);
    assert_eq!(error, Some(Error::Raised(object::OS_ERROR)));
}

/// ```python
/// f = sample.start()
/// def g():
///     f.close()
/// sample.set(g)
/// for x in f:
///     print(x)
/// ```
/// A kept function closes the handle while the loop waits for its item.
#[test]
fn a_close_during_a_loop_raises() {
    let mut image = Image::new();
    let [f, g, close, set, sample] =
        ["f", "g", "close", "set", "sample"].map(|name| image.name(name));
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
    let code = made(&mut image, code, "start")
        .with(STORE_NAME, f)
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, g)
        .with(LOAD_NAME, sample)
        .with(LOAD_METHOD, set)
        .with(LOAD_NAME, g)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, f);
    let code = printing_loop(&mut image, code, 0);
    let mut module = Image::module(16, code.end());
    module.children = std::vec![child];
    let image = image.build(module);
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        let function = vm.callback(16).unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, Value::int(5).unwrap()));
        assert_eq!(run(vm), Status::Failed);
        assert_eq!(vm.error(), Some(Error::Raised(object::OS_ERROR)));
    });
    assert_eq!(board.closed, [(2, 1)]);
    assert!(board.written.is_empty());
}

/// `for x in sample.start(): print(x)`, and `KeyboardInterrupt` while it waits.
#[test]
fn a_raise_ends_the_wait_of_a_loop() {
    let mut image = Image::new();
    let code = imported(&mut image);
    let code = made(&mut image, code, "start");
    let code = printing_loop(&mut image, code, 0);
    let image = image.build(Image::module(16, code.end()));
    let board = board(8 * 1024, &image, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert!(!vm.waits_for(1));
        assert_eq!(run(vm), Status::Failed);
        let interrupt = Error::Raised(object::KEYBOARD_INTERRUPT);
        assert_eq!(vm.error(), Some(interrupt));
    });
    assert!(board.written.is_empty());
}

/// As [`collections_close_dead_handles`], with handles that are iterators.
#[test]
fn collections_close_dead_iterable_handles() {
    let mut image = Image::new();
    let n = image.name("n");
    let code = imported(&mut image).int(1000).with(STORE_NAME, n).label(0);
    let code = made(&mut image, code, "start")
        .op(POP_TOP)
        .with(LOAD_NAME, n)
        .small(1)
        .binary(BinaryOp::Subtract)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, n)
        .jump(POP_JUMP_IF_TRUE, 0);
    let image = image.build(Image::module(8, code.end()));
    let (board, _) = ran(4 * 1024, &image, Status::Finished);
    assert!(!board.closed.is_empty());
    assert!(board.closed.iter().all(|closed| closed.0 == 2));
}

fn module_with_handlers(code: Asm) -> Func {
    Func {
        n_exc_stack: 2,
        ..Image::module(16, code)
    }
}

/// The host after `drive` has had the VM with the program of `source`.
fn sourced(
    source: &str,
    drive: impl FnOnce(&mut Vm<'_>, &mut dyn FnMut(&mut Vm<'_>) -> Status),
) -> (Board, String) {
    sourced_in(8 * 1024, source, drive)
}

/// As [`sourced`], with an arena of `words`.
fn sourced_in(
    words: usize,
    source: &str,
    drive: impl FnOnce(&mut Vm<'_>, &mut dyn FnMut(&mut Vm<'_>) -> Status),
) -> (Board, String) {
    let mut memory = std::vec![0; words];
    let mut stack = std::vec![Value::NULL; 256];
    let mut frames = std::vec![Frame::EMPTY; 16];
    let mut board = Board::default();
    let mut vm = Vm::new(&mut memory, &mut stack, &mut frames, &mut board).unwrap();
    vm.modules.give(&MODULES);
    vm.start_source(source.as_bytes(), "t.py", Input::File)
        .unwrap();
    drive(&mut vm, &mut |vm| {
        for _ in 0..1_000_000 {
            let status = vm.run(1000);
            if status != Status::Spent {
                return status;
            }
        }
        panic!("the program does not end");
    });
    let written = String::from_utf8(board.written.clone()).unwrap();
    (board, written)
}

/// What a program of `source` writes when its waits get `results` in turn.
fn walked(source: &str, results: &[Value]) -> String {
    let (_, written) = sourced_in(32 * 1024, source, |vm, run| {
        for (n, &result) in results.iter().enumerate() {
            let operation = u32::try_from(n).unwrap() + 1;
            assert_eq!(run(vm), Status::Waiting(operation), "{:?}", vm.error());
            assert!(vm.deliver(operation, result));
        }
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    written
}

#[test]
fn a_delegation_to_an_iterable_handle_can_be_thrown_into_and_closed() {
    let source = "
import sample
def g():
    try:
        yield from sample.start()
    except ValueError:
        print('caught')
        yield 9
f = g()
print(next(f))
try:
    f.send(1)
except AttributeError:
    print('no send')
f = g()
print(next(f))
print(f.throw(ValueError))
f = g()
print(next(f))
f.close()
print('closed')
";
    let results = [number(1), number(2), number(3)];
    assert_eq!(
        walked(source, &results),
        "1\nno send\n2\ncaught\n9\n3\nclosed\n"
    );
}

#[test]
fn a_class_can_give_an_iterable_handle_as_its_iterator() {
    let source = "
import sample
class C:
    def __iter__(self):
        return sample.start()
for x in C():
    print(x)
print(list(C()))
";
    let results = [number(1), Value::NONE, number(2), Value::NONE];
    assert_eq!(walked(source, &results), "1\n[2]\n");
}

/// A kept function asks the handle while the loop waits for it.
#[test]
fn a_callback_can_walk_a_handle_that_a_loop_waits_for() {
    let source = "
import sample
f = sample.start()
def again():
    print(next(f))
sample.set(again)
for x in f:
    print(x)
";
    let (_, written) = sourced(source, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        let function = vm.callback(16).unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(run(vm), Status::Waiting(2), "{:?}", vm.error());
        assert!(vm.deliver(2, number(20)));
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, number(10)));
        assert_eq!(run(vm), Status::Waiting(3), "{:?}", vm.error());
        assert!(vm.deliver(3, Value::NONE));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(written, "20\n10\n");
}

#[test]
fn both_parts_of_next_run_again_after_a_collection() {
    let source = "
import sample
sample.sum()
for x in sample.filter():
    print(x)
    break
";
    let (board, written) = sourced(source, |vm, run| {
        assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
        assert!(vm.deliver(1, number(5)));
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(written, "5\n");
    assert_eq!((board.starts.get(), board.finishes.get()), (2, 2));
    assert_eq!(board.started, 1);
}

#[test]
fn a_loop_without_a_free_frame_starts_no_operation() {
    let source = "
import sample
for x in sample.start():
    print(x)
";
    let (board, _) = sourced(source, |vm, run| {
        let frames = core::mem::take(&mut vm.frames);
        vm.frames = &mut frames[..1];
        assert_eq!(run(vm), Status::Failed);
        assert_eq!(vm.error(), Some(Error::Recursion));
    });
    assert_eq!(board.started, 0);
}

/// The stubs of the iterators, with a second part that can raise and one that
/// cannot.
#[test]
fn the_stub_of_an_iterator_says_what_it_gives() {
    for name in ["map", "zip"] {
        let from = sample::STUB.find(&std::format!("class {name}:")).unwrap();
        let class = sample::STUB.get(from..).unwrap();
        let class = class.get(..class[1..].find("\nclass ").map_or(class.len(), |n| n + 1));
        let class = class.unwrap();
        let iter = std::format!("def __iter__(self) -> {name}: ...");
        assert!(class.contains(&iter), "{class}");
        assert!(
            class.contains("def __next__(self, /) -> object:"),
            "{class}"
        );
    }
    assert_eq!(sample::STUB.matches("def __iter__").count(), 4);
    assert!(sample::STUB.contains("def __next__() -> int | None:"));
}

#[test]
fn the_methods_of_an_iterator_are_methods_of_its_type() {
    let source = "
import sample
def refused(f, *args):
    try:
        f(*args)
    except TypeError:
        print('TypeError')
h = sample.start()
refused(sample.map.__next__, sample.filter())
refused(h.__next__, 7)
refused(sample.map.__iter__, sample.filter())
refused(h.__iter__, 7)
print(h.__iter__() is h, sample.map.__iter__(h) is h)
print(h.__next__())
print(sample.map.__next__(h))
try:
    h.__next__()
except StopIteration:
    print('StopIteration')
g = (x for x in [])
print(g.__next__(8), hasattr(g, '__iter__'))
";
    let results = [number(1), number(2), Value::NONE];
    assert_eq!(
        walked(source, &results),
        "TypeError\nTypeError\nTypeError\nTypeError\nTrue True\n1\n2\nStopIteration\n8 False\n"
    );
}

#[test]
fn an_iterable_handle_goes_where_an_iterator_goes() {
    let source = "
import sample
def g():
    yield from sample.start()
    print('end')
print(list(g()))
a, b = sample.start()
print(a, b)
print([x for x in sample.start()], {x for x in sample.start()})
print({x: 0 for x in sample.start()})
print(sorted(sample.start()))
for pair in zip(sample.start(), sample.filter()):
    print(pair)
print(5 in sample.start(), 5 in sample.filter())
";
    let none = Value::NONE;
    let results = [
        [number(1), none].as_slice(),
        &[number(2), number(3), none],
        &[number(4), none, number(4), none, number(4), none],
        &[number(7), number(6), none],
        // zip: one of each, then the first one ends.
        &[number(8), number(9), none],
        &[number(5), none],
    ]
    .concat();
    assert_eq!(
        walked(source, &results),
        "end\n[1]\n2 3\n[4] {4}\n{4: 0}\n[6, 7]\n(8, 9)\nTrue False\n"
    );
}

/// The loop alone refers to the handle, while a kept function makes more
/// garbage than the arena holds.
#[test]
fn an_iterable_handle_stays_over_a_collection_in_its_wait() {
    let source = "
import sample
def garbage():
    for i in range(400):
        bytearray(1000)
sample.set(garbage)
for x in sample.filter():
    print(x)
";
    let (board, written) = sourced_in(16 * 1024, source, |vm, run| {
        for (operation, result) in [(1, number(1)), (2, number(2)), (3, Value::NONE)] {
            assert_eq!(run(vm), Status::Waiting(operation), "{:?}", vm.error());
            let function = vm.callback(16).unwrap();
            assert!(vm.interrupt(function, &[]));
            assert_eq!(run(vm), Status::Waiting(operation), "{:?}", vm.error());
            assert!(vm.deliver(operation, result));
        }
        assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
    });
    assert_eq!(written, "1\n2\n");
    assert_eq!(board.closed, []);
}

/// The first walk is of the handle that is kept, the second of another one.
#[test]
fn a_next_that_keeps_another_handle_ends_the_program() {
    for source in [
        "
import sample
print(next(sample.tuple()))
for x in sample.tuple():
    print('item')
",
        "
import sample
print(next(sample.tuple()))
sample.tuple().__next__()
print('item')
",
    ] {
        let (_, written) = sourced(source, |vm, run| {
            assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
            assert!(vm.deliver(1, number(5)));
            assert_eq!(run(vm), Status::Corrupt);
        });
        assert_eq!(written, "5\n");
    }
}

/// The host ends the wait of a handle that a callback has closed with `None`,
/// which is no `int`.
#[test]
fn a_closed_handle_raises_whatever_ends_the_wait() {
    for wait in [
        "h = sample.open()\n    h.readinto()",
        "h = sample.bool()\n    for x in h:\n        print(x)",
    ] {
        let source = std::format!(
            "
import sample
def close():
    h.close()
sample.set(close)
try:
    {wait}
except OSError:
    print('OSError')
"
        );
        let (_, written) = sourced_in(32 * 1024, &source, |vm, run| {
            assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
            let function = vm.callback(16).unwrap();
            assert!(vm.interrupt(function, &[]));
            assert_eq!(run(vm), Status::Waiting(1), "{:?}", vm.error());
            assert!(vm.deliver(1, Value::NONE));
            assert_eq!(run(vm), Status::Finished, "{:?}", vm.error());
        });
        assert_eq!(written, "OSError\n");
    }
}
