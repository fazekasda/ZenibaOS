extern crate std;

use std::vec::Vec;

use super::testing::{Asm, Image, Room, run, run_with};
use super::*;
use crate::Later;
use crate::opcode::*;

/// ```python
/// x = 1
/// y = x
/// s = "y"
/// n = -1000
/// ```
#[test]
fn constants_and_names() {
    let mut image = Image::new();
    let [x, y, s, n] = ["x", "y", "s", "n"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, x)
        .with(STORE_GLOBAL, y)
        .with(LOAD_CONST_STRING, y)
        .with(STORE_NAME, s)
        .int(-1000)
        .with(STORE_NAME, n)
        .end();
    let image = image.build(Image::module(1, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        let globals = vm.globals;
        assert_eq!(vm.global(globals, "x"), Value::int(1));
        assert_eq!(vm.global(globals, "y"), Value::int(1));
        assert_eq!(vm.global(globals, "n"), Value::int(-1000));
        let s = vm.global(globals, "s").unwrap();
        assert_eq!(vm.text(s), b"y");
        let name = vm.global(globals, "__name__").unwrap();
        assert_eq!(vm.text(name), b"__main__");
    });
}

#[test]
fn the_stack_opcodes_move_the_operands() {
    let mut image = Image::new();
    let names = ["a", "b", "c", "d", "e", "f", "g", "h", "i"].map(|name| image.name(name));
    let [a, b, c, d, e, f, g, h, i] = names;
    let code = Asm::default()
        .small(1)
        .small(2)
        .op(ROT_TWO)
        .with(STORE_NAME, a)
        .with(STORE_NAME, b)
        // 1 2 3 becomes 3 1 2.
        .small(1)
        .small(2)
        .small(3)
        .op(ROT_THREE)
        .with(STORE_NAME, c)
        .with(STORE_NAME, d)
        .with(STORE_NAME, e)
        // 4 5 becomes 4 5 4 5.
        .small(4)
        .small(5)
        .op(DUP_TOP_TWO)
        .with(STORE_NAME, f)
        .with(STORE_NAME, g)
        .op(POP_TOP)
        .op(DUP_TOP)
        .with(STORE_NAME, h)
        .with(STORE_NAME, i)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        let globals = vm.globals;
        let expected = [1, 2, 2, 1, 3, 5, 4, 4, 4];
        for (name, value) in ["a", "b", "c", "d", "e", "f", "g", "h", "i"]
            .iter()
            .zip(expected)
        {
            assert_eq!(vm.global(globals, name), Value::int(value), "{name}");
        }
    });
}

#[test]
fn a_jump_skips_instructions() {
    let mut image = Image::new();
    let x = image.name("x");
    let code = Asm::default()
        .small(1)
        .with(STORE_NAME, x)
        .jump(JUMP, 0)
        .small(2)
        .with(STORE_NAME, x)
        .label(0)
        .end();
    let image = image.build(Image::module(1, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        let globals = vm.globals;
        assert_eq!(vm.global(globals, "x"), Value::int(1));
    });
}

#[test]
fn a_missing_name_fails_with_its_error() {
    let mut image = Image::new();
    let nope = image.name("nope");
    let load = Asm::default().with(LOAD_NAME, nope).op(POP_TOP).end();
    let delete = Asm::default().with(DELETE_NAME, nope).end();
    let local = Asm::default().load(0).op(POP_TOP).end();
    let gone = Asm::default()
        .small(1)
        .with(STORE_GLOBAL, nope)
        .with(DELETE_GLOBAL, nope)
        .with(LOAD_GLOBAL, nope)
        .op(POP_TOP)
        .end();
    for (code, error) in [
        (load, "name"),
        (delete, "key"),
        (local, "local"),
        (gone, "name"),
    ] {
        let image = image.build(Image::module(2, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            let found = match vm.error().unwrap() {
                Error::NameNotDefined(name) => {
                    assert_eq!(vm.text(name), b"nope");
                    "name"
                }
                Error::Key(name) => {
                    assert_eq!(vm.text(name), b"nope");
                    "key"
                }
                Error::LocalUnbound => "local",
                _ => "other",
            };
            assert_eq!(found, error);
        });
    }
}

#[test]
fn a_cell_holds_a_local() {
    let mut image = Image::new();
    let x = image.name("x");
    let code = Asm::default()
        .small(7)
        .with(STORE_DEREF, 0)
        .with(LOAD_DEREF, 0)
        .with(STORE_NAME, x)
        .with(DELETE_DEREF, 0)
        .with(LOAD_DEREF, 0)
        .op(POP_TOP)
        .end();
    let mut module = Image::module(2, code);
    module.cells = std::vec![0];
    let image = image.build(module);
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::LocalUnbound));
        let globals = vm.globals;
        assert_eq!(vm.global(globals, "x"), Value::int(7));
    });
}

#[test]
fn bytecode_that_breaks_the_stack_is_corrupt() {
    let mut image = Image::new();
    let x = image.name("x");
    let under = Asm::default().op(POP_TOP).end();
    let over = Asm::default().small(1).small(2).end();
    let null = Asm::default().op(LOAD_NULL).with(STORE_NAME, x).end();
    let cell = Asm::default()
        .small(1)
        .store(0)
        .with(LOAD_DEREF, 0)
        .op(POP_TOP)
        .end();
    let rotate = Asm::default().small(1).op(ROT_TWO).end();
    for (n_state, code) in [(1, under), (1, over), (1, null), (2, cell), (2, rotate)] {
        let image = image.build(Image::module(n_state, code));
        run(Room::default(), &image, |_, status| {
            assert_eq!(status, Status::Corrupt);
        });
    }
}

#[test]
fn a_part_that_does_not_exist_yet_says_which() {
    let image = Image::new();
    let mut image = image;
    // `type("r", (range,), {})`: this built-in base is not there yet.
    let [kind, range] = ["type", "range"].map(|n| image.name(n));
    let code = Asm::default()
        .with(LOAD_NAME, kind)
        .with(LOAD_CONST_STRING, range)
        .with(LOAD_NAME, range)
        .with(BUILD_TUPLE, 1)
        .with(BUILD_MAP, 0)
        .with(CALL_FUNCTION, 3)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::NotImplemented(Later::Rs13)));
    });
}

/// Stores `n` globals `g0`, `g1`, … with their numbers.
fn many_globals(n: i32) -> Vec<u8> {
    let mut image = Image::new();
    let mut code = Asm::default();
    for i in 0..n {
        let name = image.name(&std::format!("g{i}"));
        code = code.int(i).with(STORE_NAME, name);
    }
    image.build(Image::module(1, code.end()))
}

fn check_many_globals(vm: &mut Vm<'_>, status: Status, n: i32) {
    assert_eq!(status, Status::Finished);
    let globals = vm.globals;
    assert_eq!(dict::len(&vm.heap, globals), Ok(n as usize + 1));
    for i in 0..n {
        let name = std::format!("g{i}");
        assert_eq!(vm.global(globals, &name), Value::int(i), "{name}");
    }
}

#[test]
fn a_collection_in_the_middle_of_a_program_loses_nothing() {
    let image = many_globals(60);
    for fuel in [1, 5, u32::MAX] {
        let room = Room {
            arena: 4096,
            fuel,
            ..Room::default()
        };
        // The program gets its frame and globals first. Then garbage fills the
        // arena, so the first allocation that does not fit what is left
        // collects while they are live.
        let fill = |vm: &mut Vm<'_>| {
            while vm.state != State::Running {
                assert_eq!(vm.run(1), Status::Spent);
            }
            assert_eq!(vm.depth, 1);
            assert!(!vm.globals.is_null());
            assert_eq!(vm.heap.stats().collections, 0);
            while vm.heap.alloc(Kind::Raw, 64).is_ok() {}
        };
        run_with(room, &image, fill, |vm, status| {
            assert!(vm.heap.stats().collections >= 1);
            check_many_globals(vm, status, 60);
        });
    }
}

#[test]
fn an_arena_that_is_too_small_fails_with_memory_error() {
    let image = many_globals(300);
    let room = Room {
        arena: 2048,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::MemoryError));
    });
}

#[test]
fn a_run_with_little_fuel_returns_and_goes_on() {
    let image = many_globals(20);
    let room = Room {
        fuel: 1,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        check_many_globals(vm, status, 20)
    });
}

#[test]
fn a_stack_too_small_for_the_module_is_recursion() {
    let image = Image::new().build(Image::module(20, Asm::default().end()));
    let room = Room {
        stack: 10,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::Recursion));
    });
}
