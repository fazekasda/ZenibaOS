//! Python compiler, VM, garbage collector and built-ins.
//!
//! [`DESIGN.md`](../DESIGN.md) holds the rules that every part relies on.

#![no_std]
#![forbid(unsafe_code)]

// The macro names the crate, also in its own tests.
#[cfg(test)]
extern crate self as zeniba_py;

mod attribute;
pub mod bind;
mod builtins;
mod bytearray;
pub mod callback;
mod class;
pub mod code;
pub mod compile;
pub mod dict;
mod dict_methods;
mod error;
pub mod exception;
mod fault;
pub mod float;
pub mod format;
pub mod handle;
pub mod heap;
mod host;
pub mod int;
pub mod list;
pub mod loader;
mod math;
mod memoryview;
pub mod module;
pub mod names;
mod number_builtins;
pub mod object;
pub mod opcode;
pub mod ops;
pub mod pack;
mod random;
mod range;
mod seq;
mod seq_builtins;
mod set_methods;
pub mod string;
mod structs;
mod system;
mod text;
mod text_builtins;
mod time;
mod value;
pub mod vm;

pub use error::{Error, FormatText, Later, Refused};
pub use fault::Fault;
pub use host::{Answer, Clock, Context, Files, Host, MARK_MASK, ReportPart, Stat};
pub use memoryview::new_shared as new_shared_view;
pub use ops::{BinaryOp, Item, Reply, UnaryOp};
pub use value::{Class, Constant, Value};
pub use vm::{Frame, Status, SystemExit, Vm};
