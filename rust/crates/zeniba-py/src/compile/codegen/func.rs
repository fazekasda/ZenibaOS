//! `def`, `class` statements, decorators and `return`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::assign::Assign;
use super::driver::Task;
use super::error::{CompileError, Stop};
use super::expr::{list_item, list_len};
use super::scope::{self, ScopeKind};
use crate::compile::Rule;
use crate::compile::node;
use crate::heap::Heap;
use crate::{Fault, Value, names};

impl State {
    /// `compile_funcdef`: the function, then the store of its name.
    pub(super) fn funcdef(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.push(heap, Task::Function, value, 0, 0)?;
        let name = node::child(heap, value, 0)?;
        self.push(heap, Task::Assign, name, Assign::Store as usize, 0)
    }

    /// `compile_classdef`: the class, then the store of its name.
    pub(super) fn classdef(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.push(heap, Task::Class, value, 0, 0)?;
        let name = node::child(heap, value, 0)?;
        self.push(heap, Task::Assign, name, Assign::Store as usize, 0)
    }

    /// `compile_decorated` from the decorator `at` on, with the `calls` that the
    /// ones before need. Their values are taken first to last, then what they
    /// decorate is made, then each is called, the last one first.
    pub(super) fn decorators(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        calls: usize,
    ) -> Result<(), Stop> {
        let list = node::child(heap, value, 0)?;
        if at >= list_len(heap, list, Rule::Decorators)? {
            let body = node::child(heap, value, 1)?;
            // The parser has no `async`.
            let make = match node::rule_of(heap, body)? {
                Some(Rule::Funcdef) => Task::Function,
                Some(Rule::Classdef) => Task::Class,
                _ => return Err(Fault::Corrupt.into()),
            };
            self.push(heap, make, body, 0, 0)?;
            self.then(heap, Task::DecoratorCalls, calls)?;
            let name = node::child(heap, body, 0)?;
            return self.push(heap, Task::Assign, name, Assign::Store as usize, 0);
        }
        let decorator = list_item(heap, list, Rule::Decorators, at)?;
        let dotted = node::child(heap, decorator, 0)?;
        let len = list_len(heap, dotted, Rule::DottedName)?;
        let first = list_item(heap, dotted, Rule::DottedName, 0)?;
        // `@micropython.bytecode` asks for what is done anyway.
        if first == names::MICROPYTHON {
            if len != 2 {
                return self.fail_at(heap, first, CompileError::InvalidDecorator);
            }
            let attribute = list_item(heap, dotted, Rule::DottedName, 1)?;
            if attribute != names::BYTECODE {
                return self.fail_at(heap, attribute, CompileError::InvalidDecorator);
            }
            return self.push(heap, Task::Decorators, value, at + 1, calls);
        }
        self.compile(heap, first)?;
        for part in 1..len {
            let name = list_item(heap, dotted, Rule::DottedName, part)?;
            self.push(heap, Task::LoadAttr, name, 0, 0)?;
        }
        self.cost += (len / 16) as u32;
        // The arguments are a call of their own, of what the name gives.
        self.compile(heap, node::child(heap, decorator, 1)?)?;
        self.push(heap, Task::Decorators, value, at + 1, calls + 1)
    }

    pub(super) fn decorator_calls(
        &mut self,
        heap: &mut Heap<'_>,
        calls: usize,
    ) -> Result<(), Stop> {
        if calls > 0 {
            self.then(heap, Task::Call, 1)?;
            self.then(heap, Task::DecoratorCalls, calls - 1)?;
        }
        Ok(())
    }

    /// `compile_return_stmt`. `return a if b else c` returns from both branches
    /// and has no jump over the second.
    pub(super) fn return_stmt(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        if scope::kind(heap, scope)? != ScopeKind::Function {
            return Err(CompileError::ReturnOutside.into());
        }
        let result = node::child(heap, value, 0)?;
        if result.is_null() {
            self.then(heap, Task::LoadNone, 0)?;
        } else if node::rule_of(heap, result)? == Some(Rule::TestIfExpr) {
            let otherwise = node::child(heap, result, 1)?;
            let fail = self.label();
            let condition = node::child(heap, otherwise, 0)?;
            self.push(heap, Task::Cond, condition, 0, fail)?;
            self.compile(heap, node::child(heap, result, 0)?)?;
            self.then(heap, Task::Return, 0)?;
            self.then(heap, Task::Place, fail)?;
            self.compile(heap, node::child(heap, otherwise, 1)?)?;
        } else {
            self.compile(heap, result)?;
        }
        self.then(heap, Task::Return, 0)
    }
}
