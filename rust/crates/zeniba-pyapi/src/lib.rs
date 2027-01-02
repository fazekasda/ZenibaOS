//! The Python modules that apps import.
//!
//! Each module is an inline Rust module with [`py_module`], which writes its
//! table and the text of its stub. It is listed here once, in the call of
//! `modules!`, which makes [`MODULES`] and [`STUBS`] of the list.
//!
//! The names of modules, functions and constants are static names of the VM. A
//! new one is added to the list `own` of `static_names!` in
//! `zeniba-py/src/names/mod.rs`, else the module does not compile. Names of
//! parameters need not be there.
//!
//! The crate is pure: a module reaches the badge through the host, see
//! `zeniba_py::bind`.

#![no_std]
#![forbid(unsafe_code)]

pub use zeniba_macros::py_module;

pub mod app;
pub mod badge;
pub mod draw;
pub mod failure;
pub mod owner;
mod peers;
pub mod process;
pub mod runner;
pub mod talk;
#[cfg(test)]
mod testing;
pub mod whole;

/// `MODULES` and `STUBS` of a list of Rust modules with [`py_module`].
macro_rules! modules {
    ($($($part:ident)::+),* $(,)?) => {
        /// The modules that the owner of a VM gives to `Vm::with_modules`.
        pub static MODULES: ::zeniba_py::module::ModuleList =
            ::zeniba_py::module::ModuleList::new(&[$(&$($part)::+::MODULE),*]);

        /// The name of each module and the text of its `.pyi` stub.
        pub const STUBS: &[(&str, &str)] = &[$(($($part)::+::NAME, $($part)::+::STUB)),*];
    };
}

modules!(badge::zeniba, talk::ipc, draw::draw);

#[cfg(test)]
mod tests;
