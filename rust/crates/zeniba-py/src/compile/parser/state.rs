//! The state of a parser, as a plain value and as the block that keeps it, and
//! its two stacks.
//!
//! The rule stack is a raw block with two words for each rule under way: its
//! number above its line, and how far it has got. The result stack is a block
//! of values, the trees that are made and not yet taken into a node. Both are
//! replaced by larger ones as they fill up.

use super::{Input, MAX_DEPTH, ParseError};
use crate::compile::Rule;
use crate::compile::lexer::{Token, TokenKind};
use crate::heap::{Heap, Kind};
use crate::int::PARSE_SLOTS;
use crate::{Fault, Value};

pub(super) const RULE_WORDS: usize = 2;
pub(super) const INITIAL_RULES: usize = 32;
pub(super) const INITIAL_RESULTS: usize = 32;
/// Words of a stack that are copied at once through the Rust stack.
const COPY_WORDS: usize = 64;

/// What the next step does.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Phase {
    /// Read the first token and put the first rule on the stack.
    Start,
    /// Read the next token.
    Lex,
    /// Work on the rule at the top of the stack.
    Grammar,
    /// Make a leaf of the current token.
    Leaf,
    /// Read a long integer.
    Integer,
    /// Copy a piece of a long literal into `pending`.
    Copy,
    /// Make the node of the object in `pending`.
    Wrap,
    /// Make a node of the results of a rule.
    Reduce,
    /// Fold `and`, `or` and `not`.
    Logical,
    /// Take `name = const(value)`.
    Define,
    /// Fold one operator of integers.
    Arithmetic,
    /// Make a tuple of constants.
    Tuple,
    /// Make the node that `reduce_rule` says, after the special cases.
    Node,
    Done,
    Failed,
}

const PHASES: [Phase; 15] = [
    Phase::Start,
    Phase::Lex,
    Phase::Grammar,
    Phase::Leaf,
    Phase::Integer,
    Phase::Copy,
    Phase::Wrap,
    Phase::Reduce,
    Phase::Logical,
    Phase::Define,
    Phase::Arithmetic,
    Phase::Tuple,
    Phase::Node,
    Phase::Done,
    Phase::Failed,
];

const INPUTS: [Input; 3] = [Input::File, Input::Single, Input::Eval];

/// The values of the block of a parser. All but the blocks and `pending` are
/// small integers.
#[derive(Clone, Copy)]
enum Field {
    Lexer,
    Rules,
    RuleTop,
    Results,
    ResultTop,
    TokenKind,
    TokenLine,
    TokenColumn,
    TokenBlock,
    TokenStart,
    TokenEnd,
    Phase,
    Input,
    Backtrack,
    LeafRule,
    Pending,
    ReduceRule,
    ReduceCount,
    ReduceLine,
    Root,
    Consts,
    FoldAcc,
    FoldIndex,
    Error,
    ErrorLine,
    /// The first of the [`PARSE_SLOTS`] of a long integer.
    Integer,
}

pub(super) const FIELDS: usize = Field::Integer as usize + PARSE_SLOTS;

#[derive(Clone, Copy)]
pub(super) struct State {
    pub lexer: Value,
    pub rules: Value,
    pub rule_top: usize,
    pub results: Value,
    pub result_top: usize,
    /// The token that is not taken yet.
    pub token: Token,
    pub phase: Phase,
    pub input: Input,
    pub backtrack: bool,
    /// The rule whose token becomes the leaf.
    pub leaf_rule: Rule,
    pub pending: Value,
    pub reduce_rule: Rule,
    pub reduce_count: usize,
    pub reduce_line: u32,
    pub root: Value,
    /// The names that `const()` gave a value, a dictionary.
    pub consts: Value,
    /// The number so far of a chain of integers, and how far it has got.
    pub fold_acc: Value,
    pub fold_index: usize,
    pub error: Option<ParseError>,
    pub error_line: u32,
    pub integer: [Value; PARSE_SLOTS],
}

impl State {
    pub fn new(lexer: Value, rules: Value, results: Value, consts: Value, input: Input) -> Self {
        Self {
            lexer,
            rules,
            rule_top: 0,
            results,
            result_top: 0,
            token: Token {
                kind: TokenKind::End,
                line: 1,
                column: 1,
                block: Value::NULL,
                start: 0,
                end: 0,
            },
            phase: Phase::Start,
            input,
            backtrack: false,
            leaf_rule: Rule::FileInput,
            pending: Value::NULL,
            reduce_rule: Rule::FileInput,
            reduce_count: 0,
            reduce_line: 0,
            root: Value::NULL,
            consts,
            fold_acc: Value::NULL,
            fold_index: 0,
            error: None,
            error_line: 0,
            integer: [Value::NULL; PARSE_SLOTS],
        }
    }

    pub fn save(&self, heap: &mut Heap<'_>, block: Value) -> Result<(), Fault> {
        // All numbers are far below 2^30: a source fits an arena of 8 MB.
        fn number(n: usize) -> Value {
            Value::int(n.min(Value::INT_MAX as usize) as i32).unwrap_or(Value::NULL)
        }
        let mut values = heap.values_mut(block)?;
        let mut set = |field: Field, value: Value| {
            if values.set(field as usize, value) {
                Ok(())
            } else {
                Err(Fault::Corrupt)
            }
        };
        set(Field::Lexer, self.lexer)?;
        set(Field::Rules, self.rules)?;
        set(Field::RuleTop, number(self.rule_top))?;
        set(Field::Results, self.results)?;
        set(Field::ResultTop, number(self.result_top))?;
        set(Field::TokenKind, number(self.token.kind as usize))?;
        set(Field::TokenLine, number(self.token.line as usize))?;
        set(Field::TokenColumn, number(self.token.column as usize))?;
        set(Field::TokenBlock, self.token.block)?;
        set(Field::TokenStart, number(self.token.start as usize))?;
        set(Field::TokenEnd, number(self.token.end as usize))?;
        set(Field::Phase, number(self.phase as usize))?;
        set(Field::Input, number(self.input as usize))?;
        set(Field::Backtrack, number(self.backtrack.into()))?;
        set(Field::LeafRule, number(self.leaf_rule as usize))?;
        set(Field::Pending, self.pending)?;
        set(Field::ReduceRule, number(self.reduce_rule as usize))?;
        set(Field::ReduceCount, number(self.reduce_count))?;
        set(Field::ReduceLine, number(self.reduce_line as usize))?;
        set(Field::Root, self.root)?;
        set(Field::Consts, self.consts)?;
        set(Field::FoldAcc, self.fold_acc)?;
        set(Field::FoldIndex, number(self.fold_index))?;
        let error = self.error.map_or(0, |e| e.code() as usize + 1);
        set(Field::Error, number(error))?;
        set(Field::ErrorLine, number(self.error_line as usize))?;
        for (index, &value) in self.integer.iter().enumerate() {
            if !values.set(Field::Integer as usize + index, value) {
                return Err(Fault::Corrupt);
            }
        }
        Ok(())
    }

    pub fn load(heap: &Heap<'_>, block: Value) -> Result<Self, Fault> {
        let values = heap.values(block)?;
        if values.len() != FIELDS {
            return Err(Fault::Corrupt);
        }
        let value = |field: Field| values.get(field as usize).ok_or(Fault::Corrupt);
        let number = |field: Field| {
            let n = value(field)?.as_int().ok_or(Fault::Corrupt)?;
            u32::try_from(n).map_err(|_| Fault::Corrupt)
        };
        let size = |field: Field| Ok::<_, Fault>(number(field)? as usize);
        let rule = |field: Field| Rule::from_number(number(field)?).ok_or(Fault::Corrupt);
        let mut integer = [Value::NULL; PARSE_SLOTS];
        for (index, slot) in integer.iter_mut().enumerate() {
            *slot = values
                .get(Field::Integer as usize + index)
                .ok_or(Fault::Corrupt)?;
        }
        let error = match number(Field::Error)?.checked_sub(1) {
            None => None,
            Some(code) => Some(ParseError::from_code(code).ok_or(Fault::Corrupt)?),
        };
        Ok(Self {
            lexer: value(Field::Lexer)?,
            rules: value(Field::Rules)?,
            rule_top: size(Field::RuleTop)?,
            results: value(Field::Results)?,
            result_top: size(Field::ResultTop)?,
            token: Token {
                kind: TokenKind::from_number(number(Field::TokenKind)?).ok_or(Fault::Corrupt)?,
                line: number(Field::TokenLine)?,
                column: number(Field::TokenColumn)?,
                block: value(Field::TokenBlock)?,
                start: number(Field::TokenStart)?,
                end: number(Field::TokenEnd)?,
            },
            phase: *PHASES.get(size(Field::Phase)?).ok_or(Fault::Corrupt)?,
            input: *INPUTS.get(size(Field::Input)?).ok_or(Fault::Corrupt)?,
            backtrack: number(Field::Backtrack)? != 0,
            leaf_rule: rule(Field::LeafRule)?,
            pending: value(Field::Pending)?,
            reduce_rule: rule(Field::ReduceRule)?,
            reduce_count: size(Field::ReduceCount)?,
            reduce_line: number(Field::ReduceLine)?,
            root: value(Field::Root)?,
            consts: value(Field::Consts)?,
            fold_acc: value(Field::FoldAcc)?,
            fold_index: size(Field::FoldIndex)?,
            error,
            error_line: number(Field::ErrorLine)?,
            integer,
        })
    }

    /// The rule on top of the stack: its number, line and progress.
    pub fn top_rule(&self, heap: &Heap<'_>) -> Result<(Rule, u32, usize), Fault> {
        let at = self.rule_top.checked_sub(1).ok_or(Fault::Corrupt)?;
        self.rule_at(heap, at)
    }

    pub fn rule_at(&self, heap: &Heap<'_>, index: usize) -> Result<(Rule, u32, usize), Fault> {
        let at = index * RULE_WORDS;
        let Some(&[head, progress]) = heap.payload(self.rules)?.get(at..at + RULE_WORDS) else {
            return Err(Fault::Corrupt);
        };
        let rule = Rule::from_number(head & 0xff).ok_or(Fault::Corrupt)?;
        Ok((rule, head >> 8, progress as usize))
    }

    fn write_rule(&self, heap: &mut Heap<'_>, index: usize, entry: [u32; 2]) -> Result<(), Fault> {
        let at = index * RULE_WORDS;
        let slot = heap.raw_mut(self.rules)?.get_mut(at..at + RULE_WORDS);
        slot.ok_or(Fault::Corrupt)?.copy_from_slice(&entry);
        Ok(())
    }

    /// Sets how far the rule on top has got.
    pub fn set_progress(&self, heap: &mut Heap<'_>, progress: usize) -> Result<(), Fault> {
        let at = self.rule_top.checked_sub(1).ok_or(Fault::Corrupt)?;
        let word = heap.raw_mut(self.rules)?.get_mut(at * RULE_WORDS + 1);
        *word.ok_or(Fault::Corrupt)? = u32::try_from(progress).map_err(|_| Fault::Corrupt)?;
        Ok(())
    }

    /// Puts a rule on the stack, which [`Self::reserve`] has made room for.
    pub fn push_rule(&mut self, heap: &mut Heap<'_>, rule: Rule, line: u32) -> Result<(), Fault> {
        let head = line.min((1 << 24) - 1) << 8 | rule as u32;
        self.write_rule(heap, self.rule_top, [head, 0])?;
        self.rule_top += 1;
        Ok(())
    }

    /// The result `from_top` places below the top.
    pub fn result(&self, heap: &Heap<'_>, from_top: usize) -> Result<Value, Fault> {
        let at = self.result_top.checked_sub(from_top + 1);
        let at = at.ok_or(Fault::Corrupt)?;
        heap.values(self.results)?.get(at).ok_or(Fault::Corrupt)
    }

    pub fn push_result(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Fault> {
        if !heap.values_mut(self.results)?.set(self.result_top, value) {
            return Err(Fault::Corrupt);
        }
        self.result_top += 1;
        Ok(())
    }

    /// Makes both stacks large enough for two more entries. It gives the number
    /// of words that it copied, and 0 if they were large enough.
    ///
    /// The rule stack stops at [`MAX_DEPTH`]: a step puts one rule at most on
    /// it, and none when it holds that many. The result stack has no such
    /// limit, because the items of a list stay on it until the list ends.
    pub fn reserve(&mut self, heap: &mut Heap<'_>) -> Result<usize, Fault> {
        let rules = heap.payload(self.rules)?.len() / RULE_WORDS;
        if self.rule_top + 2 > rules && rules < MAX_DEPTH {
            let new = heap.alloc_uninit(rules * 2 * RULE_WORDS)?;
            let used = self.rule_top * RULE_WORDS;
            let mut piece = [0; COPY_WORDS];
            for start in (0..used).step_by(COPY_WORDS) {
                let count = COPY_WORDS.min(used - start);
                let from = heap.payload(self.rules)?.get(start..start + count);
                let part = piece.get_mut(..count).ok_or(Fault::Corrupt)?;
                part.copy_from_slice(from.ok_or(Fault::Corrupt)?);
                let to = heap.raw_mut(new)?.get_mut(start..start + count);
                to.ok_or(Fault::Corrupt)?.copy_from_slice(part);
            }
            heap.free(self.rules)?;
            self.rules = new;
            return Ok(used);
        }
        let results = heap.values(self.results)?.len();
        if self.result_top + 2 > results {
            let new = heap.alloc(Kind::Values, results * 2)?;
            heap.copy_values(self.results, 0, new, 0, self.result_top)?;
            heap.free(self.results)?;
            self.results = new;
            return Ok(self.result_top);
        }
        Ok(0)
    }
}
