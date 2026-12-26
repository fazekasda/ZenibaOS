//! The Python modules that apps import.
//!
//! Each module is an inline Rust module with [`py_module`], which writes its
//! table and the text of its stub. It is added here to [`MODULES`] and to
//! [`STUBS`].
//!
//! The crate is pure: a module reaches the badge through the host, see
//! `zeniba_py::bind`.

#![no_std]
#![forbid(unsafe_code)]

pub use zeniba_macros::py_module;
use zeniba_py::module::ModuleList;

/// The modules that the owner of a VM gives to `Vm::with_modules`.
pub static MODULES: ModuleList = ModuleList::new(&[]);

/// The name of each module and the text of its `.pyi` stub.
pub const STUBS: &[(&str, &str)] = &[];

#[cfg(test)]
mod tests;
