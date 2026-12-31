//! Built-in exceptions as bases of classes (`exception.rs`, `class.rs`), and
//! `with` through an attribute that takes a call (`vm/with.rs`).
//!
//! The images are written by hand, as the compiler of the tests has no `class`.
//! MicroPython prints the same for the programs in the comments.

extern crate std;

use std::vec::Vec;

use super::class_tests::{a, body, class, method, print};
use super::container_tests::collecting;
use super::exception_tests::{output, prints};
use super::generator_tests::module;
use super::handler_tests::try_except_at;
use super::testing::{Asm, Func, Image, Room, run, run_with};
use super::traceback_tests::reports;
use crate::Status;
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

/// A function of the module that has only `n_state` slots, as the compiler
/// gives it.
fn tight(image: &mut Image, name: &str, n_state: u32, code: Asm) -> Func {
    Func {
        n_state,
        ..method(image, name, &[], code)
    }
}

fn define_all(image: &mut Image, code: Asm, names: &[&str], from: u32) -> Asm {
    names.iter().zip(from..).fold(code, |code, (name, child)| {
        code.with(MAKE_FUNCTION, child)
            .with(STORE_NAME, image.name(name))
    })
}

/// ```python
/// class E(Exception):
///     def __init__(self): pass
/// class C(Exception):
///     def __new__(cls): return cls
/// class V(Exception):
///     def __new__(cls): return ValueError
/// def f(): raise E
/// def g(): raise E from None
/// def c(): raise C
/// def v(): raise V
/// for x in (f, g, c, v):
///     try: x()
///     except Exception as e: print(repr(e))
/// ```
#[test]
fn raise_constructs_in_a_frame_without_spare_slots() {
    let mut image = Image::new();
    let [e, c, v, value_error] = ["E", "C", "V", "ValueError"].map(|n| image.name(n));
    let init = method(&mut image, "__init__", &["self"], a().end());
    let itself = method(
        &mut image,
        "__new__",
        &["cls"],
        a().load(0).op(RETURN_VALUE),
    );
    let other = method(
        &mut image,
        "__new__",
        &["cls"],
        a().with(LOAD_GLOBAL, value_error).op(RETURN_VALUE),
    );
    let children = std::vec![
        body(&mut image, "E", std::vec![init], a()),
        body(&mut image, "C", std::vec![itself], a()),
        body(&mut image, "V", std::vec![other], a()),
        tight(&mut image, "f", 1, a().with(LOAD_GLOBAL, e).op(RAISE_OBJ)),
        tight(
            &mut image,
            "g",
            2,
            a().with(LOAD_GLOBAL, e).op(LOAD_CONST_NONE).op(RAISE_FROM)
        ),
        tight(&mut image, "c", 1, a().with(LOAD_GLOBAL, c).op(RAISE_OBJ)),
        tight(&mut image, "v", 1, a().with(LOAD_GLOBAL, v).op(RAISE_OBJ)),
    ];
    let mut code = class(&mut image, a(), "E", 0, &["Exception"]);
    code = class(&mut image, code, "C", 1, &["Exception"]);
    code = class(&mut image, code, "V", 2, &["Exception"]);
    code = define_all(&mut image, code, &["f", "g", "c", "v"], 3);
    for (at, function) in [(0, "f"), (10, "g"), (20, "c"), (30, "v")] {
        code = caught(
            &mut image,
            code,
            at,
            "Exception",
            |image, code| {
                load(image, code, function)
                    .with(CALL_FUNCTION, 0)
                    .op(POP_TOP)
            },
            |image, code| print_of(image, code, "repr", "e"),
        );
    }
    let refused = "TypeError('exceptions must derive from BaseException',)\n";
    let expected = std::format!("E()\nE()\n{refused}{refused}");
    check(&image, children, code, &expected);
}

/// ```python
/// class B(Exception): pass
/// kept = B("kept")
/// plain = B()
/// def k(cls, a): return kept
/// def p(cls, a): return plain
/// B.__new__ = k
/// B("other"); print(kept.args)
/// B.__new__ = p
/// B("other"); print(plain.args)
/// class P(Exception): pass
/// class Q(StopIteration): pass
/// print(super(P, P(1, 2)).args)
/// print(super(Q, Q(5)).value)
/// classes = tuple([KeyError] * 40) + (ValueError,)
/// try: raise ValueError(1)
/// except classes as e: print(e)
/// ```
#[test]
fn an_instance_keeps_its_arguments_and_shows_them_through_super() {
    let mut image = Image::new();
    let [b, kept, plain, args, new, value, classes] =
        ["B", "kept", "plain", "args", "__new__", "value", "classes"].map(|n| image.name(n));
    let gives = |image: &mut Image, name, global| {
        method(
            image,
            name,
            &["cls", "a"],
            a().with(LOAD_GLOBAL, global).op(RETURN_VALUE),
        )
    };
    let children = std::vec![
        body(&mut image, "B", Vec::new(), a()),
        gives(&mut image, "k", kept),
        gives(&mut image, "p", plain),
        body(&mut image, "P", Vec::new(), a()),
        body(&mut image, "Q", Vec::new(), a()),
    ];
    let mut code = class(&mut image, a(), "B", 0, &["Exception"]);
    let other = image.name("other");
    code = code
        .with(LOAD_NAME, b)
        .with(LOAD_CONST_STRING, kept)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, kept)
        .with(LOAD_NAME, b)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, plain);
    code = define_all(&mut image, code, &["k", "p"], 1);
    for (function, saved) in [("k", kept), ("p", plain)] {
        let function = image.name(function);
        code = code
            .with(LOAD_NAME, function)
            .with(LOAD_NAME, b)
            .with(STORE_ATTR, new)
            .with(LOAD_NAME, b)
            .with(LOAD_CONST_STRING, other)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
        code = print(&mut image, code, |code| {
            code.with(LOAD_NAME, saved).with(LOAD_ATTR, args)
        });
    }
    code = class(&mut image, code, "P", 3, &["Exception"]);
    code = class(&mut image, code, "Q", 4, &["StopIteration"]);
    let super_name = image.name("super");
    for (class, numbers, attribute) in [("P", &[1, 2][..], args), ("Q", &[5][..], value)] {
        let class = image.name(class);
        code = print(&mut image, code, |code| {
            let mut code = code
                .with(LOAD_NAME, super_name)
                .with(LOAD_NAME, class)
                .with(LOAD_NAME, class);
            for &n in numbers {
                code = code.small(n);
            }
            code.with(CALL_FUNCTION, numbers.len() as u32)
                .with(CALL_FUNCTION, 2)
                .with(LOAD_ATTR, attribute)
        });
    }
    let [tuple, key_error, value_error] =
        ["tuple", "KeyError", "ValueError"].map(|n| image.name(n));
    code = code
        .with(LOAD_NAME, tuple)
        .with(LOAD_NAME, key_error)
        .with(BUILD_LIST, 1)
        .small(40)
        .binary(BinaryOp::Multiply)
        .with(CALL_FUNCTION, 1)
        .with(LOAD_NAME, value_error)
        .with(BUILD_TUPLE, 1)
        .binary(BinaryOp::Add)
        .with(STORE_NAME, classes);
    code = caught(
        &mut image,
        code,
        0,
        "classes",
        |image, code| {
            load(image, code, "ValueError")
                .small(1)
                .with(CALL_FUNCTION, 1)
                .op(RAISE_OBJ)
        },
        |image, code| {
            let e = image.name("e");
            print(image, code, |code| code.with(LOAD_NAME, e))
        },
    );
    let expected = "('kept',)\n()\n(1, 2)\n5\n1\n";
    check(&image, children, code, expected);
}

/// ```python
/// class E(Exception):
///     def __str__(self): return "five"
/// print(ValueError(E()))
/// print(str(Exception(ValueError(KeyError(E())))))
/// class H(Exception):
///     def __str__(self): return ValueError("boom")
/// class W(Exception):
///     def __repr__(self): return KeyError("k")
/// print(H()); print(str(H())); print(repr(W()))
/// ```
#[test]
fn a_text_method_is_used_through_exceptions_and_may_return_one() {
    let mut image = Image::new();
    let [five, boom, k, value_error, key_error] =
        ["five", "boom", "k", "ValueError", "KeyError"].map(|n| image.name(n));
    let text = method(
        &mut image,
        "__str__",
        &["self"],
        a().with(LOAD_CONST_STRING, five).op(RETURN_VALUE),
    );
    let raising = |image: &mut Image, name, class, argument| {
        method(
            image,
            name,
            &["self"],
            a().with(LOAD_GLOBAL, class)
                .with(LOAD_CONST_STRING, argument)
                .with(CALL_FUNCTION, 1)
                .op(RETURN_VALUE),
        )
    };
    let h = raising(&mut image, "__str__", value_error, boom);
    let w = raising(&mut image, "__repr__", key_error, k);
    let children = std::vec![
        body(&mut image, "E", std::vec![text], a()),
        body(&mut image, "H", std::vec![h], a()),
        body(&mut image, "W", std::vec![w], a()),
    ];
    let mut code = class(&mut image, a(), "E", 0, &["Exception"]);
    code = class(&mut image, code, "H", 1, &["Exception"]);
    code = class(&mut image, code, "W", 2, &["Exception"]);
    let [e, h, w, exception, str_name, repr_name] =
        ["E", "H", "W", "Exception", "str", "repr"].map(|n| image.name(n));
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, value_error)
            .with(LOAD_NAME, e)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, str_name)
            .with(LOAD_NAME, exception)
            .with(LOAD_NAME, value_error)
            .with(LOAD_NAME, key_error)
            .with(LOAD_NAME, e)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, h).with(CALL_FUNCTION, 0)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, str_name)
            .with(LOAD_NAME, h)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, repr_name)
            .with(LOAD_NAME, w)
            .with(CALL_FUNCTION, 0)
            .with(CALL_FUNCTION, 1)
    });
    check(&image, children, code, "five\nfive\nboom\nboom\nk\n");
}

/// ```python
/// class U(Exception):
///     def re(self): super().__init__("new")
/// u = U("old")
/// def one(): raise u
/// try: one()
/// except U: pass
/// u.re()
/// raise u
/// ```
#[test]
fn a_second_init_drops_the_frames_the_exception_passed() {
    let mut image = Image::new();
    let [super_name, u_class, init, u, old, new, re, one] =
        ["super", "U", "__init__", "u", "old", "new", "re", "one"].map(|n| image.name(n));
    let again = method(
        &mut image,
        "re",
        &["self"],
        a().with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, u_class)
            .load(0)
            .with(LOAD_SUPER_METHOD, init)
            .with(LOAD_CONST_STRING, new)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
            .end(),
    );
    let children = std::vec![
        body(&mut image, "U", std::vec![again], a()),
        tight(&mut image, "one", 1, a().with(LOAD_GLOBAL, u).op(RAISE_OBJ)),
    ];
    let mut code = class(&mut image, a(), "U", 0, &["Exception"]);
    code = code
        .with(LOAD_NAME, u_class)
        .with(LOAD_CONST_STRING, old)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, u);
    code = define_all(&mut image, code, &["one"], 1);
    code = caught(
        &mut image,
        code,
        0,
        "U",
        |_, code| code.with(LOAD_NAME, one).with(CALL_FUNCTION, 0).op(POP_TOP),
        |_, code| code,
    );
    code = code
        .with(LOAD_NAME, u)
        .with(LOAD_METHOD, re)
        .with(CALL_METHOD, 0)
        .op(POP_TOP)
        .with(LOAD_NAME, u)
        .op(RAISE_OBJ);
    let built = image.build(module(1, children, code.end()));
    reports(
        Room::default(),
        &built,
        "Traceback (most recent call last):\n  \
         File \"t.py\", line 1, in <module>\n\
         U: new\n",
    );
}

/// `__init__` called again closes a chain to a ring.
///
/// ```python
/// class R(Exception):
///     def reset(self): super().__init__(self)
/// class O(OSError):
///     def reset(self): super().__init__(2, self)
/// r = R(); r.reset()
/// o = O(); o.reset()
/// for x in (r, o):
///     try: str(x)
///     except RuntimeError as e: print(e)
/// try: print(r)
/// except RuntimeError as e: print(e)
/// raise r
/// ```
#[test]
fn a_ring_of_exceptions_ends_in_a_recursion_error() {
    let mut image = Image::new();
    let [super_name, init, reset, r_class, o_class, r, o, str_name] =
        ["super", "__init__", "reset", "R", "O", "r", "o", "str"].map(|n| image.name(n));
    let again = |image: &mut Image, class, number: bool| {
        let mut code = a()
            .with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, class)
            .load(0)
            .with(LOAD_SUPER_METHOD, init);
        if number {
            code = code.small(2);
        }
        let code = code
            .load(0)
            .with(CALL_METHOD, 1 + u32::from(number))
            .op(POP_TOP);
        method(image, "reset", &["self"], code.end())
    };
    let first = again(&mut image, r_class, false);
    let second = again(&mut image, o_class, true);
    let children = std::vec![
        body(&mut image, "R", std::vec![first], a()),
        body(&mut image, "O", std::vec![second], a()),
    ];
    let mut code = class(&mut image, a(), "R", 0, &["Exception"]);
    code = class(&mut image, code, "O", 1, &["OSError"]);
    for (class, name) in [(r_class, r), (o_class, o)] {
        code = code
            .with(LOAD_NAME, class)
            .with(CALL_FUNCTION, 0)
            .with(STORE_NAME, name)
            .with(LOAD_NAME, name)
            .with(LOAD_METHOD, reset)
            .with(CALL_METHOD, 0)
            .op(POP_TOP);
    }
    let print_name = image.name("print");
    for (at, function, value) in [(0, str_name, r), (10, str_name, o), (20, print_name, r)] {
        code = caught(
            &mut image,
            code,
            at,
            "RuntimeError",
            |_, code| {
                code.with(LOAD_NAME, function)
                    .with(LOAD_NAME, value)
                    .with(CALL_FUNCTION, 1)
                    .op(POP_TOP)
            },
            |image, code| {
                let e = image.name("e");
                print(image, code, |code| code.with(LOAD_NAME, e))
            },
        );
    }
    code = code.with(LOAD_NAME, r).op(RAISE_OBJ);
    let built = image.build(module(1, children, code.end()));
    // The text behind the error numbers takes room until the limit.
    let room = Room {
        arena: 256 * 1024,
        ..Room::default()
    };
    let caught = "maximum recursion depth exceeded\n".repeat(3);
    for fuel in [1, u32::MAX] {
        run(room, &built, |vm, status| {
            assert_eq!(status, Status::Failed, "fuel {fuel}: {:?}", vm.error());
            assert_eq!(output(vm), caught.as_bytes());
            while !vm.print_exception(fuel).unwrap() {}
            let report = std::format!(
                "{caught}Traceback (most recent call last):\n  \
                 File \"t.py\", line 1, in <module>\n\
                 R: \n"
            );
            assert_eq!(std::string::String::from_utf8(output(vm)).unwrap(), report);
        });
    }
}

/// A class can have a name of any length, which `repr` writes in pieces, also
/// when the collector runs between them.
///
/// ```python
/// x = type("b" * 3000, (Exception,), {})()
/// print(repr(x)); print(repr(x)); print(repr(x))
/// ```
#[test]
fn a_long_class_name_is_written_once_by_repr() {
    let mut image = Image::new();
    let [kind, b, x, exception] = ["type", "b", "x", "Exception"].map(|n| image.name(n));
    // 2,976 bytes, which a small integer can ask for in two steps.
    let mut code = a()
        .with(LOAD_NAME, kind)
        .with(LOAD_CONST_STRING, b)
        .int(48)
        .binary(BinaryOp::Multiply)
        .int(62)
        .binary(BinaryOp::Multiply)
        .with(LOAD_NAME, exception)
        .with(BUILD_TUPLE, 1)
        .with(BUILD_MAP, 0)
        .with(CALL_FUNCTION, 3)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, x);
    for _ in 0..3 {
        code = print_of(&mut image, code, "repr", "x");
    }
    let built = image.build(Image::module(8, code.end()));
    let expected = std::format!("{}()\n", "b".repeat(48 * 62)).repeat(3);
    for arena in (16 * 1024..48 * 1024).step_by(196) {
        let room = Room {
            arena,
            ..Room::default()
        };
        run(room, &built, |vm, status| {
            assert_eq!(status, Status::Finished, "{arena}: {:?}", vm.error());
            assert_eq!(output(vm), expected.as_bytes(), "arena {arena}");
        });
    }
}

/// An error number costs the report one link, so a long nest keeps its end.
///
/// ```python
/// x = "tail marker"
/// x = OSError(2, x)   # 40 times
/// print(str(x))
/// raise x
/// ```
#[test]
fn nested_error_numbers_are_written_to_the_end() {
    let mut image = Image::new();
    let [x, os_error, str_name, tail] =
        ["x", "OSError", "str", "tail marker"].map(|n| image.name(n));
    let mut code = a().with(LOAD_CONST_STRING, tail).with(STORE_NAME, x);
    for _ in 0..40 {
        code = code
            .with(LOAD_NAME, os_error)
            .small(2)
            .with(LOAD_NAME, x)
            .with(CALL_FUNCTION, 2)
            .with(STORE_NAME, x);
    }
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, str_name)
            .with(LOAD_NAME, x)
            .with(CALL_FUNCTION, 1)
    });
    code = code.with(LOAD_NAME, x).op(RAISE_OBJ);
    let built = image.build(module(1, Vec::new(), code.end()));
    let text = std::format!("{}tail marker", "[Errno 2] ENOENT: ".repeat(40));
    let report = std::format!(
        "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n\
         OSError: {text}\n"
    );
    let room = Room {
        arena: 128 * 1024,
        ..Room::default()
    };
    run(room, &built, |vm, status| {
        assert_eq!(status, Status::Failed, "{:?}", vm.error());
        assert_eq!(output(vm), std::format!("{text}\n").as_bytes());
    });
    reports(room, &built, &report);
}

/// The limit of links holds to the last one, also when several arguments end
/// the chain.
///
/// ```python
/// x = Exception(1, 2)
/// x = Exception(x)   # 4,096 or 4,097 times
/// print(str(x))      # only of the shorter chain
/// raise x
/// ```
#[test]
fn a_chain_is_shown_up_to_the_limit_of_links() {
    for (links, text) in [(4096, "(1, 2)"), (4097, "")] {
        for shown in [true, false] {
            let mut image = Image::new();
            let [x, exception, str_name] = ["x", "Exception", "str"].map(|n| image.name(n));
            let mut code = a()
                .with(LOAD_NAME, exception)
                .small(1)
                .small(2)
                .with(CALL_FUNCTION, 2)
                .with(STORE_NAME, x);
            for _ in 0..links {
                code = code
                    .with(LOAD_NAME, exception)
                    .with(LOAD_NAME, x)
                    .with(CALL_FUNCTION, 1)
                    .with(STORE_NAME, x);
            }
            if shown {
                code = print(&mut image, code, |code| {
                    code.with(LOAD_NAME, str_name)
                        .with(LOAD_NAME, x)
                        .with(CALL_FUNCTION, 1)
                });
            } else {
                code = code.with(LOAD_NAME, x).op(RAISE_OBJ);
            }
            let built = image.build(module(1, Vec::new(), code.end()));
            let room = Room {
                arena: 1024 * 1024,
                ..Room::default()
            };
            if !shown {
                let report = std::format!(
                    "Traceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n\
                     Exception: {text}\n"
                );
                reports(room, &built, &report);
                continue;
            }
            run(room, &built, |vm, status| match text {
                "" => assert_eq!(status, Status::Failed),
                text => {
                    assert_eq!(status, Status::Finished, "{:?}", vm.error());
                    assert_eq!(output(vm), std::format!("{text}\n").as_bytes());
                }
            });
        }
    }
}

/// A step follows a chain only as far as the work of looking for a `__str__`
/// in each class order goes.
///
/// ```python
/// C = Exception
/// C = type("C", (C,), {})   # 60 times
/// x = "tail"
/// x = C(x)                  # 130 times
/// print(x)
/// ```
#[test]
fn a_long_chain_of_a_deep_class_is_shown_in_many_steps() {
    // The steps of the program with and without the last call of `print`.
    let steps = |shown: bool| {
        let mut image = Image::new();
        let [x, c, kind, exception, tail] =
            ["x", "C", "type", "Exception", "tail"].map(|n| image.name(n));
        let mut code = a().with(LOAD_NAME, exception).with(STORE_NAME, c);
        for _ in 0..60 {
            code = code
                .with(LOAD_NAME, kind)
                .with(LOAD_CONST_STRING, c)
                .with(LOAD_NAME, c)
                .with(BUILD_TUPLE, 1)
                .with(BUILD_MAP, 0)
                .with(CALL_FUNCTION, 3)
                .with(STORE_NAME, c);
        }
        code = code.with(LOAD_CONST_STRING, tail).with(STORE_NAME, x);
        for _ in 0..130 {
            code = code
                .with(LOAD_NAME, c)
                .with(LOAD_NAME, x)
                .with(CALL_FUNCTION, 1)
                .with(STORE_NAME, x);
        }
        if shown {
            code = print(&mut image, code, |code| code.with(LOAD_NAME, x));
        }
        let built = image.build(module(1, Vec::new(), code.end()));
        let room = Room {
            arena: 256 * 1024,
            fuel: 1,
            ..Room::default()
        };
        let count = core::cell::Cell::new(0);
        run_with(
            room,
            &built,
            |vm| {
                while vm.run(1) == Status::Spent {
                    count.set(count.get() + 1);
                }
            },
            |vm, status| {
                assert_eq!(status, Status::Finished, "{:?}", vm.error());
                let expected: &[u8] = if shown { b"tail\n" } else { b"" };
                assert_eq!(output(vm), expected);
            },
        );
        count.get()
    };
    // 130 links with 62 classes each are more than 128,000 words to look at.
    assert!(steps(true) - steps(false) > 25);
}

/// `super` past a class that has no built-in base does not reach its arguments,
/// and an exception that was made before takes no part of the call.
///
/// ```python
/// class M: pass
/// class E(M, Exception): pass
/// class G:
///     def new(cls, name): return saved
/// try: super(M, E("x")).args
/// except AttributeError: print("no")
/// saved = E()
/// E.__new__ = staticmethod(G.new)
/// print(E(name="x") is saved)
/// ```
#[test]
fn super_past_a_mixin_and_a_new_with_an_instance_made_before() {
    let mut image = Image::new();
    let [
        super_name,
        m,
        e,
        g,
        new,
        new_method,
        x,
        args,
        saved,
        static_method,
    ] = [
        "super",
        "M",
        "E",
        "G",
        "new",
        "__new__",
        "x",
        "args",
        "saved",
        "staticmethod",
    ]
    .map(|n| image.name(n));
    let kept = method(
        &mut image,
        "new",
        &["cls", "name"],
        a().with(LOAD_GLOBAL, saved).op(RETURN_VALUE),
    );
    let children = std::vec![
        body(&mut image, "M", Vec::new(), a()),
        body(&mut image, "E", Vec::new(), a()),
        body(&mut image, "G", std::vec![kept], a()),
    ];
    let mut code = class(&mut image, a(), "M", 0, &[]);
    code = class(&mut image, code, "E", 1, &["M", "Exception"]);
    code = class(&mut image, code, "G", 2, &[]);
    code = caught(
        &mut image,
        code,
        0,
        "AttributeError",
        |_, code| {
            code.with(LOAD_NAME, super_name)
                .with(LOAD_NAME, m)
                .with(LOAD_NAME, e)
                .with(LOAD_CONST_STRING, x)
                .with(CALL_FUNCTION, 1)
                .with(CALL_FUNCTION, 2)
                .with(LOAD_ATTR, args)
                .op(POP_TOP)
        },
        |image, code| {
            let no = image.name("no");
            print(image, code, |code| code.with(LOAD_CONST_STRING, no))
        },
    );
    code = code
        .with(LOAD_NAME, e)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, saved)
        .with(LOAD_NAME, static_method)
        .with(LOAD_NAME, g)
        .with(LOAD_ATTR, new)
        .with(CALL_FUNCTION, 1)
        .with(LOAD_NAME, e)
        .with(STORE_ATTR, new_method);
    let name_key = image.name("name");
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, e)
            .with(LOAD_CONST_STRING, name_key)
            .with(LOAD_CONST_STRING, x)
            .with(CALL_FUNCTION, 0x100)
            .with(LOAD_NAME, saved)
            .binary(BinaryOp::Is)
    });
    check(&image, children, code, "no\nTrue\n");
}

/// A built-in type that is no exception as a base: the value of the base takes
/// the operations, and its constructor runs after an `__init__` that left it
/// out.
///
/// ```python
/// class L(list): pass
/// class K(list):
///     def __init__(self, a): super().__init__((a, a))
/// class N(list):
///     def __init__(self, a): pass
/// class I(int): pass
/// x = L((1, 2)); x.append(3)
/// print(x); print(len(x)); print(x[2]); print(x + [4]); print(x == [1, 2, 3])
/// print(K(5)); print(N((7,)))
/// print(I("12") + 1); print([4, 5][I(1)]); print(int(I(9)))
/// ```
#[test]
fn a_built_in_type_as_a_base_keeps_the_value_of_that_type() {
    let mut image = Image::new();
    let [super_name, k, init, x, append, int_name, i] =
        ["super", "K", "__init__", "x", "append", "int", "I"].map(|n| image.name(n));
    let twice = method(
        &mut image,
        "__init__",
        &["self", "a"],
        a().with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, k)
            .load(0)
            .with(LOAD_SUPER_METHOD, init)
            .load(1)
            .load(1)
            .with(BUILD_TUPLE, 2)
            .with(CALL_METHOD, 1)
            .op(POP_TOP)
            .end(),
    );
    let nothing = method(&mut image, "__init__", &["self", "a"], a().end());
    let children = std::vec![
        body(&mut image, "L", Vec::new(), a()),
        body(&mut image, "K", std::vec![twice], a()),
        body(&mut image, "N", std::vec![nothing], a()),
        body(&mut image, "I", Vec::new(), a()),
    ];
    let mut code = class(&mut image, a(), "L", 0, &["list"]);
    code = class(&mut image, code, "K", 1, &["list"]);
    code = class(&mut image, code, "N", 2, &["list"]);
    code = class(&mut image, code, "I", 3, &["int"]);
    let [l, n] = ["L", "N"].map(|n| image.name(n));
    code = code
        .with(LOAD_NAME, l)
        .small(1)
        .small(2)
        .with(BUILD_TUPLE, 2)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, x)
        .with(LOAD_NAME, x)
        .with(LOAD_METHOD, append)
        .small(3)
        .with(CALL_METHOD, 1)
        .op(POP_TOP);
    code = print(&mut image, code, |code| code.with(LOAD_NAME, x));
    let len = image.name("len");
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, len)
            .with(LOAD_NAME, x)
            .with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, x).small(2).op(LOAD_SUBSCR)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, x)
            .small(4)
            .with(BUILD_LIST, 1)
            .binary(BinaryOp::Add)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, x)
            .small(1)
            .small(2)
            .small(3)
            .with(BUILD_LIST, 3)
            .binary(BinaryOp::Equal)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, k).small(5).with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, n)
            .small(7)
            .with(BUILD_TUPLE, 1)
            .with(CALL_FUNCTION, 1)
    });
    let twelve = image.name("12");
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, i)
            .with(LOAD_CONST_STRING, twelve)
            .with(CALL_FUNCTION, 1)
            .small(1)
            .binary(BinaryOp::Add)
    });
    code = print(&mut image, code, |code| {
        code.small(4)
            .small(5)
            .with(BUILD_LIST, 2)
            .with(LOAD_NAME, i)
            .small(1)
            .with(CALL_FUNCTION, 1)
            .op(LOAD_SUBSCR)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, int_name)
            .with(LOAD_NAME, i)
            .small(9)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
    });
    check(
        &image,
        children,
        code,
        "[1, 2, 3]\n3\n3\n[1, 2, 3, 4]\nTrue\n[5, 5]\n[7]\n13\n5\n9\n",
    );
}
