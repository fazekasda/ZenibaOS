//! What MicroPython computes while it parses (`MICROPY_COMP_CONST_FOLDING`,
//! `MICROPY_COMP_CONST_TUPLE` and `MICROPY_COMP_CONST`), after a rule has
//! matched: `and`, `or` and `not` of constants, integer and float arithmetic,
//! tuples of constants and `name = const(value)`.
//!
//! An integer result that would be larger than [`MAX_FOLD_BITS`] is not folded,
//! so no step computes a huge number. The program computes it when it runs. The
//! constants of modules, such as `errno.ENOENT`, are not folded, because no
//! module of this VM has them yet.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parse.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use super::state::{Phase, State};
use super::{ParseError, Stop, charge};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::{Heap, Kind};
use crate::int::{self, Budget, Failure, Output, Start};
use crate::string::str_bytes;
use crate::{Class, Constant, Fault, Value, dict, float};

/// The most bits of an integer that is folded, and of its operands.
pub const MAX_FOLD_BITS: u32 = 4096;

impl State {
    /// `and`, `or` and `not`. It allocates nothing.
    pub(super) fn logical(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        let count = self.reduce_count;
        let start = self.result_top.checked_sub(count).ok_or(Fault::Corrupt)?;
        self.phase = Phase::Node;
        charge(fuel, count);
        if self.reduce_rule == Rule::NotTest2 {
            if let Some(truth) = truth_of(heap, self.result(heap, 0)?)? {
                let kind = if truth {
                    TokenKind::KwFalse
                } else {
                    TokenKind::KwTrue
                };
                self.set_result(heap, start, node::token(kind))?;
                self.phase = Phase::Grammar;
            }
            return Ok(());
        }
        // Constants that do not decide the result are dropped, and what is
        // behind one that does.
        let decides = self.reduce_rule == Rule::OrTest;
        let mut kept = start;
        for at in start..self.result_top {
            let value = heap.values(self.results)?.get(at).ok_or(Fault::Corrupt)?;
            self.set_result(heap, kept, value)?;
            if at + 1 == self.result_top {
                break;
            }
            match truth_of(heap, value)? {
                Some(truth) if truth == decides => break,
                Some(_) => {}
                None => kept += 1,
            }
        }
        self.result_top = kept + 1;
        self.reduce_count = self.result_top - start;
        if self.reduce_count == 1 {
            self.phase = Phase::Grammar;
        }
        Ok(())
    }

    fn set_result(&self, heap: &mut Heap<'_>, at: usize, value: Value) -> Result<(), Fault> {
        if heap.values_mut(self.results)?.set(at, value) {
            Ok(())
        } else {
            Err(Fault::Corrupt)
        }
    }

    /// One operator of a chain of integers. The first piece has `fold_index`
    /// 0, and when the last operand is taken the chain is one node.
    pub(super) fn arithmetic(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        let count = self.reduce_count;
        let start = self.result_top.checked_sub(count).ok_or(Fault::Corrupt)?;
        let at = |index: usize| count - 1 - index;
        let rule = self.reduce_rule;
        if rule == Rule::Factor2 {
            let Some(operand) = number_of(heap, self.result(heap, 0)?)? else {
                return self.not_folded();
            };
            let Node::Token(op) = node::node(heap, self.result(heap, 1)?)? else {
                return Err(Fault::Corrupt.into());
            };
            self.fold_acc = match unary(heap, op, operand)? {
                Some(value) => value,
                None => return self.not_folded(),
            };
            return self.folded(heap, start);
        }
        // The operators of these are between the operands, the others are
        // the rule.
        let step = match rule {
            Rule::ShiftExpr | Rule::ArithExpr | Rule::Term => 2,
            _ => 1,
        };
        if self.fold_index == 0 {
            let Some(first) = number_of(heap, self.result(heap, at(0))?)? else {
                return self.not_folded();
            };
            self.fold_acc = first;
            self.fold_index = step;
            return Ok(());
        }
        if self.fold_index >= count {
            return self.folded(heap, start);
        }
        let op = match rule {
            Rule::Expr => TokenKind::OpPipe,
            Rule::XorExpr => TokenKind::OpCaret,
            Rule::AndExpr => TokenKind::OpAmpersand,
            Rule::Power => TokenKind::OpDblStar,
            _ => match node::node(heap, self.result(heap, at(self.fold_index - 1))?)? {
                Node::Token(op) => op,
                _ => return Err(Fault::Corrupt.into()),
            },
        };
        let Some(right) = number_of(heap, self.result(heap, at(self.fold_index))?)? else {
            return self.not_folded();
        };
        // Multiplying costs the product of the lengths, in words.
        let words = |n| -> Result<usize, Fault> {
            if float::is_float(heap, n)? {
                return Ok(1);
            }
            Ok(int::bit_length(heap, n)?.min(MAX_FOLD_BITS) as usize / 32 + 1)
        };
        charge(fuel, words(self.fold_acc)? * words(right)?);
        match binary(heap, op, self.fold_acc, right)? {
            Some(value) => {
                self.fold_acc = value;
                self.fold_index += step;
                Ok(())
            }
            None => self.not_folded(),
        }
    }

    fn not_folded(&mut self) -> Result<(), Stop> {
        self.fold_acc = Value::NULL;
        self.fold_index = 0;
        self.phase = Phase::Node;
        Ok(())
    }

    /// Replaces the operands by the number in `fold_acc`.
    fn folded(&mut self, heap: &mut Heap<'_>, start: usize) -> Result<(), Stop> {
        let value = self.fold_acc;
        // MicroPython gives these nodes no line.
        let leaf = if value.as_int().is_some() {
            value
        } else {
            node::object(heap, value, 0)?
        };
        self.result_top = start;
        self.push_result(heap, leaf)?;
        self.fold_acc = Value::NULL;
        self.fold_index = 0;
        self.phase = Phase::Grammar;
        Ok(())
    }

    /// A tuple of constants is made at once.
    pub(super) fn tuple(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        let below = |from_top: usize| -> Result<bool, Fault> {
            let at = self
                .rule_top
                .checked_sub(from_top + 1)
                .ok_or(Fault::Corrupt)?;
            Ok(self.rule_at(heap, at)?.0 == Rule::AtomParen)
        };
        let wanted = match self.reduce_rule {
            // `(a,)`.
            Rule::TestlistComp => below(0)?,
            // `(a, b)`, where the two rules above are not needed any more.
            Rule::TestlistComp3c => below(2)?,
            Rule::TestlistStarExpr | Rule::Testlist | Rule::Subscriptlist => true,
            _ => false,
        };
        self.phase = Phase::Node;
        if !wanted {
            return Ok(());
        }
        let count = self.reduce_count;
        let start = self.result_top.checked_sub(count).ok_or(Fault::Corrupt)?;
        charge(fuel, count);
        for from_top in 0..count {
            if object_of(heap, self.result(heap, from_top)?)?.is_none() {
                return Ok(());
            }
        }
        let tuple = heap.alloc(Kind::Tuple, count)?;
        for index in 0..count {
            let value = heap.values(self.results)?.get(start + index);
            let object = object_of(heap, value.ok_or(Fault::Corrupt)?)?;
            let object = object.ok_or(Fault::Corrupt)?;
            if !heap.values_mut(tuple)?.set(index, object) {
                return Err(Fault::Corrupt.into());
            }
        }
        let branch = node::object(heap, tuple, self.reduce_line)?;
        if self.reduce_rule == Rule::TestlistComp3c {
            self.rule_top = self.rule_top.checked_sub(2).ok_or(Fault::Corrupt)?;
        }
        self.result_top = start;
        self.push_result(heap, branch)?;
        self.phase = Phase::Grammar;
        Ok(())
    }

    /// `name = const(value)`, which also puts the value in place of the call
    /// and of later uses of the name. A name that starts with `_` gets no store
    /// at all.
    pub(super) fn define_const(&mut self, heap: &mut Heap<'_>, fuel: &mut u32) -> Result<(), Stop> {
        self.phase = Phase::Node;
        let right = self.result(heap, 0)?;
        let mut call = match node::node(heap, right)? {
            Node::Null => return Ok(()),
            Node::Branch(branch) => match branch.rule {
                Rule::ExprStmtAugassign | Rule::ExprStmtAssignList => return Ok(()),
                _ => right,
            },
            _ => return Ok(()),
        };
        let Node::Name(name) = node::node(heap, self.result(heap, 1)?)? else {
            return Ok(());
        };
        if node::rule_of(heap, call)? == Some(Rule::Annassign) {
            call = node::child(heap, call, 1)?;
        }
        let Node::Branch(branch) = node::node(heap, call)? else {
            return Ok(());
        };
        if branch.rule != Rule::AtomExprNormal {
            return Ok(());
        }
        let callee = node::child(heap, call, 0)?;
        let arguments = node::child(heap, call, 1)?;
        let is_const =
            matches!(node::node(heap, callee)?, Node::Name(n) if str_bytes(heap, n)? == b"const");
        if !is_const || node::rule_of(heap, arguments)? != Some(Rule::TrailerParen) {
            return Ok(());
        }
        let value = node::child(heap, arguments, 0)?;
        let Some(object) = object_of(heap, value)? else {
            return Err(Stop::FailAt(ParseError::NotConstant, branch.line));
        };
        let private = str_bytes(heap, name)?.first() == Some(&b'_');
        // A large table is rebuilt over several pieces.
        charge(fuel, dict::store_cost(heap, self.consts, name)?);
        if !dict::set_step(heap, self.consts, name, object)? {
            self.phase = Phase::Define;
            return Ok(());
        }
        if private {
            // The statement is `pass`.
            self.result_top = self.result_top.checked_sub(2).ok_or(Fault::Corrupt)?;
            self.reduce_rule = Rule::PassStmt;
            self.reduce_count = 0;
            self.reduce_line = 0;
        } else {
            let top = self.result_top.checked_sub(1).ok_or(Fault::Corrupt)?;
            self.set_result(heap, top, value)?;
        }
        Ok(())
    }
}

/// The object of a node that is a constant.
fn object_of(heap: &Heap<'_>, value: Value) -> Result<Option<Value>, Fault> {
    Ok(match node::node(heap, value)? {
        Node::Int(_) => Some(value),
        Node::Token(TokenKind::KwNone) => Some(Value::NONE),
        Node::Token(TokenKind::KwFalse) => Some(Value::FALSE),
        Node::Token(TokenKind::KwTrue) => Some(Value::TRUE),
        Node::Token(TokenKind::Ellipsis) => Some(Value::ELLIPSIS),
        Node::Branch(branch) if branch.rule == Rule::ConstObject => {
            Some(node::child(heap, value, 0)?)
        }
        Node::Branch(branch)
            if branch.rule == Rule::AtomParen && node::child(heap, value, 0)?.is_null() =>
        {
            Some(Value::EMPTY_TUPLE)
        }
        _ => None,
    })
}

/// The integer or float of a node that is one.
fn number_of(heap: &Heap<'_>, value: Value) -> Result<Option<Value>, Fault> {
    match object_of(heap, value)? {
        Some(object) if int::is_int(heap, object)? || float::is_float(heap, object)? => {
            Ok(Some(object))
        }
        _ => Ok(None),
    }
}

/// Whether a constant node is true, `None` for a node that is no constant.
pub(in crate::compile) fn truth_of(heap: &Heap<'_>, value: Value) -> Result<Option<bool>, Fault> {
    let Some(object) = object_of(heap, value)? else {
        return Ok(None);
    };
    Ok(Some(match object.class() {
        Class::Int(number) => number != 0,
        Class::Constant(Constant::None | Constant::False | Constant::EmptyTuple) => false,
        Class::Constant(_) => true,
        Class::Name(_) => !str_bytes(heap, object)?.is_empty(),
        _ => match heap.kind(object)? {
            Kind::Str | Kind::Bytes => !heap.bytes(object)?.is_empty(),
            Kind::Tuple => !heap.values(object)?.is_empty(),
            Kind::BigInt => true,
            Kind::Float => float::truth(float::get(heap, object)?),
            _ => return Err(Fault::Corrupt),
        },
    }))
}

/// `+x`, `-x` or `~x`, or `None` where it is not folded.
fn unary(heap: &mut Heap<'_>, op: TokenKind, operand: Value) -> Result<Option<Value>, Fault> {
    if float::is_float(heap, operand)? {
        let x = float::get(heap, operand)?;
        return match op {
            TokenKind::OpPlus => Ok(Some(operand)),
            TokenKind::OpMinus => float::new(heap, float::neg(x)).map(Some),
            // A float has no `~`.
            _ => Ok(None),
        };
    }
    if int::bit_length(heap, operand)? > MAX_FOLD_BITS {
        return Ok(None);
    }
    let result = match op {
        TokenKind::OpPlus => operand,
        TokenKind::OpMinus => int::neg(heap, operand)?,
        TokenKind::OpTilde => int::invert(heap, operand)?,
        _ => return Err(Fault::Corrupt),
    };
    limited(heap, Some(result))
}

/// Drops an integer of more than [`MAX_FOLD_BITS`].
fn limited(heap: &Heap<'_>, result: Option<Value>) -> Result<Option<Value>, Fault> {
    Ok(match result {
        Some(value) if int::bit_length(heap, value)? <= MAX_FOLD_BITS => Some(value),
        _ => None,
    })
}

/// `left op right` as floats, or `None` for an operator that floats do not have
/// and for a result that is an exception.
fn float_binary(
    heap: &mut Heap<'_>,
    op: TokenKind,
    left: Value,
    right: Value,
) -> Result<Option<Value>, Fault> {
    let x = float::operand(heap, left)?.ok_or(Fault::Corrupt)?;
    let y = float::operand(heap, right)?.ok_or(Fault::Corrupt)?;
    let result = match op {
        TokenKind::OpPlus => Ok(float::add(x, y)),
        TokenKind::OpMinus => Ok(float::sub(x, y)),
        TokenKind::OpStar => Ok(float::mul(x, y)),
        TokenKind::OpSlash => float::true_div(x, y),
        TokenKind::OpDblSlash => float::floor_div(x, y),
        TokenKind::OpPercent => float::modulo(x, y),
        TokenKind::OpDblStar => float::pow(x, y),
        _ => return Ok(None),
    };
    match result {
        Ok(x) => float::new(heap, x).map(Some),
        Err(_) => Ok(None),
    }
}

/// `left op right`, or `None` where MicroPython does not fold, or where an
/// integer operand or result is larger than [`MAX_FOLD_BITS`]. That limit does
/// not apply to `/` and a negative power, which go through floats.
fn binary(
    heap: &mut Heap<'_>,
    op: TokenKind,
    left: Value,
    right: Value,
) -> Result<Option<Value>, Fault> {
    if float::is_float(heap, left)? || float::is_float(heap, right)? {
        return float_binary(heap, op, left, right);
    }
    let zero = Value::int(0).ok_or(Fault::Corrupt)?;
    // `/` and a negative power of integers give a float.
    if op == TokenKind::OpSlash
        || (op == TokenKind::OpDblStar && int::compare(heap, right, zero)?.is_lt())
    {
        return float_binary(heap, op, left, right);
    }
    let result = integer_binary(heap, op, left, right)?;
    limited(heap, result)
}

/// An operator of integers that gives an integer. It does not start where the
/// result is certain to be too large, so what it computes has at most about
/// twice [`MAX_FOLD_BITS`].
fn integer_binary(
    heap: &mut Heap<'_>,
    op: TokenKind,
    left: Value,
    right: Value,
) -> Result<Option<Value>, Fault> {
    let bits_left = int::bit_length(heap, left)?;
    let bits_right = int::bit_length(heap, right)?;
    if bits_left > MAX_FOLD_BITS || bits_right > MAX_FOLD_BITS {
        return Ok(None);
    }
    let negative = int::compare(heap, right, Value::int(0).ok_or(Fault::Corrupt)?)?.is_lt();
    let fits = |bits: u64| bits <= u64::from(MAX_FOLD_BITS);
    let result = match op {
        TokenKind::OpPipe => int::or(heap, left, right).map_err(Failure::from),
        TokenKind::OpCaret => int::xor(heap, left, right).map_err(Failure::from),
        TokenKind::OpAmpersand => int::and(heap, left, right).map_err(Failure::from),
        TokenKind::OpPlus => int::add(heap, left, right).map_err(Failure::from),
        TokenKind::OpMinus => int::sub(heap, left, right).map_err(Failure::from),
        TokenKind::OpDblLess => {
            let count = int::to_u32(heap, right)?;
            match count {
                // Zero stays zero, however far it goes, but a count beyond an `int`
                // of C raises OverflowError.
                Some(count) if bits_left == 0 && count <= i32::MAX as u32 => return Ok(Some(left)),
                Some(count) if fits(u64::from(bits_left) + u64::from(count)) => {
                    int::shl(heap, left, right)
                }
                _ => return Ok(None),
            }
        }
        TokenKind::OpDblMore if !negative => int::shr(heap, left, right),
        // A product has at least one bit less than its factors together.
        TokenKind::OpStar if fits(u64::from(bits_left + bits_right).saturating_sub(1)) => {
            let job = int::mul(heap, left, right);
            return finish(heap, job);
        }
        TokenKind::OpDblSlash => {
            let job = int::floor_div(heap, left, right);
            return finish(heap, job);
        }
        TokenKind::OpPercent => {
            let job = int::modulo(heap, left, right);
            return finish(heap, job);
        }
        TokenKind::OpDblStar => {
            // Powers of 0, 1 and -1 stay that small.
            let small = bits_left <= 1;
            match int::to_u32(heap, right)? {
                // The least bits that the power can have.
                Some(e) if small || fits(u64::from(bits_left - 1) * u64::from(e) + 1) => {}
                None if small => {}
                _ => return Ok(None),
            }
            let job = int::pow(heap, left, right);
            return finish(heap, job);
        }
        // `@` has no integer meaning.
        _ => return Ok(None),
    };
    match result {
        Ok(value) => Ok(Some(value)),
        Err(Failure::Error(_)) => Ok(None),
        Err(Failure::Fault(fault)) => Err(fault),
    }
}

/// Runs a job to its end, which the size limit keeps short.
fn finish(heap: &mut Heap<'_>, start: Result<Start, Failure>) -> Result<Option<Value>, Fault> {
    let output = match start {
        Ok(Start::Done(output)) => output,
        Ok(Start::Job(mut job)) => loop {
            let mut budget = Budget::new(1 << 16);
            if let Some(output) = job.step(heap, &mut budget)? {
                break output;
            }
        },
        Err(Failure::Error(_)) => return Ok(None),
        Err(Failure::Fault(fault)) => return Err(fault),
    };
    match output {
        Output::One(value) => Ok(Some(value)),
        Output::Two(..) => Err(Fault::Corrupt),
    }
}
