//! The macros that write built-in Python modules. Use them through
//! `zeniba-pyapi`.
//!
//! ```ignore
//! /// What the module is for.
//! #[py_module(name = "sample")]
//! pub mod sample {
//!     #[py_const]
//!     const LIMIT: i32 = 4;
//!
//!     #[py_enum]
//!     enum Mode { Off, On }
//!
//!     /// What the function does.
//!     #[py_fn(keywords)]
//!     fn add(a: i32, #[py(default = 1)] b: i32) -> i64 {
//!         i64::from(a) + i64::from(b)
//!     }
//! }
//! ```
//!
//! A constant may have another name in Python: `#[py_const(name = "x")]`.
//!
//! The module gets `MODULE`, the table for the VM, and `STUB`, the text of its
//! `.pyi` file. `#[py_submodule] use super::wifi;` makes another such module a
//! member. Names of modules and members have to be static names of the VM, see
//! `zeniba-pyapi`. A name that is a keyword of Python does not compile, nor
//! does a parameter with a default before one without.
//!
//! Arguments: `bool`, `i32`, `u32`, `i64`, `f32`, `&str`, `&[u8]`, `Value`,
//! an `#[py_enum]` of the module, `Option` of these for `None`, and `&[Value]`
//! last for any number of further ones. `#[py(default = expr)]` makes a
//! parameter optional. `keywords` lets the parameters be given by name.
//!
//! A function that changes something outside the VM takes `py: Py` first. It
//! takes `Str` and `Buffer` instead of `&str` and `&[u8]`, and reaches the
//! host to change something only through `Py::commit` and its like. See
//! `zeniba_py::bind`.
//!
//! `#[py_class(kind = 1, name = "x")]` on a unit struct makes a type of
//! handles, whose `kind` no other type of the VM has. Its functions are
//! `#[py_method(X)]` and `#[py_getter(X)]`, which take `Handle<X>` first,
//! after `py: Py` if they have that. A function that opens the object returns
//! `NewHandle<X>`. See `zeniba_py::handle`. A class of another module is
//! named with `#[py_class(module = "m", name = "x")] use super::m::X;`.
//!
//! `#[py_fn(finish = done)]`, or the same on a method, makes a function that
//! waits: it returns `Waits`, and `#[py_finish] fn done(py: Py, outcome, ...)`
//! makes the result. The values that are kept are the parameters after
//! `outcome`, and the types of the two must agree.

mod class;
mod finish;
mod module;
mod stub;
mod types;

use proc_macro::TokenStream;

/// Makes the Python module of an inline Rust module. See the crate's text.
#[proc_macro_attribute]
pub fn py_module(args: TokenStream, item: TokenStream) -> TokenStream {
    module::expand(args.into(), item.into()).into()
}
