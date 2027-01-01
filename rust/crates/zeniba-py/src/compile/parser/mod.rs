//! The parser: from the tokens of the [lexer](super::lexer) to the tree of
//! [`node`](super::node), with MicroPython's grammar table and rule stack
//! (`py/parse.c`), which does not recurse.
//!
//! All its state is in one block, which [`new_parser`] makes, and in the blocks
//! that it refers to, so a collection may run between two calls of
//! [`parse_step`]. A step does one small piece of work. After
//! [`Fault::NoSpace`] the parser has not moved on and the same call can be
//! repeated: a piece makes what it allocates before it changes anything that the
//! state before it still needs.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

#[cfg(test)]
mod dump;
mod error;
mod fold;
mod leaf;
mod reduce;
mod rules;
mod state;
#[cfg(test)]
mod tests;

pub use error::ParseError;
pub use fold::MAX_FOLD_BITS;
pub(super) use fold::truth_of;

use super::Rule;
use super::lexer::{TokenKind, new_lexer, next_token};
use crate::heap::{Heap, Kind};
use crate::host::WORDS_PER_FUEL;
use crate::names::Names;
use crate::{Fault, Value, dict};
use state::{FIELDS, INITIAL_RESULTS, INITIAL_RULES, Phase, RULE_WORDS, State};

/// The most rules that can be under way at once, which limits the nesting of the
/// source and the depth of the tree. Each `(` or `[` leaves 16 rules on the
/// stack, so the 200 brackets of the lexer fit. The stack starts with a power
/// of two part of this and doubles, so it ends at exactly this size.
pub const MAX_DEPTH: usize = 8192;

/// What the source is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Input {
    /// A module, or the source of `exec`.
    File,
    /// One interactive statement.
    Single,
    /// An expression, as for `eval`.
    Eval,
}

/// How far a parse has got.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Parsed {
    /// The fuel is used up.
    More,
    /// The root of the tree, which [`node`](super::node::node) reads.
    Done(Value),
    /// The source is wrong. The parser is of no further use.
    Failed {
        error: ParseError,
        /// From 1.
        line: u32,
    },
}

/// Why a piece of work did not end.
#[derive(Clone, Copy, Debug)]
enum Stop {
    Fault(Fault),
    /// At the line of the current token.
    Fail(ParseError),
    FailAt(ParseError, u32),
}

impl From<Fault> for Stop {
    fn from(fault: Fault) -> Self {
        Self::Fault(fault)
    }
}

impl From<ParseError> for Stop {
    fn from(error: ParseError) -> Self {
        Self::Fail(error)
    }
}

/// A parser of the source in a `str` or `bytes` block, or a static name.
pub fn new_parser(heap: &mut Heap<'_>, source: Value, input: Input) -> Result<Value, Fault> {
    let lexer = new_lexer(heap, source)?;
    let rules = heap.alloc_uninit(INITIAL_RULES * RULE_WORDS)?;
    let results = heap.alloc(Kind::Values, INITIAL_RESULTS)?;
    let consts = dict::new_dict(heap)?;
    let parser = heap.alloc(Kind::Values, FIELDS)?;
    State::new(lexer, rules, results, consts, input).save(heap, parser)?;
    Ok(parser)
}

/// Does about `fuel` pieces of work, and at least one. The lexer takes what it
/// reads from the same fuel. After [`Parsed::Done`] or [`Parsed::Failed`] it
/// gives the same again.
pub fn parse_step(
    heap: &mut Heap<'_>,
    names: &mut Names,
    parser: Value,
    fuel: &mut u32,
) -> Result<Parsed, Fault> {
    let mut state = State::load(heap, parser)?;
    let outcome = loop {
        let before = state;
        let outcome = state.piece(heap, names, fuel);
        // What the dictionary of constant names has read past what every
        // look-up may.
        charge(fuel, heap.take_read(WORDS_PER_FUEL));
        match outcome {
            Ok(Some(parsed)) => break parsed,
            Ok(None) if *fuel == 0 => break Parsed::More,
            Ok(None) => {}
            Err(Stop::Fail(error)) => {
                let line = state.token.line;
                break state.fail(before, error, line);
            }
            Err(Stop::FailAt(error, line)) => break state.fail(before, error, line),
            Err(Stop::Fault(fault)) => {
                before.save(heap, parser)?;
                return Err(fault);
            }
        }
    };
    state.save(heap, parser)?;
    Ok(outcome)
}

impl State {
    /// Ends the parse as failed, with the state before the piece that found it.
    fn fail(&mut self, before: Self, error: ParseError, line: u32) -> Parsed {
        *self = before;
        self.phase = Phase::Failed;
        self.error = Some(error);
        self.error_line = line;
        Parsed::Failed { error, line }
    }

    /// One piece of work.
    fn piece(
        &mut self,
        heap: &mut Heap<'_>,
        names: &mut Names,
        fuel: &mut u32,
    ) -> Result<Option<Parsed>, Stop> {
        // A token costs what the lexer takes for it.
        if !matches!(self.phase, Phase::Start | Phase::Lex) {
            *fuel = fuel.saturating_sub(1);
        }
        if matches!(
            self.phase,
            Phase::Grammar
                | Phase::Leaf
                | Phase::Copy
                | Phase::Wrap
                | Phase::Arithmetic
                | Phase::Tuple
                | Phase::Node
        ) {
            let copied = self.reserve(heap)?;
            if copied > 0 {
                charge(fuel, copied);
                return Ok(None);
            }
        }
        match self.phase {
            Phase::Start => {
                if self.lex(heap, fuel)? {
                    let rule = match self.input {
                        Input::File => Rule::FileInput,
                        Input::Single => Rule::SingleInput,
                        Input::Eval => Rule::EvalInput,
                    };
                    self.push_rule(heap, rule, self.token.line)?;
                    self.phase = Phase::Grammar;
                } else {
                    return Ok(Some(Parsed::More));
                }
            }
            Phase::Lex => {
                if self.lex(heap, fuel)? {
                    self.phase = Phase::Grammar;
                } else {
                    return Ok(Some(Parsed::More));
                }
            }
            Phase::Grammar => {
                if self.rule_top == 0 {
                    return self.finish(heap).map(Some);
                }
                self.rule(heap)?;
            }
            Phase::Leaf => self.leaf(heap, names, fuel)?,
            Phase::Copy => self.copy_literal(heap, fuel)?,
            Phase::Integer => self.integer(heap, fuel)?,
            Phase::Wrap => self.wrap(heap)?,
            Phase::Reduce => self.reduce(heap)?,
            Phase::Logical => self.logical(heap, fuel)?,
            Phase::Define => self.define_const(heap, fuel)?,
            Phase::Arithmetic => self.arithmetic(heap, fuel)?,
            Phase::Tuple => self.tuple(heap, fuel)?,
            Phase::Node => self.build_node(heap, fuel)?,
            Phase::Done => return Ok(Some(Parsed::Done(self.root))),
            Phase::Failed => {
                let error = self.error.ok_or(Fault::Corrupt)?;
                let line = self.error_line;
                return Ok(Some(Parsed::Failed { error, line }));
            }
        }
        Ok(None)
    }

    /// Reads the next token. `false` if the fuel ran out first.
    fn lex(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<bool, Stop> {
        let Some(token) = next_token(heap, self.lexer, fuel)? else {
            return Ok(false);
        };
        self.token = token;
        // MicroPython raises this one in the lexer.
        if token.kind == TokenKind::UnicodeName {
            return Err(ParseError::UnicodeName.into());
        }
        Ok(true)
    }

    /// The end of the grammar.
    fn finish(&mut self, heap: &Heap<'_>) -> Result<Parsed, Stop> {
        if self.token.kind != TokenKind::End || self.result_top == 0 {
            return Err(self.syntax_error().into());
        }
        if self.result_top != 1 {
            return Err(Fault::Corrupt.into());
        }
        self.root = self.result(heap, 0)?;
        self.phase = Phase::Done;
        Ok(Parsed::Done(self.root))
    }

    /// The error for a token that the grammar cannot take.
    fn syntax_error(&self) -> ParseError {
        match self.token.kind {
            TokenKind::Indent => ParseError::UnexpectedIndent,
            TokenKind::DedentMismatch => ParseError::Unindent,
            TokenKind::MalformedFString => ParseError::MalformedFString,
            TokenKind::IndentTooDeep => ParseError::IndentTooDeep,
            TokenKind::BracketsTooDeep => ParseError::BracketsTooDeep,
            TokenKind::KwAsync | TokenKind::KwAwait => ParseError::Async,
            _ => ParseError::InvalidSyntax,
        }
    }
}

/// Takes the fuel of work on `words` words.
fn charge(fuel: &mut u32, words: usize) {
    #[cfg(test)]
    crate::host::largest::note(words);
    let cost = u32::try_from(words / WORDS_PER_FUEL).unwrap_or(u32::MAX);
    *fuel = fuel.saturating_sub(cost);
}
