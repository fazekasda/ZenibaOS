//! The stepped operations: multiplication, division and powers.
//!
//! [`mul`] and the others return the result at once for small operands, and a
//! [`Job`] else. A job makes all its blocks when it starts, so only the start
//! can end in `NoSpace`, and then nothing has happened. A step does a bounded
//! piece and changes those blocks, so the caller keeps the job's new state,
//! with [`Job::save`], before it does anything that can fail.

use super::engine::{Division, Phase, Product};
use super::linear::{add_signed, shift_left, subtract_magnitudes};
use super::{
    CHUNK, Failure, IntError, Num, add, alloc, compare_magnitudes, copy, finish, from_i64,
    magnitude_bits, trimmed, write,
};
use crate::heap::{Heap, MAX_WORDS};
use crate::{Fault, Value};

/// The slots that hold the state of a job.
pub const SLOTS: usize = 29;

// The blocks of the operations. Results end in the first two.
const OUT: usize = 0;
const QUOTIENT: usize = 0;
const DIVIDEND: usize = 1;
const DIVISOR: usize = 2;
const REMAINDER: usize = 3;
const ACC: usize = 0;
const TMP: usize = 1;
const MOD_QUOTIENT: usize = 2;
const MOD_DIVIDEND: usize = 3;
const MOD_DIVISOR: usize = 4;
/// The base reduced by the modulus.
const BASE: usize = 5;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Op {
    Mul,
    Floor,
    Mod,
    DivMod,
    Pow,
    PowMod,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Stage {
    Multiply,
    Divide,
    Square,
    Times,
    /// Make what is to be reduced by the modulus ready.
    Load,
    Reduce,
    Done,
}

/// What a reduction by the modulus was for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum After {
    Base,
    Square,
    Times,
}

const OPS: [Op; 6] = [Op::Mul, Op::Floor, Op::Mod, Op::DivMod, Op::Pow, Op::PowMod];
const STAGES: [Stage; 7] = [
    Stage::Multiply,
    Stage::Divide,
    Stage::Square,
    Stage::Times,
    Stage::Load,
    Stage::Reduce,
    Stage::Done,
];
const AFTERS: [After; 3] = [After::Base, After::Square, After::Times];
const PHASES: [Phase; 5] = [
    Phase::Short,
    Phase::Estimate,
    Phase::Subtract,
    Phase::AddBack,
    Phase::Done,
];

/// The result of an operation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Output {
    One(Value),
    /// Quotient and remainder, of [`divmod`].
    Two(Value, Value),
}

/// How an operation began.
#[derive(Clone, Copy, Debug)]
pub enum Start {
    Done(Output),
    Job(Job),
}

/// An operation under way.
#[derive(Clone, Copy, Debug)]
pub struct Job {
    op: Op,
    stage: Stage,
    after: After,
    /// The operands. The third is the modulus.
    a: Value,
    b: Value,
    m: Value,
    blocks: [Value; 6],
    /// Digits of `ACC`, of `BASE` and of what a reduction takes from `TMP`.
    acc_len: usize,
    base_len: usize,
    source_len: usize,
    /// Bits of the exponent that are left.
    remaining: usize,
    product: Product,
    division: Division,
}

impl Job {
    fn new(op: Op, stage: Stage, a: Value, b: Value) -> Self {
        Self {
            op,
            stage,
            after: After::Base,
            a,
            b,
            m: Value::NULL,
            blocks: [Value::NULL; 6],
            acc_len: 0,
            base_len: 0,
            source_len: 0,
            remaining: 0,
            product: Product::default(),
            division: Division::default(),
        }
    }

    fn block(&self, which: usize) -> Result<Value, Fault> {
        self.blocks.get(which).copied().ok_or(Fault::Corrupt)
    }

    fn set_block(&mut self, which: usize, block: Value) -> Result<(), Fault> {
        *self.blocks.get_mut(which).ok_or(Fault::Corrupt)? = block;
        Ok(())
    }

    /// Does about `budget` digit operations, at least a few, takes what it did
    /// off `budget`, down to 0, and returns the result once it is there. It
    /// allocates nothing. After it has returned the result it returns the same
    /// again.
    pub fn step(
        &mut self,
        heap: &mut Heap<'_>,
        budget: &mut usize,
    ) -> Result<Option<Output>, Fault> {
        loop {
            match self.stage {
                Stage::Done => return self.output().map(Some),
                Stage::Multiply => {
                    let (a, b) = (Num::of(heap, self.a)?, Num::of(heap, self.b)?);
                    let out = self.block(OUT)?;
                    if !self.product.step(heap, &a, &b, out, budget)? {
                        return Ok(None);
                    }
                    let value = finish(heap, out, a.len + b.len, a.neg != b.neg)?;
                    self.done(value, Value::NULL);
                }
                Stage::Divide => {
                    let n = Num::of(heap, self.b)?.len;
                    let u = self.block(DIVIDEND)?;
                    let v = self.block(DIVISOR)?;
                    let q = self.block(QUOTIENT)?;
                    if !self.division.step(heap, u, v, q, n, budget)? {
                        return Ok(None);
                    }
                    *budget = budget.saturating_sub(self.division.len);
                    self.signs(heap)?;
                }
                Stage::Square | Stage::Times => {
                    let acc = Num::buffer(self.block(ACC)?, self.acc_len);
                    let factor = match (self.stage, self.op) {
                        (Stage::Square, _) => acc,
                        (_, Op::PowMod) => Num::buffer(self.block(BASE)?, self.base_len),
                        _ => Num::of(heap, self.a)?,
                    };
                    let tmp = self.block(TMP)?;
                    if !self.product.step(heap, &acc, &factor, tmp, budget)? {
                        return Ok(None);
                    }
                    self.multiplied(heap, &acc, &factor)?;
                }
                Stage::Load => self.load_dividend(heap, budget)?,
                Stage::Reduce => {
                    let n = Num::of(heap, self.m)?.len;
                    let u = self.block(MOD_DIVIDEND)?;
                    let v = self.block(MOD_DIVISOR)?;
                    let q = self.block(MOD_QUOTIENT)?;
                    if !self.division.step(heap, u, v, q, n, budget)? {
                        return Ok(None);
                    }
                    let shift = normalising_shift(heap, &Num::of(heap, self.m)?)?;
                    let (dest, _) = self.reduced_into()?;
                    remainder(heap, u, n, shift, dest)?;
                    let len = trimmed(heap, dest, n)?;
                    *budget = budget.saturating_sub(n);
                    self.reduced(heap, len)?;
                }
            }
            // A change of stage counts too: with a value of 0 it is all that
            // happens, once for every bit of an exponent.
            *budget = budget.saturating_sub(1);
            if *budget == 0 {
                return Ok(None);
            }
        }
    }

    fn output(&self) -> Result<Output, Fault> {
        let (first, second) = (self.block(0)?, self.block(1)?);
        Ok(match self.op {
            Op::Mod => Output::One(second),
            Op::DivMod => Output::Two(first, second),
            _ => Output::One(first),
        })
    }

    fn done(&mut self, first: Value, second: Value) {
        self.blocks = [
            first,
            second,
            Value::NULL,
            Value::NULL,
            Value::NULL,
            Value::NULL,
        ];
        self.stage = Stage::Done;
    }

    /// Turns the quotient and remainder of the magnitudes into those of the
    /// signed numbers, rounding towards minus infinity.
    fn signs(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        let (a, b) = (Num::of(heap, self.a)?, Num::of(heap, self.b)?);
        let q = self.block(QUOTIENT)?;
        let u = self.block(DIVIDEND)?;
        let r = self.block(REMAINDER)?;
        let n = b.len;
        remainder(heap, u, n, normalising_shift(heap, &b)?, r)?;
        let negative = a.neg != b.neg;
        let q_len = a.len.checked_sub(n).ok_or(Fault::Corrupt)? + 2;
        let mut r_len = trimmed(heap, r, n)?;
        if negative && r_len != 0 {
            let digits = heap.raw_mut(q)?;
            for digit in digits.iter_mut() {
                *digit = digit.wrapping_add(1);
                if *digit != 0 {
                    break;
                }
            }
            subtract_magnitudes(heap, &b, &Num::buffer(r, r_len), r)?;
            r_len = n;
        }
        let quotient = finish(heap, q, q_len, negative)?;
        // A remainder has the sign of the divisor.
        let rest = finish(heap, r, r_len, b.neg)?;
        self.done(quotient, rest);
        Ok(())
    }

    /// Where a reduction by the modulus goes, and what is reduced.
    fn reduced_into(&self) -> Result<(Value, Value), Fault> {
        Ok(match self.after {
            After::Base => (self.block(BASE)?, self.a),
            After::Square | After::Times => (self.block(ACC)?, self.block(TMP)?),
        })
    }

    /// After a product in `TMP`.
    fn multiplied(&mut self, heap: &mut Heap<'_>, a: &Num, b: &Num) -> Result<(), Fault> {
        let len = if a.len == 0 || b.len == 0 {
            0
        } else {
            a.len + b.len
        };
        let len = trimmed(heap, self.block(TMP)?, len)?;
        let after = match self.stage {
            Stage::Square => After::Square,
            _ => After::Times,
        };
        self.product = Product::default();
        if self.op == Op::PowMod {
            self.after = after;
            self.source_len = len;
            self.stage = Stage::Load;
            return Ok(());
        }
        self.blocks.swap(ACC, TMP);
        self.acc_len = len;
        self.after_power_product(heap, after)
    }

    fn load_dividend(&mut self, heap: &mut Heap<'_>, budget: &mut usize) -> Result<(), Fault> {
        let modulus = Num::of(heap, self.m)?;
        let (dest, source) = self.reduced_into()?;
        let source = match self.after {
            After::Base => Num::of(heap, source)?,
            _ => Num::buffer(source, self.source_len),
        };
        *budget = budget.saturating_sub(source.len);
        if source.len < modulus.len {
            copy(heap, &source, dest)?;
            return self.reduced(heap, source.len);
        }
        let shift = normalising_shift(heap, &modulus)?;
        shift_left(heap, &source, shift, self.block(MOD_DIVIDEND)?)?;
        self.division = Division::new(source.len, modulus.len);
        self.stage = Stage::Reduce;
        Ok(())
    }

    /// After a reduction, whose result has `len` digits.
    fn reduced(&mut self, heap: &mut Heap<'_>, len: usize) -> Result<(), Fault> {
        match self.after {
            After::Base => {
                self.base_len = len;
                self.acc_len = len;
                let base = Num::buffer(self.block(BASE)?, len);
                copy(heap, &base, self.block(ACC)?)?;
                self.next_bit(heap)
            }
            after => {
                self.acc_len = len;
                self.after_power_product(heap, after)
            }
        }
    }

    fn after_power_product(&mut self, heap: &mut Heap<'_>, after: After) -> Result<(), Fault> {
        if after == After::Square {
            let exponent = Num::of(heap, self.b)?;
            let bit = self.remaining.checked_sub(1).ok_or(Fault::Corrupt)?;
            if exponent.digit(heap, bit / 32)? & (1 << (bit % 32)) != 0 {
                self.stage = Stage::Times;
                return Ok(());
            }
        }
        self.remaining = self.remaining.checked_sub(1).ok_or(Fault::Corrupt)?;
        self.next_bit(heap)
    }

    fn next_bit(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        if self.remaining != 0 {
            self.stage = Stage::Square;
            return Ok(());
        }
        let base = Num::of(heap, self.a)?;
        let exponent = Num::of(heap, self.b)?;
        // Whether the power of a base below 0 is below 0.
        let flips = base.neg && exponent.digit(heap, 0)? & 1 != 0;
        let acc = self.block(ACC)?;
        let value = if self.op == Op::PowMod {
            let modulus = Num::of(heap, self.m)?;
            let mut len = self.acc_len;
            // `-r mod |m|`, and then the result takes the sign of `m`.
            for turn in [flips, modulus.neg] {
                if turn && len != 0 {
                    subtract_magnitudes(heap, &modulus, &Num::buffer(acc, len), acc)?;
                    len = trimmed(heap, acc, modulus.len)?;
                }
            }
            finish(heap, acc, len, modulus.neg)?
        } else {
            finish(heap, acc, self.acc_len, flips)?
        };
        self.done(value, Value::NULL);
        Ok(())
    }

    pub fn save(&self) -> Result<[Value; SLOTS], Fault> {
        let number = |n: usize| {
            i32::try_from(n)
                .ok()
                .and_then(Value::int)
                .ok_or(Fault::Corrupt)
        };
        let low = |n: u32| number((n & 0xffff) as usize);
        let high = |n: u32| number((n >> 16) as usize);
        let [b0, b1, b2, b3, b4, b5] = self.blocks;
        let Product {
            i,
            j,
            zeroed,
            carry,
        } = self.product;
        let division = self.division;
        Ok([
            number(self.op as usize)?,
            number(self.stage as usize)?,
            number(self.after as usize)?,
            self.a,
            self.b,
            self.m,
            b0,
            b1,
            b2,
            b3,
            b4,
            b5,
            number(self.acc_len)?,
            number(self.base_len)?,
            number(self.source_len)?,
            number(self.remaining)?,
            number(i)?,
            number(j)?,
            number(zeroed)?,
            low(carry)?,
            high(carry)?,
            number(division.len)?,
            number(division.j)?,
            number(division.k)?,
            number(division.phase as usize)?,
            low(division.carry)?,
            high(division.carry)?,
            low(division.qhat)?,
            high(division.qhat)?,
        ])
    }

    /// The job of the slots that [`Self::save`] gave.
    pub fn load(slots: &[Value; SLOTS]) -> Result<Self, Fault> {
        let number = |value: Value| {
            value
                .as_int()
                .and_then(|n| usize::try_from(n).ok())
                .ok_or(Fault::Corrupt)
        };
        let word = |low: Value, high: Value| -> Result<u32, Fault> {
            Ok((number(low)? as u32) | ((number(high)? as u32) << 16))
        };
        let [
            op,
            stage,
            after,
            a,
            b,
            m,
            b0,
            b1,
            b2,
            b3,
            b4,
            b5,
            acc_len,
            base_len,
            source_len,
            remaining,
            i,
            j,
            zeroed,
            carry_low,
            carry_high,
            len,
            digit,
            k,
            phase,
            borrow_low,
            borrow_high,
            qhat_low,
            qhat_high,
        ] = *slots;
        Ok(Self {
            op: *OPS.get(number(op)?).ok_or(Fault::Corrupt)?,
            stage: *STAGES.get(number(stage)?).ok_or(Fault::Corrupt)?,
            after: *AFTERS.get(number(after)?).ok_or(Fault::Corrupt)?,
            a,
            b,
            m,
            blocks: [b0, b1, b2, b3, b4, b5],
            acc_len: number(acc_len)?,
            base_len: number(base_len)?,
            source_len: number(source_len)?,
            remaining: number(remaining)?,
            product: Product {
                i: number(i)?,
                j: number(j)?,
                zeroed: number(zeroed)?,
                carry: word(carry_low, carry_high)?,
            },
            division: Division {
                len: number(len)?,
                j: number(digit)?,
                k: number(k)?,
                phase: *PHASES.get(number(phase)?).ok_or(Fault::Corrupt)?,
                carry: word(borrow_low, borrow_high)?,
                qhat: word(qhat_low, qhat_high)?,
            },
        })
    }
}

/// The shift that sets the top bit of a divisor of two digits or more.
fn normalising_shift(heap: &Heap<'_>, divisor: &Num) -> Result<u32, Fault> {
    Ok(match divisor.len {
        0 | 1 => 0,
        len => divisor.digit(heap, len - 1)?.leading_zeros(),
    })
}

/// The first `n` digits of `u`, shifted right by `shift`, into `out`. The
/// digit of `u` above them is 0.
fn remainder(heap: &mut Heap<'_>, u: Value, n: usize, shift: u32, out: Value) -> Result<(), Fault> {
    let from = Num::buffer(u, n);
    let mut digits = [0; CHUNK + 1];
    let mut at = 0;
    while at < n {
        let count = CHUNK.min(n - at);
        from.read(heap, at, &mut digits)?;
        let mut result = [0; CHUNK];
        for (result, pair) in result.iter_mut().zip(digits.windows(2)) {
            let &[digit, above] = pair else {
                return Err(Fault::Corrupt);
            };
            *result = if shift == 0 {
                digit
            } else {
                (digit >> shift) | (above << (32 - shift))
            };
        }
        write(heap, out, at, result.get(..count).ok_or(Fault::Corrupt)?)?;
        at += count;
    }
    Ok(())
}

/// `a * b`.
pub fn mul(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Start, Failure> {
    if let (Some(x), Some(y)) = (a.as_int(), b.as_int()) {
        let product = from_i64(heap, i64::from(x) * i64::from(y))?;
        return Ok(Start::Done(Output::One(product)));
    }
    let (mut x, mut y) = (Num::of(heap, a)?, Num::of(heap, b)?);
    if x.len == 0 || y.len == 0 {
        return Ok(Start::Done(Output::One(int(0)?)));
    }
    // The shorter operand gives the rows.
    if x.len > y.len {
        core::mem::swap(&mut x, &mut y);
    }
    let mut job = Job::new(Op::Mul, Stage::Multiply, x.value, y.value);
    job.set_block(OUT, alloc(heap, x.len + y.len)?)?;
    Ok(Start::Job(job))
}

fn int(n: i32) -> Result<Value, Fault> {
    Value::int(n).ok_or(Fault::Corrupt)
}

fn division(heap: &mut Heap<'_>, op: Op, a: Value, b: Value) -> Result<Start, Failure> {
    let (x, y) = (Num::of(heap, a)?, Num::of(heap, b)?);
    if y.len == 0 {
        return Err(IntError::ZeroDivision.into());
    }
    let done = |quotient, rest| {
        Start::Done(match op {
            Op::Mod => Output::One(rest),
            Op::DivMod => Output::Two(quotient, rest),
            _ => Output::One(quotient),
        })
    };
    if let (Some(a), Some(b)) = (x.value.as_int(), y.value.as_int()) {
        let (a, b) = (i64::from(a), i64::from(b));
        let quotient = a / b - i64::from(a % b != 0 && (a < 0) != (b < 0));
        let rest = a - quotient * b;
        let quotient = from_i64(heap, quotient)?;
        return Ok(done(quotient, from_i64(heap, rest)?));
    }
    if compare_magnitudes(heap, &x, &y)?.is_lt() {
        if x.len == 0 || x.neg == y.neg {
            return Ok(done(int(0)?, x.value));
        }
        let rest = if op == Op::Floor {
            Value::NULL
        } else {
            add_signed(heap, &x, &y, y.neg)?
        };
        return Ok(done(int(-1)?, rest));
    }
    let (len, n) = (x.len, y.len);
    let mut job = Job::new(op, Stage::Divide, x.value, y.value);
    // One digit more for the rounding down.
    let q = alloc(heap, len - n + 2)?;
    let u = alloc(heap, len + 1)?;
    let v = alloc(heap, n + 1)?;
    let r = alloc(heap, n)?;
    let shift = normalising_shift(heap, &y)?;
    write(heap, q, len - n + 1, &[0])?;
    shift_left(heap, &x, shift, u)?;
    shift_left(heap, &y, shift, v)?;
    job.set_block(QUOTIENT, q)?;
    job.set_block(DIVIDEND, u)?;
    job.set_block(DIVISOR, v)?;
    job.set_block(REMAINDER, r)?;
    job.division = Division::new(len, n);
    Ok(Start::Job(job))
}

/// `a // b`.
pub fn floor_div(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Start, Failure> {
    division(heap, Op::Floor, a, b)
}

/// `a % b`, which has the sign of `b`.
pub fn modulo(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Start, Failure> {
    division(heap, Op::Mod, a, b)
}

pub fn divmod(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Start, Failure> {
    division(heap, Op::DivMod, a, b)
}

/// `a ** b` for `b >= 0`. A result that no arena holds is `NoSpace` before any
/// work.
pub fn pow(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Start, Failure> {
    let (base, exponent) = (Num::of(heap, a)?, Num::of(heap, b)?);
    if exponent.neg {
        return Err(IntError::NegativePower.into());
    }
    let done = |value| Ok(Start::Done(Output::One(value)));
    if exponent.len == 0 {
        return done(int(1)?);
    }
    if base.len == 0 {
        return done(int(0)?);
    }
    let odd = exponent.digit(heap, 0)? & 1 != 0;
    let negative = base.neg && odd;
    let bits = magnitude_bits(heap, &base)?;
    if bits == 1 {
        return done(int(if negative { -1 } else { 1 })?);
    }
    if exponent.len > 1 {
        return Err(Fault::NoSpace.into());
    }
    let exponent_digit = exponent.digit(heap, 0)?;
    if exponent_digit == 1 {
        return done(base.value);
    }
    let too_large = |bits: u64| bits / 32 + 3 > MAX_WORDS as u64;
    if is_power_of_two(heap, &base)? {
        // A shift, with no multiplication at all.
        let count = u64::from(bits - 1) * u64::from(exponent_digit);
        if too_large(count) {
            return Err(Fault::NoSpace.into());
        }
        let count = count as u32;
        let len = (count / 32) as usize + 2;
        let out = alloc(heap, len)?;
        shift_left(heap, &Num::of(heap, Value::TRUE)?, count, out)?;
        return done(finish(heap, out, len, negative)?);
    }
    // An upper bound of the bits of the result.
    let bound = u64::from(bits) * u64::from(exponent_digit);
    if too_large(bound) {
        return Err(Fault::NoSpace.into());
    }
    // Room for a product of two parts of the result, which can have one digit
    // more than the result.
    let room = (bound / 32) as usize + 3;
    let mut job = Job::new(Op::Pow, Stage::Square, base.value, exponent.value);
    let acc = alloc(heap, room)?;
    job.set_block(TMP, alloc(heap, room)?)?;
    copy(heap, &base, acc)?;
    job.set_block(ACC, acc)?;
    job.acc_len = base.len;
    job.remaining = (31 - exponent_digit.leading_zeros()) as usize;
    Ok(Start::Job(job))
}

fn is_power_of_two(heap: &Heap<'_>, n: &Num) -> Result<bool, Fault> {
    let Some(top) = n.len.checked_sub(1) else {
        return Ok(false);
    };
    for at in 0..top {
        if n.digit(heap, at)? != 0 {
            return Ok(false);
        }
    }
    Ok(n.digit(heap, top)?.is_power_of_two())
}

/// `pow(a, e, m)`, with the results of `mpz_pow3_inpl`: an exponent below 0
/// gives 0.
pub fn pow_mod(heap: &mut Heap<'_>, a: Value, e: Value, m: Value) -> Result<Start, Failure> {
    let modulus = Num::of(heap, m)?;
    if modulus.len == 0 {
        return Err(IntError::ZeroModulus.into());
    }
    let (base, exponent) = (Num::of(heap, a)?, Num::of(heap, e)?);
    let done = |value| Ok(Start::Done(Output::One(value)));
    if exponent.neg || magnitude_bits(heap, &modulus)? == 1 {
        return done(int(0)?);
    }
    if exponent.len == 0 {
        // 1 modulo `m`, where `|m| > 1`.
        return done(if modulus.neg {
            add(heap, int(1)?, modulus.value)?
        } else {
            int(1)?
        });
    }
    if base.len == 0 {
        return done(int(0)?);
    }
    let n = modulus.len;
    let dividend = base.len.max(2 * n);
    let mut job = Job::new(Op::PowMod, Stage::Load, base.value, exponent.value);
    job.m = modulus.value;
    job.set_block(ACC, alloc(heap, n)?)?;
    job.set_block(TMP, alloc(heap, 2 * n)?)?;
    job.set_block(MOD_QUOTIENT, alloc(heap, dividend + 2)?)?;
    job.set_block(MOD_DIVIDEND, alloc(heap, dividend + 1)?)?;
    let v = alloc(heap, n + 1)?;
    job.set_block(BASE, alloc(heap, n)?)?;
    let shift = normalising_shift(heap, &modulus)?;
    shift_left(heap, &modulus, shift, v)?;
    job.set_block(MOD_DIVISOR, v)?;
    job.remaining = magnitude_bits(heap, &exponent)? as usize - 1;
    Ok(Start::Job(job))
}
