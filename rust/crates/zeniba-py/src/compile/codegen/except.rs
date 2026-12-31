//! `try`, `with`, `raise` and `assert`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::assign::Assign;
use super::block::{number, set_number};
use super::driver::Task;
use super::emit::Setup;
use super::error::{CompileError, Stop};
use super::expr::{list_item, list_len};
use super::scope;
use crate::compile::Rule;
use crate::compile::node::{self, Node};
use crate::heap::Heap;
use crate::{BinaryOp, Fault, Value, names};

/// The kinds of blocks, as the number of [`Task::Enter`].
const SETUPS: [Setup; 3] = [Setup::With, Setup::Except, Setup::Finally];
const WITH: usize = 0;
const EXCEPT: usize = 1;
const FINALLY: usize = 2;

impl State {
    /// Appends a task with a number.
    fn after(&mut self, heap: &mut Heap<'_>, task: Task, b: usize, c: usize) -> Result<(), Stop> {
        self.push(heap, task, Value::NULL, b, c)
    }

    /// Appends the change of the depth of the stack that no instruction makes.
    fn adjust_later(&mut self, heap: &mut Heap<'_>, by: isize) -> Result<(), Stop> {
        self.after(heap, Task::Adjust, by.unsigned_abs(), usize::from(by < 0))
    }

    /// `compile_increase_except_level`.
    pub(super) fn enter_block(
        &mut self,
        heap: &mut Heap<'_>,
        kind: usize,
        label: usize,
    ) -> Result<(), Stop> {
        let kind = *SETUPS.get(kind).ok_or(Fault::Corrupt)?;
        self.emit.setup_block(heap, kind, label)?;
        self.except_level += 1;
        let scope = self.scope(heap, self.scope_index)?;
        if self.except_level > number(heap, scope, scope::EXC_STACK)? {
            set_number(heap, scope, scope::EXC_STACK, self.except_level)?;
        }
        Ok(())
    }

    /// `compile_decrease_except_level`.
    pub(super) fn leave_block(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        self.except_level = self.except_level.checked_sub(1).ok_or(Fault::Corrupt)?;
        Ok(self.emit.end_finally(heap)?)
    }

    /// `compile_try_stmt`: a `finally` is a block around all the rest.
    pub(super) fn try_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let body = node::child(heap, value, 0)?;
        let rest = node::child(heap, value, 1)?;
        let (mut excepts, mut otherwise, mut finally) = (rest, Value::NULL, Value::NULL);
        match node::rule_of(heap, rest)? {
            Some(Rule::TryStmtFinally) => {
                (excepts, finally) = (Value::NULL, node::child(heap, rest, 0)?);
            }
            Some(Rule::TryStmtExceptAndMore) => {
                excepts = node::child(heap, rest, 0)?;
                otherwise = node::child(heap, rest, 1)?;
                let last = node::child(heap, rest, 2)?;
                if !last.is_null() {
                    finally = node::child(heap, last, 0)?;
                }
            }
            _ => {}
        }
        if finally.is_null() {
            return self.try_except(heap, body, excepts, otherwise);
        }
        let label = self.label();
        self.after(heap, Task::Enter, FINALLY, label)?;
        if excepts.is_null() {
            // Room for what `UNWIND_JUMP` keeps.
            self.adjust_later(heap, 3)?;
            self.compile(heap, body)?;
            self.adjust_later(heap, -3)?;
        } else {
            self.try_except(heap, body, excepts, otherwise)?;
        }
        // Tells `finally` that the block was left in the normal way.
        self.then(heap, Task::LoadNone, 0)?;
        self.then(heap, Task::Place, label)?;
        self.then(heap, Task::Grow, 0)?;
        self.compile(heap, finally)?;
        self.then(heap, Task::Shrink, 0)?;
        self.then(heap, Task::Leave, 0)
    }

    /// `compile_try_except`.
    fn try_except(
        &mut self,
        heap: &mut Heap<'_>,
        body: Value,
        excepts: Value,
        otherwise: Value,
    ) -> Result<(), Stop> {
        let (handler, success, end) = (self.label(), self.label(), self.label());
        self.after(heap, Task::Enter, EXCEPT, handler)?;
        self.compile(heap, body)?;
        self.then(heap, Task::PopExceptJump, success)?;
        self.then(heap, Task::Place, handler)?;
        // The exception and what the VM keeps with it.
        self.adjust_later(heap, 4)?;
        self.push(heap, Task::Excepts, excepts, 0, end)?;
        self.then(heap, Task::Leave, 0)?;
        self.adjust_later(heap, -3)?;
        self.then(heap, Task::Place, success)?;
        self.compile(heap, otherwise)?;
        self.then(heap, Task::Place, end)
    }

    /// The `except` blocks from `at` on. Each jumps to `end` when it is done.
    pub(super) fn excepts(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
        end: usize,
    ) -> Result<(), Stop> {
        let len = list_len(heap, list, Rule::TryStmtExceptList)?;
        if at >= len {
            return Ok(());
        }
        let item = list_item(heap, list, Rule::TryStmtExceptList, at)?;
        let mut class = node::child(heap, item, 0)?;
        let mut name = Value::NULL;
        let next = self.label();
        if class.is_null() {
            if at + 1 != len {
                return self.fail_at(heap, item, CompileError::DefaultExceptNotLast);
            }
        } else {
            if node::rule_of(heap, class)? == Some(Rule::TryStmtAsName) {
                name = node::child(heap, class, 1)?;
                class = node::child(heap, class, 0)?;
                if !matches!(node::node(heap, name)?, Node::Name(_)) {
                    return Err(Fault::Corrupt.into());
                }
            }
            self.then(heap, Task::DupTop, 0)?;
            self.compile(heap, class)?;
            self.then(heap, Task::Binary, BinaryOp::ExceptionMatch as usize)?;
            self.then(heap, Task::PopJumpIfFalse, next)?;
        }
        let body = node::child(heap, item, 1)?;
        if name.is_null() {
            self.then(heap, Task::PopTop, 0)?;
            self.compile(heap, body)?;
        } else {
            // The name is deleted however the block is left, in a `finally`
            // of its own.
            let label = self.label();
            self.push(heap, Task::Assign, name, Assign::Store as usize, 0)?;
            self.after(heap, Task::Enter, FINALLY, label)?;
            self.compile(heap, body)?;
            self.then(heap, Task::LoadNone, 0)?;
            self.then(heap, Task::Place, label)?;
            self.then(heap, Task::Grow, 0)?;
            self.then(heap, Task::LoadNone, 0)?;
            self.push(heap, Task::Assign, name, Assign::Store as usize, 0)?;
            self.push(heap, Task::Delete, name, 0, 0)?;
            self.then(heap, Task::Shrink, 0)?;
            self.then(heap, Task::Leave, 0)?;
        }
        self.then(heap, Task::PopExceptJump, end)?;
        self.then(heap, Task::Place, next)?;
        self.then(heap, Task::Grow, 0)?;
        self.push(heap, Task::Excepts, list, at + 1, end)
    }

    /// `compile_with_stmt_helper` from the item `at` on: each item is a block
    /// around the ones after it.
    pub(super) fn with_items(
        &mut self,
        heap: &mut Heap<'_>,
        statement: Value,
        at: usize,
    ) -> Result<(), Stop> {
        let list = node::child(heap, statement, 0)?;
        if at >= list_len(heap, list, Rule::WithStmtList)? {
            return self.compile(heap, node::child(heap, statement, 1)?);
        }
        let item = list_item(heap, list, Rule::WithStmtList, at)?;
        let end = self.label();
        let target = if node::rule_of(heap, item)? == Some(Rule::WithItem) {
            self.compile(heap, node::child(heap, item, 0)?)?;
            Some(node::child(heap, item, 1)?)
        } else {
            self.compile(heap, item)?;
            None
        };
        self.after(heap, Task::Enter, WITH, end)?;
        match target {
            Some(target) => {
                self.push(heap, Task::Assign, target, Assign::Store as usize, 0)?;
            }
            None => self.then(heap, Task::PopTop, 0)?,
        }
        self.push(heap, Task::WithItems, statement, at + 1, 0)?;
        self.then(heap, Task::WithCleanup, end)?;
        self.then(heap, Task::Leave, 0)
    }

    /// `compile_raise_stmt`.
    pub(super) fn raise_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let what = node::child(heap, value, 0)?;
        if what.is_null() {
            return Ok(self.emit.raise(heap, 0)?);
        }
        if node::rule_of(heap, what)? == Some(Rule::RaiseStmtArg) {
            self.compile(heap, node::child(heap, what, 0)?)?;
            self.compile(heap, node::child(heap, what, 1)?)?;
            self.then(heap, Task::Raise, 2)
        } else {
            self.compile(heap, what)?;
            self.then(heap, Task::Raise, 1)
        }
    }

    /// `compile_assert_stmt`. `AssertionError` is always the global one.
    pub(super) fn assert_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let end = self.label();
        let condition = node::child(heap, value, 0)?;
        self.push(heap, Task::Cond, condition, 1, end)?;
        self.push(heap, Task::LoadGlobal, names::ASSERTION_ERROR, 0, 0)?;
        let message = node::child(heap, value, 1)?;
        if !message.is_null() {
            self.compile(heap, message)?;
            self.then(heap, Task::Call, 1)?;
        }
        self.then(heap, Task::Raise, 1)?;
        self.then(heap, Task::Place, end)
    }
}
