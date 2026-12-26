//! A sample module with each type of argument, and what its functions make of
//! values of the right and of the wrong type.

extern crate std;

mod sample;

use core::any::Any;
use std::vec;

use zeniba_py::module::{Module, ModuleList};
use zeniba_py::{Context, Error, Fault, Frame, Host, Value, Vm, bind, float, names, string};

static SAMPLES: ModuleList = ModuleList::new(&[
    &sample::micropython::MODULE,
    &sample::net::MODULE,
    &sample::wifi::MODULE,
]);

/// Keeps what is written.
#[derive(Default)]
struct Output(std::vec::Vec<u8>);

impl Host for Output {
    fn write(&mut self, bytes: &[u8]) {
        self.0.extend_from_slice(bytes);
    }

    fn as_any(&mut self) -> &mut dyn Any {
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
        .with_modules(&SAMPLES);
    check(&mut vm.context_for_tests())
}

fn int(n: i32) -> Value {
    Value::int(n).unwrap()
}

/// Calls a function of the sample with positional arguments.
fn call(cx: &mut Context<'_, '_>, name: &str, args: &[Value]) -> Result<Value, Fault> {
    call_of(cx, &sample::micropython::MODULE, name, args, &[])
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
        assert_eq!(cx.pending_error(), Some(Error::KeywordNotStr(names::INT)));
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
        let module = &sample::micropython::MODULE;
        let keywords = [names::VALUE, int(4)];
        assert_eq!(call_of(cx, module, "set", &[], &keywords), Ok(int(4)));
        let keywords = [names::KEY, int(4)];
        assert_eq!(
            call_of(cx, module, "set", &[], &keywords),
            Err(Fault::Raise)
        );
        assert_eq!(
            cx.pending_error(),
            Some(Error::UnexpectedKeyword(names::KEY))
        );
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
    assert_eq!(output.0, b"hello");
}

#[test]
fn writes_a_stub() {
    let stub = sample::micropython::STUB;
    assert!(stub.starts_with("\"\"\"A module with each type of argument.\"\"\"\n"));
    assert!(stub.contains("from typing import Literal\n"));
    assert!(stub.contains("signed: bool\n"));
    assert!(stub.contains("def add(a: int, b: int = ..., /) -> int:\n    \"\"\"The sum.\"\"\"\n"));
    assert!(stub.contains("def set(value: int = ...) -> int:\n"));
    assert!(stub.contains("def sum(*args: object) -> int:\n"));
    assert!(sample::net::STUB.contains("from net import wifi as wifi\n"));
}
