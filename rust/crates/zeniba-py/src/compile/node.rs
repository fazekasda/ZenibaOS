//! The parse tree, in MicroPython's shape (`py/parse.h`).
//!
//! A child is a [`Value`]:
//!
//! - `NULL`: no node.
//! - A small integer: an integer literal of that value.
//! - A name, static or an interned `str` block: an identifier.
//! - An immediate that no Python value has: a token, such as `None` or `+`.
//! - A `Values` block: a branch. Its first value is a small integer with the
//!   line above the number of the [`Rule`], and the rest are the children.
//!
//! A branch of the rule `ConstObject` has one child, which is not a node but the
//! object of a literal: a `str`, a `bytes`, a large `int`, a tuple, or a name,
//! which stands for the `str` of that text.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.h, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::grammar::Rule;
use super::lexer::TokenKind;
use crate::heap::{Heap, Kind};
use crate::{Class, Fault, Value};

/// The largest line that a branch can hold. Later lines count as this one.
pub const MAX_LINE: u32 = (1 << 22) - 1;
/// The class of the immediates of tokens, which no other value uses.
const TOKEN_BITS: u32 = 0b01110;
const INDEX_SHIFT: u32 = 5;

/// What a child of a branch, or the root of a tree, is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Node {
    Null,
    Int(i32),
    Name(Value),
    Token(TokenKind),
    Branch(Branch),
}

/// A node with a rule. [`child`] reads its children.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Branch {
    pub value: Value,
    pub rule: Rule,
    pub line: u32,
    /// The number of children.
    pub len: usize,
}

pub(super) fn token(kind: TokenKind) -> Value {
    Value::from_bits((kind as u32) << INDEX_SHIFT | TOKEN_BITS)
}

fn token_kind(value: Value) -> Option<TokenKind> {
    let bits = value.bits();
    if bits & ((1 << INDEX_SHIFT) - 1) != TOKEN_BITS {
        return None;
    }
    TokenKind::from_number(bits >> INDEX_SHIFT)
}

/// Reads one child or the root.
pub fn node(heap: &Heap<'_>, value: Value) -> Result<Node, Fault> {
    Ok(match value.class() {
        Class::Null => Node::Null,
        Class::Int(number) => Node::Int(number),
        Class::Name(_) => Node::Name(value),
        Class::Ref(_) => match heap.kind(value)? {
            Kind::Str => Node::Name(value),
            Kind::Values => Node::Branch(branch(heap, value)?),
            _ => return Err(Fault::Corrupt),
        },
        _ => Node::Token(token_kind(value).ok_or(Fault::Corrupt)?),
    })
}

/// Reads a value that is a branch.
pub fn branch(heap: &Heap<'_>, value: Value) -> Result<Branch, Fault> {
    let values = heap.values(value)?;
    let head = values.get(0).and_then(Value::as_int);
    let head = head.and_then(|head| u32::try_from(head).ok());
    let head = head.ok_or(Fault::Corrupt)?;
    Ok(Branch {
        value,
        rule: Rule::from_number(head & 0xff).ok_or(Fault::Corrupt)?,
        line: head >> 8,
        len: values.len() - 1,
    })
}

/// The rule of a branch, `None` for any other node.
pub(super) fn rule_of(heap: &Heap<'_>, value: Value) -> Result<Option<Rule>, Fault> {
    Ok(match node(heap, value)? {
        Node::Branch(branch) => Some(branch.rule),
        _ => None,
    })
}

/// The child of a branch at an index from 0.
pub fn child(heap: &Heap<'_>, value: Value, index: usize) -> Result<Value, Fault> {
    let at = index.checked_add(1).ok_or(Fault::Corrupt)?;
    heap.values(value)?.get(at).ok_or(Fault::Corrupt)
}

/// A new node of the object of a literal.
pub(super) fn object(heap: &mut Heap<'_>, object: Value, line: u32) -> Result<Value, Fault> {
    let node = heap.alloc(Kind::Values, 2)?;
    let head = head(Rule::ConstObject, line)?;
    let mut values = heap.values_mut(node)?;
    if values.set(0, head) && values.set(1, object) {
        Ok(node)
    } else {
        Err(Fault::Corrupt)
    }
}

/// The first value of a branch.
pub(super) fn head(rule: Rule, line: u32) -> Result<Value, Fault> {
    let bits = line.min(MAX_LINE) << 8 | rule as u32;
    Value::int(bits.cast_signed()).ok_or(Fault::Corrupt)
}
