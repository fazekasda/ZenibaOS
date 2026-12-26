//! What `compile.c` does for a node, as tasks.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::driver::Task;
use super::emit::Pass;
use super::error::{CompileError, Stop};
use super::scope::{self, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Branch, Node};
use crate::compile::parser::truth_of;
use crate::heap::{Heap, Kind};
use crate::{Class, Fault, Value, opcode};

/// A `str` up to this length is a name in the image, as in MicroPython.
const INTERN_LEN: usize = 10;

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
            if is_name(heap, object)? {
                return self.emit.load_str(heap, object);
            }
            self.emit.set_source_line(heap, branch.line)?;
            return self.load_object(heap, object);
        }
        self.emit.set_source_line(heap, branch.line)?;
        match branch.rule {
            Rule::FileInput2 | Rule::SimpleStmt2 | Rule::SuiteBlockStmts | Rule::EvalInput => {
                self.push(heap, Task::Children, value, 0, 0)?;
            }
            Rule::PassStmt => {}
            Rule::ExprStmt => self.expr_stmt(heap, value)?,
            Rule::IfStmt => self.if_stmt(heap, value)?,
            Rule::GlobalStmt | Rule::NonlocalStmt => {
                self.global_stmt(heap, value, branch.rule == Rule::GlobalStmt)?;
            }
            Rule::AtomParen if node::child(heap, value, 0)?.is_null() => {
                self.emit.build(heap, opcode::BUILD_TUPLE, 0)?;
            }
            _ => return Err(CompileError::NotSupported.into()),
        }
        Ok(())
    }

    /// `compile_expr_stmt`.
    fn expr_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let left = node::child(heap, value, 0)?;
        let right = node::child(heap, value, 1)?;
        match node::node(heap, right)? {
            Node::Null => {
                // Nothing is done with a lonely constant.
                let constant = match node::node(heap, left)? {
                    Node::Int(_) | Node::Token(_) => true,
                    Node::Branch(branch) => branch.rule == Rule::ConstObject,
                    Node::Null | Node::Name(_) => false,
                };
                if !constant {
                    self.push(heap, Task::Node, left, 0, 0)?;
                    self.push(heap, Task::PopTop, Value::NULL, 0, 0)?;
                }
            }
            Node::Branch(branch)
                if matches!(
                    branch.rule,
                    Rule::Annassign | Rule::ExprStmtAugassign | Rule::ExprStmtAssignList
                ) =>
            {
                return Err(CompileError::NotSupported.into());
            }
            _ => {
                // The assignments of two or three values without building a
                // tuple are part of the tuple rules.
                if node::rule_of(heap, left)? == Some(Rule::TestlistStarExpr)
                    && node::rule_of(heap, right)? == Some(Rule::TestlistStarExpr)
                {
                    return Err(CompileError::NotSupported.into());
                }
                self.push(heap, Task::Node, right, 0, 0)?;
                self.push(heap, Task::Assign, left, 0, 0)?;
            }
        }
        Ok(())
    }

    /// `c_assign` with a store.
    pub(super) fn assign(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        match node::node(heap, value)? {
            Node::Name(name) => self.emit.store_id(heap, name),
            // Attributes, subscripts and tuples.
            Node::Branch(branch) if branch.rule != Rule::ConstObject => {
                Err(CompileError::NotSupported.into())
            }
            _ => Err(CompileError::CantAssign.into()),
        }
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
        let (name, more) = declared_name(heap, statement, at)?;
        self.declare(heap, statement, at, name, global)?;
        if more {
            let task = if global { Task::Global } else { Task::Nonlocal };
            self.push(heap, task, statement, at + 1, 0)?;
        }
        Ok(())
    }
}

/// Whether the object of a constant is written as a name.
fn is_name(heap: &Heap<'_>, object: Value) -> Result<bool, Fault> {
    Ok(match object.class() {
        Class::Name(_) => true,
        Class::Ref(_) => heap.kind(object)? == Kind::Str && heap.bytes(object)?.len() <= INTERN_LEN,
        _ => false,
    })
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
