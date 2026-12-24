//! Python compiler, VM, garbage collector and built-ins.
//!
//! [`DESIGN.md`](../DESIGN.md) holds the rules that every part relies on.

#![no_std]
#![forbid(unsafe_code)]

mod fault;
pub mod heap;
mod value;

pub use fault::Fault;
pub use value::{Class, Constant, Value};
