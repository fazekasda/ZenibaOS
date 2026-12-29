//! The types and built-in functions of numbers, in programs.

extern crate std;

use std::format;
use std::string::String;
use std::vec::Vec;

use super::exception_tests::{output, prints};
use super::generator_tests::{for_loop, module};
use super::stepped_tests::show;
use super::testing::{Asm, Image, Room, run, run_with};
use super::*;
use crate::BinaryOp;
use crate::heap::Kind;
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
            let text: Vec<u8> = output(vm);
            // 3^700 has 334 digits, starts with 9 and ends with 1.
            assert_eq!(text.len(), 2 + 334 + 2 + 1);
            assert!(text.starts_with(b"1 9"));
            assert!(text.ends_with(b"1 2\n"));
        });
    }
}

/// Twenty times `3 ** 600` in one `print`: each is short enough to be written
/// at once, all of them are not.
#[test]
fn print_writes_many_large_integers_in_steps() {
    let mut image = Image::new();
    let [print, r] = ["print", "r"].map(|name| image.name(name));
    let mut code = Asm::default()
        .small(3)
        .int(600)
        .binary(BinaryOp::Power)
        .with(STORE_NAME, r)
        .with(LOAD_NAME, print);
    for _ in 0..20 {
        code = code.with(LOAD_NAME, r);
    }
    let code = code.with(CALL_FUNCTION, 20).op(POP_TOP).end();
    let image = image.build(Image::module(32, code));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let text: Vec<u8> = output(vm);
            // 3^600 has 287 digits.
            let mut parts = text.split(|&b| b == b' ' || b == b'\n');
            let first = parts.next().unwrap();
            assert_eq!((first.len(), text.len()), (287, 20 * 288));
            assert!(parts.take(19).all(|part| part == first));
        });
    }
}

/// Each of these ends the program with its error.
#[test]
fn the_functions_refuse_what_micropython_refuses() {
    use Operand::{Int, None, Power, Ratio, Text};
    let cases: [(&str, &[Operand], Error); 10] = [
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
        // The value is converted before the digits.
        (
            "round",
            &[Text("a"), Text("b")],
            Error::CannotConvertFloat(crate::names::STR),
        ),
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

/// `divmod` and `pow` of large numbers, whose jobs a native frame starts, ten
/// times in an arena that the garbage fills, so that also the tuple of a
/// finished job can be made after a collection.
///
/// ```python
/// a = pow(3, 3000)
/// b = 3 ** 1500
/// for x in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
///     print(divmod(a, b)[0] == b)
/// ```
#[test]
fn a_job_of_a_native_frame_gives_its_result_to_it() {
    let mut image = Image::new();
    let [a, b, x, print] = ["a", "b", "x", "print"].map(|name| image.name(name));
    let args = [Operand::Int(3), Operand::Int(3000)];
    let code = function(&mut image, Asm::default(), "pow", 2, &args).with(STORE_NAME, a);
    let code = code.small(3).int(1500).binary(BinaryOp::Power);
    let divmod = image.name("divmod");
    let code = for_loop(
        0,
        code.with(STORE_NAME, b),
        |code| {
            (0..10)
                .fold(code, |code, n| code.small(n))
                .with(BUILD_TUPLE, 10)
        },
        x,
        |code| {
            show(code, print, |code| {
                code.with(LOAD_NAME, divmod)
                    .with(LOAD_NAME, a)
                    .with(LOAD_NAME, b)
                    .with(CALL_FUNCTION, 2)
                    .small(0)
                    .op(LOAD_SUBSCR)
                    .with(LOAD_NAME, b)
                    .binary(BinaryOp::Equal)
            })
        },
    );
    let image = image.build(module(0, std::vec![], code.end()));
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 3 * 1024,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let expected = "True\n".repeat(10);
            assert_eq!(output(vm), expected.as_bytes());
            assert!(vm.heap.stats().collections > 0);
        });
    }
}

/// The text of a large number back to a number, so that `int` parses in a
/// frame: `print(int(str(3 ** 3000)) == 3 ** 3000)`.
#[test]
fn a_long_text_is_parsed_in_a_frame() {
    let mut image = Image::new();
    let [int, str, x, print] = ["int", "str", "x", "print"].map(|name| image.name(name));
    let code = Asm::default()
        .small(3)
        .int(3000)
        .binary(BinaryOp::Power)
        .with(STORE_NAME, x);
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, int)
            .with(LOAD_NAME, str)
            .with(LOAD_NAME, x)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .with(LOAD_NAME, x)
            .binary(BinaryOp::Equal)
    });
    let image = image.build(Image::module(8, code.end()));
    prints(32 * 1024, &image, "True\n");
}

/// The decimal text of `2^n`, doubled digit by digit.
fn power_of_two(n: u32) -> String {
    let mut digits = std::vec![1_u8];
    for _ in 0..n {
        let mut carry = 0;
        for digit in &mut digits {
            let twice = *digit * 2 + carry;
            (*digit, carry) = (twice % 10, twice / 10);
        }
        if carry > 0 {
            digits.push(carry);
        }
    }
    digits.iter().rev().map(|&d| char::from(b'0' + d)).collect()
}

/// `print` writes a large integer among the arguments of an exception in full,
/// also one that is too long to be written without a frame.
#[test]
fn a_large_integer_in_an_exception_is_written() {
    use Operand::Power;
    let [short, long] = [70, 2000].map(power_of_two);
    let cases: [(&[Operand], String); 3] = [
        (&[Power(70)], format!("{short}\n")),
        (&[Power(2000)], format!("{long}\n")),
        (&[Power(70), Power(2000)], format!("({short}, {long})\n")),
    ];
    for (args, expected) in cases {
        let mut image = Image::new();
        let print = image.name("print");
        let count = args.len() as u32;
        let code = show(Asm::default(), print, |code| {
            function(&mut image, code, "ValueError", count, args)
        });
        let image = image.build(Image::module(8, code.end()));
        prints(16 * 1024, &image, &expected);
    }
}

/// `OSError` with an error number writes its second argument in full too.
///
/// ```python
/// e = OSError(2, 1 << 2000)
/// print(e)
/// print(str(e))
/// print("%s" % e)
/// ```
#[test]
fn a_large_integer_after_an_error_number_is_written() {
    let expected = format!("[Errno 2] ENOENT: {}\n", power_of_two(2000));
    let mut image = Image::new();
    let [e, print, str, format] = ["e", "print", "str", "%s"].map(|name| image.name(name));
    let code = function(
        &mut image,
        Asm::default(),
        "OSError",
        2,
        &[Operand::Int(2), Operand::Power(2000)],
    )
    .with(STORE_NAME, e);
    let code = show(code, print, |code| code.with(LOAD_NAME, e));
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, str)
            .with(LOAD_NAME, e)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |code| {
        code.with(LOAD_CONST_STRING, format)
            .with(LOAD_NAME, e)
            .binary(BinaryOp::Modulo)
    });
    let image = image.build(Image::module(8, code.end()));
    prints(32 * 1024, &image, &expected.repeat(3));
}

/// A long `print` and a `str` job, again and again in an arena that the
/// garbage fills: a repeat after a collection writes nothing twice.
///
/// ```python
/// a = 3 ** 700
/// for x in (0, 1, ..., 19):
///     print(a)
///     print(str(a))
/// ```
#[test]
fn a_long_print_after_a_collection_writes_once() {
    let mut image = Image::new();
    let [a, x, print, str] = ["a", "x", "print", "str"].map(|name| image.name(name));
    let code = Asm::default()
        .small(3)
        .int(700)
        .binary(BinaryOp::Power)
        .with(STORE_NAME, a);
    let code = for_loop(
        0,
        code,
        |code| {
            (0..20)
                .fold(code, |code, n| code.small(n))
                .with(BUILD_TUPLE, 20)
        },
        x,
        |code| {
            let code = show(code, print, |code| code.with(LOAD_NAME, a));
            show(code, print, |code| {
                code.with(LOAD_NAME, str)
                    .with(LOAD_NAME, a)
                    .with(CALL_FUNCTION, 1)
            })
        },
    );
    let mut main = module(0, std::vec![], code.end());
    // Room for the tuple.
    main.n_state = 32;
    let image = image.build(main);
    for fuel in [u32::MAX, 1] {
        let room = Room {
            arena: 2 * 1024,
            fuel,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            let text = output(vm);
            // 40 lines of 334 digits, all the same.
            assert_eq!(text.len(), 40 * 335);
            let first = text.get(..335).unwrap();
            assert!(text.chunks(335).all(|line| line == first));
            assert!(vm.heap.stats().collections > 0);
        });
    }
}

/// Loads the module, then puts `len` bytes of `'1'` in the global `s`.
fn with_global(vm: &mut Vm<'_>, kind: Kind, len: usize) {
    for _ in 0..1000 {
        if vm.depth == 1 {
            break;
        }
        vm.run(1);
    }
    let text = vm.heap.alloc_bytes_uninit(kind, len).unwrap();
    vm.heap.bytes_mut(text).unwrap().fill(b'1');
    let name = vm.names.intern(&mut vm.heap, b"s").unwrap().unwrap();
    crate::dict::set(&mut vm.heap, vm.globals, name, text).unwrap();
}

/// `int(s)` of a text that is too long for the cap, and `int.from_bytes(s)` of
/// too many bytes.
#[test]
fn too_long_a_text_or_bytes_is_refused_before_it_is_read() {
    // A base 10 digit counts as 3 bits.
    let longest = crate::int::MAX_DIGITS * 32 / 3 + 64;
    let mut image = Image::new();
    let [int, s] = ["int", "s"].map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, int)
        .with(LOAD_NAME, s)
        .with(CALL_FUNCTION, 1);
    let parse = image.build(Image::module(8, code.op(POP_TOP).end()));
    let from = image.name("from_bytes");
    let code = Asm::default()
        .with(LOAD_NAME, int)
        .with(LOAD_METHOD, from)
        .with(LOAD_NAME, s)
        .with(CALL_METHOD, 1);
    let bytes = image.build(Image::module(8, code.op(POP_TOP).end()));
    let cases = [
        (parse, Kind::Str, longest + 1),
        (bytes, Kind::Bytes, crate::int::MAX_DIGITS * 4 + 1),
    ];
    for (image, kind, len) in cases {
        let room = Room {
            arena: 64 * 1024,
            ..Room::default()
        };
        let prepare = |vm: &mut Vm<'_>| with_global(vm, kind, len);
        run_with(room, &image, prepare, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(Error::IntTooLarge));
        });
    }
}

/// The arguments that `int.to_bytes` refuses.
#[test]
fn to_bytes_refuses_wrong_arguments() {
    // The positional arguments and the keyword pairs.
    type Case = (&'static [i32], &'static [(&'static str, i32)], Error);
    let cases: [Case; 6] = [
        (&[], &[], Error::ArgumentsMissing(1)),
        (&[5, 1, 1, 1], &[], Error::ExtraPositional),
        (&[5], &[("size", 1)], Error::ExtraKeywords),
        (&[5, 1], &[("length", 1)], Error::ExtraKeywords),
        (&[5, -1], &[], Error::Raised(crate::object::VALUE_ERROR)),
        (&[5, 32_769], &[], Error::IntTooLarge),
    ];
    for (args, keywords, expected) in cases {
        let mut image = Image::new();
        let [int, to] = ["int", "to_bytes"].map(|name| image.name(name));
        let mut code = Asm::default().with(LOAD_NAME, int).with(LOAD_METHOD, to);
        for &arg in args {
            code = code.int(arg);
        }
        for &(name, value) in keywords {
            let name = image.name(name);
            code = code.with(LOAD_CONST_STRING, name).int(value);
        }
        let count = args.len() as u32 | (keywords.len() as u32) << 8;
        let code = code.with(CALL_METHOD, count).op(POP_TOP).end();
        let image = image.build(Image::module(16, code));
        run(Room::default(), &image, |vm, status| {
            assert_eq!(status, Status::Failed, "{args:?} {keywords:?}");
            assert_eq!(vm.error(), Some(expected), "{args:?} {keywords:?}");
        });
    }
}

/// Runs `print(e)`, `print(str(e))` and `print("%s" % e)`, where `make` pushes
/// `e`, and expects `line` each time.
fn written_three_ways(make: impl FnOnce(&mut Image, Asm) -> Asm, line: &str) {
    let mut image = Image::new();
    let [e, print, str, format] = ["e", "print", "str", "%s"].map(|name| image.name(name));
    let code = make(&mut image, Asm::default()).with(STORE_NAME, e);
    let code = show(code, print, |code| code.with(LOAD_NAME, e));
    let code = show(code, print, |code| {
        code.with(LOAD_NAME, str)
            .with(LOAD_NAME, e)
            .with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |code| {
        code.with(LOAD_CONST_STRING, format)
            .with(LOAD_NAME, e)
            .binary(BinaryOp::Modulo)
    });
    let mut main = module(0, std::vec![], code.end());
    main.n_state = 16;
    let image = image.build(main);
    prints(256 * 1024, &image, &format!("{line}\n").repeat(3));
}

/// ```python
/// e = OSError(2, ValueError("x"))  # and others as the second argument
/// ```
#[test]
fn an_exception_after_an_error_number_shows_its_text() {
    use Operand::{Int, Text};
    let inner: [(&str, &[Operand], &str); 4] = [
        ("ValueError", &[Text("x")], "x"),
        ("ValueError", &[], ""),
        ("OSError", &[Int(5)], "[Errno 5] EIO"),
        ("ValueError", &[Int(1), Int(2)], "(1, 2)"),
    ];
    for (class, args, text) in inner {
        written_three_ways(
            |image, code| {
                let os_error = image.name("OSError");
                let code = code.with(LOAD_NAME, os_error).int(2);
                function(image, code, class, args.len() as u32, args).with(CALL_FUNCTION, 2)
            },
            &format!("[Errno 2] ENOENT: {text}"),
        );
    }
}

/// A class and a function after an error number are written as `repr` does.
///
/// ```python
/// e = OSError(2, ValueError)
/// ```
#[test]
fn a_class_after_an_error_number_is_written() {
    for (name, text) in [
        ("ValueError", "<class 'ValueError'>"),
        ("len", "<function>"),
    ] {
        written_three_ways(
            |image, code| {
                let [os_error, name] = ["OSError", name].map(|name| image.name(name));
                code.with(LOAD_NAME, os_error)
                    .int(2)
                    .with(LOAD_NAME, name)
                    .with(CALL_FUNCTION, 2)
            },
            &format!("[Errno 2] ENOENT: {text}"),
        );
    }
}

/// A chain of exceptions that is longer than one step follows.
///
/// ```python
/// a = 1 << 2000
/// for x in range(600):
///     a = ValueError(a)
/// e = OSError(2, a)
/// ```
#[test]
fn a_long_chain_of_exceptions_is_written() {
    written_three_ways(
        |image, code| {
            let [a, x, value_error, os_error] =
                ["a", "x", "ValueError", "OSError"].map(|name| image.name(name));
            let code = load(image, code, Operand::Power(2000)).with(STORE_NAME, a);
            let range = image.name("range");
            let code = for_loop(
                0,
                code,
                |code| code.with(LOAD_NAME, range).int(600).with(CALL_FUNCTION, 1),
                x,
                |code| {
                    code.with(LOAD_NAME, value_error)
                        .with(LOAD_NAME, a)
                        .with(CALL_FUNCTION, 1)
                        .with(STORE_NAME, a)
                },
            );
            code.with(LOAD_NAME, os_error)
                .int(2)
                .with(LOAD_NAME, a)
                .with(CALL_FUNCTION, 2)
        },
        &format!("[Errno 2] ENOENT: {}", power_of_two(2000)),
    );
}

/// A text that is written and copied in pieces.
///
/// ```python
/// e = OSError(2, "s" * 20000)
/// ```
#[test]
fn a_long_text_after_an_error_number_is_written() {
    written_three_ways(
        |image, code| {
            let [s, os_error] = ["s", "OSError"].map(|name| image.name(name));
            code.with(LOAD_NAME, os_error)
                .int(2)
                .with(LOAD_CONST_STRING, s)
                .int(20_000)
                .binary(BinaryOp::Multiply)
                .with(CALL_FUNCTION, 2)
        },
        &format!("[Errno 2] ENOENT: {}", "s".repeat(20_000)),
    );
}

/// Runs `message = ...; e = OSError(2, message)` and then prints `str(e)` and
/// `str(message)` again and again, in arenas of many sizes, so that the
/// collections come at many places of the writing.
///
/// ```python
/// try:
///     ...                  # raises
/// except class as x:
///     e = OSError(2, x)
/// for i in (0, 1, ..., 19):
///     print(str(e))
///     print(str(x))
/// ```
fn written_once_after_collections(
    class: &str,
    raises: impl FnOnce(&mut Image, Asm) -> Asm,
    message: &str,
) {
    let mut image = Image::new();
    let names = ["x", "e", "i", "print", "str", "OSError", class];
    let [x, e, i, print, str, os_error, class] = names.map(|name| image.name(name));
    let code = super::handler_tests::try_except(
        Asm::default(),
        |code| raises(&mut image, code),
        class,
        x,
        |code| {
            code.with(LOAD_NAME, os_error)
                .int(2)
                .with(LOAD_NAME, x)
                .with(CALL_FUNCTION, 2)
                .with(STORE_NAME, e)
        },
    );
    let code = for_loop(
        0,
        code,
        |code| {
            (0..20)
                .fold(code, |code, n| code.small(n))
                .with(BUILD_TUPLE, 20)
        },
        i,
        |code| {
            [e, x].into_iter().fold(code, |code, name| {
                show(code, print, |code| {
                    code.with(LOAD_NAME, str)
                        .with(LOAD_NAME, name)
                        .with(CALL_FUNCTION, 1)
                })
            })
        },
    );
    let mut main = module(1, std::vec![], code.end());
    main.n_state = 32;
    let image = image.build(main);
    let expected = format!("[Errno 2] ENOENT: {message}\n{message}\n").repeat(20);
    for arena in (6 * 1024..16 * 1024).step_by(52) {
        let room = Room {
            arena,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert_eq!(status, Status::Finished, "{arena}: {:?}", vm.error());
            assert_eq!(output(vm), expected.as_bytes(), "arena {arena}");
        });
    }
}

#[test]
fn a_message_with_a_long_name_is_written_once() {
    let name = "n".repeat(200);
    let name: &'static str = name.leak();
    written_once_after_collections(
        "NameError",
        |image, code| {
            let name = image.name(name);
            code.with(LOAD_NAME, name).op(POP_TOP)
        },
        &format!("name '{name}' isn't defined"),
    );
}

/// A class name has no limit.
///
/// ```python
/// type("b" * 700, (), {})()()
/// ```
#[test]
fn a_message_with_a_long_class_name_is_written_once() {
    written_once_after_collections(
        "TypeError",
        |image, code| {
            let [kind, b] = ["type", "b"].map(|name| image.name(name));
            code.with(LOAD_NAME, kind)
                .with(LOAD_CONST_STRING, b)
                .int(700)
                .binary(BinaryOp::Multiply)
                .with(BUILD_TUPLE, 0)
                .with(BUILD_MAP, 0)
                .with(CALL_FUNCTION, 3)
                .with(CALL_FUNCTION, 0)
                .with(CALL_FUNCTION, 0)
                .op(POP_TOP)
        },
        &format!("'{}' object isn't callable", "b".repeat(700)),
    );
}

/// The quote of long `bytes` is chosen in pieces, by what stands at their end
/// also.
///
/// ```python
/// print(ValueError(b"x" * 40000 + last))
/// ```
#[test]
fn the_quote_of_long_bytes_is_chosen_at_their_end() {
    for (last, quote) in [("'", '"'), ("\"", '\''), ("y", '\'')] {
        let mut image = Image::new();
        let names = ["x", "print", "ValueError", last];
        let [x, print, value_error, last_name] = names.map(|name| image.name(name));
        let code = show(Asm::default(), print, |code| {
            code.with(LOAD_NAME, value_error)
                .with(LOAD_CONST_STRING, x)
                .int(40_000)
                .binary(BinaryOp::Multiply)
                .with(LOAD_CONST_STRING, last_name)
                .binary(BinaryOp::Add)
                .with(LOAD_METHOD, image.name("encode"))
                .with(CALL_METHOD, 0)
                .with(CALL_FUNCTION, 1)
        });
        let image = image.build(Image::module(8, code.end()));
        let expected = format!("b{quote}{}{last}{quote}\n", "x".repeat(40_000));
        prints(256 * 1024, &image, &expected);
    }
}

/// The digits of a very large integer move to their place in pieces.
///
/// ```python
/// print(str(1 << 20000))
/// print(hex(-(1 << 40000)))
/// ```
#[test]
fn the_text_of_a_very_large_integer_is_whole() {
    let mut image = Image::new();
    let [print, str, hex] = ["print", "str", "hex"].map(|name| image.name(name));
    let code = show(Asm::default(), print, |code| {
        let code = code.with(LOAD_NAME, str);
        load(&mut image, code, Operand::Power(20_000)).with(CALL_FUNCTION, 1)
    });
    let code = show(code, print, |code| {
        let code = code.with(LOAD_NAME, hex).int(-1).int(40_000);
        code.binary(BinaryOp::Lshift).with(CALL_FUNCTION, 1)
    });
    let image = image.build(Image::module(8, code.end()));
    let expected = format!("{}\n-0x1{}\n", power_of_two(20_000), "0".repeat(10_000));
    prints(64 * 1024, &image, &expected);
}

/// The quote of one value does not stay for the next, whichever comes first.
///
/// ```python
/// a = (b"x" * 128) + b"'"     # and as str
/// b = b'c"d'
/// print(a, b, sep=" ")
/// print(b, a, sep=" ")
/// print([a, b, a])
/// ```
#[test]
fn each_value_chooses_its_own_quote() {
    let x = "x".repeat(128);
    for bytes in [false, true] {
        let mut image = Image::new();
        let names = ["a", "b", "x", "'", "c\"d", "sep", " ", "print", "encode"];
        let [a, b, xs, quote, double, sep, space, print, encode] =
            names.map(|name| image.name(name));
        // `value.encode()` for `bytes`.
        let finish = |code: Asm| match bytes {
            true => code.with(LOAD_METHOD, encode).with(CALL_METHOD, 0),
            false => code,
        };
        let code = Asm::default()
            .with(LOAD_CONST_STRING, xs)
            .int(128)
            .binary(BinaryOp::Multiply)
            .with(LOAD_CONST_STRING, quote)
            .binary(BinaryOp::Add);
        let code = finish(code).with(STORE_NAME, a);
        let code = finish(code.with(LOAD_CONST_STRING, double)).with(STORE_NAME, b);
        let code = [(a, b), (b, a)]
            .into_iter()
            .fold(code, |code, (first, then)| {
                code.with(LOAD_NAME, print)
                    .with(LOAD_NAME, first)
                    .with(LOAD_NAME, then)
                    .with(LOAD_CONST_STRING, sep)
                    .with(LOAD_CONST_STRING, space)
                    .with(CALL_FUNCTION, 2 | 1 << 8)
                    .op(POP_TOP)
            });
        let code = show(code, print, |code| {
            code.with(LOAD_NAME, a)
                .with(LOAD_NAME, b)
                .with(LOAD_NAME, a)
                .with(BUILD_LIST, 3)
        });
        let image = image.build(Image::module(16, code.end()));
        // A `str` as an argument is written as it is.
        let (first, then) = match bytes {
            true => (format!("b\"{x}'\""), String::from("b'c\"d'")),
            false => (format!("{x}'"), String::from("c\"d")),
        };
        let (in_list, after) = match bytes {
            true => (first.clone(), then.clone()),
            false => (format!("\"{x}'\""), String::from("'c\"d'")),
        };
        let expected = format!("{first} {then}\n{then} {first}\n[{in_list}, {after}, {in_list}]\n");
        prints(32 * 1024, &image, &expected);
    }
}

/// More chains of exceptions than one scan follows: a frame writes them.
///
/// ```python
/// e = "x"
/// for i in range(100):
///     e = ValueError(e)
/// print(e, e, e)
/// ```
#[test]
fn many_chains_of_exceptions_are_printed() {
    let mut image = Image::new();
    let names = ["e", "i", "x", "range", "ValueError", "print"];
    let [e, i, x, range, value_error, print] = names.map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_CONST_STRING, x)
        .with(STORE_NAME, e);
    let code = for_loop(
        0,
        code,
        |code| code.with(LOAD_NAME, range).int(100).with(CALL_FUNCTION, 1),
        i,
        |code| {
            code.with(LOAD_NAME, value_error)
                .with(LOAD_NAME, e)
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, e)
        },
    )
    .with(LOAD_NAME, print)
    .with(LOAD_NAME, e)
    .with(LOAD_NAME, e)
    .with(LOAD_NAME, e)
    .with(CALL_FUNCTION, 3)
    .op(POP_TOP);
    let mut main = module(0, std::vec![], code.end());
    main.n_state = 16;
    let image = image.build(main);
    prints(64 * 1024, &image, "x x x\n");
}

/// The value of a `SystemExit` shows an exception behind an error number.
///
/// ```python
/// raise SystemExit(OSError(2, ValueError("x")))
/// ```
#[test]
fn a_system_exit_shows_an_exception_behind_an_error_number() {
    let mut image = Image::new();
    let names = ["SystemExit", "OSError", "ValueError", "x"];
    let [exit, os_error, value_error, x] = names.map(|name| image.name(name));
    let code = Asm::default()
        .with(LOAD_NAME, exit)
        .with(LOAD_NAME, os_error)
        .int(2)
        .with(LOAD_NAME, value_error)
        .with(LOAD_CONST_STRING, x)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 2)
        .with(CALL_FUNCTION, 1)
        .op(RAISE_OBJ);
    let image = image.build(Image::module(8, code.end()));
    run(Room::default(), &image, |vm, status| {
        assert_eq!(status, Status::Failed);
        vm.print_system_exit().unwrap();
        assert_eq!(output(vm), b"[Errno 2] ENOENT: x\n");
    });
}
