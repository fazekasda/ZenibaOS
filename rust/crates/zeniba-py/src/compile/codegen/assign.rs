//! Statements that give or take a value: expressions, assignments and `del`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::driver::Task;
use super::error::{CompileError, Stop};
use super::expr::{binary_operator, has_comprehension, list_item, list_len, name_of};
use super::scope::{self, IdKind, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::Heap;
use crate::{BinaryOp, Fault, Value, opcode, string};

/// `assign_kind_t`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Assign {
    Store,
    /// The load of `+=`, which keeps what the store needs.
    AugmentedLoad,
    AugmentedStore,
}

const ASSIGNS: [Assign; 3] = [Assign::Store, Assign::AugmentedLoad, Assign::AugmentedStore];

/// The targets that one task looks at for the starred one.
pub(super) const ITEMS_PIECE: usize = 256;

#[cfg(test)]
extern crate std;

// For the tests of the work of one step.
#[cfg(test)]
std::thread_local! {
    pub(super) static ITEMS_READ: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
}

impl Assign {
    pub fn from_number(number: usize) -> Result<Self, Fault> {
        ASSIGNS.get(number).copied().ok_or(Fault::Corrupt)
    }
}

impl State {
    fn store(&mut self, heap: &mut Heap<'_>, target: Value, kind: Assign) -> Result<(), Stop> {
        self.push(heap, Task::Assign, target, kind as usize, 0)
    }

    /// `compile_expr_stmt`.
    pub(super) fn expr_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let left = node::child(heap, value, 0)?;
        let mut right = node::child(heap, value, 1)?;
        match node::rule_of(heap, right)? {
            None if right.is_null() => return self.expression(heap, left),
            Some(Rule::Annassign) => {
                let assigned = node::child(heap, right, 1)?;
                if assigned.is_null() {
                    return self.annotate(heap, left);
                }
                right = assigned;
            }
            Some(Rule::ExprStmtAugassign) => return self.augmented(heap, left, right),
            Some(Rule::ExprStmtAssignList) => {
                let last = node::branch(heap, right)?
                    .len
                    .checked_sub(1)
                    .ok_or(Fault::Corrupt)?;
                self.compile(heap, node::child(heap, right, last)?)?;
                if last > 0 {
                    self.then(heap, Task::DupTop, 0)?;
                }
                // The left-most target is stored first, as CPython does.
                self.store(heap, left, Assign::Store)?;
                return self.push(heap, Task::AssignEach, right, 0, last);
            }
            _ => {}
        }
        if self.swap(heap, left, right)? {
            return Ok(());
        }
        self.compile(heap, right)?;
        self.store(heap, left, Assign::Store)
    }

    /// The targets of `a = b = c = d` after the first, up to `last`.
    pub(super) fn assign_each(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
        last: usize,
    ) -> Result<(), Stop> {
        if at < last {
            if at + 1 < last {
                self.then(heap, Task::DupTop, 0)?;
            }
            self.store(heap, node::child(heap, list, at)?, Assign::Store)?;
            self.push(heap, Task::AssignEach, list, at + 1, last)?;
        }
        Ok(())
    }

    /// An expression that is a statement. An interactive one of the module
    /// prints its value.
    fn expression(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        if !self.repl || self.scope_index != 0 {
            return self.lonely(heap, value);
        }
        let name = string::new_str(heap, b"__repl_print__")?.ok_or(Fault::Corrupt)?;
        self.emit.load_id(heap, name)?;
        self.compile(heap, value)?;
        self.then(heap, Task::Call, 1)?;
        self.then(heap, Task::PopTop, 0)
    }

    /// The value of an expression is dropped, and nothing is done with a lonely
    /// constant.
    fn lonely(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let constant = match node::node(heap, value)? {
            Node::Int(_) | Node::Token(_) => true,
            Node::Branch(branch) => branch.rule == Rule::ConstObject,
            Node::Null | Node::Name(_) => false,
        };
        if !constant {
            self.compile(heap, value)?;
            self.then(heap, Task::PopTop, 0)?;
        }
        Ok(())
    }

    /// `x: y` gives no value, but makes `x` a local of a function.
    fn annotate(&mut self, heap: &mut Heap<'_>, left: Value) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        if scope::kind(heap, scope)? == ScopeKind::Function
            && let Node::Name(name) = node::node(heap, left)?
            && scope::find_or_add(heap, scope, name, IdKind::Local)?.is_none()
        {
            return Err(Stop::Again);
        }
        Ok(())
    }

    /// `a += b`.
    fn augmented(&mut self, heap: &mut Heap<'_>, left: Value, right: Value) -> Result<(), Stop> {
        let Node::Token(token) = node::node(heap, node::child(heap, right, 0)?)? else {
            return Err(Fault::Corrupt.into());
        };
        let op = binary_operator(token, TokenKind::DelPipeEqual, BinaryOp::InplaceOr)?;
        self.store(heap, left, Assign::AugmentedLoad)?;
        self.compile(heap, node::child(heap, right, 1)?)?;
        self.push(heap, Task::Binary, Value::NULL, op as usize, 0)?;
        self.store(heap, left, Assign::AugmentedStore)
    }

    /// `a, b = c, d` and the same with three, which builds no tuple. `false` if
    /// the statement is not of this form.
    fn swap(&mut self, heap: &mut Heap<'_>, left: Value, right: Value) -> Result<bool, Stop> {
        let tuple = Some(Rule::TestlistStarExpr);
        if node::rule_of(heap, left)? != tuple || node::rule_of(heap, right)? != tuple {
            return Ok(false);
        }
        let len = node::branch(heap, left)?.len;
        if len != node::branch(heap, right)?.len || !(2..=3).contains(&len) {
            return Ok(false);
        }
        for at in 0..len {
            if node::rule_of(heap, node::child(heap, left, at)?)? == Some(Rule::StarExpr) {
                return Ok(false);
            }
        }
        self.compile_elements(heap, right, len)?;
        if len == 3 {
            self.then(heap, Task::RotThree, 0)?;
        }
        self.then(heap, Task::RotTwo, 0)?;
        for at in 0..len {
            self.store(heap, node::child(heap, left, at)?, Assign::Store)?;
        }
        Ok(true)
    }

    /// `c_assign`.
    pub(super) fn assign(
        &mut self,
        heap: &mut Heap<'_>,
        target: Value,
        kind: Assign,
    ) -> Result<(), Stop> {
        let cannot = Err(CompileError::CantAssign.into());
        let branch = match node::node(heap, target)? {
            Node::Name(name) => {
                return match kind {
                    Assign::AugmentedLoad => self.emit.load_id(heap, name),
                    Assign::Store | Assign::AugmentedStore => self.emit.store_id(heap, name),
                };
            }
            Node::Branch(branch) => branch,
            _ => return cannot,
        };
        if branch.rule == Rule::AtomExprNormal {
            return self.assign_trailer(heap, target, kind);
        }
        // All others are sequences, which `+=` cannot take.
        if kind != Assign::Store {
            return cannot;
        }
        match branch.rule {
            Rule::TestlistStarExpr | Rule::Exprlist => self.unpack(heap, target),
            Rule::AtomParen | Rule::AtomBracket => {
                let inside = node::child(heap, target, 0)?;
                if inside.is_null() {
                    // `[] = x` is allowed, `() = x` is not.
                    return if branch.rule == Rule::AtomBracket {
                        Ok(self.emit.unpack_sequence(heap, 0)?)
                    } else {
                        cannot
                    };
                }
                if node::rule_of(heap, inside)? != Some(Rule::TestlistComp) {
                    // `[a]`: the node has the one item as its child.
                    return self.unpack(heap, target);
                }
                if has_comprehension(heap, inside)? {
                    return cannot;
                }
                self.unpack(heap, inside)
            }
            _ => cannot,
        }
    }

    /// `c_assign_tuple` of the children of `list`: the unpacking, then
    /// [`Task::UnpackEach`].
    fn unpack(&mut self, heap: &mut Heap<'_>, list: Value) -> Result<(), Stop> {
        self.find_star(heap, list, 0, 0)
    }

    /// Looks for the starred target among [`ITEMS_PIECE`] children from `at`
    /// on, and unpacks after the last one. `found` is its place and 1, or 0.
    pub(super) fn find_star(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
        found: usize,
    ) -> Result<(), Stop> {
        let len = node::branch(heap, list)?.len;
        let end = len.min(at + ITEMS_PIECE);
        let mut found = found;
        // Before the walk, which may end in an error.
        self.cost += ((end - at) / 16) as u32;
        for at in at..end {
            #[cfg(test)]
            ITEMS_READ.with(|read| read.set(read.get() + 1));
            let item = node::child(heap, list, at)?;
            if node::rule_of(heap, item)? == Some(Rule::StarExpr) {
                if found != 0 {
                    return self.fail_at(heap, item, CompileError::MultipleStar);
                }
                found = at + 1;
            }
        }
        if end < len {
            return self.push(heap, Task::FindStar, list, end, found);
        }
        match found.checked_sub(1) {
            Some(at) => self.emit.unpack_ex(heap, at, len - at - 1)?,
            None => self.emit.unpack_sequence(heap, len)?,
        }
        self.push(heap, Task::UnpackEach, list, 0, 0)
    }

    /// The stores of an unpacking from `at` on.
    pub(super) fn unpack_each(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
    ) -> Result<(), Stop> {
        if at >= node::branch(heap, list)?.len {
            return Ok(());
        }
        let mut item = node::child(heap, list, at)?;
        if node::rule_of(heap, item)? == Some(Rule::StarExpr) {
            item = node::child(heap, item, 0)?;
        }
        self.store(heap, item, Assign::Store)?;
        self.push(heap, Task::UnpackEach, list, at + 1, 0)
    }

    /// The subject of `a[0]` or `a.b` as a target, with all trailers but the
    /// last, and that one.
    fn subject(&mut self, heap: &mut Heap<'_>, value: Value, load: bool) -> Result<Value, Stop> {
        let list = node::child(heap, value, 1)?;
        let len = list_len(heap, list, Rule::AtomExprTrailers)?;
        let last = len.checked_sub(1).ok_or(Fault::Corrupt)?;
        if load {
            self.compile(heap, node::child(heap, value, 0)?)?;
            if last > 0 {
                self.compile_elements(heap, list, last)?;
            }
        }
        Ok(list_item(heap, list, Rule::AtomExprTrailers, last)?)
    }

    /// `c_assign_atom_expr`.
    fn assign_trailer(
        &mut self,
        heap: &mut Heap<'_>,
        target: Value,
        kind: Assign,
    ) -> Result<(), Stop> {
        let trailer = self.subject(heap, target, kind != Assign::AugmentedStore)?;
        match node::rule_of(heap, trailer)? {
            Some(Rule::TrailerBracket) => {
                if kind == Assign::AugmentedStore {
                    self.then(heap, Task::RotThree, 0)?;
                    return self.then(heap, Task::StoreSubscr, 0);
                }
                self.compile(heap, node::child(heap, trailer, 0)?)?;
                if kind == Assign::AugmentedLoad {
                    self.then(heap, Task::DupTopTwo, 0)?;
                    self.then(heap, Task::LoadSubscr, 0)
                } else {
                    self.then(heap, Task::StoreSubscr, 0)
                }
            }
            Some(Rule::TrailerPeriod) => {
                let name = name_of(heap, node::child(heap, trailer, 0)?)?;
                if kind == Assign::AugmentedLoad {
                    self.then(heap, Task::DupTop, 0)?;
                    return self.push(heap, Task::LoadAttr, name, 0, 0);
                }
                if kind == Assign::AugmentedStore {
                    self.then(heap, Task::RotTwo, 0)?;
                }
                self.push(heap, Task::StoreAttr, name, 0, 0)
            }
            // After the tasks of the subject, which may have an error too.
            _ => self.fail_at(heap, target, CompileError::CantAssign),
        }
    }

    /// `c_del_stmt`.
    pub(super) fn delete(&mut self, heap: &mut Heap<'_>, target: Value) -> Result<(), Stop> {
        let cannot = Err(CompileError::CantDelete.into());
        match node::node(heap, target)? {
            Node::Name(name) => self.emit.delete_id(heap, name),
            Node::Branch(branch) if branch.rule == Rule::AtomExprNormal => {
                let trailer = self.subject(heap, target, true)?;
                match node::rule_of(heap, trailer)? {
                    Some(Rule::TrailerBracket) => {
                        self.compile(heap, node::child(heap, trailer, 0)?)?;
                        self.then(heap, Task::DeleteSubscr, 0)
                    }
                    Some(Rule::TrailerPeriod) => {
                        let name = node::child(heap, trailer, 0)?;
                        self.push(heap, Task::DeleteAttr, name, 0, 0)
                    }
                    // After the tasks of the subject, as in `assign_trailer`.
                    _ => self.fail_at(heap, target, CompileError::CantDelete),
                }
            }
            Node::Branch(branch) if branch.rule == Rule::AtomParen => {
                let inside = node::child(heap, target, 0)?;
                if inside.is_null() {
                    return cannot;
                }
                if has_comprehension(heap, inside)? {
                    // The error has the line of the generator expression.
                    return self.fail_at(heap, inside, CompileError::CantDelete);
                }
                self.push(heap, Task::DeleteEach, inside, 0, 0)
            }
            _ => cannot,
        }
    }

    /// `c_del_stmt` of the items of a list from `at` on: the targets of `del`,
    /// or those in brackets.
    pub(super) fn delete_each(
        &mut self,
        heap: &mut Heap<'_>,
        list: Value,
        at: usize,
    ) -> Result<(), Stop> {
        let rule = match node::rule_of(heap, list)? {
            Some(rule @ (Rule::Exprlist | Rule::TestlistComp)) => rule,
            // One target.
            _ => Rule::Exprlist,
        };
        if at < list_len(heap, list, rule)? {
            let item = list_item(heap, list, rule, at)?;
            self.push(heap, Task::Delete, item, 0, 0)?;
            self.push(heap, Task::DeleteEach, list, at + 1, 0)?;
        }
        Ok(())
    }

    /// `[a, b]` and the like as a whole statement of `del`.
    pub(super) fn del_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let targets = node::child(heap, value, 0)?;
        self.push(heap, Task::DeleteEach, targets, 0, 0)
    }

    pub(super) fn build(&mut self, heap: &mut Heap<'_>, op: usize, n: usize) -> Result<(), Stop> {
        let op = u8::try_from(op).map_err(|_| Fault::Corrupt)?;
        if !(opcode::BUILD_TUPLE..=opcode::BUILD_SLICE).contains(&op) {
            return Err(Fault::Corrupt.into());
        }
        Ok(self.emit.build(heap, op, n)?)
    }
}
