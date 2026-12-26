extern crate std;

use std::vec::Vec;

use super::exception_tests::output;
use super::generator_tests::{define, for_loop, generator, module};
use super::stepped_tests::{call, catching, finally, say, show};
use super::testing::{Asm, Func, Image, Room, run_with};
use super::*;
use crate::heap::Kind;
use crate::opcode::*;
use crate::text::{Job, Op, SLOTS};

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
        assert!(vm.waits_for(1));
        vm.raise(object::KEYBOARD_INTERRUPT).unwrap();
        assert!(!vm.waits_for(1));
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

/// Loads the program one step at a time until the module has this global.
fn until_global(vm: &mut Vm<'_>, name: &str) -> Value {
    loop {
        assert_eq!(vm.run(1), Status::Spent);
        if vm.depth != 0
            && let Some(value) = vm.global(vm.globals, name)
        {
            return value;
        }
    }
}

/// A function with no parameters.
fn plain(name: u32, n_exc_stack: u32, code: Asm) -> Func {
    Func {
        name,
        n_state: 8,
        n_exc_stack,
        code,
        ..Func::default()
    }
}

fn raises(class: u32) -> Asm {
    Asm::default().with(LOAD_GLOBAL, class).op(RAISE_OBJ).end()
}

/// ```python
/// def bad():
///     raise ValueError
/// def tick():
///     try:
///         for x in (1, 2):
///             pass
///         print("tick")
///     except Exception:
///         print("caught")
///
/// try:
///     for y in (1, 2):
///         pass
/// except ValueError:
///     print("main")
/// ```
/// `tick` is asked for while the exception of `bad` waits for a branch.
#[test]
fn a_call_asked_for_later_does_not_get_the_exception_of_an_earlier_one() {
    let mut image = Image::new();
    let [bad, tick, y, print] = ["bad", "tick", "y", "print"].map(|name| image.name(name));
    let [value, any] = ["ValueError", "Exception"].map(|name| image.name(name));
    let [ticked, caught, main] = ["tick!", "caught", "main"].map(|name| image.name(name));
    let tick_body = catching(
        0,
        Asm::default(),
        LOAD_GLOBAL,
        any,
        |code| {
            let code = code
                .small(1)
                .small(2)
                .with(BUILD_TUPLE, 2)
                .op(GET_ITER_STACK)
                .label(10)
                .forward(FOR_ITER, 11)
                .store(0)
                .jump(JUMP, 10)
                .label(11);
            say(code, print, ticked)
        },
        |code| say(code, print, caught),
    )
    .end();
    let code = catching(
        0,
        define(&[bad, tick]),
        LOAD_NAME,
        value,
        |code| {
            for_loop(
                10,
                code,
                |code| code.small(1).small(2).with(BUILD_TUPLE, 2),
                y,
                |code| code,
            )
        },
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, main)),
    );
    let children = std::vec![plain(bad, 0, raises(value)), plain(tick, 1, tick_body)];
    let image = image.build(module(1, children, code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        let prepare = |vm: &mut Vm<'_>| {
            let second = until_global(vm, "tick");
            let first = vm.global(vm.globals, "bad").unwrap();
            assert!(vm.interrupt(first, &[]));
            while vm.interrupted.is_null() {
                assert_eq!(vm.run(1), Status::Spent);
            }
            assert!(vm.interrupt(second, &[]));
        };
        run_with(room, &image, prepare, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), b"tick!\nmain\n");
        });
    }
}

/// ```python
/// def first():
///     print(wait(2))
/// def second():
///     print("s")
///
/// print(wait(1))
/// ```
/// `second` is asked for while `first` waits.
#[test]
fn a_call_asked_for_while_one_runs_starts_behind_it() {
    let mut image = Image::new();
    let [first, second, s] = ["first", "second", "s"].map(|name| image.name(name));
    let [wait, print] = ["wait", "print"].map(|name| image.name(name));
    let first_body = waiting(Asm::default().with(LOAD_GLOBAL, print), wait, 2)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .end();
    let second_body = say(Asm::default(), print, s).end();
    let code = show(define(&[first, second]), print, |code| {
        call_wait(code, wait)
    });
    let children = std::vec![plain(first, 0, first_body), plain(second, 0, second_body)];
    let image = image.build(module(0, children, code.end()));
    with_waits(&image, |vm, fuel| {
        let one = vm.global(vm.globals, "first").unwrap();
        let two = vm.global(vm.globals, "second").unwrap();
        assert!(vm.interrupt(one, &[]));
        assert_eq!(go(vm, fuel), Status::Waiting(2));
        assert!(vm.waits_for(1) && vm.waits_for(2));
        assert!(vm.interrupt(two, &[]));
        assert!(!vm.interrupt(two, &[]));
        assert_eq!(go(vm, fuel), Status::Waiting(2));
        assert!(vm.deliver(2, int(5)));
        assert_eq!(go(vm, fuel), Status::Waiting(1));
        assert!(vm.deliver(1, int(7)));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"5\ns\n7\n");
    });
}

/// ```python
/// def bad():
///     raise ValueError
///
/// print("a")
/// ```
/// No branch follows the call, so only the end of the program is left.
#[test]
fn the_exception_of_a_call_that_nothing_takes_ends_the_program() {
    let mut image = Image::new();
    let [bad, a, print] = ["bad", "a", "print"].map(|name| image.name(name));
    let value = image.name("ValueError");
    let code = show(define(&[bad]), print, |code| {
        code.with(LOAD_CONST_STRING, a)
    });
    let children = std::vec![plain(bad, 0, raises(value))];
    let image = image.build(module(0, children, code.end()));
    let prepare = |vm: &mut Vm<'_>| {
        let function = until_global(vm, "bad");
        assert!(vm.interrupt(function, &[]));
    };
    run_with(Room::default(), &image, prepare, |vm, status| {
        assert_eq!(status, Status::Failed);
        let raised = vm.exception().unwrap();
        let class = exception::class_of(&vm.heap, raised);
        assert_eq!(class, Ok(object::VALUE_ERROR));
        assert_eq!(output(vm), b"a\n");
    });
}

/// ```python
/// try:
///     wait(1)
/// except ValueError:
///     print("v")
/// ```
/// The arena is full when the exception is raised, so making it needs a
/// collection, and the wait is over before that.
#[test]
fn a_wait_has_ended_while_its_exception_is_being_made() {
    let mut image = Image::new();
    let [wait, print, v] = ["wait", "print", "v"].map(|name| image.name(name));
    let value = image.name("ValueError");
    let code = catching(
        0,
        Asm::default(),
        LOAD_NAME,
        value,
        |code| call_wait(code, wait).op(POP_TOP),
        |code| show(code, print, |code| code.with(LOAD_CONST_STRING, v)),
    );
    let image = image.build(module(1, Vec::new(), code.end()));
    with_waits(&image, |vm, fuel| {
        vm.raise(object::VALUE_ERROR).unwrap();
        let mut words = 1024;
        loop {
            if vm.heap.alloc(Kind::Values, words).is_err() {
                if words == 0 {
                    break;
                }
                words /= 2;
            }
        }
        assert_eq!(vm.run(1), Status::Spent);
        assert!(vm.collection != Collection::Off);
        assert!(!vm.waits_for(1));
        assert!(!vm.deliver(1, int(1)));
        assert_eq!(go(vm, fuel), Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), b"v\n");
    });
}

/// A module with `a = bytearray(40000)`, the function `cb` with the body that
/// `change` writes, and then the statements that `rest` writes.
fn changing(
    change: impl FnOnce(&mut Image, Asm) -> Asm,
    rest: impl FnOnce(&mut Image, Asm) -> Asm,
) -> Vec<u8> {
    let mut image = Image::new();
    let [a, cb, bytearray] = ["a", "cb", "bytearray"].map(|name| image.name(name));
    let body = change(&mut image, Asm::default());
    let body = body.op(LOAD_CONST_NONE).op(RETURN_VALUE).end();
    let code = define(&[cb])
        .with(LOAD_NAME, bytearray)
        .int(40_000)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, a);
    let code = rest(&mut image, code);
    let function = Func {
        name: cb,
        n_state: 8,
        code: body,
        ..Func::default()
    };
    image.build(module(0, std::vec![function], code.end()))
}

/// `a[:] = bytes()`
fn empties(image: &mut Image, code: Asm) -> Asm {
    let [a, bytes] = ["a", "bytes"].map(|name| image.name(name));
    code.with(LOAD_GLOBAL, bytes)
        .with(CALL_FUNCTION, 0)
        .with(LOAD_GLOBAL, a)
        .op(LOAD_CONST_NONE)
        .op(LOAD_CONST_NONE)
        .with(BUILD_SLICE, 2)
        .op(STORE_SUBSCR)
}

/// `print(len(value))` for the value that `value` pushes.
fn say_len(image: &mut Image, code: Asm, value: impl FnOnce(Asm) -> Asm) -> Asm {
    let [print, len] = ["print", "len"].map(|name| image.name(name));
    show(code, print, |code| {
        value(code.with(LOAD_NAME, len)).with(CALL_FUNCTION, 1)
    })
}

/// Whether `frame` is a `TEXT_JOB` that does `op`.
fn runs(vm: &Vm<'_>, frame: &Frame, op: Op) -> bool {
    if frame.function != object::TEXT_JOB {
        return false;
    }
    let base = frame.base as usize;
    let slots = <&[Value; SLOTS]>::try_from(&vm.stack[base..base + SLOTS]).unwrap();
    Job::load(slots).unwrap().op == op
}

fn searches(vm: &Vm<'_>, frame: &Frame) -> bool {
    runs(vm, frame, Op::Find)
}

/// Asks for a call of `cb` before every step of the job, which `job` tells by
/// its frame, and expects the output.
fn call_during(image: &[u8], job: impl Fn(&Vm<'_>, &Frame) -> bool, expected: &[u8]) {
    let room = Room {
        arena: 512 * 1024,
        ..Room::default()
    };
    let asks = |vm: &mut Vm<'_>| {
        let mut steps = 0;
        for _ in 0..10_000 {
            assert_eq!(vm.run(1), Status::Spent);
            if vm.frame().is_ok_and(|f| job(vm, &f)) {
                let cb = vm.global(vm.globals, "cb").unwrap();
                vm.interrupt(cb, &[]);
                steps += 1;
            } else if steps > 0 {
                break;
            }
        }
        assert!(steps > 1, "the job takes steps");
        // The call has not started on top of the job.
        let mut frames = vm.frames.iter().take(vm.depth);
        assert!(!frames.any(|f| job(vm, f)));
    };
    run_with(room, image, asks, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        assert_eq!(output(vm), expected);
    });
}

/// ```python
/// def cb():
///     a[:] = bytes()
/// a = bytearray(40000)
/// print(len(bytes(a)))
/// print(len(a))
/// ```
#[test]
fn a_call_waits_for_a_job_that_reads_a_bytearray() {
    let image = changing(empties, |image, code| {
        let [a, bytes] = ["a", "bytes"].map(|name| image.name(name));
        let code = say_len(image, code, |code| {
            code.with(LOAD_NAME, bytes)
                .with(LOAD_NAME, a)
                .with(CALL_FUNCTION, 1)
        });
        say_len(image, code, |code| code.with(LOAD_NAME, a))
    });
    let job = |_: &Vm<'_>, f: &Frame| f.function == object::BYTES_NEW && f.phase == 1;
    call_during(&image, job, b"40000\n0\n");
}

/// As above, with `bytes(memoryview(a))`: a job that reads through a view.
#[test]
fn a_call_waits_for_a_job_that_reads_through_a_view() {
    let image = changing(empties, |image, code| {
        let [a, bytes, view] = ["a", "bytes", "memoryview"].map(|name| image.name(name));
        let code = say_len(image, code, |code| {
            code.with(LOAD_NAME, bytes)
                .with(LOAD_NAME, view)
                .with(LOAD_NAME, a)
                .with(CALL_FUNCTION, 1)
                .with(CALL_FUNCTION, 1)
        });
        say_len(image, code, |code| code.with(LOAD_NAME, a))
    });
    let job = |_: &Vm<'_>, f: &Frame| f.function == object::BYTES_NEW && f.phase == 1;
    call_during(&image, job, b"40000\n0\n");
}

/// `print(len(bytes().join([a, bytearray(40000)])))`, while `cb` makes `a`
/// shorter.
#[test]
fn a_call_waits_for_a_join_that_writes() {
    let image = changing(empties, |image, code| {
        let [a, bytes, bytearray, join] =
            ["a", "bytes", "bytearray", "join"].map(|name| image.name(name));
        let code = say_len(image, code, |code| {
            code.with(LOAD_NAME, bytes)
                .with(CALL_FUNCTION, 0)
                .with(LOAD_METHOD, join)
                .with(LOAD_NAME, a)
                .with(LOAD_NAME, bytearray)
                .int(40_000)
                .with(CALL_FUNCTION, 1)
                .with(BUILD_LIST, 2)
                .with(CALL_METHOD, 1)
        });
        say_len(image, code, |code| code.with(LOAD_NAME, a))
    });
    let job = |_: &Vm<'_>, f: &Frame| f.function == object::BYTES_JOIN && f.phase >= 3;
    call_during(&image, job, b"80000\n0\n");
}

/// `a += bytearray(40000)`, while `cb` appends to `a`: its byte comes after
/// what was added.
#[test]
fn a_call_waits_for_a_splice() {
    let appends = |image: &mut Image, code: Asm| {
        let [a, append] = ["a", "append"].map(|name| image.name(name));
        code.with(LOAD_GLOBAL, a)
            .with(LOAD_METHOD, append)
            .small(1)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
    };
    let image = changing(appends, |image, code| {
        let [a, bytearray] = ["a", "bytearray"].map(|name| image.name(name));
        let code = code
            .with(LOAD_NAME, a)
            .with(LOAD_NAME, bytearray)
            .int(40_000)
            .with(CALL_FUNCTION, 1)
            .binary(crate::BinaryOp::InplaceAdd)
            .with(STORE_NAME, a);
        say_len(image, code, |code| code.with(LOAD_NAME, a))
    });
    let job = |_: &Vm<'_>, f: &Frame| f.function == object::BYTEARRAY_IEXTEND && f.phase == 3;
    call_during(&image, job, b"80001\n");
}

/// Runs until the frame that `job` tells is on top, asks for a call of `cb`
/// and expects its frame on top of that one at once.
fn call_starts_at(image: &[u8], job: impl Fn(&Vm<'_>, &Frame) -> bool) {
    let asks = move |vm: &mut Vm<'_>| {
        for _ in 0..10_000 {
            assert_eq!(vm.run(1), Status::Spent);
            if vm.frame().is_ok_and(|f| job(vm, &f)) {
                break;
            }
        }
        let cb = vm.global(vm.globals, "cb").unwrap();
        assert!(vm.interrupt(cb, &[]));
        assert_eq!(vm.run(1), Status::Spent);
        assert_eq!(vm.frame().unwrap().function, object::INTERRUPT);
        let below = vm.frames.get(vm.depth - 2).unwrap();
        assert!(job(vm, below));
    };
    let room = Room {
        arena: 512 * 1024,
        ..Room::default()
    };
    run_with(room, image, asks, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
    });
}

#[test]
fn a_call_comes_in_during_a_long_operator_and_between_items() {
    let nothing = |_: &mut Image, code: Asm| code;
    let power = changing(nothing, |_, code| {
        code.small(3)
            .int(3000)
            .binary(crate::BinaryOp::Power)
            .op(POP_TOP)
    });
    call_starts_at(&power, |_, f| f.function == object::LONG_JOB);
    let extends = changing(nothing, |image, code| {
        let [a, extend] = ["a", "extend"].map(|name| image.name(name));
        code.with(LOAD_NAME, a)
            .with(LOAD_METHOD, extend)
            .small(1)
            .small(2)
            .with(BUILD_LIST, 2)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
    });
    call_starts_at(&extends, |_, f| {
        f.function == object::BYTEARRAY_EXTEND && f.phase == 1
    });
}

/// `value.find(needle)`, printed.
fn say_find(
    image: &mut Image,
    code: Asm,
    value: impl FnOnce(&mut Image, Asm) -> Asm,
    needle: impl FnOnce(&mut Image, Asm) -> Asm,
) -> Asm {
    let [print, find] = ["print", "find"].map(|name| image.name(name));
    let code = value(image, code.with(LOAD_NAME, print));
    let code = needle(image, code.with(LOAD_METHOD, find));
    code.with(CALL_METHOD, 1).with(CALL_FUNCTION, 1).op(POP_TOP)
}

/// ```python
/// print(('x' * 4000).find('x' * 100 + 'y'))
/// ```
#[test]
fn a_call_comes_in_during_a_long_search_in_a_str() {
    let nothing = |_: &mut Image, code: Asm| code;
    let image = changing(nothing, |image, code| {
        let [x, y] = ["x", "y"].map(|name| image.name(name));
        say_find(
            image,
            code,
            |_, code| {
                code.with(LOAD_CONST_STRING, x)
                    .int(4000)
                    .binary(crate::BinaryOp::Multiply)
            },
            |_, code| {
                code.with(LOAD_CONST_STRING, x)
                    .int(100)
                    .binary(crate::BinaryOp::Multiply)
                    .with(LOAD_CONST_STRING, y)
                    .binary(crate::BinaryOp::Add)
            },
        )
    });
    call_starts_at(&image, searches);
}

/// The same search in a `bytearray`, while `cb` empties it:
/// `print(a.find(bytes(100) + bytes([1])))`.
#[test]
fn a_call_waits_for_a_long_search_in_a_bytearray() {
    let image = changing(empties, |image, code| {
        let [a, bytes] = ["a", "bytes"].map(|name| image.name(name));
        say_find(
            image,
            code,
            |_, code| code.with(LOAD_NAME, a),
            |_, code| {
                code.with(LOAD_NAME, bytes)
                    .int(100)
                    .with(CALL_FUNCTION, 1)
                    .with(LOAD_NAME, bytes)
                    .small(1)
                    .with(BUILD_LIST, 1)
                    .with(CALL_FUNCTION, 1)
                    .binary(crate::BinaryOp::Add)
            },
        )
    });
    call_during(&image, searches, b"-1\n");
}

/// A view over `bytes` cannot change:
/// `print(memoryview(bytes(40000)) == bytes(40000))`.
#[test]
fn a_call_comes_in_during_a_long_comparison_through_a_view_of_bytes() {
    let nothing = |_: &mut Image, code: Asm| code;
    let image = changing(nothing, |image, code| {
        let [print, bytes, view] = ["print", "bytes", "memoryview"].map(|name| image.name(name));
        let code = code
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, view)
            .with(LOAD_NAME, bytes)
            .int(40_000)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .with(LOAD_NAME, bytes)
            .int(40_000)
            .with(CALL_FUNCTION, 1);
        code.binary(crate::BinaryOp::Equal)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
    });
    call_starts_at(&image, |vm, f| runs(vm, f, Op::Compare));
}
