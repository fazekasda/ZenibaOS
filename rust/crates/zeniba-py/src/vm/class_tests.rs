//! Classes and instances (`class.rs`, `vm/construct.rs`).
//!
//! The images are written by hand, as the compiler of the tests has no `class`.

extern crate std;

use std::string::String;
use std::vec::Vec;

use super::Status;
use super::container_tests::collecting;
use super::exception_tests::{output, prints};
use super::generator_tests::module;
use super::testing::{Asm, Func, Image, Room, run, run_with};
use crate::class::{self, Merged, Order};
use crate::heap::Kind;
use crate::opcode::*;
use crate::ops::BinaryOp;
use crate::{Context, Error, Fault, Value, dict, names};

pub(super) fn a() -> Asm {
    Asm::default()
}

/// A function with these parameters, which are its locals from 0.
pub(super) fn method(image: &mut Image, name: &str, params: &[&str], code: Asm) -> Func {
    Func {
        name: image.name(name),
        n_state: 8,
        params: params.iter().map(|p| image.name(p)).collect(),
        code,
        ..Func::default()
    }
}

/// The body of `class name:` with these methods and then `more`.
pub(super) fn body(image: &mut Image, name: &str, methods: Vec<Func>, more: Asm) -> Func {
    let [own, module_name, qualname] =
        ["__name__", "__module__", "__qualname__"].map(|n| image.name(n));
    let class = image.name(name);
    let mut code = a()
        .with(LOAD_NAME, own)
        .with(STORE_NAME, module_name)
        .with(LOAD_CONST_STRING, class)
        .with(STORE_NAME, qualname);
    for (at, func) in methods.iter().enumerate() {
        code = code
            .with(MAKE_FUNCTION, at as u32)
            .with(STORE_NAME, func.name);
    }
    Func {
        name: class,
        n_state: 8,
        code: code.append(more).end(),
        children: methods,
        ..Func::default()
    }
}

/// `class name(bases):` with the body in child `child` of the module.
pub(super) fn class(image: &mut Image, code: Asm, name: &str, child: u32, bases: &[&str]) -> Asm {
    let class = image.name(name);
    let mut code = code
        .op(LOAD_BUILD_CLASS)
        .with(MAKE_FUNCTION, child)
        .with(LOAD_CONST_STRING, class);
    for base in bases {
        code = code.with(LOAD_NAME, image.name(base));
    }
    code.with(CALL_FUNCTION, 2 + bases.len() as u32)
        .with(STORE_NAME, class)
}

/// `print(value)`.
pub(super) fn print(image: &mut Image, code: Asm, value: impl FnOnce(Asm) -> Asm) -> Asm {
    let print = image.name("print");
    value(code.with(LOAD_NAME, print))
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
}

/// ```python
/// class C:
///     x = 1
///     def __init__(self, a, b=0):
///         self.a = a
///     def get(self):
///         return self.a
/// c = C(5)
/// print(c.get()); print(c.x); c.x = 2; print(c.x); print(C.x)
/// del c.x; print(c.x); print(C.__name__); print(c.__class__)
/// print(C.get.__name__); print(c.get.__name__); print(C)
/// ```
#[test]
fn a_class_with_methods_makes_instances() {
    let mut image = Image::new();
    let [c_class, c, x, attr_a, get] = ["C", "c", "x", "a", "get"].map(|n| image.name(n));
    let init = method(
        &mut image,
        "__init__",
        &["self", "a_"],
        a().load(1).load(0).with(STORE_ATTR, attr_a).end(),
    );
    let getter = method(
        &mut image,
        "get",
        &["self"],
        a().load(0).with(LOAD_ATTR, attr_a).op(RETURN_VALUE),
    );
    let body = body(
        &mut image,
        "C",
        std::vec![init, getter],
        a().small(1).with(STORE_NAME, x),
    );
    let mut code = class(&mut image, a(), "C", 0, &[]);
    code = code
        .with(LOAD_NAME, c_class)
        .small(5)
        .with(CALL_FUNCTION, 1)
        .with(STORE_NAME, c);
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c)
            .with(LOAD_METHOD, get)
            .with(CALL_METHOD, 0)
    });
    let read = |code: Asm| code.with(LOAD_NAME, c).with(LOAD_ATTR, x);
    code = print(&mut image, code, read);
    code = code.small(2).with(LOAD_NAME, c).with(STORE_ATTR, x);
    code = print(&mut image, code, read);
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c_class).with(LOAD_ATTR, x)
    });
    code = code.op(LOAD_NULL).with(LOAD_NAME, c).with(STORE_ATTR, x);
    code = print(&mut image, code, read);
    let name = image.name("__name__");
    let of = image.name("__class__");
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c_class).with(LOAD_ATTR, name)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c).with(LOAD_ATTR, of)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c_class)
            .with(LOAD_ATTR, get)
            .with(LOAD_ATTR, name)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c)
            .with(LOAD_ATTR, get)
            .with(LOAD_ATTR, name)
    });
    let image = image.build(module(0, std::vec![body], code.end()));
    let expected = "5\n1\n2\n1\n1\nC\n<class 'C'>\nget\nget\n";
    prints(1 << 16, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// class A: x = 1; y = 1
/// class B(A): x = 2
/// class C(A): x = 3; y = 3
/// class D(B, C): pass
/// print(D.x); print(D.y); print(D().y)
/// print(isinstance(D(), A)); print(issubclass(B, C)); print(issubclass(D, object))
/// ```
/// The search goes depth first, so `y` is that of `A`, which is below `B`,
/// and not that of `C` as in Python's MRO.
#[test]
fn bases_are_searched_depth_first() {
    let mut image = Image::new();
    let [x, y, d] = ["x", "y", "D"].map(|n| image.name(n));
    let pair = |x_value: i32, y_value: Option<i32>| {
        let mut code = a().small(x_value).with(STORE_NAME, x);
        if let Some(value) = y_value {
            code = code.small(value).with(STORE_NAME, y);
        }
        code
    };
    let children = std::vec![
        body(&mut image, "A", Vec::new(), pair(1, Some(1))),
        body(&mut image, "B", Vec::new(), pair(2, None)),
        body(&mut image, "C", Vec::new(), pair(3, Some(3))),
        body(&mut image, "D", Vec::new(), a()),
    ];
    let mut code = class(&mut image, a(), "A", 0, &[]);
    code = class(&mut image, code, "B", 1, &["A"]);
    code = class(&mut image, code, "C", 2, &["A"]);
    code = class(&mut image, code, "D", 3, &["B", "C"]);
    for name in [x, y] {
        code = print(&mut image, code, |code| {
            code.with(LOAD_NAME, d).with(LOAD_ATTR, name)
        });
    }
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, d)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_ATTR, y)
    });
    let [isinstance, issubclass, class_a, class_b, class_c, object] =
        ["isinstance", "issubclass", "A", "B", "C", "object"].map(|n| image.name(n));
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, isinstance)
            .with(LOAD_NAME, d)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_NAME, class_a)
            .with(CALL_FUNCTION, 2)
    });
    for (class, of) in [(class_b, class_c), (d, object)] {
        code = print(&mut image, code, |code| {
            code.with(LOAD_NAME, issubclass)
                .with(LOAD_NAME, class)
                .with(LOAD_NAME, of)
                .with(CALL_FUNCTION, 2)
        });
    }
    let image = image.build(module(0, children, code.end()));
    let expected = "2\n1\n1\nTrue\nFalse\nTrue\n";
    prints(1 << 16, &image, expected);
    collecting(&image, expected);
}

/// The last line of the report of a program that fails.
pub(super) fn last_line(image: &[u8]) -> String {
    let mut line = String::new();
    run(Room::default(), image, |vm, status| {
        assert_eq!(status, Status::Failed, "{:?}", vm.error());
        let start = output(vm).len();
        while !vm.print_exception(u32::MAX).unwrap() {}
        let report = String::from_utf8(output(vm)[start..].to_vec()).unwrap();
        line = report.lines().last().unwrap().into();
    });
    line
}

/// What a class and an instance do not have, a base that will not do, an
/// `__init__` that returns a value and a special method that no operation
/// calls yet.
#[test]
fn errors_name_the_class() {
    let mut image = Image::new();
    let [c_class, x, int, object] = ["C", "x", "int", "object"].map(|n| image.name(n));
    let init = method(
        &mut image,
        "__init__",
        &["self"],
        a().small(1).op(RETURN_VALUE),
    );
    let repr = method(&mut image, "__reversed__", &["self"], a().end());
    let children = std::vec![
        body(&mut image, "C", Vec::new(), a()),
        body(&mut image, "D", std::vec![init], a()),
        body(&mut image, "E", std::vec![repr], a()),
    ];
    let made = |image: &mut Image| class(image, a(), "C", 0, &[]);
    let mut cases: Vec<(Asm, &str)> = Vec::new();
    let code = made(&mut image).with(LOAD_NAME, c_class).with(LOAD_ATTR, x);
    cases.push((code, "AttributeError: type object 'C' has no attribute 'x'"));
    let new = |code: Asm| code.with(LOAD_NAME, c_class).with(CALL_FUNCTION, 0);
    let code = new(made(&mut image)).with(LOAD_ATTR, x);
    cases.push((code, "AttributeError: 'C' object has no attribute 'x'"));
    let code = new(made(&mut image).op(LOAD_NULL)).with(STORE_ATTR, x);
    cases.push((code, "AttributeError: 'C' object has no attribute 'x'"));
    let code = a()
        .small(1)
        .with(LOAD_NAME, object)
        .with(CALL_FUNCTION, 0)
        .with(STORE_ATTR, x);
    cases.push((code, "AttributeError: 'object' object has no attribute 'x'"));
    let code = class(&mut image, a(), "D", 1, &[]);
    let d = image.name("D");
    let code = code.with(LOAD_NAME, d).with(CALL_FUNCTION, 0);
    cases.push((code, "TypeError: __init__() should return None, not 'int'"));
    let code = class(&mut image, a(), "E", 2, &[]);
    cases.push((code, "NotImplementedError: not supported yet (RS13)"));
    // A base that is an instance.
    let c = image.name("c");
    let code = new(made(&mut image)).with(STORE_NAME, c);
    let code = class(&mut image, code, "D", 1, &["c"]);
    cases.push((code, "TypeError: "));
    let getattr = image.name("getattr");
    let code = a()
        .with(LOAD_NAME, getattr)
        .with(LOAD_NAME, int)
        .small(5)
        .with(CALL_FUNCTION, 2);
    cases.push((
        code,
        "TypeError: can't convert 'int' object to str implicitly",
    ));
    let code = a()
        .with(LOAD_NAME, int)
        .with(CALL_FUNCTION, 0)
        .with(LOAD_ATTR, x);
    cases.push((code, "AttributeError: 'int' object has no attribute 'x'"));
    // More bases than a class can have in its order.
    let type_name = image.name("type");
    let code = a()
        .with(LOAD_NAME, type_name)
        .with(LOAD_CONST_STRING, c_class)
        .with(LOAD_NAME, object)
        .with(BUILD_TUPLE, 1)
        .int(65)
        .binary(BinaryOp::Multiply)
        .with(BUILD_MAP, 0)
        .with(CALL_FUNCTION, 3);
    cases.push((code, "RuntimeError: maximum recursion depth exceeded"));
    for (code, expected) in cases {
        let children = children.to_vec();
        let image = image.build(module(0, children, code.op(POP_TOP).end()));
        let line = last_line(&image);
        assert!(line.starts_with(expected), "{line} instead of {expected}");
    }
}

/// ```python
/// class C:
///     def __new__(cls, a):
///         return a
///     def __init__(self, a):
///         raise ValueError
/// class D:
///     def __init__(self, v, w):
///         self.v = w
/// print(C(7)); print(D(w=3, v=4).v); print(hasattr(D, "x"))
/// setattr(D, "x", 5); print(getattr(D(1, 2), "x")); print(getattr(D, "y", 6))
/// ```
#[test]
fn a_call_of_a_class_runs_new_and_init() {
    let mut image = Image::new();
    let [c, d, v, w, x, y] = ["C", "D", "v", "w", "x", "y"].map(|n| image.name(n));
    let [hasattr, setattr, getattr] = ["hasattr", "setattr", "getattr"].map(|n| image.name(n));
    let error = image.name("ValueError");
    let new = method(
        &mut image,
        "__new__",
        &["cls", "a_"],
        a().load(1).op(RETURN_VALUE),
    );
    let raises = a().with(LOAD_GLOBAL, error).op(RAISE_OBJ).end();
    let refuses = method(&mut image, "__init__", &["self", "a_"], raises);
    let stores = a().load(2).load(0).with(STORE_ATTR, v).end();
    let init = method(&mut image, "__init__", &["self", "v", "w"], stores);
    let children = std::vec![
        body(&mut image, "C", std::vec![new, refuses], a()),
        body(&mut image, "D", std::vec![init], a()),
    ];
    let mut code = class(&mut image, a(), "C", 0, &[]);
    code = class(&mut image, code, "D", 1, &[]);
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, c).small(7).with(CALL_FUNCTION, 1)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, d)
            .with(LOAD_CONST_STRING, w)
            .small(3)
            .with(LOAD_CONST_STRING, v)
            .small(4)
            .with(CALL_FUNCTION, 2 << 8)
            .with(LOAD_ATTR, v)
    });
    let has = |code: Asm| {
        code.with(LOAD_NAME, hasattr)
            .with(LOAD_NAME, d)
            .with(LOAD_CONST_STRING, x)
            .with(CALL_FUNCTION, 2)
    };
    code = print(&mut image, code, has);
    code = code
        .with(LOAD_NAME, setattr)
        .with(LOAD_NAME, d)
        .with(LOAD_CONST_STRING, x)
        .small(5)
        .with(CALL_FUNCTION, 3)
        .op(POP_TOP);
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, getattr)
            .with(LOAD_NAME, d)
            .small(1)
            .small(2)
            .with(CALL_FUNCTION, 2)
            .with(LOAD_CONST_STRING, x)
            .with(CALL_FUNCTION, 2)
    });
    code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, getattr)
            .with(LOAD_NAME, d)
            .with(LOAD_CONST_STRING, y)
            .small(6)
            .with(CALL_FUNCTION, 3)
    });
    let image = image.build(module(0, children, code.end()));
    let expected = "7\n3\nFalse\n5\n6\n";
    prints(1 << 16, &image, expected);
    collecting(&image, expected);
}

/// An exception from `__init__` and one from a class body go to the caller, and
/// the names after it are stored in the module as before.
#[test]
fn an_exception_leaves_the_class_frames() {
    let mut image = Image::new();
    let [c, x] = ["C", "x"].map(|n| image.name(n));
    let error = image.name("ValueError");
    let raise = || a().with(LOAD_NAME, error).op(RAISE_OBJ);
    let in_init = a().with(LOAD_GLOBAL, error).op(RAISE_OBJ).end();
    let init = method(&mut image, "__init__", &["self"], in_init);
    let children = std::vec![
        body(&mut image, "C", std::vec![init], a()),
        body(&mut image, "D", Vec::new(), raise()),
    ];
    // try: <what> except: pass
    let tried = |code: Asm, at: u32, what: Asm| {
        code.forward(SETUP_EXCEPT, at)
            .append(what)
            .forward(POP_EXCEPT_JUMP, at + 1)
            .label(at)
            .op(POP_TOP)
            .forward(POP_EXCEPT_JUMP, at + 1)
            .op(END_FINALLY)
            .label(at + 1)
    };
    let mut code = class(&mut image, a(), "C", 0, &[]);
    let call = a().with(LOAD_NAME, c).with(CALL_FUNCTION, 0).op(POP_TOP);
    code = tried(code, 0, call);
    let failing = class(&mut image, a(), "D", 1, &[]);
    code = tried(code, 2, failing);
    code = code.small(1).with(STORE_NAME, x);
    code = print(&mut image, code, |code| code.with(LOAD_GLOBAL, x));
    let mut module = module(1, children, code.end());
    module.n_state = 16;
    let image = image.build(module);
    prints(1 << 16, &image, "1\n");
    collecting(&image, "1\n");
}

/// Classes that are called by a native frame, without a frame of their own.
///
/// ```python
/// class A:
///     pass
/// class N:
///     __new__ = A
/// class M:
///     def __new__(cls):
///         return object.__new__(cls)
/// print(len(list(map(A, [1, 2])))); print(sorted([1], key=A))
/// print(isinstance(N(), A)); m = M(); print(isinstance(m.__new__(M), M))
/// class B:
///     def __init__(self, v):
///         pass
/// print(len(list(map(B, [1, 2])))); print(sorted([1], key=B))
/// print(isinstance(1, (A,) * 40 + (int,))); print(isinstance(1, (A,) * 40))
/// ```
#[test]
fn a_native_frame_gets_the_instance_of_a_class_without_methods() {
    let mut image = Image::new();
    let [a_class, n, v, key] = ["A", "N", "a_", "key"].map(|n| image.name(n));
    let [len, list, map, sorted] = ["len", "list", "map", "sorted"].map(|n| image.name(n));
    let [isinstance, new, object, m] =
        ["isinstance", "__new__", "object", "M"].map(|n| image.name(n));
    let makes = method(
        &mut image,
        "__new__",
        &["cls"],
        a().with(LOAD_GLOBAL, object)
            .with(LOAD_METHOD, new)
            .load(0)
            .with(CALL_METHOD, 1)
            .op(RETURN_VALUE),
    );
    let init = method(&mut image, "__init__", &["self", "v"], a().end());
    let children = std::vec![
        body(&mut image, "A", Vec::new(), a()),
        body(
            &mut image,
            "N",
            Vec::new(),
            a().with(LOAD_NAME, a_class).with(STORE_NAME, new)
        ),
        body(&mut image, "M", std::vec![makes], a()),
        body(&mut image, "B", std::vec![init], a()),
    ];
    let code = class(&mut image, a(), "A", 0, &[]);
    let code = class(&mut image, code, "N", 1, &[]);
    let code = class(&mut image, code, "M", 2, &[]);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, len)
            .with(LOAD_NAME, list)
            .with(LOAD_NAME, map)
            .with(LOAD_NAME, a_class)
            .small(1)
            .small(2)
            .with(BUILD_LIST, 2)
            .with(CALL_FUNCTION, 2)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
    });
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, sorted)
            .small(1)
            .with(BUILD_LIST, 1)
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, a_class)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, isinstance)
            .with(LOAD_NAME, n)
            .with(CALL_FUNCTION, 0)
            .with(LOAD_NAME, a_class)
            .with(CALL_FUNCTION, 2)
    });
    let code = code
        .with(LOAD_NAME, m)
        .with(CALL_FUNCTION, 0)
        .with(STORE_NAME, v);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, isinstance)
            .with(LOAD_NAME, v)
            .with(LOAD_METHOD, new)
            .with(LOAD_NAME, m)
            .with(CALL_METHOD, 1)
            .with(LOAD_NAME, m)
            .with(CALL_FUNCTION, 2)
    });
    let [b_class, int] = ["B", "int"].map(|n| image.name(n));
    let code = class(&mut image, code, "B", 3, &[]);
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, len)
            .with(LOAD_NAME, list)
            .with(LOAD_NAME, map)
            .with(LOAD_NAME, b_class)
            .small(1)
            .small(2)
            .with(BUILD_LIST, 2)
            .with(CALL_FUNCTION, 2)
            .with(CALL_FUNCTION, 1)
            .with(CALL_FUNCTION, 1)
    });
    let code = print(&mut image, code, |code| {
        code.with(LOAD_NAME, sorted)
            .small(1)
            .with(BUILD_LIST, 1)
            .with(LOAD_CONST_STRING, key)
            .with(LOAD_NAME, b_class)
            .with(CALL_FUNCTION, 1 | 1 << 8)
    });
    // Longer than one step of `isinstance` looks at.
    let many = |code: Asm| {
        code.with(LOAD_NAME, isinstance)
            .small(1)
            .with(LOAD_NAME, a_class)
            .with(BUILD_TUPLE, 1)
            .small(40)
            .binary(BinaryOp::Multiply)
    };
    let code = print(&mut image, code, |code| {
        many(code)
            .with(LOAD_NAME, int)
            .with(BUILD_TUPLE, 1)
            .binary(BinaryOp::Add)
            .with(CALL_FUNCTION, 2)
    });
    let code = print(&mut image, code, |code| many(code).with(CALL_FUNCTION, 2));
    let image = image.build(module(0, children, code.end()));
    let expected = "2\n[1]\nTrue\nTrue\n2\n[1]\nTrue\nFalse\n";
    prints(16 * 1024, &image, expected);
    collecting(&image, expected);
}

/// ```python
/// def other(self):
///     print(2)
/// class C:
///     def __new__(cls):
///         C.__init__ = other
///         return object.__new__(cls)
///     def __init__(self):
///         print(1)
/// C()
/// ```
#[test]
fn new_can_replace_init() {
    let mut image = Image::new();
    let [c, other, object, new, init, print_name] =
        ["C", "other", "object", "__new__", "__init__", "print"].map(|n| image.name(n));
    let shows = |image: &mut Image, name, params, n| {
        let code = a()
            .with(LOAD_GLOBAL, print_name)
            .small(n)
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
            .end();
        method(image, name, params, code)
    };
    let other_function = shows(&mut image, "other", &["self"], 2);
    let first = shows(&mut image, "__init__", &["self"], 1);
    let makes = method(
        &mut image,
        "__new__",
        &["cls"],
        a().with(LOAD_GLOBAL, other)
            .with(LOAD_GLOBAL, c)
            .with(STORE_ATTR, init)
            .with(LOAD_GLOBAL, object)
            .with(LOAD_METHOD, new)
            .load(0)
            .with(CALL_METHOD, 1)
            .op(RETURN_VALUE),
    );
    let children = std::vec![
        other_function,
        body(&mut image, "C", std::vec![makes, first], a()),
    ];
    let code = a().with(MAKE_FUNCTION, 0).with(STORE_NAME, other);
    let code = class(&mut image, code, "C", 1, &[]);
    let code = code.with(LOAD_NAME, c).with(CALL_FUNCTION, 0).op(POP_TOP);
    let image = image.build(module(0, children, code.end()));
    prints(16 * 1024, &image, "2\n");
    collecting(&image, "2\n");
}

/// A class of the program with these bases.
fn class_with(cx: &mut Context<'_, '_>, bases: &[Value]) -> Result<Value, Fault> {
    let tuple = match bases.len() {
        0 => Value::EMPTY_TUPLE,
        len => {
            let tuple = cx.heap.alloc_filling(Kind::Tuple, len)?;
            cx.heap.fill(tuple, bases)?;
            tuple
        }
    };
    let dict = dict::new_dict(cx.heap)?;
    class::new(cx, names::TYPE, tuple, dict)
}

/// The order that a class with these bases gets, after itself, and the entries
/// and positions that were read to make it.
fn merged(cx: &mut Context<'_, '_>, bases: &[Value]) -> (Vec<Value>, usize, usize) {
    let tuple = cx.heap.alloc_filling(Kind::Tuple, bases.len()).unwrap();
    cx.heap.fill(tuple, bases).unwrap();
    let mut order = Order::new();
    assert_eq!(order.merge(cx.heap, tuple).unwrap(), Merged::Done);
    let entries = order.entries[1..order.used].to_vec();
    (entries, order.read, order.looked)
}

/// Classes that each inherit from the one before, the first one first.
fn chain(cx: &mut Context<'_, '_>, length: usize) -> Vec<Value> {
    let mut classes: Vec<Value> = Vec::new();
    for _ in 0..length {
        let base = classes.last().map(|&class| std::vec![class]);
        classes.push(class_with(cx, &base.unwrap_or_default()).unwrap());
    }
    classes
}

fn with_context(test: impl FnOnce(&mut Context<'_, '_>)) {
    let room = Room {
        arena: 64 * 1024,
        ..Room::default()
    };
    with_room(room, test);
}

fn with_room(room: Room, test: impl FnOnce(&mut Context<'_, '_>)) {
    let image = Image::new().build(module(0, Vec::new(), a().end()));
    run_with(room, &image, |vm| test(&mut vm.context()), |_, _| {});
}

/// The bases of a class are merged with a small number of entries read,
/// however they share their own bases, and the order is that of MicroPython's
/// search.
#[test]
fn an_order_is_made_in_one_short_step() {
    with_context(|cx| {
        let classes = chain(cx, 63);
        let reversed: Vec<Value> = classes.iter().rev().copied().collect();
        // One base many times is read once.
        let same = [classes[62]; 64];
        assert_eq!(merged(cx, &same), (reversed.clone(), 63, 127));
        // The positions that are left in the classes mislead nothing.
        assert_eq!(merged(cx, &same), (reversed.clone(), 63, 127));
        class_with(cx, &same).unwrap();
        // Each base adds one class and repeats all the others, which is the
        // most that is read.
        assert_eq!(merged(cx, &classes), (classes.clone(), 2016, 63 + 2016));
        // The most bases there can be, so the most that one step reads is
        // 4,096 words.
        let mut most = classes.clone();
        most.push(classes[0]);
        assert_eq!(merged(cx, &most), (classes.clone(), 2016, 64 + 2016));
        // A base that is no class is found before any order is read.
        let zero = Value::int(0).unwrap();
        let bad = [classes[62], classes[62], classes[62], zero];
        assert_eq!(class_with(cx, &bad), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::BadType));
    });
    with_context(|cx| {
        let shared = chain(cx, 42);
        let bases: Vec<Value> = (0..21)
            .map(|_| class_with(cx, &[shared[41]]).unwrap())
            .collect();
        let mut expected = std::vec![bases[0]];
        expected.extend(shared.iter().rev());
        expected.extend(&bases[1..]);
        assert_eq!(merged(cx, &bases), (expected, 21 * 43, 21 + 21 * 43));
    });
}

/// An order that is refused counts all of the order it was copying.
#[test]
fn a_refused_order_counts_its_whole_copy() {
    let room = Room {
        arena: 256 * 1024,
        ..Room::default()
    };
    with_room(room, |cx| {
        let mut bases = chain(cx, 63);
        let other = chain(cx, 64);
        bases.push(other[63]);
        let tuple = cx.heap.alloc_filling(Kind::Tuple, bases.len()).unwrap();
        cx.heap.fill(tuple, &bases).unwrap();
        let mut order = Order::new();
        assert_eq!(order.merge(cx.heap, tuple).unwrap(), Merged::Full);
        // The chain fills the order, and nothing of the last base fits.
        assert_eq!((order.read, order.looked), (2016 + 64, 63 + 2016 + 2));
        assert_eq!(class_with(cx, &bases), Err(Fault::Raise));
        assert_eq!(cx.pending_error(), Some(Error::Recursion));
    });
}

/// Where the classes lie makes no difference. Classes 646 words apart, and
/// less with each one, all fell into one place of a table by their address.
#[test]
fn an_order_is_as_short_for_classes_far_apart() {
    let room = Room {
        arena: 256 * 1024,
        ..Room::default()
    };
    with_room(room, |cx| {
        let mut classes: Vec<Value> = Vec::new();
        for n in 0..63 {
            cx.heap.alloc(Kind::Tuple, 608 - n).unwrap();
            let base = classes.last().map(|&class| std::vec![class]);
            classes.push(class_with(cx, &base.unwrap_or_default()).unwrap());
        }
        assert_eq!(merged(cx, &classes), (classes.clone(), 2016, 63 + 2016));
        class_with(cx, &classes).unwrap();
    });
}

/// Names that share their first place in a dictionary make a look-up read all
/// of them, and it is charged by what it reads.
#[test]
fn names_that_collide_are_charged() {
    with_context(|cx| {
        let dict = dict::new_dict(cx.heap).unwrap();
        let mut names: Vec<Value> = Vec::new();
        for n in 0u32.. {
            let text = std::format!("k{n}");
            let hash = crate::string::hash_bytes(text.as_bytes());
            if dict::home_slot(hash, 256) != 0 {
                continue;
            }
            let name = cx.heap.alloc_bytes_uninit(Kind::Str, text.len()).unwrap();
            cx.heap
                .bytes_mut(name)
                .unwrap()
                .copy_from_slice(text.as_bytes());
            dict::set(cx.heap, dict, name, Value::TRUE).unwrap();
            names.push(name);
            if names.len() == 64 {
                break;
            }
        }
        let class = class::new(cx, names::TYPE, Value::EMPTY_TUPLE, dict).unwrap();
        let cost = |cx: &mut Context<'_, '_>, name| {
            cx.heap.take_read(1);
            *cx.fuel = 1_000;
            assert_eq!(class::lookup(cx, class, name), Ok(Some(Value::TRUE)));
            // What the VM takes after each step.
            let read = cx.heap.take_read(16);
            cx.charge(read);
            1_000 - *cx.fuel
        };
        let (first, last) = (cost(cx, names[0]), cost(cx, names[63]));
        // One unit for the class, and one for each four places past the
        // first four.
        assert_eq!((first, last), (1, 1 + 15));
    });
}
