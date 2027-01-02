//! The memory that streams and shared buffers share.
//!
//! The owner lends it, and it may be PSRAM. It is cut into pages of [`PAGE`]
//! bytes. A block is a chain of pages that need not lie side by side, so every
//! free page can be used and freeing gives back every page. A block is read and
//! written by offset, and never by address.
//!
//! A new block holds what its pages held before, which may be the bytes of
//! another process. Whoever allocates it must not let anyone read what has not
//! been written since.

use core::ops::Range;

use crate::Error;
use crate::id::{PROCESSES, ProcessId};

/// Bytes in one page.
pub const PAGE: usize = 1024;
/// Bytes that the pool can use. More lent memory stays unused.
pub const POOL: usize = 768 * 1024;
/// Bytes that all streams have together.
pub const STREAM_TOTAL: usize = 192 * 1024;
/// Bytes of shared buffers that one process made.
pub const BUFFER_PER_PROCESS: usize = 256 * 1024;
/// Bytes that all shared buffers have together.
pub const BUFFER_TOTAL: usize = 512 * 1024;

const PAGES: usize = POOL / PAGE;

/// What a block is for. Each kind has its own limits.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Kind {
    Stream,
    Buffer,
}

/// Pages of one owner. It is neither `Clone` nor `Copy`, so it is freed once.
#[must_use = "a dropped block is lost to the pool"]
pub(crate) struct Block {
    head: u16,
    tail: u16,
    pages: u16,
    kind: Kind,
    owner: ProcessId,
}

impl Block {
    pub(crate) fn size(&self) -> usize {
        usize::from(self.pages) * PAGE
    }
}

/// The buffer pages of the latest process of one slot.
#[derive(Clone, Copy)]
struct Account {
    generation: u32,
    pages: u16,
}

/// The shared pool. Every method looks at no more than the pages of one block.
pub struct Pool<'m> {
    memory: &'m mut [u8],
    /// The page that follows in the same block or in the free list.
    next: [u16; PAGES],
    /// Pages that the lent memory holds.
    total: u16,
    /// Pages from here on were never used. The free list holds `fresh - used`.
    fresh: u16,
    used: u16,
    /// The first page of the free list.
    free: u16,
    stream_pages: u16,
    buffer_pages: u16,
    accounts: [Account; PROCESSES],
}

/// Pages that `memory` holds and the pool uses.
const fn pages(memory: &[u8]) -> u16 {
    let pages = memory.len() / PAGE;
    (if pages < PAGES { pages } else { PAGES }) as u16
}

impl<'m> Pool<'m> {
    /// The memory may hold anything. A rest of less than a page stays unused.
    pub const fn new(memory: &'m mut [u8]) -> Self {
        let mut this = Self::empty();
        this.total = pages(memory);
        this.memory = memory;
        this
    }

    /// Without memory, see [`crate::Ipc::empty`].
    pub(crate) const fn empty() -> Self {
        Self {
            memory: &mut [],
            next: [0; PAGES],
            total: 0,
            fresh: 0,
            used: 0,
            free: 0,
            stream_pages: 0,
            buffer_pages: 0,
            accounts: [Account {
                generation: 0,
                pages: 0,
            }; PROCESSES],
        }
    }

    pub(crate) fn lend(&mut self, memory: &'m mut [u8]) {
        self.total = pages(memory);
        self.memory = memory;
    }

    /// A block of at least `bytes` bytes, counted against `owner`, who is a
    /// live process.
    ///
    /// `Invalid` for no bytes or more than the kind ever allows, `Limit` if the
    /// buffers of the owner would pass [`BUFFER_PER_PROCESS`], `Busy` if the
    /// kind would pass its total or the pool has too few free pages.
    pub(crate) fn allocate(
        &mut self,
        owner: ProcessId,
        kind: Kind,
        bytes: usize,
    ) -> Result<Block, Error> {
        let most = match kind {
            Kind::Stream => STREAM_TOTAL,
            Kind::Buffer => BUFFER_PER_PROCESS,
        };
        if bytes == 0 || bytes > most {
            return Err(Error::Invalid);
        }
        // At most `most / PAGE`, which fits.
        let pages = bytes.div_ceil(PAGE) as u16;
        let free = self.total.saturating_sub(self.used);
        match kind {
            Kind::Stream => {
                if pages > pages_of(STREAM_TOTAL).saturating_sub(self.stream_pages) || pages > free
                {
                    return Err(Error::Busy);
                }
                self.stream_pages += pages;
            }
            Kind::Buffer => {
                let account = self
                    .accounts
                    .get_mut(owner.slot() as usize)
                    .ok_or(Error::Invalid)?;
                if account.generation != owner.generation().get() {
                    *account = Account {
                        generation: owner.generation().get(),
                        pages: 0,
                    };
                }
                if pages > pages_of(BUFFER_PER_PROCESS).saturating_sub(account.pages) {
                    return Err(Error::Limit);
                }
                if pages > pages_of(BUFFER_TOTAL).saturating_sub(self.buffer_pages) || pages > free
                {
                    return Err(Error::Busy);
                }
                account.pages += pages;
                self.buffer_pages += pages;
            }
        }
        let (mut head, mut tail) = (0, 0);
        for count in 0..pages {
            let page = if self.fresh > self.used {
                let page = self.free;
                self.free = follow(&self.next, page);
                page
            } else {
                self.fresh += 1;
                self.fresh - 1
            };
            self.used += 1;
            if count == 0 {
                head = page;
            } else {
                self.link(tail, page);
            }
            tail = page;
        }
        Ok(Block {
            head,
            tail,
            pages,
            kind,
            owner,
        })
    }

    /// Puts the pages back. It takes the same time for every size.
    pub(crate) fn free(&mut self, block: Block) {
        self.link(block.tail, self.free);
        self.free = block.head;
        self.used = self.used.saturating_sub(block.pages);
        match block.kind {
            Kind::Stream => self.stream_pages = self.stream_pages.saturating_sub(block.pages),
            Kind::Buffer => {
                self.buffer_pages = self.buffer_pages.saturating_sub(block.pages);
                // A later process in the slot has a count of its own.
                if let Some(account) = self.accounts.get_mut(block.owner.slot() as usize)
                    && account.generation == block.owner.generation().get()
                {
                    account.pages = account.pages.saturating_sub(block.pages);
                }
            }
        }
    }

    /// Copies `bytes` into the block from `offset` on, as far as the block
    /// goes, and returns how many it copied.
    pub(crate) fn write(&mut self, block: &Block, offset: usize, bytes: &[u8]) -> usize {
        let mut done = 0;
        for piece in pieces(&self.next, block, offset, bytes.len()) {
            let Some(to) = self.memory.get_mut(piece) else {
                break;
            };
            let Some(from) = bytes.get(done..done + to.len()) else {
                break;
            };
            to.copy_from_slice(from);
            done += to.len();
        }
        done
    }

    /// Copies the block from `offset` on into `into`, as far as the block
    /// goes, and returns how many bytes it copied.
    pub(crate) fn read(&self, block: &Block, offset: usize, into: &mut [u8]) -> usize {
        let mut done = 0;
        for piece in pieces(&self.next, block, offset, into.len()) {
            let Some(from) = self.memory.get(piece) else {
                break;
            };
            let Some(to) = into.get_mut(done..done + from.len()) else {
                break;
            };
            to.copy_from_slice(from);
            done += from.len();
        }
        done
    }

    fn link(&mut self, page: u16, to: u16) {
        if let Some(next) = self.next.get_mut(usize::from(page)) {
            *next = to;
        }
    }

    /// Bytes of the pages in use, of all processes.
    pub fn used(&self) -> usize {
        usize::from(self.used) * PAGE
    }

    /// Pages in use, those of streams and those of buffers.
    #[cfg(test)]
    pub(crate) fn used_pages(&self) -> (u16, u16, u16) {
        (self.used, self.stream_pages, self.buffer_pages)
    }
}

const fn pages_of(bytes: usize) -> u16 {
    (bytes / PAGE) as u16
}

fn follow(next: &[u16; PAGES], page: u16) -> u16 {
    next.get(usize::from(page)).copied().unwrap_or(0)
}

/// Where in the memory the range of the block lies, page by page.
fn pieces<'a>(
    next: &'a [u16; PAGES],
    block: &Block,
    offset: usize,
    length: usize,
) -> impl Iterator<Item = Range<usize>> + use<'a> {
    let mut left = length.min(block.size().saturating_sub(offset));
    let mut page = block.head;
    if left > 0 {
        for _ in 0..offset / PAGE {
            page = follow(next, page);
        }
    }
    let mut within = offset % PAGE;
    core::iter::from_fn(move || {
        if left == 0 {
            return None;
        }
        let length = left.min(PAGE - within);
        let start = usize::from(page) * PAGE + within;
        page = follow(next, page);
        within = 0;
        left -= length;
        Some(start..start + length)
    })
}

#[cfg(test)]
mod tests;
