//! Loops, `class` and `import`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::assign::Assign;
use super::block;
use super::driver::Task;
use super::emit::{BREAK_FROM_FOR, Pass};
use super::error::{CompileError, Stop};
use super::expr::{BASES, list_item, list_len, name_of};
use super::scope::{self, IdKind, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::compile::parser::truth_of;
use crate::heap::Heap;
use crate::loader::MAX_NAME_LEN;
use crate::{BinaryOp, Fault, Value, names, opcode, string};

/// The labels of the loop around a statement, for `break` and `continue`. A
/// label is stored with 1 added, and 0 means that there is no loop.
#[derive(Clone, Copy)]
pub(super) struct Loop {
    /// Twice that, with 1 added if `break` has an iterator to drop.
    pub brk: usize,
    pub cont: usize,
    /// The blocks of `try` and `with` around the loop itself.
    pub level: usize,
}

/// The dots of a `from` import that one task counts.
const DOTS: usize = 64;

impl State {
    /// Appends the task that makes `inner` the loop of what follows.
    fn enter(&mut self, heap: &mut Heap<'_>, inner: Loop) -> Result<(), Stop> {
        let level = block::int(inner.level)?;
        self.push(heap, Task::Loop, level, inner.brk, inner.cont)
    }

    /// `compile_while_stmt`. `else` is outside the loop for `break`.
    pub(super) fn while_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let condition = node::child(heap, value, 0)?;
        let (brk, cont) = (self.label(), self.label());
        let outer = self.inner;
        let truth = truth_of(heap, condition)?;
        // Nothing is emitted for `while False`.
        if truth != Some(false) {
            let top = self.label();
            let inner = Loop {
                brk: 2 * (brk + 1),
                cont: cont + 1,
                level: self.except_level,
            };
            self.enter(heap, inner)?;
            // `while True` does not jump to its condition first.
            if truth != Some(true) {
                self.then(heap, Task::Jump, cont)?;
            }
            self.then(heap, Task::Place, top)?;
            self.compile(heap, node::child(heap, value, 1)?)?;
            self.then(heap, Task::Place, cont)?;
            self.push(heap, Task::Cond, condition, 1, top)?;
            self.enter(heap, outer)?;
        }
        self.compile(heap, node::child(heap, value, 2)?)?;
        self.then(heap, Task::Place, brk)
    }

    /// `compile_for_stmt`.
    pub(super) fn for_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        if let Some([start, end, step]) = range_of(heap, value)? {
            return self.for_range(heap, value, start, end, step);
        }
        let (brk, cont, pop) = (self.label(), self.label(), self.label());
        let outer = self.inner;
        let inner = Loop {
            brk: 2 * (brk + 1) + 1,
            cont: cont + 1,
            level: self.except_level,
        };
        self.enter(heap, inner)?;
        self.compile(heap, node::child(heap, value, 1)?)?;
        self.then(heap, Task::GetIterStack, 0)?;
        self.then(heap, Task::Place, cont)?;
        self.then(heap, Task::ForIter, pop)?;
        let target = node::child(heap, value, 0)?;
        self.push(heap, Task::Assign, target, Assign::Store as usize, 0)?;
        self.compile(heap, node::child(heap, value, 2)?)?;
        self.then(heap, Task::Jump, cont)?;
        self.then(heap, Task::Place, pop)?;
        self.then(heap, Task::ForIterEnd, 0)?;
        self.enter(heap, outer)?;
        self.compile(heap, node::child(heap, value, 3)?)?;
        self.then(heap, Task::Place, brk)
    }

    /// `compile_for_stmt_optimised_range`: the stack holds the end, unless it
    /// is a small integer, and the next value of the variable.
    fn for_range(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        start: Value,
        end: Value,
        step: Value,
    ) -> Result<(), Stop> {
        let (brk, cont) = (self.label(), self.label());
        let (top, entry) = (self.label(), self.label());
        let outer = self.inner;
        let inner = Loop {
            brk: 2 * (brk + 1),
            cont: cont + 1,
            level: self.except_level,
        };
        self.enter(heap, inner)?;
        let end_on_stack = !matches!(node::node(heap, end)?, Node::Int(_));
        if end_on_stack {
            self.compile(heap, end)?;
        }
        self.compile(heap, start)?;
        self.then(heap, Task::Jump, entry)?;
        self.then(heap, Task::Place, top)?;
        self.then(heap, Task::DupTop, 0)?;
        let target = node::child(heap, value, 0)?;
        self.push(heap, Task::Assign, target, Assign::Store as usize, 0)?;
        self.compile(heap, node::child(heap, value, 2)?)?;
        self.then(heap, Task::Place, cont)?;
        self.compile(heap, step)?;
        self.then(heap, Task::Binary, BinaryOp::InplaceAdd as usize)?;
        self.then(heap, Task::Place, entry)?;
        if end_on_stack {
            self.then(heap, Task::DupTopTwo, 0)?;
            self.then(heap, Task::RotTwo, 0)?;
        } else {
            self.then(heap, Task::DupTop, 0)?;
            self.compile(heap, end)?;
        }
        let Node::Int(by) = node::node(heap, step)? else {
            return Err(Fault::Corrupt.into());
        };
        let test = if by >= 0 {
            BinaryOp::Less
        } else {
            BinaryOp::More
        };
        self.then(heap, Task::Binary, test as usize)?;
        self.then(heap, Task::PopJumpIfTrue, top)?;
        self.enter(heap, outer)?;

        // `else` may leave the loop around, so it runs without the two values.
        let otherwise = node::child(heap, value, 3)?;
        let mut done = None;
        if !otherwise.is_null() {
            self.then(heap, Task::PopTop, 0)?;
            if end_on_stack {
                self.then(heap, Task::PopTop, 0)?;
            }
            self.compile(heap, otherwise)?;
            let label = self.label();
            done = Some(label);
            self.then(heap, Task::Jump, label)?;
            self.then(heap, Task::Grow, 0)?;
            if end_on_stack {
                self.then(heap, Task::Grow, 0)?;
            }
        }
        self.then(heap, Task::Place, brk)?;
        self.then(heap, Task::PopTop, 0)?;
        if end_on_stack {
            self.then(heap, Task::PopTop, 0)?;
        }
        match done {
            Some(label) => self.then(heap, Task::Place, label),
            None => Ok(()),
        }
    }

    /// `compile_break_cont_stmt`.
    pub(super) fn leave_loop(&mut self, heap: &mut Heap<'_>, brk: bool) -> Result<(), Stop> {
        let (label, from_for) = if brk {
            (self.inner.brk / 2, self.inner.brk % 2 == 1)
        } else {
            (self.inner.cont, false)
        };
        let label = label.checked_sub(1).ok_or(CompileError::OutsideLoop)?;
        let left = self.except_level.checked_sub(self.inner.level);
        let depth = u16::try_from(left.ok_or(Fault::Corrupt)?)
            .ok()
            .filter(|&depth| depth < BREAK_FROM_FOR)
            .ok_or(CompileError::TooDeep)?;
        let depth = if from_for {
            depth | BREAK_FROM_FOR
        } else {
            depth
        };
        self.emit.unwind_jump(heap, label, depth)
    }

    /// `compile_classdef_helper`: makes the class of a `classdef` and leaves
    /// it on the stack.
    pub(super) fn class(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.link_scope(heap, ScopeKind::Class, value, value, 3)?;
        self.emit.load_build_class(heap)?;
        let index = self.linked_scope(heap, value, 3)?;
        self.close_over(heap, value, index, 0, 0)?;
        let name = node::child(heap, value, 0)?;
        self.push(heap, Task::LoadStr, name, 0, 0)?;
        let mut bases = node::child(heap, value, 1)?;
        // `class C():`
        if node::rule_of(heap, bases)? == Some(Rule::Classdef2) {
            bases = Value::NULL;
        }
        self.push(heap, Task::Arguments, bases, 0, BASES)
    }

    /// The body of the scope of a class.
    pub(super) fn class_body(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        if self.emit.pass == Pass::Scope {
            let scope = self.scope(heap, self.scope_index)?;
            if scope::find_or_add(heap, scope, names::__CLASS__, IdKind::Local)?.is_none() {
                return Err(Stop::Again);
            }
        }
        self.push(heap, Task::LoadId, names::__NAME__, 0, 0)?;
        self.push(
            heap,
            Task::Assign,
            names::__MODULE__,
            Assign::Store as usize,
            0,
        )?;
        let name = node::child(heap, value, 0)?;
        self.push(heap, Task::LoadStr, name, 0, 0)?;
        self.push(
            heap,
            Task::Assign,
            names::__QUALNAME__,
            Assign::Store as usize,
            0,
        )?;
        self.compile(heap, node::child(heap, value, 2)?)?;
        self.then(heap, Task::ClassEnd, 0)
    }

    /// A class returns the cell of `__class__` if a method uses it.
    pub(super) fn class_end(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        let id = scope::find(heap, scope, names::__CLASS__)?.ok_or(Fault::Corrupt)?;
        if id.kind == IdKind::Local {
            self.emit.load_none(heap)?;
        } else {
            self.emit.load_fast(heap, id.local)?;
        }
        Ok(())
    }

    /// `compile_dotted_as_name` of the items of an `import` from `at` on.
    pub(super) fn import_each(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
    ) -> Result<(), Stop> {
        if at >= list_len(heap, list, Rule::DottedAsNames)? {
            return Ok(());
        }
        let mut item = list_item(heap, list, Rule::DottedAsNames, at)?;
        let mut asked = None;
        if node::rule_of(heap, item)? == Some(Rule::DottedAsName) {
            asked = Some(node::child(heap, item, 1)?);
            item = node::child(heap, item, 0)?;
        }
        let base = match asked {
            Some(name) => name,
            None => list_item(heap, item, Rule::DottedName, 0)?,
        };
        self.emit.load_small_int(heap, 0)?;
        self.emit.load_none(heap)?;
        self.push(heap, Task::ImportModule, item, asked.is_some().into(), 0)?;
        self.push(heap, Task::Assign, base, Assign::Store as usize, 0)?;
        self.push(heap, Task::ImportEach, list, at + 1, 0)
    }

    /// `do_import_name`: `IMPORT_NAME` of nothing, a name or `a.b.c`, and
    /// with `as` the attributes down to the last part.
    pub(super) fn import_module(
        &mut self,
        heap: &mut Heap<'_>,
        module: Value,
        asked: bool,
    ) -> Result<(), Stop> {
        if module.is_null() {
            return self.emit.import_name(heap, names::EMPTY);
        }
        if node::rule_of(heap, module)? != Some(Rule::DottedName) {
            let name = name_of(heap, module)?;
            return self.emit.import_name(heap, name);
        }
        let parts = node::branch(heap, module)?.len;
        let mut text = [0; MAX_NAME_LEN];
        let mut len = 0;
        for at in 0..parts {
            let part = name_of(heap, node::child(heap, module, at)?)?;
            let part = string::str_bytes(heap, part)?;
            let dot = usize::from(at > 0);
            let to = text
                .get_mut(len..len + dot + part.len())
                .ok_or(CompileError::NameTooLong)?;
            let (first, rest) = to.split_at_mut(dot);
            first.fill(b'.');
            rest.copy_from_slice(part);
            len += dot + part.len();
        }
        self.cost += (parts / 16) as u32;
        let text = text.get(..len).ok_or(Fault::Corrupt)?;
        let name = string::new_str(heap, text)?.ok_or(Fault::Corrupt)?;
        self.emit.import_name(heap, name)?;
        if asked {
            self.push(heap, Task::LoadAttrs, module, 1, 0)?;
        }
        Ok(())
    }

    /// `compile_import_from`. The source may start with any number of dots, so
    /// they are counted from `at` on, a part of them in one task, with the
    /// `level` of those before.
    pub(super) fn import_from(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        level: usize,
    ) -> Result<(), Stop> {
        let mut source = node::child(heap, value, 0)?;
        let mut dots = Value::NULL;
        match node::node(heap, source)? {
            Node::Token(_) => (dots, source) = (source, Value::NULL),
            Node::Branch(branch) if branch.rule == Rule::OneOrMorePeriodOrEllipsis => {
                (dots, source) = (source, Value::NULL);
            }
            Node::Branch(branch) if branch.rule == Rule::ImportFrom2b => {
                dots = node::child(heap, source, 0)?;
                source = node::child(heap, source, 1)?;
            }
            _ => {}
        }
        let count = list_len(heap, dots, Rule::OneOrMorePeriodOrEllipsis)?;
        let end = count.min(at.saturating_add(DOTS));
        let mut level = level;
        for at in at..end {
            let dot = list_item(heap, dots, Rule::OneOrMorePeriodOrEllipsis, at)?;
            let one = node::node(heap, dot)? == Node::Token(TokenKind::DelPeriod);
            level += if one { 1 } else { 3 };
        }
        if end < count {
            return self.push(heap, Task::ImportFrom, value, end, level);
        }
        let level = i32::try_from(level).map_err(|_| Fault::Corrupt)?;

        let what = node::child(heap, value, 1)?;
        if node::node(heap, what)? == Node::Token(TokenKind::OpStar) {
            let scope = self.scope(heap, self.scope_index)?;
            if scope::kind(heap, scope)? != ScopeKind::Module {
                return Err(CompileError::ImportStarInside.into());
            }
            self.emit.load_small_int(heap, level)?;
            self.emit.load_str(heap, names::STAR)?;
            self.emit.build(heap, opcode::BUILD_TUPLE, 1)?;
            self.push(heap, Task::ImportModule, source, 0, 0)?;
            return self.then(heap, Task::ImportStar, 0);
        }
        self.emit.load_small_int(heap, level)?;
        self.push(heap, Task::FromNames, what, 0, 0)?;
        let len = list_len(heap, what, Rule::ImportAsNames)?;
        let tuple = usize::from(opcode::BUILD_TUPLE);
        self.push(heap, Task::Build, Value::NULL, tuple, len)?;
        self.push(heap, Task::ImportModule, source, 0, 0)?;
        self.push(heap, Task::FromStores, what, 0, 0)?;
        self.then(heap, Task::PopTop, 0)
    }

    /// The names of a `from` import from `at` on, for the list of what is
    /// wanted.
    pub(super) fn imported_names(
        &mut self,
        heap: &mut Heap<'_>,
        what: Value,
        at: usize,
    ) -> Result<(), Stop> {
        if at >= list_len(heap, what, Rule::ImportAsNames)? {
            return Ok(());
        }
        let item = list_item(heap, what, Rule::ImportAsNames, at)?;
        let name = node::child(heap, item, 0)?;
        self.push(heap, Task::LoadStr, name, 0, 0)?;
        self.push(heap, Task::FromNames, what, at + 1, 0)
    }

    /// `IMPORT_FROM` and the store of the names from `at` on.
    pub(super) fn imported_stores(
        &mut self,
        heap: &mut Heap<'_>,
        what: Value,
        at: usize,
    ) -> Result<(), Stop> {
        if at >= list_len(heap, what, Rule::ImportAsNames)? {
            return Ok(());
        }
        let item = list_item(heap, what, Rule::ImportAsNames, at)?;
        let name = node::child(heap, item, 0)?;
        let mut target = node::child(heap, item, 1)?;
        if target.is_null() {
            target = name;
        }
        self.emit.import_from(heap, name)?;
        self.push(heap, Task::Assign, target, Assign::Store as usize, 0)?;
        self.push(heap, Task::FromStores, what, at + 1, 0)
    }
}

/// The start, end and step of `for <name> in range(...)` with one to three
/// plain arguments, the step a small integer that is not 0.
fn range_of(heap: &Heap<'_>, statement: Value) -> Result<Option<[Value; 3]>, Fault> {
    let target = node::child(heap, statement, 0)?;
    let iterable = node::child(heap, statement, 1)?;
    if !matches!(node::node(heap, target)?, Node::Name(_))
        || node::rule_of(heap, iterable)? != Some(Rule::AtomExprNormal)
        || node::child(heap, iterable, 0)? != names::RANGE
    {
        return Ok(None);
    }
    let paren = node::child(heap, iterable, 1)?;
    if node::rule_of(heap, paren)? != Some(Rule::TrailerParen) {
        return Ok(None);
    }
    let args = node::child(heap, paren, 0)?;
    let len = list_len(heap, args, Rule::Arglist)?;
    let arg = |at| list_item(heap, args, Rule::Arglist, at);
    let (zero, one) = (Value::int(0), Value::int(1));
    let (zero, one) = (zero.ok_or(Fault::Corrupt)?, one.ok_or(Fault::Corrupt)?);
    let [start, end, step] = match len {
        1 => [zero, arg(0)?, one],
        2 => [arg(0)?, arg(1)?, one],
        3 => [arg(0)?, arg(1)?, arg(2)?],
        _ => return Ok(None),
    };
    if !matches!(node::node(heap, step)?, Node::Int(by) if by != 0) {
        return Ok(None);
    }
    for value in [start, end] {
        if matches!(
            node::rule_of(heap, value)?,
            Some(Rule::ArglistStar | Rule::ArglistDblStar | Rule::Argument)
        ) {
            return Ok(None);
        }
    }
    Ok(Some([start, end, step]))
}
