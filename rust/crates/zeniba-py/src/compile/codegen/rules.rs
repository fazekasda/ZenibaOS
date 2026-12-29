//! What `compile.c` does for a node, as tasks.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::driver::Task;
use super::emit::Pass;
use super::error::{CompileError, Stop};
use super::expr::is_name;
use super::scope::{self, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Branch, Node};
use crate::compile::parser::truth_of;
use crate::heap::Heap;
use crate::{Fault, UnaryOp, Value, opcode};

/// A `str` up to this length is a name in the image, as in MicroPython.
pub(super) const INTERN_LEN: usize = 10;

impl State {
    /// `compile_node`.
    pub(super) fn node(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        match node::node(heap, value)? {
            Node::Null => {}
            Node::Int(n) => self.emit.load_small_int(heap, n)?,
            Node::Name(name) => self.emit.load_id(heap, name)?,
            Node::Token(token) => match token {
                TokenKind::Newline => {}
                TokenKind::KwNone => self.emit.load_none(heap)?,
                TokenKind::KwTrue => self.emit.load_bool(heap, true)?,
                TokenKind::KwFalse => self.emit.load_bool(heap, false)?,
                TokenKind::Ellipsis => self.load_object(heap, Value::ELLIPSIS)?,
                _ => return Err(Fault::Corrupt.into()),
            },
            Node::Branch(branch) => self.branch(heap, branch)?,
        }
        Ok(())
    }

    /// A constant of the table, which is searched one by one.
    fn load_object(&mut self, heap: &mut Heap<'_>, object: Value) -> Result<(), Stop> {
        self.cost += (self.emit.tables.const_count / 8) as u32;
        self.emit.load_object(heap, object)
    }

    fn branch(&mut self, heap: &mut Heap<'_>, branch: Branch) -> Result<(), Stop> {
        let value = branch.value;
        if branch.rule == Rule::ConstObject {
            let object = node::child(heap, value, 0)?;
            // A short `str` is a leaf in MicroPython, which has no line.
            if is_name(heap, object, INTERN_LEN)? {
                return self.emit.load_str(heap, object);
            }
            self.emit.set_source_line(heap, branch.line)?;
            return self.load_object(heap, object);
        }
        self.emit.set_source_line(heap, branch.line)?;
        match branch.rule {
            Rule::FileInput2 | Rule::SimpleStmt2 | Rule::SuiteBlockStmts | Rule::EvalInput => {
                self.compile_all(heap, value)?;
            }
            Rule::PassStmt => {}
            Rule::ExprStmt => self.expr_stmt(heap, value)?,
            Rule::DelStmt => self.del_stmt(heap, value)?,
            Rule::TestlistStarExpr | Rule::Testlist | Rule::Subscriptlist => {
                self.display(heap, value, opcode::BUILD_TUPLE)?;
            }
            Rule::OrTest | Rule::AndTest => self.or_and(heap, value)?,
            Rule::NotTest2 => {
                self.compile(heap, node::child(heap, value, 0)?)?;
                self.then(heap, Task::Unary, UnaryOp::Not as usize)?;
            }
            Rule::Comparison => self.comparison(heap, value)?,
            Rule::StarExpr => return Err(CompileError::StarOutside.into()),
            Rule::Expr | Rule::XorExpr | Rule::AndExpr => self.chain(heap, value, 0)?,
            Rule::ShiftExpr | Rule::ArithExpr | Rule::Term => self.term(heap, value, 0)?,
            Rule::Factor2 => self.factor(heap, value)?,
            Rule::Power => self.power(heap, value)?,
            Rule::TestIfExpr => self.test_if(heap, value)?,
            Rule::AtomExprNormal => self.atom_expr(heap, value)?,
            Rule::AtomParen => self.atom_paren(heap, value)?,
            Rule::AtomBracket => self.atom_bracket(heap, value)?,
            Rule::AtomBrace => self.atom_brace(heap, value)?,
            Rule::TrailerParen => {
                let args = node::child(heap, value, 0)?;
                self.push(heap, Task::Arguments, args, 0, 0)?;
            }
            Rule::TrailerBracket => {
                self.compile(heap, node::child(heap, value, 0)?)?;
                self.then(heap, Task::LoadSubscr, 0)?;
            }
            Rule::TrailerPeriod => {
                let name = node::child(heap, value, 0)?;
                self.emit.load_attr(heap, name)?;
            }
            Rule::Subscript2 | Rule::Subscript3 => self.slice(heap, value)?,
            Rule::DictorsetmakerItem => self.pair(heap, value)?,
            Rule::Lambdef | Rule::LambdefNocond => self.lambda(heap, value)?,
            Rule::NamedexprTest => {
                let target = node::child(heap, value, 0)?;
                self.named(heap, target, node::child(heap, value, 1)?)?;
            }
            Rule::YieldExpr => self.yield_expr(heap, value)?,
            Rule::YieldStmt => {
                self.compile(heap, node::child(heap, value, 0)?)?;
                self.then(heap, Task::PopTop, 0)?;
            }
            Rule::IfStmt => self.if_stmt(heap, value)?,
            Rule::Funcdef => self.funcdef(heap, value)?,
            Rule::Decorated => self.push(heap, Task::Decorators, value, 0, 0)?,
            Rule::ReturnStmt => self.return_stmt(heap, value)?,
            Rule::TryStmt => self.try_stmt(heap, value)?,
            Rule::WithStmt => self.push(heap, Task::WithItems, value, 0, 0)?,
            Rule::RaiseStmt => self.raise_stmt(heap, value)?,
            Rule::AssertStmt => self.assert_stmt(heap, value)?,
            Rule::WhileStmt => self.while_stmt(heap, value)?,
            Rule::ForStmt => self.for_stmt(heap, value)?,
            Rule::BreakStmt | Rule::ContinueStmt => {
                self.leave_loop(heap, branch.rule == Rule::BreakStmt)?;
            }
            Rule::Classdef => self.classdef(heap, value)?,
            Rule::ImportName => {
                let list = node::child(heap, value, 0)?;
                self.push(heap, Task::ImportEach, list, 0, 0)?;
            }
            Rule::ImportFrom => self.push(heap, Task::ImportFrom, value, 0, 0)?,
            Rule::GlobalStmt | Rule::NonlocalStmt => {
                self.global_stmt(heap, value, branch.rule == Rule::GlobalStmt)?;
            }
            _ => return Err(CompileError::NotSupported.into()),
        }
        Ok(())
    }

    /// `compile_if_stmt`.
    fn if_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let condition = node::child(heap, value, 0)?;
        let block = node::child(heap, value, 1)?;
        let end = self.label();
        let truth = truth_of(heap, condition)?;
        // Nothing is emitted for `if False`.
        if truth != Some(false) {
            let fail = self.label();
            self.push(heap, Task::Cond, condition, 0, fail)?;
            self.push(heap, Task::Node, block, 0, 0)?;
            // Everything else is skipped after `if True`.
            if truth == Some(true) {
                return self.push(heap, Task::Place, Value::NULL, end, 0);
            }
            if !(node::child(heap, value, 2)?.is_null() && node::child(heap, value, 3)?.is_null()) {
                self.push(heap, Task::Jump, Value::NULL, end, 0)?;
            }
            self.push(heap, Task::Place, Value::NULL, fail, 0)?;
        }
        self.push(heap, Task::Elif, value, 0, end)
    }

    /// The `elif` blocks of an `if`, then its `else` and its end.
    pub(super) fn elif(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        end: usize,
    ) -> Result<(), Stop> {
        let list = node::child(heap, value, 2)?;
        let item = match node::node(heap, list)? {
            Node::Branch(branch) if branch.rule == Rule::IfStmtElifList => {
                (at < branch.len).then(|| node::child(heap, list, at))
            }
            Node::Null => None,
            _ => (at == 0).then_some(Ok(list)),
        };
        let Some(item) = item.transpose()? else {
            self.push(heap, Task::Node, node::child(heap, value, 3)?, 0, 0)?;
            return self.push(heap, Task::Place, Value::NULL, end, 0);
        };
        let condition = node::child(heap, item, 0)?;
        let truth = truth_of(heap, condition)?;
        if truth != Some(false) {
            let fail = self.label();
            self.push(heap, Task::Cond, condition, 0, fail)?;
            self.push(heap, Task::Node, node::child(heap, item, 1)?, 0, 0)?;
            if truth == Some(true) {
                return self.push(heap, Task::Place, Value::NULL, end, 0);
            }
            self.push(heap, Task::Jump, Value::NULL, end, 0)?;
            self.push(heap, Task::Place, Value::NULL, fail, 0)?;
        }
        self.push(heap, Task::Elif, value, at + 1, end)
    }

    /// `c_if_cond`: jumps to `label` if the node is true, or with `jump_if`
    /// false if it is false.
    pub(super) fn cond(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        jump_if: bool,
        label: usize,
    ) -> Result<(), Stop> {
        if let Some(truth) = truth_of(heap, value)? {
            if truth == jump_if {
                self.push(heap, Task::Jump, Value::NULL, label, 0)?;
            }
            return Ok(());
        }
        match node::rule_of(heap, value)? {
            Some(rule @ (Rule::OrTest | Rule::AndTest)) => {
                // `a or b` jumps if true from either, and if false only
                // after the last. `and` is the other way round.
                let any = (rule == Rule::OrTest) == jump_if;
                if any {
                    let c = usize::from(jump_if) + 4 * label;
                    self.push(heap, Task::CondEach, value, 0, c)?;
                } else {
                    let skip = self.label();
                    let c = usize::from(!jump_if) + 2 + 4 * skip;
                    self.push(heap, Task::CondEach, value, 0, c)?;
                    let branch = node::branch(heap, value)?;
                    let last = branch.len.checked_sub(1).ok_or(Fault::Corrupt)?;
                    let last = node::child(heap, value, last)?;
                    self.push(heap, Task::Cond, last, jump_if.into(), label)?;
                    self.push(heap, Task::Place, Value::NULL, skip, 0)?;
                }
            }
            Some(Rule::NotTest2) => {
                let child = node::child(heap, value, 0)?;
                self.push(heap, Task::Cond, child, (!jump_if).into(), label)?;
            }
            _ => {
                self.push(heap, Task::Node, value, 0, 0)?;
                let task = if jump_if {
                    Task::PopJumpIfTrue
                } else {
                    Task::PopJumpIfFalse
                };
                self.push(heap, task, Value::NULL, label, 0)?;
            }
        }
        Ok(())
    }

    pub(super) fn cond_each(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        c: usize,
    ) -> Result<(), Stop> {
        let (jump_if, skip_last, label) = (c & 1 != 0, c >> 1 & 1, c >> 2);
        let len = node::branch(heap, value)?.len;
        if at + skip_last < len {
            let child = node::child(heap, value, at)?;
            self.push(heap, Task::Cond, child, jump_if.into(), label)?;
            self.push(heap, Task::CondEach, value, at + 1, c)?;
        }
        Ok(())
    }

    /// `compile_global_nonlocal_stmt`, which the scope pass alone does.
    fn global_stmt(&mut self, heap: &mut Heap<'_>, value: Value, global: bool) -> Result<(), Stop> {
        if self.emit.pass != Pass::Scope {
            return Ok(());
        }
        let scope = self.scope(heap, self.scope_index)?;
        if !global && scope::kind(heap, scope)? == ScopeKind::Module {
            return Err(CompileError::NonlocalInModule.into());
        }
        let task = if global { Task::Global } else { Task::Nonlocal };
        self.push(heap, task, value, 0, 0)
    }

    /// The names of a `global` or `nonlocal` statement from `at` on. The tasks
    /// hold the statement, whose line an error has.
    pub(super) fn names(
        &mut self,
        heap: &mut Heap<'_>,
        statement: Value,
        at: usize,
        global: bool,
    ) -> Result<(), Stop> {
        self.declare(heap, statement, at, global)
    }
}

/// The name at `at` of a `global` or `nonlocal` statement, and whether more
/// follow.
pub(super) fn declared_name(
    heap: &Heap<'_>,
    statement: Value,
    at: usize,
) -> Result<(Value, bool), Fault> {
    let list = node::child(heap, statement, 0)?;
    Ok(match node::node(heap, list)? {
        Node::Name(name) => (name, false),
        Node::Branch(branch) if branch.rule == Rule::NameList => {
            (node::child(heap, list, at)?, at + 1 < branch.len)
        }
        _ => return Err(Fault::Corrupt),
    })
}
