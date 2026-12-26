//! The leaves of the tree, from tokens: `push_result_token`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use super::state::{Phase, State};
use super::{ParseError, Stop, charge};
use crate::compile::Rule;
use crate::compile::lexer::{Token, TokenKind, copy_text, text};
use crate::compile::node;
use crate::heap::{Heap, Kind};
use crate::int::{self, Begun, Budget, Failure, IntError, MAX_DIGITS, Parse};
use crate::names::{Names, find_static};
use crate::{Fault, Value, dict, float};

/// The longest name, as in MicroPython.
const MAX_NAME_LEN: usize = 255;
/// A `str` up to this length becomes a name, as in MicroPython. A longer one
/// does only if it is a static name already.
const INTERN_LEN: usize = 10;

impl State {
    /// Makes the leaf of the current token, whose text is valid until the next
    /// one is read. A literal that needs a node first leaves its object in
    /// `pending`.
    pub(super) fn leaf(
        &mut self,
        heap: &mut Heap<'_>,
        names: &mut Names,
        fuel: &mut u32,
    ) -> Result<(), Stop> {
        let token = self.token;
        match token.kind {
            TokenKind::Name => {
                let name = intern(heap, names, &token)?;
                // A name on its own that `const()` gave a value to is that
                // value.
                let value = if self.leaf_rule == Rule::Atom {
                    dict::get(heap, self.consts, name)?
                } else {
                    None
                };
                match value {
                    Some(value) if value.as_int().is_none() => {
                        self.pending = value;
                        self.phase = Phase::Wrap;
                    }
                    value => self.push_leaf(heap, value.unwrap_or(name))?,
                }
            }
            TokenKind::Integer => {
                let digits = copy_text(heap, &token, Kind::Bytes)?;
                charge(fuel, heap.bytes(digits)?.len() / 4);
                match int::parse(heap, digits, 0).map_err(integer_error)? {
                    Begun::Done(number) => self.number(heap, number)?,
                    Begun::Job(job) => {
                        self.integer = job.save()?;
                        self.phase = Phase::Integer;
                    }
                }
            }
            TokenKind::FloatOrImag => {
                let bytes = text(heap, &token)?;
                charge(fuel, bytes.len() / 4);
                if let Some((b'j' | b'J', number)) = bytes.split_last() {
                    // Only a number in front of the `j` makes it complex.
                    float::parse(number).map_err(|_| ParseError::Number)?;
                    return Err(ParseError::Complex.into());
                }
                let x = float::parse(bytes).map_err(|_| ParseError::Number)?;
                self.pending = float::new(heap, x)?;
                self.phase = Phase::Wrap;
            }
            TokenKind::String => {
                let bytes = text(heap, &token)?;
                let len = bytes.len();
                charge(fuel, len / 4);
                if core::str::from_utf8(bytes).is_err() {
                    return Err(ParseError::NotUtf8.into());
                }
                self.pending = if len <= INTERN_LEN {
                    intern(heap, names, &token)?
                } else if let Some(name) = find_static(bytes) {
                    name
                } else {
                    copy_text(heap, &token, Kind::Str)?
                };
                self.phase = Phase::Wrap;
            }
            TokenKind::Bytes => {
                self.pending = copy_text(heap, &token, Kind::Bytes)?;
                charge(fuel, heap.bytes(self.pending)?.len() / 4);
                self.phase = Phase::Wrap;
            }
            kind => self.push_leaf(heap, node::token(kind))?,
        }
        Ok(())
    }

    /// One piece of a long integer literal.
    pub(super) fn integer(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        let mut job = Parse::load(&self.integer)?;
        let before = (*fuel).max(1).saturating_mul(64);
        let mut budget = Budget::new(before as usize);
        let done = job.step(heap, &mut budget).map_err(integer_error)?;
        // The job changed its blocks in place, so it is kept before anything
        // else can fail.
        self.integer = job.save()?;
        let used = u32::try_from(budget.used()).map_or(before, |used| used.min(before));
        *fuel = fuel.saturating_sub(used / 64);
        if let Some(number) = done {
            self.integer = [Value::NULL; int::PARSE_SLOTS];
            self.number(heap, number)?;
        }
        Ok(())
    }

    /// A small integer is in the tree itself, a large one in a node.
    fn number(&mut self, heap: &mut Heap<'_>, number: Value) -> Result<(), Stop> {
        if number.as_int().is_some() {
            Ok(self.push_leaf(heap, number)?)
        } else if heap.payload(number)?.len() > MAX_DIGITS {
            // No image may hold it, and no program could use it.
            Err(ParseError::IntegerTooLarge.into())
        } else {
            self.pending = number;
            self.phase = Phase::Wrap;
            Ok(())
        }
    }

    /// Makes the node of the object in `pending`.
    pub(super) fn wrap(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let branch = node::object(heap, self.pending, self.token.line)?;
        self.pending = Value::NULL;
        self.push_leaf(heap, branch)?;
        Ok(())
    }

    fn push_leaf(&mut self, heap: &mut Heap<'_>, leaf: Value) -> Result<(), Fault> {
        self.push_result(heap, leaf)?;
        self.phase = Phase::Lex;
        Ok(())
    }
}

/// The name of a token's text.
fn intern(heap: &mut Heap<'_>, names: &mut Names, token: &Token) -> Result<Value, Stop> {
    let text = text(heap, token)?;
    if text.len() > MAX_NAME_LEN {
        return Err(ParseError::NameTooLong.into());
    }
    let mut copy = [0; MAX_NAME_LEN];
    let copy = copy.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
    copy.copy_from_slice(text);
    names
        .intern(heap, copy)?
        .map_err(|_| ParseError::NotUtf8.into())
}

fn integer_error(failure: Failure) -> Stop {
    match failure {
        Failure::Fault(fault) => fault.into(),
        Failure::Error(IntError::Syntax(base)) => ParseError::Integer(base).into(),
        Failure::Error(_) => Fault::Corrupt.into(),
    }
}
