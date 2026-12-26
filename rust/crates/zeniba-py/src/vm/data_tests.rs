extern crate std;

use std::vec::Vec;

use super::testing::{Asm, Image, Room, run, run_with};
use super::*;
use crate::opcode::*;
use crate::ops::{BinaryOp, UnaryOp};
use crate::{Later, list};

/// The items of the list in the global `name`.
fn items(vm: &mut Vm<'_>, name: &str) -> Vec<Value> {
    let globals = vm.globals;
    let target = vm.global(globals, name).unwrap();
    let len = list::len(&vm.heap, target).unwrap();
    (0..len)
        .map(|at| list::get(&vm.heap, target, at).unwrap().unwrap())
        .collect()
}

fn int(n: i32) -> Value {
    Value::int(n).unwrap()
}

fn expect(vm: &mut Vm<'_>, name: &str, value: Value) {
    let globals = vm.globals;
    assert_eq!(vm.global(globals, name), Some(value), "{name}");
}

/// ```python
/// s = 0
/// i = 0
/// while i < 10:
///     s += i
///     i += 1
/// ```
fn sum_loop(image: &mut Image) -> Asm {
    let [s, i] = ["s", "i"].map(|name| image.name(name));
    Asm::default()
        .small(0)
        .with(STORE_NAME, s)
        .small(0)
        .with(STORE_NAME, i)
        .jump(JUMP, 1)
        .label(0)
        .with(LOAD_NAME, s)
        .with(LOAD_NAME, i)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, s)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, i)
        .label(1)
        .with(LOAD_NAME, i)
        .small(10)
        .binary(BinaryOp::Less)
        .jump(POP_JUMP_IF_TRUE, 0)
        .end()
}

#[test]
fn a_loop_counts_to_ten_with_any_fuel() {
    let mut image = Image::new();
    let code = sum_loop(&mut image);
    let image = image.build(Image::module(2, code));
    for fuel in [1, 2, 7, u32::MAX] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{fuel}");
            expect(vm, "s", int(45));
            expect(vm, "i", int(10));
        });
    }
}

#[test]
fn operators_on_small_integers_and_booleans() {
    use BinaryOp::*;
    let cases = [
        // The quotient goes towards minus infinity.
        (FloorDivide, -7, 2, int(-4)),
        (Modulo, -7, 2, int(1)),
        (Modulo, 7, -2, int(-1)),
        (Power, 2, 10, int(1024)),
        (Lshift, 1, 29, int(536_870_912)),
        (Rshift, -16, 2, int(-4)),
        (Rshift, -16, 40, int(-1)),
        (Subtract, 3, 10, int(-7)),
        (Multiply, -6, 7, int(-42)),
        (Xor, 5, 3, int(6)),
        (LessEqual, 3, 3, Value::TRUE),
        (More, 3, 3, Value::FALSE),
        (NotEqual, 3, 4, Value::TRUE),
    ];
    for (op, a, b, expected) in cases {
        let mut image = Image::new();
        let r = image.name("r");
        let code = Asm::default()
            .int(a)
            .int(b)
            .binary(op)
            .with(STORE_NAME, r)
            .end();
        let image = image.build(Image::module(2, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{op:?} {a} {b}");
            expect(vm, "r", expected);
        });
    }
}

#[test]
fn unary_operators_and_booleans_in_arithmetic() {
    let mut image = Image::new();
    let [a, b, c, d, e] = ["a", "b", "c", "d", "e"].map(|name| image.name(name));
    let code = Asm::default()
        .small(5)
        .unary(UnaryOp::Invert)
        .with(STORE_NAME, a)
        .small(0)
        .unary(UnaryOp::Not)
        .with(STORE_NAME, b)
        .op(LOAD_CONST_TRUE)
        .unary(UnaryOp::Negative)
        .with(STORE_NAME, c)
        .op(LOAD_CONST_TRUE)
        .op(LOAD_CONST_TRUE)
        .binary(BinaryOp::Add)
        .with(STORE_NAME, d)
        .op(LOAD_CONST_TRUE)
        .small(1)
        .binary(BinaryOp::Equal)
        .with(STORE_NAME, e)
        .end();
    let image = image.build(Image::module(2, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        expect(vm, "a", int(-6));
        expect(vm, "b", Value::TRUE);
        expect(vm, "c", int(-1));
        expect(vm, "d", int(2));
        expect(vm, "e", Value::TRUE);
    });
}

#[test]
fn operators_that_fail() {
    use BinaryOp::*;
    let cases = [
        (FloorDivide, 1, 0, Error::ZeroDivision),
        (Modulo, 1, 0, Error::ZeroDivision),
        (Lshift, 1, -1, Error::NegativeShift),
        (Add, Value::INT_MAX, 1, Error::NotImplemented(Later::Rs12)),
        (Lshift, 1, 30, Error::NotImplemented(Later::Rs12)),
        (Power, 3, 40, Error::NotImplemented(Later::Rs12)),
        (TrueDivide, 1, 2, Error::NotImplemented(Later::Rs12)),
    ];
    for (op, a, b, error) in cases {
        let image = Image::new().build(Image::module(
            2,
            Asm::default().int(a).int(b).binary(op).op(POP_TOP).end(),
        ));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "{op:?} {a} {b}");
            assert_eq!(vm.error(), Some(error), "{op:?} {a} {b}");
        });
    }
}

#[test]
fn an_operator_that_a_type_does_not_have_names_the_types() {
    let mut image = Image::new();
    let x = image.name("x");
    let code = Asm::default()
        .small(1)
        .with(LOAD_CONST_STRING, x)
        .binary(BinaryOp::InplaceAdd)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(2, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(
            vm.error(),
            Some(Error::UnsupportedBinary {
                op: BinaryOp::Add,
                left: crate::names::INT,
                right: crate::names::STR,
            })
        );
    });
}

/// ```python
/// l = [1, 2, 3]
/// l[0] = 10
/// del l[1]
/// a = l[0]
/// b = l[-1]
/// d = {"k": 5}
/// e = d["k"]
/// f = "k" in d
/// del d["k"]
/// g = "k" in d
/// h = () == ()
/// ```
#[test]
fn items_of_lists_and_dictionaries() {
    let mut image = Image::new();
    let [l, a, b, d, e, f, g, h, k] =
        ["l", "a", "b", "d", "e", "f", "g", "h", "k"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .small(3)
        .with(BUILD_LIST, 3)
        .with(STORE_NAME, l)
        .small(10)
        .with(LOAD_NAME, l)
        .small(0)
        .op(STORE_SUBSCR)
        .op(LOAD_NULL)
        .with(LOAD_NAME, l)
        .small(1)
        .op(STORE_SUBSCR)
        .with(LOAD_NAME, l)
        .small(0)
        .op(LOAD_SUBSCR)
        .with(STORE_NAME, a)
        .with(LOAD_NAME, l)
        .small(-1)
        .op(LOAD_SUBSCR)
        .with(STORE_NAME, b)
        .with(BUILD_MAP, 1)
        .small(5)
        .with(LOAD_CONST_STRING, k)
        .op(STORE_MAP)
        .with(STORE_NAME, d)
        .with(LOAD_NAME, d)
        .with(LOAD_CONST_STRING, k)
        .op(LOAD_SUBSCR)
        .with(STORE_NAME, e)
        .with(LOAD_CONST_STRING, k)
        .with(LOAD_NAME, d)
        .binary(BinaryOp::In)
        .with(STORE_NAME, f)
        .op(LOAD_NULL)
        .with(LOAD_NAME, d)
        .with(LOAD_CONST_STRING, k)
        .op(STORE_SUBSCR)
        .with(LOAD_CONST_STRING, k)
        .with(LOAD_NAME, d)
        .binary(BinaryOp::In)
        .with(STORE_NAME, g)
        .with(BUILD_TUPLE, 0)
        .with(BUILD_TUPLE, 0)
        .binary(BinaryOp::Equal)
        .with(STORE_NAME, h)
        .end();
    let image = image.build(Image::module(3, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        assert_eq!(items(vm, "l"), [int(10), int(3)]);
        expect(vm, "a", int(10));
        expect(vm, "b", int(3));
        expect(vm, "e", int(5));
        expect(vm, "f", Value::TRUE);
        expect(vm, "g", Value::FALSE);
        expect(vm, "h", Value::TRUE);
    });
}

#[test]
fn items_that_fail() {
    let mut image = Image::new();
    let k = image.name("k");
    let range = Asm::default()
        .with(BUILD_LIST, 0)
        .small(0)
        .op(LOAD_SUBSCR)
        .op(POP_TOP)
        .end();
    let missing = Asm::default()
        .with(BUILD_MAP, 0)
        .with(LOAD_CONST_STRING, k)
        .op(LOAD_SUBSCR)
        .op(POP_TOP)
        .end();
    let unhashable = Asm::default()
        .with(BUILD_MAP, 0)
        .small(1)
        .with(BUILD_LIST, 0)
        .op(STORE_MAP)
        .op(POP_TOP)
        .end();
    let frozen = Asm::default()
        .small(1)
        .small(2)
        .with(BUILD_TUPLE, 1)
        .small(0)
        .op(STORE_SUBSCR)
        .end();
    let codes = [range, missing, unhashable, frozen];
    for (code, expected) in codes.into_iter().zip(0..) {
        let image = image.build(Image::module(3, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "{expected}");
            let found = match vm.error().unwrap() {
                Error::IndexRange(name) => (name == crate::names::LIST).then_some(0),
                Error::Key(key) => (vm.text(key) == b"k").then_some(1),
                Error::Unhashable(name) => (name == crate::names::LIST).then_some(2),
                Error::NoItemAssignment(name) => (name == crate::names::TUPLE).then_some(3),
                _ => None,
            };
            assert_eq!(found, Some(expected));
        });
    }
}

/// ```python
/// a, b = (1, 2)
/// x, *y, z = [1, 2, 3, 4]
/// ```
#[test]
fn unpacking_puts_the_first_item_on_top() {
    let mut image = Image::new();
    let [a, b, x, y, z] = ["a", "b", "x", "y", "z"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .with(BUILD_TUPLE, 2)
        .with(UNPACK_SEQUENCE, 2)
        .with(STORE_NAME, a)
        .with(STORE_NAME, b)
        .small(1)
        .small(2)
        .small(3)
        .small(4)
        .with(BUILD_LIST, 4)
        .with(UNPACK_EX, 1 | 1 << 8)
        .with(STORE_NAME, x)
        .with(STORE_NAME, y)
        .with(STORE_NAME, z)
        .end();
    let image = image.build(Image::module(4, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        expect(vm, "a", int(1));
        expect(vm, "b", int(2));
        expect(vm, "x", int(1));
        assert_eq!(items(vm, "y"), [int(2), int(3)]);
        expect(vm, "z", int(4));
    });
}

#[test]
fn unpacking_the_wrong_number_of_items_fails() {
    for (n, error) in [(3, Error::TooFewValues(2)), (1, Error::TooManyValues(1))] {
        let code = Asm::default()
            .small(1)
            .small(2)
            .with(BUILD_TUPLE, 2)
            .with(UNPACK_SEQUENCE, n)
            .end();
        let image = Image::new().build(Image::module(3, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(error));
        });
    }
}

/// ```python
/// t = (1, 2, 3)
/// l = [x * 2 for x in t]      # and the same as a set and a dictionary
/// c = [ch for ch in "hé"]
/// ```
/// The comprehensions run in the module's own frame here.
#[test]
fn loops_over_tuples_and_text() {
    let mut image = Image::new();
    let [t, l, c, x, s, d, text] =
        ["t", "l", "c", "x", "s", "d", "hé"].map(|name| image.name(name));
    let code = Asm::default()
        .small(1)
        .small(2)
        .small(3)
        .with(BUILD_TUPLE, 3)
        .with(STORE_NAME, t)
        .with(BUILD_LIST, 0)
        .with(LOAD_NAME, t)
        .op(GET_ITER_STACK)
        .label(0)
        .forward(FOR_ITER, 1)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, x)
        .small(2)
        .binary(BinaryOp::Multiply)
        .with(STORE_COMP, 5 << 2)
        .jump(JUMP, 0)
        .label(1)
        .with(STORE_NAME, l)
        .with(BUILD_SET, 0)
        .with(LOAD_NAME, t)
        .op(GET_ITER_STACK)
        .label(2)
        .forward(FOR_ITER, 3)
        .with(STORE_COMP, 5 << 2 | 2)
        .jump(JUMP, 2)
        .label(3)
        .with(STORE_NAME, s)
        .with(BUILD_MAP, 0)
        .with(LOAD_NAME, t)
        .op(GET_ITER_STACK)
        .label(4)
        .forward(FOR_ITER, 5)
        // The value, then the key.
        .op(DUP_TOP)
        .with(STORE_COMP, 6 << 2 | 1)
        .jump(JUMP, 4)
        .label(5)
        .with(STORE_NAME, d)
        .with(BUILD_LIST, 0)
        .with(LOAD_CONST_STRING, text)
        .op(GET_ITER_STACK)
        .label(6)
        .forward(FOR_ITER, 7)
        .with(STORE_COMP, 5 << 2)
        .jump(JUMP, 6)
        .label(7)
        .with(STORE_NAME, c)
        .end();
    let image = image.build(Image::module(8, code));
    for fuel in [1, u32::MAX] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished);
            assert_eq!(items(vm, "l"), [int(2), int(4), int(6)]);
            let chars = items(vm, "c");
            assert_eq!(chars.len(), 2);
            assert_eq!(vm.text(chars[0]), b"h");
            assert_eq!(vm.text(chars[1]), "é".as_bytes());
            let globals = vm.globals;
            let set = vm.global(globals, "s").unwrap();
            let keys = crate::ops::types::set_keys(&vm.context(), set).unwrap();
            assert_eq!(dict::len(&vm.heap, keys), Ok(3));
            let map = vm.global(globals, "d").unwrap();
            assert_eq!(dict::get(&vm.heap, map, int(2)), Ok(Some(int(2))));
            assert_eq!(dict::len(&vm.heap, map), Ok(3));
        });
    }
}

/// A generator expression's loop: the iterator is an object in the second slot.
#[test]
fn a_loop_over_an_iterator_object() {
    let mut image = Image::new();
    let [it, x] = ["it", "x"].map(|name| image.name(name));
    let code = Asm::default()
        .small(4)
        .small(5)
        .with(BUILD_TUPLE, 2)
        .op(GET_ITER)
        .with(STORE_NAME, it)
        .op(LOAD_NULL)
        .with(LOAD_NAME, it)
        .op(LOAD_NULL)
        .op(LOAD_NULL)
        .label(0)
        .forward(FOR_ITER, 1)
        .with(STORE_NAME, x)
        .jump(JUMP, 0)
        .label(1)
        .end();
    let image = image.build(Image::module(5, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        expect(vm, "x", int(5));
    });
}

#[test]
fn conditional_jumps_keep_or_pop_the_value() {
    let mut image = Image::new();
    let [a, b] = ["a", "b"].map(|name| image.name(name));
    // `a = 0 or 7` and `b = 0 and 7`.
    let code = Asm::default()
        .small(0)
        .forward(JUMP_IF_TRUE_OR_POP, 0)
        .small(7)
        .label(0)
        .with(STORE_NAME, a)
        .small(0)
        .forward(JUMP_IF_FALSE_OR_POP, 1)
        .small(7)
        .label(1)
        .with(STORE_NAME, b)
        .end();
    let image = image.build(Image::module(1, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished);
        expect(vm, "a", int(7));
        expect(vm, "b", int(0));
    });
}

#[test]
fn slots_that_bytecode_filled_wrongly_are_corrupt() {
    let iterator = Asm::default()
        .small(1)
        .small(1)
        .small(1)
        .small(1)
        .forward(FOR_ITER, 0)
        .label(0)
        .end();
    let not_an_object = Asm::default()
        .op(LOAD_NULL)
        .small(1)
        .op(LOAD_NULL)
        .op(LOAD_NULL)
        .forward(FOR_ITER, 0)
        .label(0)
        .end();
    let not_a_dict = Asm::default()
        .with(BUILD_LIST, 0)
        .small(1)
        .small(1)
        .op(STORE_MAP)
        .end();
    let count = Asm::default().with(BUILD_TUPLE, 2).end();
    for code in [iterator, not_an_object, not_a_dict, count] {
        let image = Image::new().build(Image::module(5, code));
        run(Room::default(), &image, |_, status| {
            assert_eq!(status, Status::Corrupt);
        });
    }
}

/// ```python
/// i = 0
/// while i < 400:
///     l = [i]
///     i += 1
/// ```
#[test]
fn garbage_is_collected_in_the_middle_of_a_loop() {
    let mut image = Image::new();
    let [i, l] = ["i", "l"].map(|name| image.name(name));
    let code = Asm::default()
        .small(0)
        .with(STORE_NAME, i)
        .jump(JUMP, 1)
        .label(0)
        .with(LOAD_NAME, i)
        .with(BUILD_LIST, 1)
        .with(STORE_NAME, l)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, i)
        .label(1)
        .with(LOAD_NAME, i)
        .int(400)
        .binary(BinaryOp::Less)
        .jump(POP_JUMP_IF_TRUE, 0)
        .end();
    let image = image.build(Image::module(2, code));
    for fuel in [1, u32::MAX] {
        let room = Room {
            arena: 2048,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished);
            assert!(vm.heap.stats().collections >= 1);
            assert_eq!(items(vm, "l"), [int(399)]);
        });
    }
}

/// `l = None` and then `l = [l]` for ever.
#[test]
fn data_that_outgrows_the_arena_is_memory_error() {
    let mut image = Image::new();
    let l = image.name("l");
    let code = Asm::default()
        .op(LOAD_CONST_NONE)
        .with(STORE_NAME, l)
        .label(0)
        .with(LOAD_NAME, l)
        .with(BUILD_LIST, 1)
        .with(STORE_NAME, l)
        .jump(JUMP, 0)
        .end();
    let image = image.build(Image::module(1, code));
    let room = Room {
        arena: 2048,
        ..Room::default()
    };
    run(room, &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::MemoryError));
    });
}

/// A global that grows step by step keeps every entry.
#[test]
fn a_dictionary_that_grows_in_a_loop_keeps_its_entries() {
    let mut image = Image::new();
    let [d, i] = ["d", "i"].map(|name| image.name(name));
    let code = Asm::default()
        .with(BUILD_MAP, 0)
        .with(STORE_NAME, d)
        .small(0)
        .with(STORE_NAME, i)
        .jump(JUMP, 1)
        .label(0)
        .with(LOAD_NAME, i)
        .with(LOAD_NAME, d)
        .with(LOAD_NAME, i)
        .op(STORE_SUBSCR)
        .with(LOAD_NAME, i)
        .small(1)
        .binary(BinaryOp::InplaceAdd)
        .with(STORE_NAME, i)
        .label(1)
        .with(LOAD_NAME, i)
        .int(300)
        .binary(BinaryOp::Less)
        .jump(POP_JUMP_IF_TRUE, 0)
        .end();
    let image = image.build(Image::module(3, code));
    let room = Room {
        arena: 16 * 1024,
        fuel: 3,
        ..Room::default()
    };
    run_with(
        room,
        &image,
        |_| {},
        |vm, status| {
            assert_eq!(status, Status::Finished);
            let globals = vm.globals;
            let map = vm.global(globals, "d").unwrap();
            assert_eq!(dict::len(&vm.heap, map), Ok(300));
            for n in [0, 8, 9, 64, 299] {
                assert_eq!(dict::get(&vm.heap, map, int(n)), Ok(Some(int(n))));
            }
        },
    );
}

/// ```python
/// a = n == n
/// b = n != n
/// c = x == x
/// e = x != x
/// d = {}
/// d[n] = 1
/// f = n in d
/// g = d[n]
/// ```
///
/// `n` is a NaN and `x` is 1.5.
#[test]
fn a_nan_is_not_equal_to_itself_and_is_found_as_a_key() {
    let mut image = Image::new();
    let [n, x, a, b, c, d, e, f, g] =
        ["n", "x", "a", "b", "c", "d", "e", "f", "g"].map(|name| image.name(name));
    let mut code = Asm::default();
    for (operand, op, target) in [
        (n, BinaryOp::Equal, a),
        (n, BinaryOp::NotEqual, b),
        (x, BinaryOp::Equal, c),
        (x, BinaryOp::NotEqual, e),
    ] {
        code = code
            .with(LOAD_NAME, operand)
            .with(LOAD_NAME, operand)
            .binary(op)
            .with(STORE_NAME, target);
    }
    let code = code
        .with(BUILD_MAP, 0)
        .with(STORE_NAME, d)
        .small(1)
        .with(LOAD_NAME, d)
        .with(LOAD_NAME, n)
        .op(STORE_SUBSCR)
        .with(LOAD_NAME, n)
        .with(LOAD_NAME, d)
        .binary(BinaryOp::In)
        .with(STORE_NAME, f)
        .with(LOAD_NAME, d)
        .with(LOAD_NAME, n)
        .op(LOAD_SUBSCR)
        .with(STORE_NAME, g)
        .end();
    let image = image.build(Image::module(3, code));
    let floats = |vm: &mut Vm<'_>| {
        for (name, number) in [("n", f32::NAN), ("x", 1.5)] {
            let number = crate::float::new(&mut vm.heap, number).unwrap();
            let name = vm.names.intern(&mut vm.heap, name.as_bytes());
            let name = name.unwrap().unwrap();
            crate::dict::set(&mut vm.heap, vm.globals, name, number).unwrap();
        }
    };
    run_with(Room::default(), &image, floats, |vm, status| {
        assert_eq!(status, Status::Finished);
        expect(vm, "a", Value::FALSE);
        expect(vm, "b", Value::TRUE);
        expect(vm, "c", Value::TRUE);
        expect(vm, "e", Value::FALSE);
        expect(vm, "f", Value::TRUE);
        expect(vm, "g", int(1));
    });
}
