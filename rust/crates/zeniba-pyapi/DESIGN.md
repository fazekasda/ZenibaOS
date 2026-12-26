# How to write a module

A module is an inline Rust module with `#[py_module]`. The macro writes its table and the text of its `.pyi` stub. It is listed once in `modules!` in `src/lib.rs`. The names of modules, members and types are static names of the VM: a new one goes into the list `own` of `static_names!` in `zeniba-py/src/names/mod.rs`. The rules behind all of this are in `zeniba-py/DESIGN.md`.

```rust
/// What the module is for.
#[py_module(name = "example")]
pub mod example {
    use core::num::NonZeroU64;
    use zeniba_py::bind::{Buffer, Callable, Count, Py, Str, Waits, Writable};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::{Error, Fault, Value};

    #[py_const]
    const LIMIT: i32 = 4;

    #[py_enum]
    pub enum Mode { Off, On }

    /// A plain function. It may borrow from the arena and cannot reach the host.
    #[py_fn(keywords)]
    pub fn count(text: &str, #[py(default = Mode::On)] mode: Mode) -> u32 {
        // ...
    }

    /// A function that asks or changes the host takes `Py` first.
    #[py_fn]
    pub fn send(py: Py, topic: Str, data: Buffer) -> Result<(), Fault> {
        let (host, (topic, data)) = py.commit_with::<MyHost, _>((topic, data))?;
        host.send(topic, data);
        Ok(())
    }

    /// A type of handles. Python sees no fields.
    #[py_class(kind = 1, name = "file")]
    pub struct File;

    /// Opening: the handle takes its memory, then the host opens.
    #[py_fn]
    pub fn open(mut py: Py, path: Str) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, path, |host: &mut MyHost, path| host.open(path))
    }

    /// A method. `close`, `with` and `repr` are there without one.
    #[py_method(File)]
    pub fn readinto(py: Py, this: Handle<File>, to: Writable) -> Result<Count, Fault> {
        let (host, to) = py.commit_into::<MyHost>(to)?;
        Ok(Count(host.read(this.number(), to)))
    }

    #[py_getter(File)]
    pub fn size(mut py: Py, this: Handle<File>) -> Result<Value, Fault> {
        let size = py.ask_as::<MyHost>()?.size(this.number());
        py.value(size)
    }

    /// A function that waits: a first part that starts, a second that finishes.
    #[py_method(File, finish = flushed)]
    pub fn flush(py: Py, this: Handle<File>) -> Result<Waits<(Handle<File>,)>, Fault> {
        let operation = py.commit::<MyHost>()?.start_flush(this.number());
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn flushed(py: Py, ok: bool, this: Handle<File>) -> Result<(), Fault> {
        // ...
    }

    /// A function of Python that the host keeps and calls later.
    #[py_fn]
    pub fn on_event(py: Py, function: Callable) -> Result<(), Fault> {
        let (host, number) = py.commit_callback::<MyHost>(function)?;
        host.on_event(number);
        Ok(())
    }
}
```

## Rules

- **Change the host last.** A step runs again after a collection. Make everything that needs memory before `commit`, `commit_with`, `commit_into`, `commit_filling`, `commit_open` or `commit_callback`; the types refuse the other order. A result of a function with `Py` needs no memory, or was made before.
- **Ask freely.** `ask`, `ask_as` and `ask_with` change nothing.
- **Be short.** A function runs at most 5 ms. Longer work waits.
- **A stale number is the host's to see.** A closed handle raises `OSError` by itself. The host answers `Err` for one whose object is gone.
- **A closed handle ends its operations.** The host still delivers a result for an operation on it.
- **A view of a shared buffer** comes from `py.shared_view(&handle, len)`, which keeps the handle alive. For a new handle, make it before the host opens the buffer.
- **A getter only reads.**
- **A class of another module** is named with `#[py_class(module = "m", name = "x")] use super::m::X;`.
- **Errors** are `Error` values: return `Err` or `Result`, and never panic.
