extern crate std;

use std::vec::Vec;

use super::testing::{Asm, Image, Output, Room, run};
use super::*;
use crate::BinaryOp;
use crate::object;
use crate::opcode::*;

pub(super) fn output(vm: &mut Vm<'_>) -> Vec<u8> {
    let host = vm.host.as_any().downcast_mut::<Output>().unwrap();
    host.0.clone()
}

/// Runs the image with all the fuel at once and with one unit at a time, and
/// expects it to finish with this output.
pub(super) fn prints(arena: usize, image: &[u8], expected: &str) {
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena,
            fuel,
            ..Room::default()
        };
        run(room, image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), expected.as_bytes(), "fuel {fuel}");
        });
    }
}

/// `print(class(args))`, where the code pushes `count` arguments.
fn printed(image: &mut Image, class: &str, args: impl FnOnce(Asm) -> Asm, count: u32) -> Asm {
    let [print, class] = ["print", class].map(|name| image.name(name));
    let code = Asm::default().with(LOAD_NAME, print).with(LOAD_NAME, class);
    args(code).with(CALL_FUNCTION, count).with(CALL_FUNCTION, 1)
}

/// ```python
/// print(ValueError())
/// print(ValueError("a'b", "c\nd"))
/// print(KeyError("k"))
/// print(OSError(2))
/// print(OSError(2, "x"))
/// print(ValueError(ValueError(-7)))
/// print(OSError(1000, None))
/// ```
#[test]
fn an_exception_prints_its_arguments() {
    let mut image = Image::new();
    let [quote, newline, k, x] = ["a'b", "c\nd", "k", "x"].map(|text| image.name(text));
    let [print, value_error] = ["print", "ValueError"].map(|name| image.name(name));
    let parts = [
        printed(&mut image, "ValueError", |a| a, 0),
        printed(
            &mut image,
            "ValueError",
            |a| {
                a.with(LOAD_CONST_STRING, quote)
                    .with(LOAD_CONST_STRING, newline)
            },
            2,
        ),
        printed(&mut image, "KeyError", |a| a.with(LOAD_CONST_STRING, k), 1),
        printed(&mut image, "OSError", |a| a.small(2), 1),
        printed(
            &mut image,
            "OSError",
            |a| a.small(2).with(LOAD_CONST_STRING, x),
            2,
        ),
        Asm::default()
            .with(LOAD_NAME, print)
            .with(LOAD_NAME, value_error)
            .with(LOAD_NAME, value_error)
            .int(-7)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1),
        printed(
            &mut image,
            "OSError",
            |a| a.int(1000).op(LOAD_CONST_NONE),
            2,
        ),
    ];
    let code = parts
        .into_iter()
        .fold(Asm::default(), |code, part| code.append(part.op(POP_TOP)));
    let image = image.build(Image::module(6, code.end()));
    let expected = "\n\
                    (\"a'b\", 'c\\nd')\n\
                    k\n\
                    [Errno 2] ENOENT\n\
                    [Errno 2] ENOENT: x\n\
                    -7\n\
                    (1000, None)\n";
    prints(16 * 1024, &image, expected);
}

/// ```python
/// e = ValueError("a", 1)
/// print(e.args)
/// ```
/// and what `.value`, `.errno` and `__class__` give.
#[test]
fn an_exception_has_its_attributes() {
    let mut image = Image::new();
    let [e, a, value, errno, class, name, x, y, z, w] = [
        "e",
        "a",
        "value",
        "errno",
        "__class__",
        "__name__",
        "x",
        "y",
        "z",
        "w",
    ]
    .map(|name| image.name(name));
    let [value_error, args] = ["ValueError", "args"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, value_error)
        .with(LOAD_CONST_STRING, a)
        .small(1)
        .with(CALL_FUNCTION, 2)
        .with(STORE_NAME, e)
        .with(LOAD_NAME, e)
        .with(LOAD_ATTR, value)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, e)
        .with(LOAD_ATTR, errno)
        .with(STORE_NAME, y)
        .with(LOAD_NAME, e)
        .with(LOAD_ATTR, args)
        .with(STORE_NAME, z)
        .with(LOAD_NAME, e)
        .with(LOAD_ATTR, class)
        .with(LOAD_ATTR, name)
        .with(STORE_NAME, w)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        let globals = vm.globals;
        let x = vm.global(globals, "x").unwrap();
        assert_eq!(vm.text(x), b"a");
        assert_eq!(vm.global(globals, "y"), Some(x));
        let z = vm.global(globals, "z").unwrap();
        let z = vm.heap.values(z).unwrap();
        assert_eq!(z.len(), 2);
        assert_eq!(z.get(1), Value::int(1));
        let w = vm.global(globals, "w").unwrap();
        assert_eq!(vm.text(w), b"ValueError");
    });
}

/// `value` matched against `classes` for each pair, stored as `r0`, `r1`, …
#[test]
fn a_class_matches_itself_and_its_bases() {
    let cases: [(&str, &[&str], bool); 6] = [
        ("KeyError", &["KeyError"], true),
        ("KeyError", &["LookupError"], true),
        ("KeyError", &["BaseException"], true),
        ("ValueError", &["TypeError", "ValueError"], true),
        ("KeyboardInterrupt", &["Exception"], false),
        ("Exception", &["TypeError"], false),
    ];
    let mut image = Image::new();
    let mut code = Asm::default();
    for (at, (raised, classes, _)) in cases.iter().enumerate() {
        let result = image.name(&std::format!("r{at}"));
        let raised = image.name(raised);
        code = code.with(LOAD_NAME, raised).with(CALL_FUNCTION, 0);
        for class in classes.iter() {
            let class = image.name(class);
            code = code.with(LOAD_NAME, class);
        }
        if classes.len() > 1 {
            code = code.with(BUILD_TUPLE, classes.len() as u32);
        }
        code = code
            .binary(BinaryOp::ExceptionMatch)
            .with(STORE_NAME, result);
    }
    let image = image.build(Image::module(4, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        let globals = vm.globals;
        for (at, (_, _, expected)) in cases.iter().enumerate() {
            let result = vm.global(globals, &std::format!("r{at}"));
            assert_eq!(result, Some(Value::bool(*expected)), "case {at}");
        }
    });
}

#[test]
fn a_match_with_what_is_no_class_is_a_type_error() {
    let image = Image::new();
    let code = Asm::default()
        .small(1)
        .small(2)
        .binary(BinaryOp::ExceptionMatch)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(2, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert!(matches!(
            vm.error(),
            Some(Error::UnsupportedBinary {
                op: BinaryOp::ExceptionMatch,
                ..
            })
        ));
        let exception = vm.exception().unwrap();
        let class = crate::exception::class_of(&vm.heap, exception).unwrap();
        assert_eq!(class, object::TYPE_ERROR);
    });
}

#[test]
fn an_exception_takes_no_keyword_arguments() {
    let mut image = Image::new();
    let [value_error, key] = ["ValueError", "key"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, value_error)
        .with(LOAD_CONST_STRING, key)
        .small(1)
        .with(CALL_FUNCTION, 1 << 8)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::NoKeywords));
    });
}

/// The name in the message comes from the program, so it lies in the arena.
#[test]
fn a_name_error_has_its_message_as_argument_and_text() {
    let mut image = Image::new();
    let missing = image.name("missing");
    let code = Asm::default().with(LOAD_NAME, missing).op(POP_TOP).end();
    let image = image.build(Image::module(1, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        let exception = vm.exception().unwrap();
        let args = crate::exception::args(&mut vm.context(), exception).unwrap();
        let args = vm.heap.values(args).unwrap();
        assert_eq!(args.len(), 1);
        let message = args.get(0).unwrap();
        assert_eq!(vm.text(message), b"name 'missing' isn't defined");
        crate::exception::text::print(&mut vm.context(), exception).unwrap();
        assert_eq!(output(vm), b"name 'missing' isn't defined");
    });
}

/// `l = []` and then `l.append(1)` for ever.
#[test]
fn a_memory_error_has_no_arguments() {
    let mut image = Image::new();
    let [l, append] = ["l", "append"].map(|name| image.name(name));
    let code = Asm::default()
        .with(BUILD_LIST, 0)
        .with(STORE_NAME, l)
        .label(0)
        .with(LOAD_NAME, l)
        .with(LOAD_METHOD, append)
        .small(1)
        .with(CALL_METHOD, 1)
        .op(POP_TOP)
        .jump(JUMP, 0)
        .end();
    let image = image.build(Image::module(4, code));
    let room = Room {
        arena: 4096,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        let exception = vm.exception().unwrap();
        let args = crate::exception::args(&mut vm.context(), exception).unwrap();
        assert_eq!(args, Value::EMPTY_TUPLE);
    });
}

/// `except (ValueError, 1):` names the type of the item that is no class.
#[test]
fn a_match_with_a_tuple_names_the_item_that_is_no_class() {
    let mut image = Image::new();
    let [key_error, value_error] = ["KeyError", "ValueError"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, key_error)
        .with(CALL_FUNCTION, 0)
        .with(LOAD_NAME, value_error)
        .small(1)
        .with(BUILD_TUPLE, 2)
        .binary(BinaryOp::ExceptionMatch)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(
            vm.error(),
            Some(Error::UnsupportedBinary {
                op: BinaryOp::ExceptionMatch,
                left: crate::names::KEY_ERROR,
                right: crate::names::INT,
            })
        );
    });
}
