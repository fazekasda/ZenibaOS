//! Mark and sweep, without moving anything, as a state machine.
//!
//! The process does not run between the start and the end of a collection, so
//! there is no write barrier. The blocks that wait to be scanned form a list
//! through their link words: no memory and no recursion. Each block is scanned
//! once and swept once, so the time is linear in the size of the arena.

use super::{HEADER_WORDS, Header, Heap, Kind, Layout, MARK};
use crate::{Fault, Value};

/// Words of work that one unit of fuel pays for.
const WORDS_PER_FUEL: u32 = 16;
/// What taking a block off the list and sweeping a block cost, in words.
const SCAN_COST: u32 = 2;
const SWEEP_COST: u32 = 4;

/// What a call of [`Heap::gc_step`] ended with.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Progress {
    /// The fuel is used up.
    More,
    /// Everything live is marked and nothing is swept yet. Reported once. Now
    /// is the time to drop weak references, with [`Heap::is_marked`].
    Marked,
    /// The collection is over.
    Done,
}

#[derive(Clone, Copy, Default)]
enum Phase {
    #[default]
    Idle,
    Mark,
    Marked,
    Sweep,
}

#[derive(Default)]
pub(super) struct Gc {
    phase: Phase,
    /// The first block that waits to be scanned, 0 for none.
    pending: u32,
    /// The next word to scan and the end of the block that is being scanned.
    cursor: u32,
    end: u32,
    /// The next block to sweep.
    position: u32,
    /// Free and dead blocks that the sweep is joining.
    run_start: u32,
    run_size: u32,
    pub(super) collections: u32,
}

impl Heap<'_> {
    /// Starts a collection. Until it is done nothing can be allocated or freed.
    /// Give every root to [`Self::mark_root`] before the first step.
    pub fn gc_start(&mut self) -> Result<(), Fault> {
        self.check_idle()?;
        self.gc.phase = Phase::Mark;
        self.gc.pending = 0;
        self.gc.cursor = 0;
        self.gc.end = 0;
        Ok(())
    }

    /// Keeps a value and all it reaches. Values without a block are ignored.
    pub fn mark_root(&mut self, value: Value) -> Result<(), Fault> {
        if !matches!(self.gc.phase, Phase::Mark) {
            return Err(Fault::Corrupt);
        }
        self.mark(value)
    }

    /// Whether a block survives. Only between [`Progress::Marked`] and the next
    /// step.
    pub fn is_marked(&self, value: Value) -> Result<bool, Fault> {
        if !matches!(self.gc.phase, Phase::Marked) {
            return Err(Fault::Corrupt);
        }
        let block = self.block(value)?;
        Ok(self.word(block.offset)? & MARK != 0)
    }

    /// Does about `fuel` times 16 words of work, and at least one piece.
    /// `dead_handle` gets the payload of each handle block that dies.
    ///
    /// Without a collection this is `Done`.
    pub fn gc_step(
        &mut self,
        fuel: u32,
        mut dead_handle: impl FnMut(&[u32]),
    ) -> Result<Progress, Fault> {
        let mut budget = fuel.max(1).saturating_mul(WORDS_PER_FUEL);
        match self.gc.phase {
            Phase::Idle => Ok(Progress::Done),
            Phase::Mark => self.mark_step(budget),
            Phase::Marked => {
                self.clear_lists()?;
                self.free_words = 0;
                self.gc.position = self.first;
                self.gc.run_size = 0;
                self.gc.phase = Phase::Sweep;
                self.sweep_step(&mut budget, &mut dead_handle)
            }
            Phase::Sweep => self.sweep_step(&mut budget, &mut dead_handle),
        }
    }

    /// [`Fault::Corrupt`] while a collection runs.
    pub(crate) fn check_idle(&self) -> Result<(), Fault> {
        match self.gc.phase {
            Phase::Idle => Ok(()),
            _ => Err(Fault::Corrupt),
        }
    }

    fn mark(&mut self, value: Value) -> Result<(), Fault> {
        if !value.is_reference() {
            return Ok(());
        }
        let block = self.block(value)?;
        let header = self.word(block.offset)?;
        if header & MARK != 0 {
            return Ok(());
        }
        self.set_word(block.offset, header | MARK)?;
        if matches!(block.kind.layout(), Layout::Values { .. } | Layout::Filling) {
            self.set_word(block.offset + 1, self.gc.pending)?;
            self.gc.pending = block.offset;
        }
        Ok(())
    }

    fn mark_step(&mut self, mut budget: u32) -> Result<Progress, Fault> {
        loop {
            // A large block stays in `cursor..end` over several steps.
            while self.gc.cursor < self.gc.end {
                if budget == 0 {
                    return Ok(Progress::More);
                }
                let word = self.word(self.gc.cursor)?;
                self.gc.cursor += 1;
                budget -= 1;
                self.mark(Value::from_bits(word))?;
            }
            let offset = self.gc.pending;
            if offset == 0 {
                self.gc.phase = Phase::Marked;
                return Ok(Progress::Marked);
            }
            if budget == 0 {
                return Ok(Progress::More);
            }
            budget = budget.saturating_sub(SCAN_COST);
            let header = Header(self.word(offset)?);
            self.gc.pending = self.word(offset + 1)?;
            self.set_word(offset + 1, 0)?;
            let payload = offset + HEADER_WORDS;
            let end = offset + header.size();
            (self.gc.cursor, self.gc.end) = match header.kind().map(Kind::layout) {
                Some(Layout::Values { prefix }) => (end.min(payload + prefix), end),
                Some(Layout::Filling) => {
                    // The last word counts the written values and is not one.
                    let written = self.word(end - 1)?;
                    (payload, payload + written.min(end - 1 - payload))
                }
                _ => return Err(Fault::Corrupt),
            };
        }
    }

    fn sweep_step(
        &mut self,
        budget: &mut u32,
        dead_handle: &mut impl FnMut(&[u32]),
    ) -> Result<Progress, Fault> {
        let len = self.words.len() as u32;
        while self.gc.position < len {
            if *budget == 0 {
                return Ok(Progress::More);
            }
            *budget = budget.saturating_sub(SWEEP_COST);
            let offset = self.gc.position;
            let word = self.word(offset)?;
            let header = Header(word);
            let size = header.size();
            let kind = header.kind().ok_or(Fault::Corrupt)?;
            // A size of 0 would never get to the end.
            if size == 0 || size > len - offset {
                return Err(Fault::Corrupt);
            }
            self.gc.position = offset + size;
            if kind != Kind::Free && word & MARK != 0 {
                self.set_word(offset, word & !MARK)?;
                self.end_run()?;
                continue;
            }
            if kind == Kind::Handle {
                dead_handle(self.words_ref(offset + HEADER_WORDS, offset + size)?);
            }
            if self.gc.run_size == 0 {
                self.gc.run_start = offset;
            } else {
                self.set_start(offset, false)?;
            }
            self.gc.run_size += size;
        }
        self.end_run()?;
        self.gc.phase = Phase::Idle;
        self.gc.collections = self.gc.collections.wrapping_add(1);
        Ok(Progress::Done)
    }

    fn end_run(&mut self) -> Result<(), Fault> {
        if self.gc.run_size != 0 {
            self.make_free(self.gc.run_start, self.gc.run_size)?;
            self.free_words += self.gc.run_size;
            self.gc.run_size = 0;
        }
        Ok(())
    }
}
