//! Python compiler, VM, garbage collector and built-ins.
//!
//! [`DESIGN.md`](../DESIGN.md) holds the rules that every part relies on.

#![no_std]
#![forbid(unsafe_code)]

pub mod code;
pub mod dict;
mod fault;
pub mod heap;
pub mod loader;
pub mod names;
pub mod opcode;
pub mod string;
mod value;

pub use fault::Fault;
pub use value::{Class, Constant, Value};
