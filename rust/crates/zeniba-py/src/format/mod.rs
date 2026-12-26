//! Numbers as text: the format specification of `format`, the flags of `%`,
//! the digits of floats and the padding, with MicroPython's layout
//! (`py/objstr.c`, `py/mpprint.c`, `py/formatfloat.c`).
//!
//! A [`Field`] is one formatted value: what is around it and what is in it. It
//! holds no memory of the arena of its own, and any part of its text can be
//! read at any time. So `print` writes it to the host piece by piece
//! ([`Field::read`]), and `str` and the formatting of text copy it into a block
//! that is allocated first ([`Field::copy_step`]).
//!
//! # Simple and stepped
//!
//! | Function | Form |
//! | --- | --- |
//! | [`float_repr`], [`float_field`], [`integer_field`], [`text_field`] | simple: constant time |
//! | [`Spec::parse`] | simple: linear in the specification |
//! | `item`, `percent`, `conversion` | simple: linear in one piece of a format string, a literal run at most `RUN` |
//! | [`Field::read`] | simple: linear in the piece that is read |
//! | [`Field::copy_step`] | stepped: a width can be larger than the arena |
//!
//! The digits of an integer come from [`int::to_str`](crate::int::to_str),
//! which is stepped.

mod field;
mod float;
mod spec;
mod template;
#[cfg(test)]
mod tests;

pub use field::{Field, float_field, integer_field, text_field};
pub use float::{Short, float_repr};
pub use spec::{Align, FormatError, Integer, Sign, Spec};
pub(crate) use template::{Amount, Item, Percent, Range, conversion, item, percent};
