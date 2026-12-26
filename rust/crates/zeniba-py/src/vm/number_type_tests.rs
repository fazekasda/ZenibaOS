//! The types and built-in functions of numbers, in programs.

extern crate std;

use std::string::String;
use std::vec::Vec;

use super::exception_tests::prints;
use super::stepped_tests::show;
use super::testing::{Asm, Image, Room, run};
use super::*;
use crate::BinaryOp;
use crate::opcode::*;

/// `name(args)`, where `args` pushes `count` of them.
fn function(image: &mut Image, code: Asm, name: &str, count: u32, args: &[Operand]) -> Asm {
    let name = image.name(name);
    let mut code = code.with(LOAD_NAME, name);
    for &arg in args {
        code = load(image, code, arg);
    }
    code.with(CALL_FUNCTION, count)
}

#[derive(Clone, Copy)]
enum Operand {
    Int(i32),
    /// `1 << n`.
    Power(i32),
    /// `a / b`, which is a float.
    Ratio(i32, i32),
    Text(&'static str),
    None,
}

fn load(image: &mut Image, code: Asm, arg: Operand) -> Asm {
    match arg {
        Operand::Int(n) => code.int(n),
        Operand::Power(n) => code.small(1).int(n).binary(BinaryOp::Lshift),
        Operand::Ratio(a, b) => code.int(a).int(b).binary(BinaryOp::TrueDivide),
        Operand::Text(text) => {
            let name = image.name(text);
            code.with(LOAD_CONST_STRING, name)
        }
        Operand::None => code.op(LOAD_CONST_NONE),
    }
}

/// Prints each `name(args)` and expects its line.
fn check(cases: &[(&str, &[Operand], &str)]) {
    let mut image = Image::new();
    let print = image.name("print");
    let mut code = Asm::default();
    let mut expected = String::new();
    for &(name, args, line) in cases {
        let count = args.len() as u32;
        code = show(code, print, |code| {
            function(&mut image, code, name, count, args)
        });
        expected.push_str(line);
        expected.push('\n');
    }
    let image = image.build(Image::module(8, code.end()));
    prints(32 * 1024, &image, &expected);
}

#[test]
fn the_types_make_numbers() {
    use Operand::{Int, Power, Ratio, Text};
    check(&[
        ("int", &[], "0"),
        ("int", &[Ratio(-7, 2)], "-3"),
        ("int", &[Text(" 42 ")], "42"),
        ("int", &[Text("ff"), Int(16)], "255"),
        ("int", &[Text("0x10"), Int(0)], "16"),
        (
            "int",
            &[Text("12345678901234567890")],
            "12345678901234567890",
        ),
        ("int", &[Power(40)], "1099511627776"),
        ("float", &[], "0.0"),
        ("float", &[Int(3)], "3.0"),
        ("float", &[Text("2.5")], "2.5"),
        ("float", &[Power(31)], "2147483600.0"),
        ("bool", &[], "False"),
        ("bool", &[Power(40)], "True"),
        ("bool", &[Ratio(0, 1)], "False"),
    ]);
}

#[test]
fn numbers_are_written() {
    use Operand::{Int, None, Power, Ratio, Text};
    check(&[
        ("str", &[], ""),
        ("str", &[Text("a")], "a"),
        ("str", &[Int(-5)], "-5"),
        ("str", &[Power(70)], "1180591620717411303424"),
        ("repr", &[Ratio(1, 2)], "0.5"),
        ("repr", &[None], "None"),
        ("hex", &[Int(-255)], "-0xff"),
        ("hex", &[Power(72)], "0x1000000000000000000"),
        ("oct", &[Int(8)], "0o10"),
        ("bin", &[Int(5)], "0b101"),
    ]);
}

#[test]
fn the_functions_of_numbers() {
    use Operand::{Int, None, Power, Ratio};
    check(&[
        ("abs", &[Int(-3)], "3"),
        ("abs", &[Ratio(-1, 2)], "0.5"),
        ("pow", &[Int(3), Int(4)], "81"),
        ("pow", &[Int(3), Int(4), None], "81"),
        ("pow", &[Int(3), Int(4), Int(5)], "1"),
        ("pow", &[Int(2), Int(100), Int(1_000_000)], "205376"),
        ("hash", &[Int(7)], "7"),
        ("round", &[Ratio(5, 2)], "2"),
        ("round", &[Int(25), Int(-1)], "20"),
        ("round", &[Int(35), Int(-1)], "40"),
        ("round", &[Int(-26), Int(-1)], "-30"),
        ("round", &[Power(40), Int(-3)], "1099511628000"),
        ("round", &[Int(5), Int(2)], "5"),
    ]);
}

/// ```python
/// r = int.from_bytes(n.to_bytes(8, "little"), "little") for n = 2**40 + 5
/// ```
#[test]
fn an_integer_goes_to_bytes_and_back() {
    let mut image = Image::new();
    let [int, from, to, r] = ["int", "from_bytes", "to_bytes", "r"].map(|name| image.name(name));
    let [little, length, order] = ["little", "length", "byteorder"].map(|name| image.name(name));
    let code = Asm::default().with(LOAD_NAME, int).with(LOAD_METHOD, from);
    let code = code.small(1).small(40).binary(BinaryOp::Lshift).small(5);
    let code = code
        .binary(BinaryOp::Add)
        .with(LOAD_METHOD, to)
        .with(LOAD_CONST_STRING, length)
        .small(8)
        .with(LOAD_CONST_STRING, order)
        .with(LOAD_CONST_STRING, little)
        // Two keyword pairs.
        .with(CALL_METHOD, 2 << 8)
        .with(LOAD_CONST_STRING, little)
        .with(CALL_METHOD, 2)
        .with(STORE_NAME, r)
        .end();
    let image = image.build(Image::module(16, code));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Finished, "{:?}", vm.error());
        let globals = vm.globals;
        let r = vm.global(globals, "r").unwrap();
        assert_eq!(crate::int::to_i64(&vm.heap, r), Ok(Some((1 << 40) + 5)));
    });
}

/// `print(1, 3 ** 700, 2)`, where the power has more digits than `print`
/// writes at once.
#[test]
fn print_writes_a_long_integer_in_steps() {
    let mut image = Image::new();
    let [print, r] = ["print", "r"].map(|name| image.name(name));
    let code = Asm::default()
        .small(3)
        .int(700)
        .binary(BinaryOp::Power)
        .with(STORE_NAME, r)
        .with(LOAD_NAME, print)
        .small(1)
        .with(LOAD_NAME, r)
        .small(2)
        .with(CALL_FUNCTION, 3)
        .op(POP_TOP)
        .end();
    let image = image.build(Image::module(8, code));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let text: Vec<u8> = super::exception_tests::output(vm);
            // 3^700 has 334 digits, starts with 1 and ends with 1.
            assert_eq!(text.len(), 2 + 334 + 2 + 1);
            assert!(text.starts_with(b"1 9"));
            assert!(text.ends_with(b"1 2\n"));
        });
    }
}

/// Each of these ends the program with its error.
#[test]
fn the_functions_refuse_what_micropython_refuses() {
    use Operand::{Int, None, Power, Ratio, Text};
    let cases: [(&str, &[Operand], Error); 9] = [
        (
            "int",
            &[None],
            Error::CannotConvertInt(crate::names::NONE_TYPE),
        ),
        ("int", &[Text("x")], Error::IntSyntax(10)),
        ("int", &[Text("1"), Int(1)], Error::IntBase),
        (
            "float",
            &[None],
            Error::CannotConvertFloat(crate::names::NONE_TYPE),
        ),
        ("float", &[Text("x")], Error::FloatSyntax),
        ("pow", &[Ratio(1, 2), Int(2), Int(3)], Error::PowIntegers),
        ("pow", &[Int(1), Int(2), Int(0)], Error::ZeroModulus),
        ("bin", &[None], Error::NotBinary(crate::names::NONE_TYPE)),
        ("round", &[Int(1), Power(40)], Error::IntOverflow),
    ];
    for (name, args, expected) in cases {
        let mut image = Image::new();
        let count = args.len() as u32;
        let code = function(&mut image, Asm::default(), name, count, args);
        let image = image.build(Image::module(8, code.op(POP_TOP).end()));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "{name}");
            assert_eq!(vm.error(), Some(expected), "{name}");
        });
    }
}

/// ```python
/// print(divmod(-7, 2)[0])
/// print(divmod(-7, 2)[1])
/// ```
#[test]
fn divmod_gives_a_tuple() {
    let mut image = Image::new();
    let print = image.name("print");
    let mut code = Asm::default();
    for at in 0..2 {
        code = show(code, print, |code| {
            let args = [Operand::Int(-7), Operand::Int(2)];
            function(&mut image, code, "divmod", 2, &args)
                .small(at)
                .op(LOAD_SUBSCR)
        });
    }
    let image = image.build(Image::module(8, code.end()));
    prints(16 * 1024, &image, "-4\n1\n");
}
