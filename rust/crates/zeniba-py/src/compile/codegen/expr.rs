//! The rules of expressions and calls, as tasks.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::driver::Task;
use super::error::{CompileError, Stop};
use super::scope::{self, IS_PARAM, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::{Heap, Kind};
use crate::{BinaryOp, Class, Fault, UnaryOp, Value, names, opcode};

/// The bits of a small integer in the image, of which the map of the `*`
/// arguments takes all but the sign.
const SMALL_INT_BITS: usize = 31;

// What `compile_trailer_paren_helper` has seen, and what kind of call it is.
const METHOD: usize = 1;
const KEYWORD: usize = 2;
const DOUBLE_STAR: usize = 4;
/// The call of a class statement, which has two arguments before these.
pub(super) const BASES: usize = 8;
/// There is a `*` or `**` argument.
const STARRED: usize = 16;
// Above the flags are the counts of the positional and of the keyword
// arguments, each in 9 bits. A call takes 255, so they stop at 256.
const POSITIONALS: usize = 1 << 5;
const KEYWORDS: usize = 1 << 14;

fn counted(seen: usize, unit: usize) -> usize {
    (seen / unit) & 0x1ff
}

fn count(seen: usize, unit: usize) -> usize {
    seen + if counted(seen, unit) > 0xff { 0 } else { unit }
}

/// The children of the branch `value` if its rule is `list`, else `value`
/// itself unless it is no node: `mp_parse_node_extract_list`.
pub(super) fn list_len(heap: &Heap<'_>, value: Value, list: Rule) -> Result<usize, Fault> {
    Ok(match node::node(heap, value)? {
        Node::Null => 0,
        Node::Branch(branch) if branch.rule == list => branch.len,
        _ => 1,
    })
}

pub(super) fn list_item(
    heap: &Heap<'_>,
    value: Value,
    list: Rule,
    at: usize,
) -> Result<Value, Fault> {
    match node::rule_of(heap, value)? {
        Some(rule) if rule == list => node::child(heap, value, at),
        _ => Ok(value),
    }
}

/// The name of a node that the grammar makes a name.
pub(super) fn name_of(heap: &Heap<'_>, value: Value) -> Result<Value, Fault> {
    match node::node(heap, value)? {
        Node::Name(name) => Ok(name),
        _ => Err(Fault::Corrupt),
    }
}

/// `MP_PARSE_NODE_TESTLIST_COMP_HAS_COMP_FOR`.
pub(super) fn has_comprehension(heap: &Heap<'_>, list: Value) -> Result<bool, Fault> {
    Ok(node::branch(heap, list)?.len == 2
        && node::rule_of(heap, node::child(heap, list, 1)?)? == Some(Rule::CompFor))
}

fn token_of(heap: &Heap<'_>, value: Value) -> Result<TokenKind, Fault> {
    match node::node(heap, value)? {
        Node::Token(token) => Ok(token),
        _ => Err(Fault::Corrupt),
    }
}

/// The operator of a token, from the first token of its run and the first
/// operator of it.
pub(super) fn binary_operator(
    token: TokenKind,
    first_token: TokenKind,
    first: BinaryOp,
) -> Result<BinaryOp, Fault> {
    let code = (token as u32)
        .checked_sub(first_token as u32)
        .ok_or(Fault::Corrupt)?;
    BinaryOp::from_code(first as u32 + code).ok_or(Fault::Corrupt)
}

impl State {
    /// Appends a task that has no value.
    pub(super) fn then(&mut self, heap: &mut Heap<'_>, task: Task, b: usize) -> Result<(), Stop> {
        self.push(heap, task, Value::NULL, b, 0)
    }

    pub(super) fn compile(&mut self, heap: &mut Heap<'_>, node: Value) -> Result<(), Stop> {
        self.push(heap, Task::Node, node, 0, 0)
    }

    /// The children of a node from the first to the one before `end`.
    pub(super) fn compile_elements(
        &mut self,
        heap: &mut Heap<'_>,
        node: Value,
        end: usize,
    ) -> Result<(), Stop> {
        self.push(heap, Task::Elements, node, end, 0)
    }

    /// `compile_generic_all_nodes`.
    pub(super) fn compile_all(&mut self, heap: &mut Heap<'_>, node: Value) -> Result<(), Stop> {
        self.push(heap, Task::Children, node, 0, 0)
    }

    /// `compile_generic_tuple`: the items and `BUILD_TUPLE`, or with another
    /// opcode a list.
    pub(super) fn display(&mut self, heap: &mut Heap<'_>, list: Value, op: u8) -> Result<(), Stop> {
        let len = node::branch(heap, list)?.len;
        // Only the list display keeps the lines of its items.
        if op == opcode::BUILD_LIST {
            self.compile_all(heap, list)?;
        } else {
            self.compile_elements(heap, list, len)?;
        }
        self.push(heap, Task::Build, Value::NULL, usize::from(op), len)
    }

    fn binary(&mut self, heap: &mut Heap<'_>, op: BinaryOp, invert: bool) -> Result<(), Stop> {
        self.push(
            heap,
            Task::Binary,
            Value::NULL,
            op as usize,
            usize::from(invert),
        )
    }

    /// `compile_or_and_test`.
    pub(super) fn or_and(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let any = node::branch(heap, value)?.rule == Rule::OrTest;
        let end = self.label();
        self.push(heap, Task::OrAndEach, value, 0, usize::from(any) + 2 * end)
    }

    pub(super) fn or_and_each(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        c: usize,
    ) -> Result<(), Stop> {
        let (any, end) = (c & 1, c >> 1);
        let len = node::branch(heap, value)?.len;
        self.compile(heap, node::child(heap, value, at)?)?;
        if at + 1 < len {
            self.push(heap, Task::JumpIfOrPop, Value::NULL, end, any)?;
            self.push(heap, Task::OrAndEach, value, at + 1, c)
        } else {
            self.then(heap, Task::Place, end)
        }
    }

    /// `compile_comparison`. Its loop is [`Task::CompareEach`], which goes on
    /// from the operator at `at`; what follows the loop in C is its last turn.
    pub(super) fn comparison(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let many = node::branch(heap, value)?.len > 3;
        // The label after the loop, with 1 added, or 0 for one comparison.
        let fail = if many { self.label() + 1 } else { 0 };
        self.compile(heap, node::child(heap, value, 0)?)?;
        self.push(heap, Task::CompareEach, value, 1, fail)
    }

    pub(super) fn compare_each(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        fail: usize,
    ) -> Result<(), Stop> {
        let len = node::branch(heap, value)?.len;
        if at + 1 >= len {
            if let Some(fail) = fail.checked_sub(1) {
                let end = self.label();
                self.then(heap, Task::Jump, end)?;
                self.then(heap, Task::Place, fail)?;
                self.then(heap, Task::Grow, 0)?;
                self.then(heap, Task::RotTwo, 0)?;
                self.then(heap, Task::PopTop, 0)?;
                self.then(heap, Task::Place, end)?;
            }
            return Ok(());
        }
        let more = at + 2 < len;
        self.compile(heap, node::child(heap, value, at + 1)?)?;
        if more {
            self.then(heap, Task::DupTop, 0)?;
            self.then(heap, Task::RotThree, 0)?;
        }
        let operator = node::child(heap, value, at)?;
        match node::node(heap, operator)? {
            Node::Token(TokenKind::KwIn) => self.binary(heap, BinaryOp::In, false)?,
            Node::Token(token) => {
                let op = binary_operator(token, TokenKind::OpLess, BinaryOp::Less)?;
                self.binary(heap, op, false)?;
            }
            Node::Branch(branch) if branch.rule == Rule::CompOpNotIn => {
                self.binary(heap, BinaryOp::In, true)?;
            }
            Node::Branch(branch) if branch.rule == Rule::CompOpIs => {
                let not = !node::child(heap, operator, 0)?.is_null();
                self.binary(heap, BinaryOp::Is, not)?;
            }
            _ => return Err(Fault::Corrupt.into()),
        }
        if more {
            let fail = fail.checked_sub(1).ok_or(Fault::Corrupt)?;
            self.push(heap, Task::JumpIfOrPop, Value::NULL, fail, 0)?;
        }
        self.push(heap, Task::CompareEach, value, at + 2, fail)
    }

    /// `compile_binary_op`: operands with the operator of the rule.
    pub(super) fn chain(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
    ) -> Result<(), Stop> {
        let branch = node::branch(heap, value)?;
        if at >= branch.len {
            return Ok(());
        }
        self.compile(heap, node::child(heap, value, at)?)?;
        if at > 0 {
            let op = match branch.rule {
                Rule::Expr => BinaryOp::Or,
                Rule::XorExpr => BinaryOp::Xor,
                _ => BinaryOp::And,
            };
            self.binary(heap, op, false)?;
        }
        self.push(heap, Task::Chain, value, at + 1, 0)
    }

    /// `compile_term`: operands with operator tokens between them. `at` is the
    /// place of an operator, or 0 for the first operand.
    pub(super) fn term(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
    ) -> Result<(), Stop> {
        let len = node::branch(heap, value)?.len;
        if at == 0 {
            self.compile(heap, node::child(heap, value, 0)?)?;
        } else if at + 1 < len {
            self.compile(heap, node::child(heap, value, at + 1)?)?;
            let token = token_of(heap, node::child(heap, value, at)?)?;
            let op = binary_operator(token, TokenKind::OpDblLess, BinaryOp::Lshift)?;
            self.binary(heap, op, false)?;
        } else {
            return Ok(());
        }
        let next = if at == 0 { 1 } else { at + 2 };
        self.push(heap, Task::Term, value, next, 0)
    }

    /// `compile_factor_2`.
    pub(super) fn factor(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let op = match token_of(heap, node::child(heap, value, 0)?)? {
            TokenKind::OpPlus => UnaryOp::Positive,
            TokenKind::OpMinus => UnaryOp::Negative,
            _ => UnaryOp::Invert,
        };
        self.compile(heap, node::child(heap, value, 1)?)?;
        self.then(heap, Task::Unary, op as usize)
    }

    /// `compile_power`.
    pub(super) fn power(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.compile_all(heap, value)?;
        self.binary(heap, BinaryOp::Power, false)
    }

    /// `compile_test_if_expr`.
    pub(super) fn test_if(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let otherwise = node::child(heap, value, 1)?;
        let fail = self.label();
        let end = self.label();
        let condition = node::child(heap, otherwise, 0)?;
        self.push(heap, Task::Cond, condition, 0, fail)?;
        self.compile(heap, node::child(heap, value, 0)?)?;
        self.then(heap, Task::Jump, end)?;
        self.then(heap, Task::Place, fail)?;
        // The value of the first branch is not there in the second.
        self.then(heap, Task::Shrink, 0)?;
        self.compile(heap, node::child(heap, otherwise, 1)?)?;
        self.then(heap, Task::Place, end)
    }

    /// The start of `compile_atom_expr_normal`: the subject, then the
    /// trailers from the first on.
    pub(super) fn atom_expr(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.compile(heap, node::child(heap, value, 0)?)?;
        self.push(heap, Task::Trailers, value, 0, 0)
    }

    /// The loop of `compile_atom_expr_normal` from the trailer `at` on.
    pub(super) fn trailers(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
    ) -> Result<(), Stop> {
        let list = node::child(heap, value, 1)?;
        let len = list_len(heap, list, Rule::AtomExprTrailers)?;
        if at >= len {
            return Ok(());
        }
        if at == 0 && self.is_super(heap, value, list)? {
            return self.super_call(heap, value, list, len);
        }
        let trailer = list_item(heap, list, Rule::AtomExprTrailers, at)?;
        if at + 1 < len && node::rule_of(heap, trailer)? == Some(Rule::TrailerPeriod) {
            let next = list_item(heap, list, Rule::AtomExprTrailers, at + 1)?;
            if node::rule_of(heap, next)? == Some(Rule::TrailerParen) {
                // A method call makes no bound method.
                let name = node::child(heap, trailer, 0)?;
                self.push(heap, Task::LoadMethod, name, 0, 0)?;
                let args = node::child(heap, next, 0)?;
                self.push(heap, Task::Arguments, args, 0, METHOD)?;
                return self.push(heap, Task::Trailers, value, at + 2, 0);
            }
        }
        self.compile(heap, trailer)?;
        self.push(heap, Task::Trailers, value, at + 1, 0)
    }

    /// Whether the node starts with `super()` in a function.
    fn is_super(&self, heap: &Heap<'_>, value: Value, list: Value) -> Result<bool, Fault> {
        let scope = self.scope(heap, self.scope_index)?;
        if scope::kind(heap, scope)? != ScopeKind::Function
            || node::child(heap, value, 0)? != names::SUPER
        {
            return Ok(false);
        }
        let first = list_item(heap, list, Rule::AtomExprTrailers, 0)?;
        Ok(node::rule_of(heap, first)? == Some(Rule::TrailerParen)
            && node::child(heap, first, 0)?.is_null())
    }

    /// `super()` gets the class and the first parameter.
    fn super_call(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        list: Value,
        len: usize,
    ) -> Result<(), Stop> {
        self.push(heap, Task::LoadId, names::__CLASS__, 0, 0)?;
        let scope = self.scope(heap, self.scope_index)?;
        // The parameters are the first names, so only the first one can be it.
        let mut first = None;
        if scope::id_count(heap, scope)? > 0 {
            let (name, id) = scope::id_at(heap, scope, 0)?;
            first = (id.flags & IS_PARAM != 0).then_some(name);
        }
        let Some(first) = first else {
            // The error has the line of the `()`.
            let paren = list_item(heap, list, Rule::AtomExprTrailers, 0)?;
            return self.fail_at(heap, paren, CompileError::NoSelf);
        };
        self.push(heap, Task::LoadId, first, 0, 0)?;
        if len >= 3 {
            let period = list_item(heap, list, Rule::AtomExprTrailers, 1)?;
            let paren = list_item(heap, list, Rule::AtomExprTrailers, 2)?;
            if node::rule_of(heap, period)? == Some(Rule::TrailerPeriod)
                && node::rule_of(heap, paren)? == Some(Rule::TrailerParen)
            {
                let name = node::child(heap, period, 0)?;
                self.push(heap, Task::LoadMethod, name, 1, 0)?;
                let args = node::child(heap, paren, 0)?;
                self.push(heap, Task::Arguments, args, 0, METHOD)?;
                return self.push(heap, Task::Trailers, value, 3, 0);
            }
        }
        // A call of `super` with these two.
        self.push(heap, Task::Call, Value::NULL, 2, 0)?;
        self.push(heap, Task::Trailers, value, 1, 0)
    }

    /// The error of a node, in the order of the tasks.
    pub(super) fn fail_at(
        &mut self,
        heap: &mut Heap<'_>,
        node: Value,
        error: CompileError,
    ) -> Result<(), Stop> {
        self.push(heap, Task::Fail, node, error.code(), 0)
    }

    /// The loop of `compile_trailer_paren_helper` from the argument `at` on,
    /// with what it has `seen` and counted.
    pub(super) fn arguments(
        &mut self,
        heap: &mut Heap<'_>,
        args: Value,
        at: usize,
        seen: usize,
    ) -> Result<(), Stop> {
        if at >= list_len(heap, args, Rule::Arglist)? {
            return self.push(heap, Task::CallEnd, args, seen, 0);
        }
        let arg = list_item(heap, args, Rule::Arglist, at)?;
        let mut seen_now = seen;
        match node::rule_of(heap, arg)? {
            Some(Rule::ArglistStar) => {
                if seen & DOUBLE_STAR != 0 {
                    return self.fail_at(heap, arg, CompileError::StarAfterDoubleStar);
                }
                if seen & KEYWORD != 0 {
                    return self.fail_at(heap, arg, CompileError::StarAfterKeyword);
                }
                if at >= SMALL_INT_BITS - 1 {
                    return self.fail_at(heap, arg, CompileError::TooManyArguments);
                }
                seen_now = count(seen_now | STARRED, POSITIONALS);
                self.compile(heap, node::child(heap, arg, 0)?)?;
            }
            Some(Rule::ArglistDblStar) => {
                seen_now = count(seen_now | KEYWORD | DOUBLE_STAR | STARRED, KEYWORDS);
                self.then(heap, Task::LoadNull, 0)?;
                self.compile(heap, node::child(heap, arg, 0)?)?;
            }
            Some(Rule::Argument) => {
                let value = node::child(heap, arg, 1)?;
                // A walrus and a generator expression are positional, and
                // unlike others may follow a keyword argument.
                match node::rule_of(heap, value)? {
                    Some(Rule::Argument3) => {
                        let target = node::child(heap, arg, 0)?;
                        let expression = node::child(heap, value, 0)?;
                        seen_now = count(seen_now, POSITIONALS);
                        self.named(heap, target, expression)?;
                    }
                    Some(Rule::CompFor) => {
                        seen_now = count(seen_now, POSITIONALS);
                        self.comprehension(heap, arg, ScopeKind::GenExpr)?;
                    }
                    _ => {
                        let target = node::child(heap, arg, 0)?;
                        let Node::Name(name) = node::node(heap, target)? else {
                            return self.fail_at(heap, arg, CompileError::KeywordNotName);
                        };
                        seen_now = count(seen_now | KEYWORD, KEYWORDS);
                        self.push(heap, Task::LoadStr, name, 0, 0)?;
                        self.compile(heap, value)?;
                    }
                }
            }
            _ => {
                if seen & DOUBLE_STAR != 0 {
                    return self.fail_at(heap, arg, CompileError::PositionalAfterDoubleStar);
                }
                if seen & KEYWORD != 0 {
                    return self.fail_at(heap, arg, CompileError::PositionalAfterKeyword);
                }
                seen_now = count(seen_now, POSITIONALS);
                self.compile(heap, arg)?;
            }
        }
        self.push(heap, Task::Arguments, args, at + 1, seen_now)
    }

    /// The end of `compile_trailer_paren_helper`: the map of the `*` arguments
    /// and the call, with what [`Self::arguments`] has `seen`.
    pub(super) fn call_end(
        &mut self,
        heap: &mut Heap<'_>,
        args: Value,
        seen: usize,
    ) -> Result<(), Stop> {
        let mut positional = counted(seen, POSITIONALS);
        if seen & BASES != 0 {
            positional += 2;
        }
        let star = seen & STARRED != 0;
        if star {
            // A `*` argument comes no later than the map has bits.
            let len = list_len(heap, args, Rule::Arglist)?.min(SMALL_INT_BITS - 1);
            let mut map = 0_i32;
            for at in 0..len {
                let arg = list_item(heap, args, Rule::Arglist, at)?;
                if node::rule_of(heap, arg)? == Some(Rule::ArglistStar) {
                    map |= 1 << at;
                }
            }
            self.emit.load_small_int(heap, map)?;
        }
        let keyword = counted(seen, KEYWORDS);
        self.emit
            .call(heap, seen & METHOD != 0, positional, keyword, star)?;
        Ok(())
    }

    /// `compile_atom_paren`.
    pub(super) fn atom_paren(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let list = node::child(heap, value, 0)?;
        if list.is_null() {
            return Ok(self.emit.build(heap, opcode::BUILD_TUPLE, 0)?);
        }
        if has_comprehension(heap, list)? {
            return self.comprehension(heap, list, ScopeKind::GenExpr);
        }
        self.display(heap, list, opcode::BUILD_TUPLE)
    }

    /// `compile_atom_bracket`.
    pub(super) fn atom_bracket(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let list = node::child(heap, value, 0)?;
        if list.is_null() {
            return Ok(self.emit.build(heap, opcode::BUILD_LIST, 0)?);
        }
        if node::rule_of(heap, list)? != Some(Rule::TestlistComp) {
            self.compile(heap, list)?;
            return self.push(
                heap,
                Task::Build,
                Value::NULL,
                usize::from(opcode::BUILD_LIST),
                1,
            );
        }
        if has_comprehension(heap, list)? {
            return self.comprehension(heap, list, ScopeKind::ListComp);
        }
        self.display(heap, list, opcode::BUILD_LIST)
    }

    /// `compile_atom_brace_helper`, which makes the dictionary too.
    pub(super) fn atom_brace(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let inside = node::child(heap, value, 0)?;
        if inside.is_null() {
            return Ok(self.emit.build(heap, opcode::BUILD_MAP, 0)?);
        }
        match node::rule_of(heap, inside)? {
            Some(Rule::DictorsetmakerItem) => {
                self.emit.build(heap, opcode::BUILD_MAP, 1)?;
                self.compile(heap, inside)?;
                self.then(heap, Task::StoreMap, 0)
            }
            Some(Rule::Dictorsetmaker) => {
                let first = node::child(heap, inside, 0)?;
                let tail = node::child(heap, inside, 1)?;
                // The first element says whether it is a dictionary or a set.
                let dict = node::rule_of(heap, first)? == Some(Rule::DictorsetmakerItem);
                if node::rule_of(heap, tail)? == Some(Rule::CompFor) {
                    let kind = if dict {
                        ScopeKind::DictComp
                    } else {
                        ScopeKind::SetComp
                    };
                    return self.comprehension(heap, inside, kind);
                }
                let rest = node::child(heap, tail, 0)?;
                let len = 1 + list_len(heap, rest, Rule::DictorsetmakerList2)?;
                if dict {
                    self.emit.build(heap, opcode::BUILD_MAP, len)?;
                }
                self.compile(heap, first)?;
                if dict {
                    self.then(heap, Task::StoreMap, 0)?;
                }
                self.push(heap, Task::BraceEach, inside, 0, usize::from(dict))?;
                if !dict {
                    let op = usize::from(opcode::BUILD_SET);
                    self.push(heap, Task::Build, Value::NULL, op, len)?;
                }
                Ok(())
            }
            // A set of one element.
            _ => {
                self.compile(heap, inside)?;
                let op = usize::from(opcode::BUILD_SET);
                self.push(heap, Task::Build, Value::NULL, op, 1)
            }
        }
    }

    /// The elements of a dictionary or set after the first, from `at` on.
    pub(super) fn brace_each(
        &mut self,
        heap: &mut Heap<'_>,
        maker: Value,
        at: usize,
        dict: bool,
    ) -> Result<(), Stop> {
        let tail = node::child(heap, maker, 1)?;
        let rest = node::child(heap, tail, 0)?;
        if at >= list_len(heap, rest, Rule::DictorsetmakerList2)? {
            return Ok(());
        }
        let item = list_item(heap, rest, Rule::DictorsetmakerList2, at)?;
        let pair = node::rule_of(heap, item)? == Some(Rule::DictorsetmakerItem);
        self.compile(heap, item)?;
        match (dict, pair) {
            (true, true) => self.then(heap, Task::StoreMap, 0)?,
            (true, false) => return self.fail_at(heap, maker, CompileError::ExpectedPair),
            (false, true) => return self.fail_at(heap, maker, CompileError::ExpectedValue),
            (false, false) => {}
        }
        self.push(heap, Task::BraceEach, maker, at + 1, usize::from(dict))
    }

    /// `compile_dictorsetmaker_item`: the value, then the key.
    pub(super) fn pair(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.compile(heap, node::child(heap, value, 1)?)?;
        self.compile(heap, node::child(heap, value, 0)?)
    }

    /// `compile_subscript`: a slice.
    pub(super) fn slice(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let rest = if node::branch(heap, value)?.rule == Rule::Subscript2 {
            self.compile(heap, node::child(heap, value, 0)?)?;
            node::child(heap, value, 1)?
        } else {
            self.then(heap, Task::LoadNone, 0)?;
            value
        };
        let stop = node::child(heap, rest, 0)?;
        let mut parts = 2;
        match node::rule_of(heap, stop)? {
            Some(Rule::Subscript3c) => {
                self.then(heap, Task::LoadNone, 0)?;
                let step = node::child(heap, stop, 0)?;
                if !step.is_null() {
                    self.compile(heap, step)?;
                    parts = 3;
                }
            }
            Some(Rule::Subscript3d) => {
                self.compile(heap, node::child(heap, stop, 0)?)?;
                let step = node::child(heap, node::child(heap, stop, 1)?, 0)?;
                if !step.is_null() {
                    self.compile(heap, step)?;
                    parts = 3;
                }
            }
            _ if stop.is_null() => self.then(heap, Task::LoadNone, 0)?,
            _ => self.compile(heap, stop)?,
        }
        let op = usize::from(opcode::BUILD_SLICE);
        self.push(heap, Task::Build, Value::NULL, op, parts)
    }
}

/// Whether the object of a constant is written as a name.
pub(super) fn is_name(heap: &Heap<'_>, object: Value, limit: usize) -> Result<bool, Fault> {
    Ok(match object.class() {
        Class::Name(_) => true,
        Class::Ref(_) => heap.kind(object)? == Kind::Str && heap.bytes(object)?.len() <= limit,
        _ => false,
    })
}
