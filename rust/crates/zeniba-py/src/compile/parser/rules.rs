//! One rule of the grammar, as far as it goes without a new token or a child:
//! the loop of `mp_parse`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use super::state::{Phase, State};
use super::{Input, MAX_DEPTH, ParseError, Stop};
use crate::compile::Rule;
use crate::compile::grammar::{Act, Arg, Def};
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::Heap;
use crate::{Fault, Value};

impl State {
    pub(super) fn rule(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let (rule, line, progress) = self.top_rule(heap)?;
        let def = rule.def().ok_or(Fault::Corrupt)?;
        match def.act {
            Act::Or => self.or(heap, rule, def, progress),
            Act::And | Act::AndIdent | Act::AndBlank => self.and(heap, rule, def, line, progress),
            Act::OneOrMore | Act::List | Act::ListWithEnd => {
                self.list(heap, rule, def, line, progress)
            }
        }
    }

    fn or(
        &mut self,
        heap: &mut Heap<'_>,
        rule: Rule,
        def: &Def,
        mut progress: usize,
    ) -> Result<(), Stop> {
        // It was kept to be tried again, and its child has matched.
        if progress > 0 && !self.backtrack {
            self.rule_top -= 1;
            return Ok(());
        }
        self.backtrack = false;
        while let Some(&arg) = def.args.get(progress) {
            match arg {
                Arg::Token(kind) => {
                    if self.token.kind == kind {
                        self.rule_top -= 1;
                        return self.take_token(Some(rule));
                    }
                }
                Arg::Rule(child) | Arg::Optional(child) => {
                    if progress + 1 < def.args.len() {
                        self.set_progress(heap, progress + 1)?;
                    } else {
                        self.rule_top -= 1;
                    }
                    return self.enter(heap, child);
                }
            }
            progress += 1;
        }
        self.backtrack = true;
        self.rule_top -= 1;
        Ok(())
    }

    fn and(
        &mut self,
        heap: &mut Heap<'_>,
        rule: Rule,
        def: &Def,
        line: u32,
        progress: usize,
    ) -> Result<(), Stop> {
        if self.backtrack {
            let last = progress.checked_sub(1).and_then(|at| def.args.get(at));
            match last.ok_or(Fault::Corrupt)? {
                Arg::Optional(_) => {
                    self.push_result(heap, Value::NULL)?;
                    self.backtrack = false;
                }
                // Tokens are taken, so there is no way back.
                _ if progress > 1 => return Err(self.syntax_error().into()),
                _ => {
                    self.rule_top -= 1;
                    return Ok(());
                }
            }
        }
        // Each argument is one piece of work.
        if let Some(&arg) = def.args.get(progress) {
            match arg {
                Arg::Token(kind) => {
                    if self.token.kind != kind {
                        if progress > 0 {
                            return Err(self.syntax_error().into());
                        }
                        self.backtrack = true;
                        self.rule_top -= 1;
                        return Ok(());
                    }
                    self.set_progress(heap, progress + 1)?;
                    return self.take_token((kind == TokenKind::Name).then_some(rule));
                }
                Arg::Rule(child) | Arg::Optional(child) => {
                    self.set_progress(heap, progress + 1)?;
                    return self.enter(heap, child);
                }
            }
        }
        self.rule_top -= 1;
        self.matched(heap, rule, def, line)
    }

    /// All arguments of an `and` rule have matched.
    fn matched(
        &mut self,
        heap: &mut Heap<'_>,
        rule: Rule,
        def: &Def,
        line: u32,
    ) -> Result<(), Stop> {
        // A statement that is only a constant, such as a docstring, is `pass`.
        if rule == Rule::ExprStmt
            && self.input != Input::Single
            && self.result(heap, 0)?.is_null()
            && is_constant_statement(heap, self.result(heap, 1)?)?
        {
            self.result_top -= 2;
            self.reduce_later(Rule::PassStmt, 0, line);
            return Ok(());
        }
        // Only names are on the result stack, of all tokens.
        let mut count = 0;
        let mut filled = 0;
        for arg in def.args.iter().rev() {
            match arg {
                Arg::Token(TokenKind::Name) => {
                    count += 1;
                    filled += 1;
                }
                Arg::Token(_) => {}
                Arg::Rule(_) | Arg::Optional(_) => {
                    if !self.result(heap, count)?.is_null() {
                        filled += 1;
                    }
                    count += 1;
                }
            }
        }
        if filled == 1 && def.act == Act::AndIdent {
            let mut child = Value::NULL;
            for from_top in 0..count {
                let value = self.result(heap, from_top)?;
                if !value.is_null() {
                    child = value;
                }
            }
            self.result_top -= count;
            self.push_result(heap, child)?;
            return Ok(());
        }
        if def.act == Act::AndBlank {
            self.push_result(heap, Value::NULL)?;
            count += 1;
        }
        self.reduce_later(rule, count, line);
        Ok(())
    }

    fn list(
        &mut self,
        heap: &mut Heap<'_>,
        rule: Rule,
        def: &Def,
        line: u32,
        mut progress: usize,
    ) -> Result<(), Stop> {
        let separated = def.act != Act::OneOrMore;
        if !self.backtrack {
            let at = if separated { progress & 1 } else { 0 };
            match *def.args.get(at).ok_or(Fault::Corrupt)? {
                Arg::Token(kind) => {
                    if self.token.kind == kind {
                        self.set_progress(heap, progress + 1)?;
                        // Separators that are tokens are not kept.
                        return self.take_token((at == 0).then_some(rule));
                    }
                    progress += 1;
                    self.backtrack = true;
                }
                Arg::Rule(child) | Arg::Optional(child) => {
                    self.set_progress(heap, progress + 1)?;
                    return self.enter(heap, child);
                }
            }
        }
        // An item or separator did not match.
        let mut trailing = false;
        if progress == 1 {
            self.rule_top -= 1;
            return Ok(());
        }
        if separated && progress & 1 == 1 {
            if def.act != Act::ListWithEnd {
                return Err(self.syntax_error().into());
            }
            trailing = true;
        }
        self.backtrack = false;
        let mut count = progress.checked_sub(1).ok_or(Fault::Corrupt)?;
        if separated && matches!(def.args.get(1), Some(Arg::Token(_))) {
            count = count.div_ceil(2);
        }
        self.rule_top -= 1;
        // A list of one item is that item, unless a separator follows it.
        if count != 1 || trailing {
            self.reduce_later(rule, count, line);
        }
        Ok(())
    }

    /// The token matched. Its leaf is made for `leaf`, then the next token is
    /// read.
    fn take_token(&mut self, leaf: Option<Rule>) -> Result<(), Stop> {
        if matches!(self.token.kind, TokenKind::KwAsync | TokenKind::KwAwait) {
            return Err(ParseError::Async.into());
        }
        match leaf {
            Some(rule) => {
                self.leaf_rule = rule;
                self.phase = Phase::Leaf;
            }
            None => self.phase = Phase::Lex,
        }
        Ok(())
    }

    /// Goes on with a child rule.
    fn enter(&mut self, heap: &mut Heap<'_>, child: Rule) -> Result<(), Stop> {
        if self.rule_top >= MAX_DEPTH {
            return Err(ParseError::TooDeep.into());
        }
        self.push_rule(heap, child, self.token.line)?;
        Ok(())
    }

    fn reduce_later(&mut self, rule: Rule, count: usize, line: u32) {
        self.reduce_rule = rule;
        self.reduce_count = count;
        self.reduce_line = line;
        self.phase = Phase::Reduce;
    }
}

/// A literal, as MicroPython takes it in a statement: not a name, and not `()`.
fn is_constant_statement(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(match node::node(heap, value)? {
        Node::Int(_) | Node::Token(_) => true,
        Node::Branch(branch) => branch.rule == Rule::ConstObject,
        _ => false,
    })
}
