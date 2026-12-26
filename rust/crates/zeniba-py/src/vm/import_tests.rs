extern crate std;

use std::vec::Vec;

use super::exception_tests::output;
use super::stepped_tests::catching;
use super::testing::{Asm, Image, Room, run_with};
use super::*;
use crate::bind::{Function, MAX_PARAMS, Param, Ret};
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::opcode::*;
use crate::ops::BinaryOp;
use crate::{Context, Error, Fault, Later};

/// Gives back its argument.
fn same(_: &mut Context<'_, '_>, args: &[Value; MAX_PARAMS], _: &[Value]) -> Result<Value, Fault> {
    Ok(args[0])
}

const GET: Function = Function::new(
    &[Param {
        name: "value",
        required: true,
    }],
    false,
    false,
    same,
);

/// `set(value, key=None, *rest)`: what it got, and how many further ones.
fn got(
    cx: &mut Context<'_, '_>,
    args: &[Value; MAX_PARAMS],
    rest: &[Value],
) -> Result<Value, Fault> {
    let key = match args[1].is_null() {
        true => Value::NONE,
        false => args[1],
    };
    let count = u8::try_from(rest.len()).map_err(|_| Fault::Corrupt)?;
    (args[0], key, count).into_value(cx)
}

const SET: Function = Function::new(
    &[
        Param {
            name: "value",
            required: true,
        },
        Param {
            name: "key",
            required: false,
        },
    ],
    true,
    true,
    got,
);

const WIFI_MEMBERS: [(Value, Member); 2] = ordered([
    (required("value"), Member::Value(Value::TRUE)),
    (required("set"), Member::Function(&SET)),
]);
static WIFI: Module = Module::new(required("net.wifi"), &WIFI_MEMBERS);
const NET_MEMBERS: &[(Value, Member)] = &[(required("wifi"), Member::Module(&WIFI))];
static NET: Module = Module::new(required("net"), NET_MEMBERS);

const MEMBERS: [(Value, Member); 5] = ordered([
    (required("get"), Member::Function(&GET)),
    (required("pow"), Member::Float(1.5)),
    (
        required("key"),
        Member::Str("a text that is no static name"),
    ),
    (required("count"), Member::Value(required("join"))),
    (required("_"), Member::Value(Value::NONE)),
]);
static FIRST: Module = Module::new(required("micropython"), &MEMBERS);

static MODULES: ModuleList = ModuleList::new(&[&FIRST, &NET, &WIFI]);

/// `import name` or the start of `from name import ...`, which leaves the
/// module on the stack. An empty `from` stands for `None`.
fn import(image: &mut Image, code: Asm, name: &str, level: i32, from: &[&str]) -> Asm {
    let name = image.name(name);
    let mut code = code.small(level);
    if from.is_empty() {
        code = code.op(LOAD_CONST_NONE);
    } else {
        for text in from {
            let text = image.name(text);
            code = code.with(LOAD_CONST_STRING, text);
        }
        code = code.with(BUILD_TUPLE, from.len() as u32);
    }
    code.with(IMPORT_NAME, name)
}

/// `print(object.a.b)` for the path `object.a.b`.
fn show(image: &mut Image, code: Asm, path: &str) -> Asm {
    let print = image.name("print");
    let mut parts = path.split('.');
    let first = image.name(parts.next().unwrap());
    let mut code = code.with(LOAD_NAME, print).with(LOAD_NAME, first);
    for part in parts {
        let part = image.name(part);
        code = code.with(LOAD_ATTR, part);
    }
    code.with(CALL_FUNCTION, 1).op(POP_TOP)
}

/// Runs the image with the modules of the tests to its end.
fn check<R>(image: &[u8], check: impl FnOnce(&mut Vm<'_>, Status) -> R) -> R {
    let prepare = |vm: &mut Vm<'_>| vm.modules = Modules::new(&MODULES);
    run_with(Room::default(), image, prepare, check)
}

/// As `prints` of the exception tests, with the modules of the tests.
fn shows(image: &[u8], expected: &str) {
    for fuel in [u32::MAX, 1] {
        let room = Room {
            fuel,
            ..Room::default()
        };
        let prepare = |vm: &mut Vm<'_>| vm.modules = Modules::new(&MODULES);
        run_with(room, image, prepare, |vm, status| {
            assert_eq!(status, Status::Finished, "{:?}", vm.error());
            assert_eq!(output(vm), expected.as_bytes(), "fuel {fuel}");
        });
    }
}

/// ```python
/// import micropython
/// print(micropython)
/// print(repr(micropython))
/// print(micropython.__name__)
/// print(micropython.count)
/// print(micropython.key)
/// print(micropython.pow)
/// print(micropython.get(7))
/// import micropython as m
/// print(m is micropython)
/// print(m.get is m.get)
/// ```
#[test]
fn a_module_has_its_members() {
    let mut image = Image::new();
    let [micropython, m, get, repr, print] =
        ["micropython", "m", "get", "repr", "print"].map(|name| image.name(name));
    let code = import(&mut image, Asm::default(), "micropython", 0, &[]);
    let mut code = code.with(STORE_NAME, micropython);
    code = show(&mut image, code, "micropython");
    code = code
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, repr)
        .with(LOAD_NAME, micropython)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    for path in ["__name__", "count", "key", "pow"] {
        let path = std::format!("micropython.{path}");
        code = show(&mut image, code, &path);
    }
    code = code
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, micropython)
        .with(LOAD_METHOD, get)
        .small(7)
        .with(CALL_METHOD, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    code = import(&mut image, code, "micropython", 0, &[]).with(STORE_NAME, m);
    code = code
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, m)
        .with(LOAD_NAME, micropython)
        .binary(BinaryOp::Is)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, m)
        .with(LOAD_ATTR, get)
        .with(LOAD_NAME, m)
        .with(LOAD_ATTR, get)
        .binary(BinaryOp::Is)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(6, code.end()));
    shows(
        &image,
        "<module 'micropython'>\n<module 'micropython'>\nmicropython\njoin\n\
         a text that is no static name\n1.5\n7\nTrue\nTrue\n",
    );
}

/// ```python
/// from micropython import count, key
/// print(count)
/// print(key)
/// from micropython import *
/// print(key)
/// print(get(3))
/// print(__name__)
/// print(_)
/// ```
#[test]
fn from_takes_names_and_a_star_takes_the_public_ones() {
    let mut image = Image::new();
    let [count, key, get, print] = ["count", "key", "get", "print"].map(|n| image.name(n));
    let code = import(
        &mut image,
        Asm::default(),
        "micropython",
        0,
        &["count", "copy"],
    );
    let mut code = code
        .with(IMPORT_FROM, count)
        .with(STORE_NAME, count)
        .with(IMPORT_FROM, key)
        .with(STORE_NAME, key)
        .op(POP_TOP);
    code = show(&mut image, code, "count");
    code = show(&mut image, code, "key");
    code = import(&mut image, code, "micropython", 0, &["*"]).op(IMPORT_STAR);
    code = show(&mut image, code, "key");
    code = code
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, get)
        .small(3)
        .with(CALL_FUNCTION, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    code = show(&mut image, code, "__name__");
    // `_` is not public, so it is not defined.
    code = show(&mut image, code, "_");
    let image = image.build(Image::module(4, code.end()));
    check(&image, |vm, status| {
        assert_eq!(status, Status::Failed);
        assert_eq!(vm.error(), Some(Error::NameNotDefined(required("_"))));
        assert_eq!(
            output(vm),
            b"join\na text that is no static name\na text that is no static name\n3\n__main__\n"
        );
    });
}

/// ```python
/// import net.wifi
/// print(net.wifi.value)
/// import net.wifi as w
/// print(w)
/// from net.wifi import value
/// print(value)
/// print(w.__name__)
/// ```
#[test]
fn a_dotted_name_goes_through_submodules() {
    let mut image = Image::new();
    let [net, wifi, w, value] = ["net", "wifi", "w", "value"].map(|name| image.name(name));
    let code = import(&mut image, Asm::default(), "net.wifi", 0, &[]);
    let mut code = code.with(STORE_NAME, net);
    code = show(&mut image, code, "net.wifi.value");
    code = import(&mut image, code, "net.wifi", 0, &[])
        .with(LOAD_ATTR, wifi)
        .with(STORE_NAME, w);
    code = show(&mut image, code, "w");
    code = import(&mut image, code, "net.wifi", 0, &["value"])
        .with(IMPORT_FROM, value)
        .with(STORE_NAME, value)
        .op(POP_TOP);
    code = show(&mut image, code, "value");
    code = show(&mut image, code, "w.__name__");
    let image = image.build(Image::module(4, code.end()));
    shows(&image, "True\n<module 'net.wifi'>\nTrue\nnet.wifi\n");
}

/// ```python
/// from net.wifi import set
/// print(set(1))
/// print(set(key=2, value=1))
/// print(set(*(1, 2, 3, 4)))
/// print(set(**{"value": 5}))
/// try:
///     set(1, wrong=2)
/// except TypeError:
///     print("caught")
/// print(set(6))
/// ```
/// The keywords, `*` and `**` reach a function of a module, and an error after
/// the arguments were laid out leaves the stack right for the handler.
#[test]
fn a_function_of_a_module_takes_keywords_and_starred_arguments() {
    let mut image = Image::new();
    let [set, key, value, wrong, print, error, caught] = [
        "set",
        "key",
        "value",
        "wrong",
        "print",
        "TypeError",
        "caught",
    ]
    .map(|name| image.name(name));
    let code = import(&mut image, Asm::default(), "net.wifi", 0, &["set"])
        .with(IMPORT_FROM, set)
        .with(STORE_NAME, set)
        .op(POP_TOP);
    let shown = |code: Asm, args: &dyn Fn(Asm) -> Asm| {
        args(code.with(LOAD_NAME, print).with(LOAD_NAME, set))
            .with(CALL_FUNCTION, 1)
            .op(POP_TOP)
    };
    let mut code = shown(code, &|c| c.small(1).with(CALL_FUNCTION, 1));
    code = shown(code, &|c| {
        c.with(LOAD_CONST_STRING, key)
            .small(2)
            .with(LOAD_CONST_STRING, value)
            .small(1)
            .with(CALL_FUNCTION, 2 << 8)
    });
    // The tuple is starred, so bit 0 of the bitmap is set.
    code = shown(code, &|c| {
        c.small(1)
            .small(2)
            .small(3)
            .small(4)
            .with(BUILD_TUPLE, 4)
            .small(1)
            .with(CALL_FUNCTION_VAR_KW, 1)
    });
    code = shown(code, &|c| {
        c.op(LOAD_NULL)
            .with(BUILD_MAP, 1)
            .small(5)
            .with(LOAD_CONST_STRING, value)
            .op(STORE_MAP)
            .small(0)
            .with(CALL_FUNCTION_VAR_KW, 1 << 8)
    });
    code = catching(
        0,
        code,
        LOAD_NAME,
        error,
        |code| {
            code.with(LOAD_NAME, set)
                .small(1)
                .with(LOAD_CONST_STRING, wrong)
                .small(2)
                .with(CALL_FUNCTION, 1 | 1 << 8)
                .op(POP_TOP)
        },
        |code| {
            code.with(LOAD_NAME, print)
                .with(LOAD_CONST_STRING, caught)
                .with(CALL_FUNCTION, 1)
                .op(POP_TOP)
        },
    );
    code = shown(code, &|c| c.small(6).with(CALL_FUNCTION, 1));
    let mut module = Image::module(12, code.end());
    module.n_exc_stack = 1;
    let image = image.build(module);
    shows(
        &image,
        "(1, None, 0)\n(1, 2, 0)\n(1, 2, 2)\n(5, None, 0)\ncaught\n(6, None, 0)\n",
    );
}

/// The exception that ends the program, as `print_exception` writes its last
/// line.
fn fails(image: &[u8], last_line: &str) {
    check(image, |vm, status| {
        assert_eq!(status, Status::Failed);
        while !vm.print_exception(u32::MAX).unwrap() {}
        let written: Vec<u8> = output(vm);
        let line = std::format!("\n{last_line}\n");
        assert!(written.ends_with(line.as_bytes()), "{written:?}");
    });
}

#[test]
fn a_missing_name_or_submodule_is_an_import_error() {
    let mut image = Image::new();
    let code = import(&mut image, Asm::default(), "net", 0, &["zip"]);
    let zip = image.name("zip");
    let code = code.with(IMPORT_FROM, zip).op(POP_TOP).op(POP_TOP);
    let built = image.build(Image::module(3, code.end()));
    fails(&built, "ImportError: can't import name zip");

    for (name, missing) in [("net.zip", "net.zip"), ("net.wifi.a.b", "net.wifi.a")] {
        let mut image = Image::new();
        let code = import(&mut image, Asm::default(), name, 0, &[]).op(POP_TOP);
        let built = image.build(Image::module(3, code.end()));
        let line = std::format!("ImportError: no module named '{missing}'");
        fails(&built, &line);
    }
}

#[test]
fn what_is_not_built_in_waits_for_rs32() {
    for (name, level) in [
        ("zip", 0),
        ("not_a_static_name", 0),
        ("micropython", 1),
        // The last part of a submodule's name is no module.
        ("wifi", 0),
    ] {
        let mut image = Image::new();
        let code = import(&mut image, Asm::default(), name, level, &[]).op(POP_TOP);
        let image = image.build(Image::module(3, code.end()));
        check(&image, |vm, status| {
            assert_eq!(status, Status::Failed);
            assert_eq!(vm.error(), Some(Error::NotImplemented(Later::Rs32)));
        });
    }
}

/// ```python
/// import micropython
/// micropython.count = 1
/// ```
#[test]
fn a_built_in_module_takes_no_store() {
    let mut image = Image::new();
    let [micropython, count] = ["micropython", "count"].map(|name| image.name(name));
    let code = import(&mut image, Asm::default(), "micropython", 0, &[])
        .with(STORE_NAME, micropython)
        .small(1)
        .with(LOAD_NAME, micropython)
        .with(STORE_ATTR, count);
    let image = image.build(Image::module(3, code.end()));
    fails(
        &image,
        "AttributeError: 'module' object has no attribute 'count'",
    );
}

#[test]
fn a_table_is_put_in_the_order_of_its_names() {
    assert!(MEMBERS.windows(2).all(|w| w[0].0.bits() < w[1].0.bits()));
}

/// ```python
/// import micropython
/// print([micropython])
/// ```
#[test]
fn a_container_shows_a_module_as_repr_does() {
    let mut image = Image::new();
    let [micropython, print] = ["micropython", "print"].map(|name| image.name(name));
    let code = import(&mut image, Asm::default(), "micropython", 0, &[]);
    let code = code
        .with(STORE_NAME, micropython)
        .with(LOAD_NAME, print)
        .with(LOAD_NAME, micropython)
        .with(BUILD_LIST, 1)
        .with(CALL_FUNCTION, 1)
        .op(POP_TOP);
    let image = image.build(Image::module(6, code.end()));
    shows(&image, "[<module 'micropython'>]\n");
}
