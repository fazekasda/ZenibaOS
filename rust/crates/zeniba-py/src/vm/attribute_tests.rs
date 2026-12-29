//! Attributes that take a call: properties, descriptors, `__getattr__` and the
//! like, `super`, and the built-ins that lead to them (`attribute.rs`,
//! `vm/access.rs`).
//!
//! The images are written by hand, as the compiler of the tests has no `class`.

extern crate std;

use std::format;
use std::string::String;
use std::vec::Vec;

use super::Status;
use super::class_tests::{a, body, class, last_line, method, print};
use super::container_tests::collecting;
use super::exception_tests::prints;
use super::generator_tests::module;
use super::testing::{Asm, Func, Image, Room, run};
use crate::opcode::*;
use crate::ops::BinaryOp;

/// Runs a module with these children, with all the fuel, with one unit at a
/// time, and with a collection between all steps.
fn check(image: Image, children: Vec<Func>, code: Asm, expected: &str) {
    let built = image.build(module(0, children, code.end()));
    prints(32 * 1024, &built, expected);
    collecting(&built, expected);
}

/// `function(arguments)`, where `arguments` pushes `count` of them.
fn call(
    image: &mut Image,
    code: Asm,
    function: &str,
    count: u32,
    arguments: impl FnOnce(&mut Image, Asm) -> Asm,
) -> Asm {
    let function = image.name(function);
    let code = code.with(LOAD_NAME, function);
    arguments(image, code).with(CALL_FUNCTION, count)
}

fn load(image: &mut Image, code: Asm, name: &str) -> Asm {
    code.with(LOAD_NAME, image.name(name))
}

/// `object.name`.
fn attribute(image: &mut Image, code: Asm, object: &str, name: &str) -> Asm {
    let code = load(image, code, object);
    code.with(LOAD_ATTR, image.name(name))
}

fn text(image: &mut Image, code: Asm, value: &str) -> Asm {
    code.with(LOAD_CONST_STRING, image.name(value))
}

/// `name = class()`.
fn instance(image: &mut Image, code: Asm, name: &str, class: &str) -> Asm {
    let code = load(image, code, class).with(CALL_FUNCTION, 0);
    code.with(STORE_NAME, image.name(name))
}

/// `name = wrapper(arguments)` in a class body, with names as arguments.
fn wrap(image: &mut Image, code: Asm, name: &str, wrapper: &str, arguments: &[&str]) -> Asm {
    let code = call(
        image,
        code,
        wrapper,
        arguments.len() as u32,
        |image, code| {
            arguments
                .iter()
                .fold(code, |code, name| load(image, code, name))
        },
    );
    code.with(STORE_NAME, image.name(name))
}

/// `print(value)` in a function, where `print` is a global.
fn shows(image: &mut Image, code: Asm, value: impl FnOnce(Asm) -> Asm) -> Asm {
    let print = image.name("print");
    value(code.with(LOAD_GLOBAL, print))
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// ```python
/// class A:
///     def x(self): return self.v
///     def setx(self, v): self.v = v
///     x = property(x, setx)
///     def s(a): return a
///     s = staticmethod(s)
///     def c(cls): return cls
///     c = classmethod(c)
///     def f(self): return 1
/// class B(A):
///     def f(self): return super().f() + 10
///     def g(self): return super(B, self).f
/// a = A(); a.x = 7; print(a.x); print(a.s(2)); print(A.s(3))
/// print(a.c()); print(B.c()); print(B().f()); print(B().g()())
/// ```
#[test]
fn properties_methods_of_classes_and_super() {
    let mut image = Image::new();
    let [v, x, f, super_name, b, g] = ["v", "x", "f", "super", "B", "g"].map(|n| image.name(n));
    let getter = method(
        &mut image,
        "x",
        &["self"],
        a().load(0).with(LOAD_ATTR, v).op(RETURN_VALUE),
    );
    let setter = method(
        &mut image,
        "setx",
        &["self", "v"],
        a().load(1)
            .load(0)
            .with(STORE_ATTR, v)
            .op(LOAD_CONST_NONE)
            .op(RETURN_VALUE),
    );
    let same = method(&mut image, "s", &["a_"], a().load(0).op(RETURN_VALUE));
    let of = method(&mut image, "c", &["cls"], a().load(0).op(RETURN_VALUE));
    let one = method(&mut image, "f", &["self"], a().small(1).op(RETURN_VALUE));
    let more = wrap(&mut image, a(), "x", "property", &["x", "setx"]);
    let more = wrap(&mut image, more, "s", "staticmethod", &["s"]);
    let more = wrap(&mut image, more, "c", "classmethod", &["c"]);
    let first = body(
        &mut image,
        "A",
        std::vec![getter, setter, same, of, one],
        more,
    );

    let ten = method(
        &mut image,
        "f",
        &["self"],
        a().with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, b)
            .load(0)
            .with(LOAD_SUPER_METHOD, f)
            .with(CALL_METHOD, 0)
            .small(10)
            .binary(BinaryOp::Add)
            .op(RETURN_VALUE),
    );
    let made = method(
        &mut image,
        "g",
        &["self"],
        a().with(LOAD_GLOBAL, super_name)
            .with(LOAD_GLOBAL, b)
            .load(0)
            .with(CALL_FUNCTION, 2)
            .with(LOAD_ATTR, f)
            .op(RETURN_VALUE),
    );
    let second = body(&mut image, "B", std::vec![ten, made], a());

    let code = class(&mut image, a(), "A", 0, &[]);
    let code = class(&mut image, code, "B", 1, &["A"]);
    let code = instance(&mut image, code, "o", "A");
    let o = image.name("o");
    let code = code.small(7).with(LOAD_NAME, o).with(STORE_ATTR, x);
    let mut code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, o).with(LOAD_ATTR, x)
    });
    let s = image.name("s");
    let c = image.name("c");
    let class_a = image.name("A");
    for (object, n) in [(o, 2), (class_a, 3)] {
        code = print(&mut image, code, |code| {
            code.with(LOAD_NAME, object)
                .with(LOAD_METHOD, s)
                .small(n)
                .with(CALL_METHOD, 1)
        });
    }
    for object in [o, b] {
        code = print(&mut image, code, |code| {
            code.with(LOAD_NAME, object)
                .with(LOAD_METHOD, c)
                .with(CALL_METHOD, 0)
        });
    }
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, b)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_METHOD, f)
            .with(CALL_METHOD, 0)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, b)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_METHOD, g)
            .with(CALL_METHOD, 0)
            .with(CALL_FUNCTION, 0)
    });
    check(
        image,
        std::vec![first, second],
        code,
        "7\n2\n3\n<class 'A'>\n<class 'B'>\n11\n1\n",
    );
}

/// ```python
/// class G:
///     def __getattr__(self, n): return n
///     def __setattr__(self, n, v): print(n); object.__setattr__(self, n, v)
///     def __delattr__(self, n): print(n); object.__delattr__(self, n)
/// g = G(); print(g.foo); g.a = 1; print(g.a); del g.a; print(g.a)
/// setattr(g, "b", 2); print(getattr(g, "b")); delattr(g, "b")
/// print(hasattr(g, "b")); print(getattr(g, "c", 3))
/// ```
#[test]
fn the_attribute_methods_of_a_class_run() {
    let mut image = Image::new();
    let [object, setattr, delattr] =
        ["object", "__setattr__", "__delattr__"].map(|n| image.name(n));
    let get = method(
        &mut image,
        "__getattr__",
        &["self", "n"],
        a().load(1).op(RETURN_VALUE),
    );
    let code = shows(&mut image, a(), |code| code.load(1))
        .with(LOAD_GLOBAL, object)
        .with(LOAD_METHOD, setattr)
        .load(0)
        .load(1)
        .load(2)
        .with(CALL_METHOD, 3)
        .op(RETURN_VALUE);
    let set = method(&mut image, "__setattr__", &["self", "n", "v"], code);
    let code = shows(&mut image, a(), |code| code.load(1))
        .with(LOAD_GLOBAL, object)
        .with(LOAD_METHOD, delattr)
        .load(0)
        .load(1)
        .with(CALL_METHOD, 2)
        .op(RETURN_VALUE);
    let delete = method(&mut image, "__delattr__", &["self", "n"], code);
    let child = body(&mut image, "G", std::vec![get, set, delete], a());

    let code = class(&mut image, a(), "G", 0, &[]);
    let code = instance(&mut image, code, "g", "G");
    let [g, name_a, foo] = ["g", "a", "foo"].map(|n| image.name(n));
    let shown = |image: &mut Image, code: Asm, name: u32| {
        print(image, code, |code| {
            code.with(LOAD_NAME, g).with(LOAD_ATTR, name)
        })
    };
    let code = shown(&mut image, code, foo);
    let code = code.small(1).with(LOAD_NAME, g).with(STORE_ATTR, name_a);
    let code = shown(&mut image, code, name_a);
    let code = code
        .op(LOAD_NULL)
        .with(LOAD_NAME, g)
        .with(STORE_ATTR, name_a);
    let code = shown(&mut image, code, name_a);
    let with_b = |image: &mut Image, code: Asm| {
        let code = load(image, code, "g");
        text(image, code, "b")
    };
    let code = call(&mut image, code, "setattr", 3, |image, code| {
        with_b(image, code).small(2)
    })
    .op(POP_TOP);
    let print_name = image.name("print");
    let code = call(
        &mut image,
        code.with(LOAD_NAME, print_name),
        "getattr",
        2,
        with_b,
    )
    .with(CALL_FUNCTION, 1)
    .op(POP_TOP);
    let code = call(&mut image, code, "delattr", 2, with_b).op(POP_TOP);
    let code = call(
        &mut image,
        code.with(LOAD_NAME, print_name),
        "hasattr",
        2,
        with_b,
    )
    .with(CALL_FUNCTION, 1)
    .op(POP_TOP);
    let code = call(
        &mut image,
        code.with(LOAD_NAME, print_name),
        "getattr",
        3,
        |image, code| {
            let code = load(image, code, "g");
            text(image, code, "c").small(3)
        },
    )
    .with(CALL_FUNCTION, 1)
    .op(POP_TOP);
    check(
        image,
        std::vec![child],
        code,
        "foo\na\n1\na\na\nb\n2\nb\nTrue\nc\n",
    );
}

/// The called function changes the class that the look-up went through.
///
/// ```python
/// class A:
///     def p(self):
///         delattr(A, "p"); return 5
///     p = property(p)
/// a = A(); print(a.p); print(hasattr(a, "p"))
/// class D:
///     def __set_name__(self, o, n):
///         print(n); setattr(o, "z", 1); delattr(o, n)
/// E = type("E", (), {"d": D(), "e": D()})
/// print(E.z); print(hasattr(E, "e"))
/// ```
#[test]
fn a_call_may_change_what_the_look_up_went_through() {
    let mut image = Image::new();
    let [delattr, setattr, class_a, p, z, n_e] =
        ["delattr", "setattr", "A", "p", "z", "E"].map(|n| image.name(n));
    let getter = method(
        &mut image,
        "p",
        &["self"],
        a().with(LOAD_GLOBAL, delattr)
            .with(LOAD_GLOBAL, class_a)
            .with(LOAD_CONST_STRING, p)
            .with(CALL_FUNCTION, 2)
            .op(POP_TOP)
            .small(5)
            .op(RETURN_VALUE),
    );
    let more = wrap(&mut image, a(), "p", "property", &["p"]);
    let first = body(&mut image, "A", std::vec![getter], more);
    let code = shows(&mut image, a(), |code| code.load(2))
        .with(LOAD_GLOBAL, setattr)
        .load(1)
        .with(LOAD_CONST_STRING, z)
        .small(1)
        .with(CALL_FUNCTION, 3)
        .op(POP_TOP)
        .with(LOAD_GLOBAL, delattr)
        .load(1)
        .load(2)
        .with(CALL_FUNCTION, 2)
        .op(RETURN_VALUE);
    let named = method(&mut image, "__set_name__", &["self", "o", "n"], code);
    let second = body(&mut image, "D", std::vec![named], a());

    let code = class(&mut image, a(), "A", 0, &[]);
    let code = instance(&mut image, code, "o", "A");
    let has = |image: &mut Image, code: Asm, object: &str, name: &str| {
        let print = image.name("print");
        call(
            image,
            code.with(LOAD_NAME, print),
            "hasattr",
            2,
            |image, code| {
                let code = load(image, code, object);
                text(image, code, name)
            },
        )
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
    };
    let o = image.name("o");
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, o).with(LOAD_ATTR, p)
    });
    let code = has(&mut image, code, "o", "p");
    let code = class(&mut image, code, "D", 1, &[]);
    let code = call(&mut image, code, "type", 3, |image, code| {
        let code = text(image, code, "E").with(BUILD_TUPLE, 0);
        let code = code.with(BUILD_MAP, 2);
        ["d", "e"].iter().fold(code, |code, name| {
            let code = load(image, code, "D").with(CALL_FUNCTION, 0);
            text(image, code, name).op(STORE_MAP)
        })
    })
    .with(STORE_NAME, n_e);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, n_e).with(LOAD_ATTR, z)
    });
    let code = has(&mut image, code, "E", "e");
    check(
        image,
        std::vec![first, second],
        code,
        "5\nFalse\nd\ne\n1\nFalse\n",
    );
}

/// ```python
/// class V:
///     def __get__(self, o, t): return 4
///     def __set__(self, o, v): print(v)
///     def __delete__(self, o): print(0)
///     def __set_name__(self, o, n): print(n)
/// class H:
///     h = V()
/// x = H(); print(x.h); x.h = 9; del x.h
/// ```
#[test]
fn a_descriptor_takes_loads_stores_and_deletes() {
    let mut image = Image::new();
    let h = image.name("h");
    let get = method(
        &mut image,
        "__get__",
        &["self", "o", "t"],
        a().small(4).op(RETURN_VALUE),
    );
    let code = shows(&mut image, a(), |code| code.load(2))
        .op(LOAD_CONST_NONE)
        .op(RETURN_VALUE);
    let set = method(&mut image, "__set__", &["self", "o", "v"], code);
    let code = shows(&mut image, a(), |code| code.small(0))
        .op(LOAD_CONST_NONE)
        .op(RETURN_VALUE);
    let delete = method(&mut image, "__delete__", &["self", "o"], code);
    let code = shows(&mut image, a(), |code| code.load(2))
        .op(LOAD_CONST_NONE)
        .op(RETURN_VALUE);
    let named = method(&mut image, "__set_name__", &["self", "o", "n"], code);
    let first = body(&mut image, "V", std::vec![get, set, delete, named], a());
    let more = load(&mut image, a(), "V")
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, h);
    let second = body(&mut image, "H", Vec::new(), more);

    let code = class(&mut image, a(), "V", 0, &[]);
    let code = class(&mut image, code, "H", 1, &[]);
    let code = instance(&mut image, code, "x", "H");
    let x = image.name("x");
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, x).with(LOAD_ATTR, h)
    });
    let code = code.small(9).with(LOAD_NAME, x).with(STORE_ATTR, h);
    let code = code.op(LOAD_NULL).with(LOAD_NAME, x).with(STORE_ATTR, h);
    check(image, std::vec![first, second], code, "h\n4\n9\n0\n");
}

/// A class whose getters raise, and a property without one.
///
/// ```python
/// class A:
///     def p(self): raise AttributeError
///     p = property(p)
///     def q(self): raise ValueError
///     q = property(q)
///     r = property()
/// o = A()
/// ```
fn raising(image: &mut Image) -> (Vec<Func>, Asm) {
    let mut raises = |name: &str, error: &str| {
        let error = image.name(error);
        let code = a()
            .with(LOAD_GLOBAL, error)
            .with(CALL_FUNCTION, 0)
            .op(RAISE_OBJ);
        method(image, name, &["self"], code)
    };
    let p = raises("p", "AttributeError");
    let q = raises("q", "ValueError");
    let more = wrap(image, a(), "p", "property", &["p"]);
    let more = wrap(image, more, "q", "property", &["q"]);
    let more = wrap(image, more, "r", "property", &[]);
    let child = body(image, "A", std::vec![p, q], more);
    let code = class(image, a(), "A", 0, &[]);
    (std::vec![child], instance(image, code, "o", "A"))
}

/// ```python
/// print(hasattr(o, "p")); print(getattr(o, "p", 3))
/// print(hasattr(o, "r")); print(getattr(o, "r", 3))
/// ```
#[test]
fn hasattr_and_getattr_catch_attribute_errors() {
    let mut image = Image::new();
    let (children, mut code) = raising(&mut image);
    let print_name = image.name("print");
    for name in ["p", "r"] {
        for (function, count) in [("hasattr", 2), ("getattr", 3)] {
            code = code.with(LOAD_NAME, print_name);
            code = call(&mut image, code, function, count, |image, code| {
                let code = load(image, code, "o");
                let code = text(image, code, name);
                if count == 3 { code.small(3) } else { code }
            })
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
        }
    }
    check(image, children, code, "False\n3\nTrue\n<property>\n");
}

#[test]
fn what_a_look_up_calls_may_raise() {
    for (name, function, expected) in [
        ("q", None, "ValueError: "),
        ("q", Some("hasattr"), "ValueError: "),
        ("r", None, "AttributeError: unreadable attribute"),
        ("r", Some("getattr"), "AttributeError: unreadable attribute"),
        ("p", Some("getattr"), "AttributeError: "),
    ] {
        let mut image = Image::new();
        let (children, code) = raising(&mut image);
        let code = match function {
            None => attribute(&mut image, code, "o", name),
            Some(function) => call(&mut image, code, function, 2, |image, code| {
                let code = load(image, code, "o");
                text(image, code, name)
            }),
        };
        let built = image.build(module(0, children, code.op(POP_TOP).end()));
        let line = last_line(&built);
        assert!(line.starts_with(expected), "{line} instead of {expected}");
    }
}

/// ```python
/// class D:
///     def __set_name__(self, o, n): raise ValueError
/// class E:
///     e = D()
/// ```
#[test]
fn set_name_may_raise() {
    let mut image = Image::new();
    let [error, e] = ["ValueError", "e"].map(|n| image.name(n));
    let code = a()
        .with(LOAD_GLOBAL, error)
        .with(CALL_FUNCTION, 0)
        .op(RAISE_OBJ);
    let named = method(&mut image, "__set_name__", &["self", "o", "n"], code);
    let first = body(&mut image, "D", std::vec![named], a());
    let more = load(&mut image, a(), "D")
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, e);
    let second = body(&mut image, "E", Vec::new(), more);
    let code = class(&mut image, a(), "D", 0, &[]);
    let code = class(&mut image, code, "E", 1, &[]);
    let built = image.build(module(0, std::vec![first, second], code.end()));
    let line = last_line(&built);
    assert!(line.starts_with("ValueError: "), "{line}");
}

/// ```python
/// class C:
///     pass
/// def f(x): return x
/// c = C(); C.__new__ = f; print(c.__new__() is c)
/// class N:
///     def __new__(cls): return object.__new__(cls)
/// print(isinstance(N.__new__(N), N)); print(isinstance(N().__new__(N), N))
/// ```
#[test]
fn a_new_that_is_stored_later_is_bound() {
    let mut image = Image::new();
    let [object, new, f, c, class_c, n] =
        ["object", "__new__", "f", "c", "C", "N"].map(|n| image.name(n));
    let same = method(&mut image, "f", &["x"], a().load(0).op(RETURN_VALUE));
    let first = body(&mut image, "C", Vec::new(), a());
    let code = a()
        .with(LOAD_GLOBAL, object)
        .with(LOAD_METHOD, new)
        .load(0)
        .with(CALL_METHOD, 1)
        .op(RETURN_VALUE);
    let makes = method(&mut image, "__new__", &["cls"], code);
    let second = body(&mut image, "N", std::vec![makes], a());

    let code = a().with(MAKE_FUNCTION, 0).with(STORE_NAME, f);
    let code = class(&mut image, code, "C", 1, &[]);
    let code = instance(&mut image, code, "c", "C");
    let code = code
        .with(LOAD_NAME, f)
        .with(LOAD_NAME, class_c)
        .with(STORE_ATTR, new);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c)
            .with(LOAD_METHOD, new)
            .with(CALL_METHOD, 0)
            .with(LOAD_NAME, c)
            .binary(BinaryOp::Is)
    });
    let mut code = class(&mut image, code, "N", 2, &[]);
    let [print_name, isinstance] = ["print", "isinstance"].map(|n| image.name(n));
    for made in [false, true] {
        code = code
            .with(LOAD_NAME, print_name)
            .with(LOAD_NAME, isinstance)
            .with(LOAD_NAME, n);
        if made {
            code = code.with(CALL_FUNCTION, 0);
        }
        code = code
            .with(LOAD_METHOD, new)
            .with(LOAD_NAME, n)
            .with(CALL_METHOD, 1)
            .with(LOAD_NAME, n)
            .with(CALL_FUNCTION, 2)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP);
    }
    check(
        image,
        std::vec![same, first, second],
        code,
        "True\nTrue\nTrue\n",
    );
}

/// `object.__setattr__` for so many names that the dictionary of the instance
/// grows in several steps.
#[test]
fn object_setattr_grows_the_dictionary_in_steps() {
    let mut image = Image::new();
    let [object, setattr, o] = ["object", "__setattr__", "o"].map(|n| image.name(n));
    let child = body(&mut image, "A", Vec::new(), a());
    let code = class(&mut image, a(), "A", 0, &[]);
    let mut code = instance(&mut image, code, "o", "A");
    let names: Vec<String> = (0..40).map(|n| format!("n{n}")).collect();
    for (n, name) in names.iter().enumerate() {
        code = code
            .with(LOAD_NAME, object)
            .with(LOAD_METHOD, setattr)
            .with(LOAD_NAME, o);
        code = text(&mut image, code, name)
            .small(n as i32)
            .with(CALL_METHOD, 3)
            .op(POP_TOP);
    }
    let last = image.name("n39");
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, o).with(LOAD_ATTR, last)
    });
    check(image, std::vec![child], code, "39\n");
}

/// ```python
/// class A:
///     def f(self): return 42
///     p = property(f, doc="d")
/// print(A().p)
/// property(fget=1)
/// ```
/// As in MicroPython, `doc` is the only keyword.
#[test]
fn property_takes_the_keyword_doc() {
    let mut image = Image::new();
    let [property, f, p, doc, fget, class_a] =
        ["property", "f", "p", "doc", "fget", "A"].map(|n| image.name(n));
    let get = method(&mut image, "f", &["self"], a().small(42).op(RETURN_VALUE));
    let more = a().with(LOAD_NAME, property).with(LOAD_NAME, f);
    let more = text(&mut image, more.with(LOAD_CONST_STRING, doc), "d")
        .with(CALL_FUNCTION, 0x101)
        .with(STORE_NAME, p);
    let child = body(&mut image, "A", std::vec![get], more);
    let code = class(&mut image, a(), "A", 0, &[]);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, class_a)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_ATTR, p)
    });
    let code = code
        .with(LOAD_NAME, property)
        .with(LOAD_CONST_STRING, fget)
        .small(1)
        .with(CALL_FUNCTION, 0x100);
    let built = image.build(module(0, std::vec![child], code.end()));
    assert_eq!(
        last_line(&built),
        "TypeError: extra keyword arguments given"
    );
}

/// ```python
/// class A:
///     pass
/// a = A(); a.__setattr__ = 1; a.__delattr__ = 1
/// a.x = 2; print(a.x); del a.x
/// ```
/// An attribute of the instance takes over no store and no delete.
#[test]
fn an_instance_does_not_take_over_its_stores() {
    let mut image = Image::new();
    let [a_name, set, delete, x] = ["a", "__setattr__", "__delattr__", "x"].map(|n| image.name(n));
    let child = body(&mut image, "A", Vec::new(), a());
    let code = class(&mut image, a(), "A", 0, &[]);
    let mut code = instance(&mut image, code, "a", "A");
    for name in [set, delete] {
        code = code.small(1).with(LOAD_NAME, a_name).with(STORE_ATTR, name);
    }
    let code = code.small(2).with(LOAD_NAME, a_name).with(STORE_ATTR, x);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, a_name).with(LOAD_ATTR, x)
    });
    let code = code
        .op(LOAD_NULL)
        .with(LOAD_NAME, a_name)
        .with(STORE_ATTR, x);
    check(image, std::vec![child], code, "2\n");
}

/// ```python
/// class D:
///     def __set_name__(self, owner, name): print(name)
/// class S:
///     def __set_name__(a, b): print(a)
///     __set_name__ = staticmethod(__set_name__)
/// n = S(); n.__set_name__ = 1; s = S(); d = D()
/// class H:
///     n = n
///     s = s
///     d = d  # after 200 names that are stored and deleted
/// ```
/// Only a call that is bound is made, and the names are gone through in parts.
#[test]
fn only_a_bound_set_name_is_called() {
    let mut image = Image::new();
    let [n, s, d, set_name] = ["n", "s", "d", "__set_name__"].map(|n| image.name(n));
    let code = shows(&mut image, a(), |code| code.load(2))
        .op(LOAD_CONST_NONE)
        .op(RETURN_VALUE);
    let bound = method(&mut image, "__set_name__", &["self", "owner", "name"], code);
    let code = shows(&mut image, a(), |code| code.load(0))
        .op(LOAD_CONST_NONE)
        .op(RETURN_VALUE);
    let free = method(&mut image, "__set_name__", &["a", "b"], code);
    let first = body(&mut image, "D", std::vec![bound], a());
    let more = wrap(
        &mut image,
        a(),
        "__set_name__",
        "staticmethod",
        &["__set_name__"],
    );
    let second = body(&mut image, "S", std::vec![free], more);
    let mut more = a()
        .with(LOAD_NAME, n)
        .with(STORE_NAME, n)
        .with(LOAD_NAME, s)
        .with(STORE_NAME, s);
    for at in 0..200 {
        let gone = image.name(&format!("g{at}"));
        more = more.small(0).with(STORE_NAME, gone).with(DELETE_NAME, gone);
    }
    let more = more.with(LOAD_NAME, d).with(STORE_NAME, d);
    let third = body(&mut image, "H", Vec::new(), more);
    let code = class(&mut image, a(), "D", 0, &[]);
    let code = class(&mut image, code, "S", 1, &[]);
    let code = instance(&mut image, code, "n", "S");
    let code = code.small(1).with(LOAD_NAME, n).with(STORE_ATTR, set_name);
    let code = instance(&mut image, code, "s", "S");
    let code = instance(&mut image, code, "d", "D");
    let code = class(&mut image, code, "H", 2, &[]);
    check(image, std::vec![first, second, third], code, "d\n");
}

/// ```python
/// class A:
///     def f(self, c): return 5
/// a = A()
/// class C:
///     f = classmethod(a.f)
/// f = C.f; print(f())
/// ```
/// A method that is bound over a bound method gets both receivers.
#[test]
fn a_class_method_of_a_bound_method_is_called() {
    let mut image = Image::new();
    let [f, a_name, c_name] = ["f", "a", "C"].map(|n| image.name(n));
    let get = method(
        &mut image,
        "f",
        &["self", "c"],
        a().small(5).op(RETURN_VALUE),
    );
    let first = body(&mut image, "A", std::vec![get], a());
    let more = a()
        .with(LOAD_NAME, image.name("classmethod"))
        .with(LOAD_NAME, a_name)
        .with(LOAD_ATTR, f)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, f);
    let second = body(&mut image, "C", Vec::new(), more);
    let code = class(&mut image, a(), "A", 0, &[]);
    let code = instance(&mut image, code, "a", "A");
    let code = class(&mut image, code, "C", 1, &[])
        .with(LOAD_NAME, c_name)
        .with(LOAD_ATTR, f)
        .with(STORE_NAME, f);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, f).with(CALL_FUNCTION, 0)
    });
    check(image, std::vec![first, second], code, "5\n");
}

/// A name of 255 bytes is a name, one byte more is refused.
#[test]
fn an_attribute_name_has_at_most_255_bytes() {
    let mut image = Image::new();
    let child = body(&mut image, "A", Vec::new(), a());
    let code = class(&mut image, a(), "A", 0, &[]);
    let code = instance(&mut image, code, "o", "A");
    // An image holds no name of more than 255 bytes, so this one is made.
    let long = "x".repeat(255);
    let code = call(&mut image, code, "hasattr", 2, |image, code| {
        let code = load(image, code, "o");
        text(image, code, &long)
    });
    let code = code.op(POP_TOP);
    let code = call(&mut image, code, "hasattr", 2, |image, code| {
        let code = load(image, code, "o");
        let code = text(image, code, &long);
        text(image, code, "x").binary(BinaryOp::Add)
    });
    let built = image.build(module(0, std::vec![child], code.end()));
    assert_eq!(last_line(&built), "RuntimeError: name too long");
}

/// `hasattr` and `getattr` with a default make no `AttributeError` for a name
/// that is not there: they take no more memory than for one that is.
#[test]
fn a_missing_name_allocates_nothing() {
    let used = |name: &str| {
        let mut image = Image::new();
        let child = body(&mut image, "A", Vec::new(), a());
        image.name("__class__");
        image.name("gone");
        let code = class(&mut image, a(), "A", 0, &[]);
        let code = instance(&mut image, code, "o", "A");
        let code = call(&mut image, code, "hasattr", 2, |image, code| {
            let code = load(image, code, "o");
            text(image, code, name)
        });
        let code = code.op(POP_TOP);
        let code = call(&mut image, code, "getattr", 3, |image, code| {
            let code = load(image, code, "o");
            text(image, code, name).small(0)
        });
        let built = image.build(module(0, std::vec![child], code.op(POP_TOP).end()));
        run(Room::default(), &built, |vm, status| {
            assert_eq!(status, Status::Finished);
            vm.heap.stats().used
        })
    };
    assert_eq!(used("gone"), used("__class__"));
}
