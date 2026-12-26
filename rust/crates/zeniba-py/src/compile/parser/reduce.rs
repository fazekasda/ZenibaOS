//! A rule has matched and its results become a node: `push_result_rule`.
//!
//! [`State::reduce`] handles the rules that change the shape, then `fold` may
//! replace the results by a constant, and [`State::build_node`] makes the node.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use super::state::{Phase, State};
use super::{Stop, charge};
use crate::Fault;
use crate::compile::Rule;
use crate::compile::node::{self, Node};
use crate::heap::{Heap, Kind};

impl State {
    pub(super) fn reduce(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        match self.reduce_rule {
            // Brackets around one expression are dropped. Those of `()` and of
            // a tuple or generator stay.
            Rule::AtomParen => {
                let top = node::node(heap, self.result(heap, 0)?)?;
                let keep = match top {
                    Node::Null => true,
                    Node::Branch(branch) => branch.rule == Rule::TestlistComp,
                    _ => false,
                };
                if !keep {
                    self.phase = Phase::Grammar;
                    return Ok(());
                }
            }
            // The one child of `(...)` or `[...]`, whose second part says what
            // it is.
            Rule::TestlistComp => {
                let top = self.result(heap, 0)?;
                match node::rule_of(heap, top)? {
                    // One item with a comma behind it.
                    Some(Rule::TestlistComp3b) => {
                        self.result_top -= 1;
                        self.reduce_count -= 1;
                    }
                    // More items, which this node takes over under its own
                    // rule.
                    Some(Rule::TestlistComp3c) => {
                        self.result_top -= 1;
                        let list = self.result(heap, 0)?;
                        let line = node::branch(heap, list)?.line;
                        let head = node::head(Rule::TestlistComp, line)?;
                        if !heap.values_mut(list)?.set(0, head) {
                            return Err(Fault::Corrupt.into());
                        }
                        self.phase = Phase::Grammar;
                        return Ok(());
                    }
                    _ => {}
                }
            }
            // It takes the first item of the rule above with it.
            Rule::TestlistComp3c => self.reduce_count += 1,
            _ => {}
        }
        // The folding that the rule allows comes before the node.
        self.phase = match self.reduce_rule {
            Rule::OrTest | Rule::AndTest | Rule::NotTest2 => Phase::Logical,
            Rule::Expr
            | Rule::XorExpr
            | Rule::AndExpr
            | Rule::Power
            | Rule::ShiftExpr
            | Rule::ArithExpr
            | Rule::Term
            | Rule::Factor2 => Phase::Arithmetic,
            Rule::ExprStmt => Phase::Define,
            _ => Phase::Tuple,
        };
        Ok(())
    }

    pub(super) fn build_node(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        let count = self.reduce_count;
        let start = self.result_top.checked_sub(count).ok_or(Fault::Corrupt)?;
        charge(fuel, count);
        let branch = heap.alloc(Kind::Values, count + 1)?;
        let head = node::head(self.reduce_rule, self.reduce_line)?;
        if !heap.values_mut(branch)?.set(0, head) {
            return Err(Fault::Corrupt.into());
        }
        heap.copy_values(self.results, start, branch, 1, count)?;
        self.result_top = start;
        // The rule above expects a result where the first item was.
        if self.reduce_rule == Rule::TestlistComp3c {
            self.push_result(heap, branch)?;
        }
        self.push_result(heap, branch)?;
        self.phase = Phase::Grammar;
        Ok(())
    }
}
