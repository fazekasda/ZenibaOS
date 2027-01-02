//! A sample module with each type of argument, and what its functions make of
//! values of the right and of the wrong type.

extern crate std;

mod sample;

use core::any::Any;
use core::num::NonZeroU64;
use std::vec;
use std::vec::Vec;

use zeniba_py::module::Module;
use zeniba_py::ops::{self, Target};
use zeniba_py::{
    Context, Error, Fault, Frame, Host, Value, Vm, bind, float, names, object, string,
};

modules!(sample::sample_module, sample::net, sample::wifi);

/// The owner's host: what was written, what is to be read and the time.
#[derive(Default)]
struct Output {
    written: Vec<u8>,
    pending: Vec<u8>,
    clock: u32,
    opened: u64,
    closed: Vec<(u16, u64)>,
}

impl Output {
    /// What `stat` would answer: a question that changes nothing.
    fn size(&self, path: &str) -> u32 {
        u32::try_from(path.len()).unwrap_or(u32::MAX)
    }
}

impl Host for Output {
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

/// Runs `check` with what a built-in gets, on a VM of its own.
fn with_context<R>(host: &mut Output, check: impl FnOnce(&mut Context<'_, '_>) -> R) -> R {
    let mut arena = vec![0; 4096];
    let mut stack = vec![Value::NULL; 64];
    let mut frames = vec![Frame::EMPTY; 8];
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, host)
        .unwrap()
        .with_modules(&MODULES);
    check(&mut vm.context_for_tests())
}

fn int(n: i32) -> Value {
    Value::int(n).unwrap()
}

/// A `bytearray` of `len` zeros.
fn bytearray_of(cx: &mut Context<'_, '_>, len: usize) -> Value {
    bind::new_bytearray(cx.heap, &vec![0; len]).unwrap()
}

/// Calls a function of the sample with positional arguments.
fn call(cx: &mut Context<'_, '_>, name: &str, args: &[Value]) -> Result<Value, Fault> {
    call_of(cx, &sample::sample_module::MODULE, name, args, &[])
}

fn call_of(
    cx: &mut Context<'_, '_>,
    module: &Module,
    name: &str,
    args: &[Value],
    keywords: &[Value],
) -> Result<Value, Fault> {
    let function = module.function(bind::name(name)).unwrap();
    function.invoke(cx, args, keywords)
}

#[test]
fn takes_numbers_and_bools() {
    with_context(&mut Output::default(), |cx| {
        assert_eq!(call(cx, "add", &[int(2), int(3)]), Ok(int(5)));
        assert_eq!(call(cx, "add", &[Value::TRUE]), Ok(int(2)));
        assert_eq!(call(cx, "sum", &[int(1), int(2), int(3)]), Ok(int(6)));
        let half = float::new(cx.heap, 1.5).unwrap();
        assert_eq!(call(cx, "add", &[half]), Err(Fault::Raise));
        assert_eq!(
            cx.pending_error(),
            Some(Error::CannotConvertInt(names::FLOAT))
        );
        assert_eq!(call(cx, "add", &[Value::NONE]), Err(Fault::Raise));
        assert_eq!(call(cx, "add", &[]), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::ArgumentsMissing(1)));
    });
}

#[test]
fn takes_text_and_buffers() {
    with_context(&mut Output::default(), |cx| {
        let text = string::new_str(cx.heap, b"abcabc").unwrap().unwrap();
        let needle = string::new_bytes(cx.heap, b"b").unwrap();
        assert_eq!(call(cx, "count", &[text, needle]), Ok(int(2)));
        assert_eq!(call(cx, "find", &[text, needle]), Ok(int(1)));
        assert_eq!(call(cx, "find", &[text, needle, Value::NONE]), Ok(int(1)));
        assert_eq!(call(cx, "count", &[int(1), text]), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::NotStr(names::INT)));
        assert_eq!(call(cx, "index", &[int(1)]), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::BufferRequired));
        let joined = call(cx, "join", &[text, needle]).unwrap();
        assert_eq!(string::bytes_of(cx.heap, joined), Ok(&b"abcabcb"[..]));
    });
}

#[test]
fn takes_choices_and_keywords() {
    with_context(&mut Output::default(), |cx| {
        let signed = names::SIGNED;
        assert_eq!(call(cx, "get", &[signed]), Ok(int(1)));
        assert_eq!(call(cx, "get", &[int(0)]), Ok(int(0)));
        assert_eq!(call(cx, "get", &[int(9)]), Err(Fault::Raise));
        let module = &sample::sample_module::MODULE;
        let keywords = [names::VALUE, int(4)];
        assert_eq!(call_of(cx, module, "set", &[], &keywords), Ok(int(4)));
        let keywords = [names::KEY, int(4)];
        assert_eq!(
            call_of(cx, module, "set", &[], &keywords),
            Err(Fault::Raise)
        );
        assert_eq!(cx.pending_error(), Some(Error::ExtraKeywords));
        assert_eq!(
            call_of(cx, module, "add", &[], &keywords),
            Err(Fault::Raise)
        );
        assert_eq!(cx.pending_error(), Some(Error::NoKeywords));
    });
}

#[test]
fn reaches_the_host_only_after_it_has_its_memory() {
    let mut output = Output::default();
    with_context(&mut output, |cx| {
        let data = string::new_bytes(cx.heap, b"hello").unwrap();
        assert_eq!(call(cx, "write", &[data]), Ok(Value::NONE));
    });
    assert_eq!(output.written, b"hello");
}

#[test]
fn asks_the_host_before_it_takes_memory() {
    let mut output = Output {
        pending: b"abc".to_vec(),
        clock: 7,
        ..Output::default()
    };
    with_context(&mut output, |cx| {
        let read = call(cx, "read", &[]).unwrap();
        assert_eq!(string::bytes_of(cx.heap, read), Ok(&b"abc"[..]));
        assert!(call(cx, "splitlines", &[]).is_ok());
    });
    assert!(output.pending.is_empty());
}

#[test]
fn checks_keywords_as_mp_arg_parse_all() {
    with_context(&mut Output::default(), |cx| {
        let module = &sample::sample_module::MODULE;
        let key = [names::KEY, int(1)];
        assert_eq!(call_of(cx, module, "update", &[], &key), Err(Fault::Raise));
        assert_eq!(
            cx.pending_error(),
            Some(Error::ArgumentRequired(names::VALUE))
        );
        let both = call_of(cx, module, "update", &[int(1)], &key);
        assert_eq!(both, Ok(int(2)));
        let three = [int(1), int(2), int(3)];
        assert_eq!(
            call_of(cx, module, "update", &three, &[]),
            Err(Fault::Raise)
        );
        assert_eq!(cx.pending_error(), Some(Error::ExtraPositional));
        let twice = [names::VALUE, int(1)];
        assert_eq!(
            call_of(cx, module, "update", &[int(1)], &twice),
            Err(Fault::Raise)
        );
        assert_eq!(cx.pending_error(), Some(Error::ExtraKeywords));
    });
}

struct Other;

impl Host for Other {
    fn write(&mut self, _: &[u8]) {}

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

#[test]
fn refuses_another_host() {
    let mut arena = vec![0; 4096];
    let mut stack = vec![Value::NULL; 64];
    let mut frames = vec![Frame::EMPTY; 8];
    let mut host = Other;
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
    let cx = &mut vm.context_for_tests();
    assert_eq!(call(cx, "splitlines", &[]), Err(Fault::Raise));
    assert_eq!(
        cx.pending_error(),
        Some(Error::Raised(object::RUNTIME_ERROR))
    );
}

#[test]
fn lends_arguments_with_the_host() {
    let mut output = Output::default();
    with_context(&mut output, |cx| {
        let topic = string::new_str(cx.heap, b"a/b").unwrap().unwrap();
        let data = string::new_bytes(cx.heap, b"c").unwrap();
        assert_eq!(call(cx, "send", &[topic, data]), Ok(Value::NONE));
        assert_eq!(call(cx, "rfind", &[topic]), Ok(int(3)));
    });
    assert_eq!(output.written, b"a/bc");
}

/// Looks up `object.name` as the VM does and calls it.
fn method(
    cx: &mut Context<'_, '_>,
    object: Value,
    name: &str,
    args: &[Value],
) -> Result<Value, Fault> {
    let (function, bound) = ops::attribute(cx, object, bind::name(name))?;
    let mut all = vec![];
    all.extend((!bound.is_null()).then_some(bound));
    all.extend_from_slice(args);
    match ops::callee(cx, function)?.target {
        Target::Module(function) => function.invoke(cx, &all, &[]),
        Target::Builtin(builtin) => (builtin.function)(cx, &all),
        _ => Err(Fault::Corrupt),
    }
}

#[test]
fn a_handle_has_methods_and_is_closed_once() {
    let mut output = Output {
        pending: b"abc".to_vec(),
        ..Output::default()
    };
    with_context(&mut output, |cx| {
        let file = call(cx, "open", &[]).unwrap();
        let data = bytearray_of(cx, 2);
        assert_eq!(method(cx, file, "readinto", &[data]), Ok(int(2)));
        assert_eq!(
            ops::attribute(cx, file, bind::name("length")),
            Ok((int(2), Value::NULL))
        );
        let (class, _) = ops::attribute(cx, file, names::__CLASS__).unwrap();
        let name = ops::attribute(cx, class, names::__NAME__).unwrap().0;
        assert_eq!(name, bind::name("file"));
        assert_eq!(method(cx, file, "__enter__", &[]), Ok(file));
        let none = [Value::NONE; 3];
        assert_eq!(method(cx, file, "__exit__", &none), Ok(Value::NONE));
        assert_eq!(method(cx, file, "close", &[]), Ok(Value::NONE));
        // Closed: its methods raise.
        assert_eq!(method(cx, file, "readinto", &[data]), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::Raised(object::OS_ERROR)));
        // The method of the type, called with something that is no file.
        let unbound = ops::attribute(cx, class, bind::name("readinto")).unwrap().0;
        let Ok(Target::Module(function)) = ops::callee(cx, unbound).map(|c| c.target) else {
            panic!("a method of a module");
        };
        assert_eq!(function.invoke(cx, &[int(1), data], &[]), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::WrongArgumentType));
        assert_eq!(ops::callee(cx, class).map(|_| ()), Err(Fault::Raise));
        assert_eq!(
            cx.pending_error(),
            Some(Error::CannotCreate(bind::name("file")))
        );
    });
    assert_eq!(output.closed, [(1, 1)]);
}

#[test]
fn a_second_module_opens_and_accepts_files() {
    let mut output = Output::default();
    with_context(&mut output, |cx| {
        let net = &sample::net::MODULE;
        let path = string::new_str(cx.heap, b"/a").unwrap().unwrap();
        let server = call_of(cx, net, "open", &[path], &[]).unwrap();
        let pair = call_of(cx, net, "start", &[server], &[]).unwrap();
        let (file, name) = {
            let items = cx.heap.values(pair).unwrap();
            (items.get(0).unwrap(), items.get(1).unwrap())
        };
        assert_eq!(string::bytes_of(cx.heap, name), Ok(&b"peer"[..]));
        assert_eq!(method(cx, file, "close", &[]), Ok(Value::NONE));
    });
    assert_eq!(output.written, b"/a");
    assert_eq!(output.closed, [(1, 102)]);
}

#[test]
fn writes_a_stub() {
    assert_eq!(STUBS.len(), 3);
    assert_eq!(STUBS[2].0, "net.wifi");
    let stub = sample::sample_module::STUB;
    assert!(stub.starts_with("\"\"\"A module with each type of argument.\"\"\"\n"));
    assert!(stub.contains("from typing import Literal\n"));
    assert!(stub.contains("signed: bool\n"));
    assert!(stub.contains("class file:\n    \"\"\"A file of the owner.\"\"\"\n"));
    assert!(stub.contains("    def readinto(self, buffer: bytearray | memoryview, /) -> int:\n"));
    assert!(stub.contains("    @property\n    def length(self) -> object:\n"));
    assert!(stub.contains("def open() -> file:\n"));
    assert!(stub.contains("def add(a: int, b: int = ..., /) -> int:\n    \"\"\"The sum.\"\"\"\n"));
    assert!(stub.contains("def set(value: int = ...) -> int:\n"));
    assert!(stub.contains("def sum(*rest: object) -> int:\n"));
    let stub = sample::net::STUB;
    assert!(stub.contains("from net import wifi as wifi\n"));
    assert!(stub.contains("from sample import file\n"));
    assert!(stub.contains("def open(path: str, /) -> file:\n"));
    assert!(stub.contains("def start(server: file, /) -> object:\n"));
}

/// A stub that names `module.Thing` without an import of `module` tells a
/// checker nothing.
#[test]
fn a_stub_imports_what_it_names() {
    for (module, stub) in crate::STUBS {
        // Docstrings talk of other modules without naming a type.
        let code = || stub.split("\"\"\"").step_by(2).flat_map(str::lines);
        let imported: std::vec::Vec<&str> = code()
            .filter_map(|line| {
                let words: std::vec::Vec<&str> = line.split_whitespace().collect();
                match words.as_slice() {
                    ["import", name] => Some(*name),
                    ["from", _, "import", .., name] => Some(*name),
                    _ => None,
                }
            })
            .collect();
        for line in code().filter(|line| !line.starts_with("from ")) {
            let parts: std::vec::Vec<&str> = line.split('.').collect();
            for pair in parts.windows(2) {
                let [before, after] = pair else { continue };
                let name = before
                    .rsplit(|c: char| !c.is_alphanumeric() && c != '_')
                    .next()
                    .unwrap_or_default();
                if name.starts_with(char::is_alphabetic) && after.starts_with(char::is_alphabetic) {
                    assert!(
                        imported.contains(&name),
                        "{module}: no import of {name}: {line}"
                    );
                }
            }
        }
    }
}
