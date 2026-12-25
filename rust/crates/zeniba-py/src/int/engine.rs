//! Long multiplication and long division of magnitudes in blocks, in pieces.
//! Neither allocates. Both change blocks as they go, so their state has to be
//! kept with them after each step.

use super::{CHUNK, Num, write};
use crate::Fault;
use crate::Value;
use crate::heap::Heap;

fn spend(budget: &mut usize, work: usize) {
    *budget = budget.saturating_sub(work);
}

/// `a * b` into the first `a.len + b.len` digits of `out`, row by row.
#[derive(Clone, Copy, Debug, Default)]
pub(super) struct Product {
    /// The digit of `a`, the digit of `b` and the digits of `out` that are 0.
    pub(super) i: usize,
    pub(super) j: usize,
    pub(super) zeroed: usize,
    pub(super) carry: u32,
}

impl Product {
    /// `true` when the product is complete. Without a digit on one side
    /// nothing is written.
    pub(super) fn step(
        &mut self,
        heap: &mut Heap<'_>,
        a: &Num,
        b: &Num,
        out: Value,
        budget: &mut usize,
    ) -> Result<bool, Fault> {
        if a.len == 0 || b.len == 0 {
            return Ok(true);
        }
        // Each row adds to what the rows before it wrote and sets one digit
        // more. So only the digits of the first row start as 0.
        while self.zeroed < b.len {
            let zeros = [0; CHUNK];
            let part = zeros
                .get(..CHUNK.min(b.len - self.zeroed))
                .ok_or(Fault::Corrupt)?;
            write(heap, out, self.zeroed, part)?;
            self.zeroed += part.len();
            spend(budget, part.len());
            if *budget == 0 {
                return Ok(false);
            }
        }
        let (mut digits, mut sum) = ([0; CHUNK], [0; CHUNK]);
        while self.i < a.len {
            let factor = u64::from(a.digit(heap, self.i)?);
            while self.j < b.len {
                let count = CHUNK.min(b.len - self.j);
                let at = self.i + self.j;
                b.read(heap, self.j, &mut digits)?;
                let held = heap.payload(out)?.get(at..at + count);
                let part = sum.get_mut(..count).ok_or(Fault::Corrupt)?;
                part.copy_from_slice(held.ok_or(Fault::Corrupt)?);
                for (sum, &digit) in part.iter_mut().zip(&digits) {
                    // At most 2^64 - 1.
                    let total = factor * u64::from(digit) + u64::from(*sum) + u64::from(self.carry);
                    *sum = total as u32;
                    self.carry = (total >> 32) as u32;
                }
                write(heap, out, at, part)?;
                self.j += count;
                spend(budget, count);
                if *budget == 0 && self.j < b.len {
                    return Ok(false);
                }
            }
            write(heap, out, self.i + b.len, &[self.carry])?;
            self.carry = 0;
            self.j = 0;
            self.i += 1;
            if *budget == 0 && self.i < a.len {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) enum Phase {
    /// Division by one digit.
    Short,
    /// Guess the next digit of the quotient.
    #[default]
    Estimate,
    /// Take the guess times the divisor off.
    Subtract,
    /// The guess was one too large: add the divisor back.
    AddBack,
    Done,
}

/// Algorithm D of Knuth, TAOCP volume 2, 4.3.1, and the division by one digit.
///
/// `u` holds the dividend, shifted left so that the highest digit of the
/// divisor has its top bit set, in one digit more than the dividend has. It
/// ends with the remainder, shifted by as much. `v` holds the divisor, shifted
/// alike. `q` gets the quotient. A divisor of one digit is not shifted.
#[derive(Clone, Copy, Debug, Default)]
pub(super) struct Division {
    /// Digits of the dividend, at least those of the divisor.
    pub(super) len: usize,
    /// The digit of the quotient that is made, or for one digit the number of
    /// digits left.
    pub(super) j: usize,
    pub(super) k: usize,
    pub(super) phase: Phase,
    pub(super) carry: u32,
    pub(super) qhat: u32,
}

impl Division {
    /// Of a dividend of `len` digits by a divisor of `n`, `1 <= n <= len`.
    pub(super) fn new(len: usize, n: usize) -> Self {
        let (j, phase) = if n == 1 {
            (len, Phase::Short)
        } else {
            (len - n, Phase::Estimate)
        };
        Self {
            len,
            j,
            phase,
            ..Self::default()
        }
    }

    /// `true` when `q` and `u` are complete.
    pub(super) fn step(
        &mut self,
        heap: &mut Heap<'_>,
        u: Value,
        v: Value,
        q: Value,
        n: usize,
        budget: &mut usize,
    ) -> Result<bool, Fault> {
        loop {
            match self.phase {
                Phase::Short => self.short(heap, u, v, q, budget)?,
                Phase::Estimate => {
                    self.estimate(heap, u, v, n)?;
                    spend(budget, 4);
                }
                Phase::Subtract => self.subtract(heap, u, v, q, n, budget)?,
                Phase::AddBack => self.add_back(heap, u, v, q, n, budget)?,
                Phase::Done => return Ok(true),
            }
            if *budget == 0 {
                return Ok(self.phase == Phase::Done);
            }
        }
    }

    fn short(
        &mut self,
        heap: &mut Heap<'_>,
        u: Value,
        v: Value,
        q: Value,
        budget: &mut usize,
    ) -> Result<(), Fault> {
        let divisor = u64::from(digit(heap, v, 0)?);
        let count = CHUNK.min(self.j);
        let at = self.j - count;
        let mut digits = [0; CHUNK];
        let part = digits.get_mut(..count).ok_or(Fault::Corrupt)?;
        part.copy_from_slice(heap.payload(u)?.get(at..self.j).ok_or(Fault::Corrupt)?);
        let mut rest = u64::from(self.carry);
        for digit in part.iter_mut().rev() {
            // `rest` is below the divisor, so the quotient fits one digit.
            let current = (rest << 32) | u64::from(*digit);
            let quotient = current.checked_div(divisor).ok_or(Fault::Corrupt)?;
            rest = current - quotient * divisor;
            *digit = quotient as u32;
        }
        write(heap, q, at, part)?;
        self.carry = rest as u32;
        self.j = at;
        spend(budget, count);
        if at == 0 {
            write(heap, u, 0, &[self.carry])?;
            self.phase = Phase::Done;
        }
        Ok(())
    }

    fn estimate(&mut self, heap: &mut Heap<'_>, u: Value, v: Value, n: usize) -> Result<(), Fault> {
        let top = self.j + n;
        let high = u64::from(digit(heap, u, top)?);
        // Saved state that a faulty caller changed must not panic here.
        let under = |at: usize, by: usize| at.checked_sub(by).ok_or(Fault::Corrupt);
        let middle = u64::from(digit(heap, u, under(top, 1)?)?);
        let low = u64::from(digit(heap, u, under(top, 2)?)?);
        let first = u64::from(digit(heap, v, under(n, 1)?)?);
        let second = u64::from(digit(heap, v, under(n, 2)?)?);
        let current = (high << 32) | middle;
        let mut guess = current.checked_div(first).ok_or(Fault::Corrupt)?;
        let mut rest = current - guess * first;
        // At most twice. After it, the guess is right or one too large.
        while guess > u64::from(u32::MAX) || guess * second > ((rest << 32) | low) {
            guess -= 1;
            rest += first;
            if rest > u64::from(u32::MAX) {
                break;
            }
        }
        self.qhat = guess as u32;
        self.k = 0;
        self.carry = 0;
        self.phase = Phase::Subtract;
        Ok(())
    }

    fn subtract(
        &mut self,
        heap: &mut Heap<'_>,
        u: Value,
        v: Value,
        q: Value,
        n: usize,
        budget: &mut usize,
    ) -> Result<(), Fault> {
        let factor = u64::from(self.qhat);
        let count = CHUNK.min(n.checked_sub(self.k).ok_or(Fault::Corrupt)?);
        let at = self.j + self.k;
        let (mut left, mut right) = ([0; CHUNK], [0; CHUNK]);
        let left = left.get_mut(..count).ok_or(Fault::Corrupt)?;
        left.copy_from_slice(heap.payload(u)?.get(at..at + count).ok_or(Fault::Corrupt)?);
        let right = right.get_mut(..count).ok_or(Fault::Corrupt)?;
        right.copy_from_slice(
            heap.payload(v)?
                .get(self.k..self.k + count)
                .ok_or(Fault::Corrupt)?,
        );
        for (digit, &divisor) in left.iter_mut().zip(right.iter()) {
            let product = factor * u64::from(divisor) + u64::from(self.carry);
            let (difference, borrow) = digit.overflowing_sub(product as u32);
            *digit = difference;
            // No overflow: a high half of 2^32 - 1 has a low half of 0,
            // which does not borrow.
            self.carry = (product >> 32) as u32 + u32::from(borrow);
        }
        write(heap, u, at, left)?;
        self.k += count;
        spend(budget, count);
        if self.k < n {
            return Ok(());
        }
        let top = self.j + n;
        let (difference, borrow) = digit(heap, u, top)?.overflowing_sub(self.carry);
        write(heap, u, top, &[difference])?;
        if borrow {
            self.qhat = self.qhat.wrapping_sub(1);
            self.k = 0;
            self.carry = 0;
            self.phase = Phase::AddBack;
            Ok(())
        } else {
            self.store(heap, q)
        }
    }

    fn add_back(
        &mut self,
        heap: &mut Heap<'_>,
        u: Value,
        v: Value,
        q: Value,
        n: usize,
        budget: &mut usize,
    ) -> Result<(), Fault> {
        let count = CHUNK.min(n.checked_sub(self.k).ok_or(Fault::Corrupt)?);
        let at = self.j + self.k;
        let (mut left, mut right) = ([0; CHUNK], [0; CHUNK]);
        let left = left.get_mut(..count).ok_or(Fault::Corrupt)?;
        left.copy_from_slice(heap.payload(u)?.get(at..at + count).ok_or(Fault::Corrupt)?);
        let right = right.get_mut(..count).ok_or(Fault::Corrupt)?;
        right.copy_from_slice(
            heap.payload(v)?
                .get(self.k..self.k + count)
                .ok_or(Fault::Corrupt)?,
        );
        for (digit, &divisor) in left.iter_mut().zip(right.iter()) {
            let sum = u64::from(*digit) + u64::from(divisor) + u64::from(self.carry);
            *digit = sum as u32;
            self.carry = (sum >> 32) as u32;
        }
        write(heap, u, at, left)?;
        self.k += count;
        spend(budget, count);
        if self.k < n {
            return Ok(());
        }
        // The carry out of the top cancels the borrow of the subtraction.
        let top = self.j + n;
        let sum = digit(heap, u, top)?.wrapping_add(self.carry);
        write(heap, u, top, &[sum])?;
        self.store(heap, q)
    }

    /// Keeps the digit of the quotient and goes to the next one.
    fn store(&mut self, heap: &mut Heap<'_>, q: Value) -> Result<(), Fault> {
        write(heap, q, self.j, &[self.qhat])?;
        match self.j.checked_sub(1) {
            Some(next) => {
                self.j = next;
                self.phase = Phase::Estimate;
            }
            None => self.phase = Phase::Done,
        }
        Ok(())
    }
}

fn digit(heap: &Heap<'_>, block: Value, at: usize) -> Result<u32, Fault> {
    heap.payload(block)?.get(at).copied().ok_or(Fault::Corrupt)
}
