extern crate std;

use std::vec::Vec;

use super::exception_tests::output;
use super::generator_tests::{define, for_loop, generator, module};
use super::stepped_tests::{call, catching, finally, say, show};
use super::testing::{Asm, Func, Image, Room, run_with};
use super::*;
use crate::opcode::*;

/// Makes `wait` a global of a module that has started and done nothing yet.
fn install(vm: &mut Vm<'_>) {
    while vm.depth == 0 {
        assert_eq!(vm.run(1), Status::Spent);
    }
    let name = vm.names.intern(&mut vm.heap, b"wait").unwrap().unwrap();
    while !dict::set_step(&mut vm.heap, vm.globals, name, object::WAIT).unwrap() {}
}

/// Runs until something else than the end of the fuel.
fn go(vm: &mut Vm<'_>, fuel: u32) -> Status {
    for _ in 0..1_000_000 {
        match vm.run(fuel) {
            Status::Spent => {}
            status => return status,
        }
    }
    panic!("the program does not end");
}

fn int(n: i32) -> Value {
    Value::int(n).unwrap()
}

/// Runs an image with `wait` installed, once with all the fuel and once with
/// one unit at a time.
fn with_waits(image: &[u8], test: impl Fn(&mut Vm<'_>, u32)) {
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run_with(room, image, install, |vm, status| {
            assert_eq!(status, Status::Waiting(1));
            test(vm, fuel);
        });
    }
}

/// `wait(n)` inside a function.
fn waiting(code: Asm, wait: u32, n: i32) -> Asm {
    code.with(LOAD_GLOBAL, wait).small(n).with(CALL_FUNCTION, 1)
}

/// ```python
/// print(wait(1))
/// ```
#[test]
fn a_wait_pauses_until_its_result_is_delivered() {
    let mut image = Image::new();
    let [wait, print] = ["wait", "print"].map(|name| image.name(name));
    let code = show(Asm::default(), print, |code| {
        code.with(LOAD_NAME, wait).small(1).with(CALL_FUNCTION, 1)
    });
    let image = image.build(module(0, Vec::new(), code.end()));
    with_waits(&image, |vm, fuel| {
        assert_eq!(go(vm, fuel), Status::Waiting(1));
        assert!(!vm.deliver(2, int(5)));
        assert!(!vm.deliver(1, vm.globals));
        assert!(vm.deliver(1, int(42)));
        assert!(!vm.deliver(1, int(43)));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"42\n");
    });
}

/// ```python
/// def g():
///     yield wait(1)
///     yield wait(2)
/// def h(a):
///     print(a)
///     print(wait(3))
///
/// for x in g():
///     print(x)
/// ```
/// `h(5)` interrupts the first wait, and its result arrives inside it.
#[test]
fn a_call_interrupts_a_wait_inside_a_loop_over_a_generator() {
    let mut image = Image::new();
    let [g, h, a, x] = ["g", "h", "a", "x"].map(|name| image.name(name));
    let [wait, print] = ["wait", "print"].map(|name| image.name(name));
    let g_body = waiting(Asm::default(), wait, 1).op(YIELD_VALUE).op(POP_TOP);
    let g_body = waiting(g_body, wait, 2).op(YIELD_VALUE).op(POP_TOP).end();
    let h_body = Asm::default()
        .with(LOAD_GLOBAL, print)
        .load(0)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_GLOBAL, print);
    let h_body = waiting(h_body, wait, 3)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let code = for_loop(
        0,
        define(&[g, h]),
        |code| code.with(LOAD_NAME, g).with(CALL_FUNCTION, 0),
        x,
        |code| {
            code.with(LOAD_NAME, print)
                .with(LOAD_NAME, x)
                .with(CALL_FUNCTION, 1)
                .op(POP_TOP)
        },
    );
    let h_function = Func {
        name: h,
        n_state: 8,
        params: std::vec![a],
        code: h_body,
        ..Func::default()
    };
    let children = std::vec![generator(g, Vec::new(), 8, g_body), h_function];
    let image = image.build(module(0, children, code.end()));
    with_waits(&image, |vm, fuel| {
        let function = vm.global(vm.globals, "h").unwrap();
        assert!(vm.interrupt(function, &[int(5)]));
        assert!(!vm.interrupt(function, &[int(6)]));
        assert_eq!(go(vm, fuel), Status::Waiting(3));
        assert!(vm.deliver(1, int(10)));
        assert!(vm.deliver(3, int(30)));
        assert_eq!(go(vm, fuel), Status::Waiting(2));
        assert!(vm.deliver(2, int(20)));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"5\n30\n10\n20\n");
    });
}

/// ```python
/// try:
///     try:
///         wait(1)
///     finally:
///         print("f")
/// except KeyboardInterrupt:
///     print("k")
/// ```
#[test]
fn a_raise_ends_a_wait_and_the_cleanup_runs() {
    let mut image = Image::new();
    let [wait, print, f, k] = ["wait", "print", "f", "k"].map(|name| image.name(name));
    let interrupt = image.name("KeyboardInterrupt");
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        interrupt,
        |code| {
            finally(
                10,
                code,
                |code| {
                    code.with(LOAD_NAME, wait)
                        .small(1)
                        .with(CALL_FUNCTION, 1)
                        .op(POP_TOP)
                },
                |code| show(code, print, |code| code.with(LOAD_CONST_STRING, f)),
            )
        },
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, k)),
    );
    let image = image.build(module(2, Vec::new(), code.end()));
    with_waits(&image, |vm, fuel| {
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert!(!vm.deliver(1, int(1)));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert!(!vm.deliver(1, int(1)));
        assert_eq!(output(vm), b"f\nk\n");
    });
}

/// ```python
/// def h():
///     raise ValueError
///
/// try:
///     wait(1)
/// except ValueError:
///     print("v")
/// ```
#[test]
fn the_exception_of_an_interrupting_call_goes_into_the_wait() {
    let mut image = Image::new();
    let [h, v] = ["h", "v"].map(|name| image.name(name));
    let [wait, print, value] = ["wait", "print", "ValueError"].map(|name| image.name(name));
    let body = Asm::default().with(LOAD_GLOBAL, value).op(RAISE_OBJ).end();
    let code = catching(
        0,
        define(&[h]),
        LOAD_NAME,
        value,
        |code| call_wait(code, wait).op(POP_TOP),
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, v)),
    );
    let function = Func {
        name: h,
        n_state: 4,
        code: body,
        ..Func::default()
    };
    let image = image.build(module(1, std::vec![function], code.end()));
    with_waits(&image, |vm, fuel| {
        let function = vm.global(vm.globals, "h").unwrap();
        assert!(vm.interrupt(function, &[]));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"v\n");
    });
}

/// `wait(1)` in the module.
fn call_wait(code: Asm, wait: u32) -> Asm {
    code.with(LOAD_NAME, wait).small(1).with(CALL_FUNCTION, 1)
}

/// ```python
/// def h():
///     print("h")
///
/// for x in (1, 2):
///     print(x)
/// ```
/// The call is asked for as soon as `h` exists, and runs before the loop.
#[test]
fn a_call_interrupts_code_between_two_instructions() {
    let mut image = Image::new();
    let [h, x, print, said] = ["h", "x", "print", "h!"].map(|name| image.name(name));
    let body = say(Asm::default(), print, said).end();
    let code = for_loop(
        0,
        define(&[h]),
        |code| code.small(1).small(2).with(BUILD_TUPLE, 2),
        x,
        |code| call(code, print, x).op(POP_TOP),
    );
    let function = Func {
        name: h,
        n_state: 4,
        code: body,
        ..Func::default()
    };
    let image = image.build(module(0, std::vec![function], code.end()));
    let room = Room {
        fuel: 1,
        ..Room::default()
    };
    let prepare = |vm: &mut Vm<'_>| {
        assert!(!vm.interrupt(object::NONE_TYPE, &[]));
        loop {
            assert_eq!(vm.run(1), Status::Spent);
            if vm.depth == 0 {
                continue;
            }
            if let Some(function) = vm.global(vm.globals, "h") {
                assert!(vm.interrupt(function, &[]));
                break;
            }
        }
    };
    run_with(room, &image, prepare, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"h!\n1\n2\n");
    });
}
