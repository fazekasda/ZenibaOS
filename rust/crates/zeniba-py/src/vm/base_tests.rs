//! Built-in exceptions as bases of classes (`exception.rs`, `class.rs`), and
//! `with` through an attribute that takes a call (`vm/with.rs`).
//!
//! The images are written by hand, as the compiler of the tests has no `class`.
//! MicroPython prints the same for the programs in the comments.

extern crate std;

use std::vec::Vec;

use super::class_tests::{a, body, class, method, print};
use super::container_tests::collecting;
use super::exception_tests::prints;
use super::generator_tests::module;
use super::handler_tests::try_except_at;
use super::testing::{Asm, Func, Image};
use crate::opcode::*;
use crate::ops::BinaryOp;

/// Runs a module with these children, with all the fuel, with one unit at a
/// time, and with a collection between all steps.
fn check(image: &Image, children: Vec<Func>, code: Asm, expected: &str) {
    let built = image.build(module(1, children, code.end()));
    prints(32 * 1024, &built, expected);
    collecting(&built, expected);
}

fn load(image: &mut Image, code: Asm, name: &str) -> Asm {
    code.with(LOAD_NAME, image.name(name))
}

/// `print(function(name))`.
fn print_of(image: &mut Image, code: Asm, function: &str, name: &str) -> Asm {
    let [function, name] = [function, name].map(|n| image.name(n));
    print(image, code, |code| {
        code.with(LOAD_NAME, function)
            .with(LOAD_NAME, name)
            .with(CALL_FUNCTION, 1)
    })
}

/// `try: body` `except class as e: handler`, with labels from `at` on.
fn caught(
    image: &mut Image,
    code: Asm,
    at: u32,
    class: &str,
    body: impl FnOnce(&mut Image, Asm) -> Asm,
    handler: impl FnOnce(&mut Image, Asm) -> Asm,
) -> Asm {
    let [class, e] = [class, "e"].map(|n| image.name(n));
    // The closures share the image, one after the other.
    let image = core::cell::RefCell::new(image);
    try_except_at(
        at,
        code,
        |code| body(&mut image.borrow_mut(), code),
        class,
        e,
        |code| handler(&mut image.borrow_mut(), code),
    )
}

/// ```python
/// class E(Exception):
///     def __init__(self, code):
///         super().__init__(code, 2)
///         self.code = code
/// class G(E): pass
/// class F(Exception):
///     def __str__(self): return "eff"
///     def __repr__(self): return "F!"
/// class D(Exception):
///     def __init__(self): self.n = 3
/// try: raise G(7)
/// except E as e: print(e.code); print(e); print(e.args); print(repr(e))
/// try: raise F
/// except Exception as e: print(e); print(str(e)); print([e]); print("%s" % e)
/// try: raise D
/// except D as e: print(e.n)
/// print(isinstance(G(1), Exception))
/// ```
#[test]
fn a_class_of_an_exception_is_raised_caught_and_written() {
    let mut image = Image::new();
    let [super_name, e_class, init, code_name, n] =
        ["super", "E", "__init__", "code", "n"].map(|n| image.name(n));
    let first = method(
        &mut image,
        "__init__",
        &["self", "code"],
        a().with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, e_class)
            .load(0)
            .with(LOAD_SUPER_METHOD, init)
            .load(1)
            .small(2)
            .with(CALL_METHOD, 2)
            .op(POP_TOP)
            .load(1)
            .load(0)
            .with(STORE_ATTR, code_name)
            .end(),
    );
    let eff = image.name("eff");
    let mark = image.name("F!");
    let text = method(
        &mut image,
        "__str__",
        &["self"],
        a().with(LOAD_CONST_STRING, eff).op(RETURN_VALUE),
    );
    let repr = method(
        &mut image,
        "__repr__",
        &["self"],
        a().with(LOAD_CONST_STRING, mark).op(RETURN_VALUE),
    );
    let own = method(
        &mut image,
        "__init__",
        &["self"],
        a().small(3).load(0).with(STORE_ATTR, n).end(),
    );
    let children = std::vec![
        body(&mut image, "E", std::vec![first], a()),
        body(&mut image, "G", Vec::new(), a()),
        body(&mut image, "F", std::vec![text, repr], a()),
        body(&mut image, "D", std::vec![own], a()),
    ];
    let mut code = class(&mut image, a(), "E", 0, &["Exception"]);
    code = class(&mut image, code, "G", 1, &["E"]);
    code = class(&mut image, code, "F", 2, &["Exception"]);
    code = class(&mut image, code, "D", 3, &["Exception"]);
    code = caught(
        &mut image,
        code,
        0,
        "E",
        |image, code| {
            load(image, code, "G")
                .small(7)
                .with(CALL_FUNCTION, 1)
                .op(RAISE_OBJ)
        },
        |image, mut code| {
            for name in ["code", "", "args"] {
                let attribute = (!name.is_empty()).then(|| image.name(name));
                let e = image.name("e");
                code = print(image, code, |code| {
                    let code = code.with(LOAD_NAME, e);
                    match attribute {
                        Some(name) => code.with(LOAD_ATTR, name),
                        None => code,
                    }
                });
            }
            print_of(image, code, "repr", "e")
        },
    );
    code = caught(
        &mut image,
        code,
        10,
        "Exception",
        |image, code| load(image, code, "F").op(RAISE_OBJ),
        |image, code| {
            let [e, format] = ["e", "%s"].map(|n| image.name(n));
            let code = print(image, code, |code| code.with(LOAD_NAME, e));
            let code = print_of(image, code, "str", "e");
            let code = print(image, code, |code| {
                code.with(LOAD_NAME, e).with(BUILD_LIST, 1)
            });
            print(image, code, |code| {
                code.with(LOAD_CONST_STRING, format)
                    .with(LOAD_NAME, e)
                    .binary(BinaryOp::Modulo)
            })
        },
    );
    code = caught(
        &mut image,
        code,
        20,
        "D",
        |image, code| load(image, code, "D").op(RAISE_OBJ),
        |image, code| {
            let e = image.name("e");
            print(image, code, |code| {
                code.with(LOAD_NAME, e).with(LOAD_ATTR, n)
            })
        },
    );
    let [isinstance, g, exception] = ["isinstance", "G", "Exception"].map(|n| image.name(n));
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, isinstance)
            .with(LOAD_NAME, g)
            .small(1)
            .with(CALL_FUNCTION, 1)
            .with(LOAD_NAME, exception)
            .with(CALL_FUNCTION, 2)
    });
    let expected = "7\n(7, 2)\n(7, 2)\nG(7, 2)\neff\neff\n[F!]\neff\n3\nTrue\n";
    check(&image, children, code, expected);
}

/// ```python
/// class O(OSError): pass
/// print(O(2, "gone"))
/// try:
///     class X(KeyError, ValueError): pass
/// except TypeError as e: print(e)
/// try: O(a=1)
/// except TypeError as e: print(e)
/// ```
#[test]
fn a_built_in_base_writes_errno_and_refuses_what_it_cannot_take() {
    let mut image = Image::new();
    let [o, gone, a_name] = ["O", "gone", "a"].map(|n| image.name(n));
    let children = std::vec![
        body(&mut image, "O", Vec::new(), a()),
        body(&mut image, "X", Vec::new(), a()),
    ];
    let mut code = class(&mut image, a(), "O", 0, &["OSError"]);
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, o)
            .small(2)
            .with(LOAD_CONST_STRING, gone)
            .with(CALL_FUNCTION, 2)
    });
    let show = |image: &mut Image, code: Asm| {
        let e = image.name("e");
        print(image, code, |code| code.with(LOAD_NAME, e))
    };
    code = caught(
        &mut image,
        code,
        0,
        "TypeError",
        |image, code| class(image, code, "X", 1, &["KeyError", "ValueError"]),
        show,
    );
    code = caught(
        &mut image,
        code,
        10,
        "TypeError",
        |_, code| {
            code.with(LOAD_NAME, o)
                .with(LOAD_CONST_STRING, a_name)
                .small(1)
                .with(CALL_FUNCTION, 0x100)
                .op(POP_TOP)
        },
        show,
    );
    let expected = "[Errno 2] ENOENT: gone\n\
                    multiple bases have instance lay-out conflict\n\
                    function doesn't take keyword arguments\n";
    check(&image, children, code, expected);
}

/// ```python
/// def en(): return "in"
/// def ex(t, v, b):
///     print("out")
///     return True
/// class P:
///     def a(self): return en
///     __enter__ = property(a)
///     def b(self): return ex
///     __exit__ = property(b)
/// class Q:
///     def __getattr__(self, n):
///         print(n)
///         if n == "__enter__": return en
///         return ex
/// with P() as x: print(x)
/// with Q() as x:
///     print(x)
///     raise ValueError
/// print("end")
/// ```
#[test]
fn with_takes_enter_and_exit_from_a_property_or_getattr() {
    let mut image = Image::new();
    let [
        print_name,
        en,
        ex,
        x,
        inside,
        out,
        enter,
        exit,
        property,
        end,
    ] = [
        "print",
        "en",
        "ex",
        "x",
        "in",
        "out",
        "__enter__",
        "__exit__",
        "property",
        "end",
    ]
    .map(|n| image.name(n));
    let entered = method(
        &mut image,
        "en",
        &[],
        a().with(LOAD_CONST_STRING, inside).op(RETURN_VALUE),
    );
    let left = method(
        &mut image,
        "ex",
        &["t", "v", "b"],
        a().with(LOAD_GLOBAL, print_name)
            .with(LOAD_CONST_STRING, out)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .op(LOAD_CONST_TRUE)
            .op(RETURN_VALUE),
    );
    let gives = |image: &mut Image, name, global| {
        method(
            image,
            name,
            &["self"],
            a().with(LOAD_GLOBAL, global).op(RETURN_VALUE),
        )
    };
    let getters = std::vec![gives(&mut image, "a_", en), gives(&mut image, "b_", ex)];
    let [first, second] = ["a_", "b_"].map(|n| image.name(n));
    let properties = a()
        .with(LOAD_NAME, property)
        .with(LOAD_NAME, first)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, enter)
        .with(LOAD_NAME, property)
        .with(LOAD_NAME, second)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, exit);
    let getattr = method(
        &mut image,
        "__getattr__",
        &["self", "n"],
        a().with(LOAD_GLOBAL, print_name)
            .load(1)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .load(1)
            .with(LOAD_CONST_STRING, enter)
            .binary(BinaryOp::Equal)
            .jump(POP_JUMP_IF_FALSE, 0)
            .with(LOAD_GLOBAL, en)
            .op(RETURN_VALUE)
            .label(0)
            .with(LOAD_GLOBAL, ex)
            .op(RETURN_VALUE),
    );
    let children = std::vec![
        entered,
        left,
        body(&mut image, "P", getters, properties),
        body(&mut image, "Q", std::vec![getattr], a()),
    ];
    let mut code = a()
        .with(MAKE_FUNCTION, 0)
        .with(STORE_NAME, en)
        .with(MAKE_FUNCTION, 1)
        .with(STORE_NAME, ex);
    code = class(&mut image, code, "P", 2, &[]);
    code = class(&mut image, code, "Q", 3, &[]);
    for (at, name) in [(1, "P"), (2, "Q")] {
        code = load(&mut image, code, name)
            .with(CALL_FUNCTION, 0)
            .forward(SETUP_WITH, at)
            .with(STORE_NAME, x);
        code = print(&mut image, code, |code| code.with(LOAD_NAME, x));
        if name == "Q" {
            code = load(&mut image, code, "ValueError").op(RAISE_OBJ);
        }
        code = code
            .op(LOAD_CONST_NONE)
            .label(at)
            .op(WITH_CLEANUP)
            .op(END_FINALLY);
    }
    code = print(&mut image, code, |code| code.with(LOAD_CONST_STRING, end));
    let expected = "in\nout\n__exit__\n__enter__\nin\nout\nend\n";
    check(&image, children, code, expected);
}
