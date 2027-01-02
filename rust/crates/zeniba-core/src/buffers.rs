//! Shared buffers: bytes that one process writes once and others then read,
//! for images and files.
//!
//! A process makes a buffer of a size, writes it from the start in pieces and
//! seals it. From then on nobody writes. To share it, a process that holds it
//! grants it to one other process and gets an opaque handle, which it sends in
//! a request or a reply. Only the process that the grant names can accept it,
//! so made-up bytes give nothing. Each process that uses the buffer has a
//! handle of its own and reads by offset. There is no address and no slice of
//! the whole buffer.
//!
//! The buffer lives as long as one of its handles, the grants that wait
//! included. A grant ends with the process that made it and with the process
//! that it names. A sender that could not send the handle gives the grant up
//! with [`Buffers::withdraw`]. A sender that exits before the other process
//! has accepted takes the grant with it.
//!
//! The pages count against the process that made the buffer, and against the
//! total of all buffers, until the last handle goes. When that process dies
//! first, its own count goes with it, and only the total still counts the
//! pages. A new process in its slot starts from nothing.
//!
//! No call waits and nothing changes for another process except by its own
//! calls, so no method returns a wake-up.
//!
//! The bytes lie in the [`Pool`]. Every call must be given the same one. To
//! find an offset the pool walks the pages of the buffer from the first, up to
//! 255 steps, so read in pieces of some hundred bytes and not byte by byte.

use crate::Error;
use crate::codec::HANDLE;
use crate::id::{PROCESSES, PerProcess, ProcessId};
use crate::pool::{Block, Kind, Pool};
use crate::table::{Key, Table};

/// Bytes that one write or read copies at most.
pub const BUFFER_COPY: usize = 512;
/// Handles that one process has at a time, the grants that wait for another
/// process included.
pub const BUFFER_HANDLES: usize = 16;
/// Every handle counts for one live process, so no more can exist. A buffer
/// has at least one, so there are no more buffers either.
const HOLDS: usize = PROCESSES * BUFFER_HANDLES;
/// What marks a handle as that of a buffer.
const HANDLE_KIND: u8 = 2;

/// Names the handle of one process for one buffer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BufferId {
    process: ProcessId,
    key: Key,
}

impl BufferId {
    pub const fn process(self) -> ProcessId {
        self.process
    }
}

struct Buffer {
    block: Block,
    /// Bytes that it can take, as asked for. The block may be larger.
    size: usize,
    /// Bytes written so far, which is its length. Only these are ever read.
    written: usize,
    sealed: bool,
}

/// One handle.
#[derive(Clone, Copy)]
struct Hold {
    buffer: Key,
    holder: ProcessId,
    /// Who granted it. The holder itself for the handle of the creator.
    from: ProcessId,
    /// The holder has not accepted it yet.
    offered: bool,
}

impl Hold {
    fn counts_for(&self, process: ProcessId) -> bool {
        if self.offered {
            self.from == process
        } else {
            self.holder == process
        }
    }

    fn ends_with(&self, process: ProcessId) -> bool {
        self.holder == process || (self.offered && self.from == process)
    }
}

/// The shared buffers of all processes. Every method looks at no more than 64
/// handles and the pages of one buffer, and copies no more than
/// [`BUFFER_COPY`] bytes. `close_all` alone frees up to 64 buffers.
pub struct Buffers {
    processes: PerProcess<()>,
    buffers: Table<Buffer, HOLDS>,
    holds: Table<Hold, HOLDS>,
}

impl Buffers {
    pub const fn new() -> Self {
        Self {
            processes: PerProcess::new(),
            buffers: Table::new(),
            holds: Table::new(),
        }
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.start(process, ())
    }

    /// Drops the handles of the process, the grants that it made and nobody
    /// accepted, and the grants to it. A buffer whose last handle that was is
    /// freed.
    pub(crate) fn close_all(
        &mut self,
        pool: &mut Pool<'_>,
        process: ProcessId,
    ) -> Result<(), Error> {
        self.processes.close(process)?;
        // Each turn removes one handle, so this ends.
        loop {
            let next = self
                .holds
                .iter()
                .find(|(_, hold)| hold.ends_with(process))
                .map(|(key, hold)| (key, hold.buffer));
            let Some((key, buffer)) = next else {
                break;
            };
            self.drop_hold(pool, key, buffer);
        }
        Ok(())
    }

    /// Makes an empty buffer that can take `size` bytes.
    ///
    /// `Invalid` for a size of 0 or more than [`crate::BUFFER_PER_PROCESS`],
    /// `Limit` if the creator has [`BUFFER_HANDLES`] or its buffers would pass
    /// that size together, `Busy` if the pool has no room.
    pub fn create(
        &mut self,
        pool: &mut Pool<'_>,
        creator: ProcessId,
        size: usize,
    ) -> Result<BufferId, Error> {
        self.processes.get(creator)?;
        // The second test cannot fail while the first one holds. It is here
        // because a block without a record would be lost.
        if self.count(creator) >= BUFFER_HANDLES || self.buffers.iter().count() >= HOLDS {
            return Err(Error::Limit);
        }
        let block = pool.allocate(creator, Kind::Buffer, size)?;
        let buffer = Buffer {
            block,
            size,
            written: 0,
            sealed: false,
        };
        let buffer = self.buffers.insert(buffer).ok_or(Error::Limit)?;
        let hold = Hold {
            buffer,
            holder: creator,
            from: creator,
            offered: false,
        };
        let key = self.holds.insert(hold).ok_or(Error::Limit)?;
        Ok(BufferId {
            process: creator,
            key,
        })
    }

    /// Appends as much of `bytes` as fits, at most [`BUFFER_COPY`], and returns
    /// how much that was.
    ///
    /// `Invalid` once the buffer is sealed, or for bytes when it is full.
    pub fn write(
        &mut self,
        pool: &mut Pool<'_>,
        id: BufferId,
        bytes: &[u8],
    ) -> Result<usize, Error> {
        let buffer = self.held(id)?;
        if buffer.sealed {
            return Err(Error::Invalid);
        }
        let room = buffer.size.saturating_sub(buffer.written);
        if room == 0 && !bytes.is_empty() {
            return Err(Error::Invalid);
        }
        let count = bytes.len().min(room).min(BUFFER_COPY);
        let piece = bytes.get(..count).ok_or(Error::Invalid)?;
        pool.write(&buffer.block, buffer.written, piece);
        buffer.written += count;
        Ok(count)
    }

    /// Ends the writing. The length stays what was written. `Invalid` for a
    /// buffer that is sealed already.
    pub fn seal(&mut self, id: BufferId) -> Result<(), Error> {
        let buffer = self.held(id)?;
        if buffer.sealed {
            return Err(Error::Invalid);
        }
        buffer.sealed = true;
        Ok(())
    }

    /// Bytes that were written.
    pub fn length(&mut self, id: BufferId) -> Result<usize, Error> {
        Ok(self.held(id)?.written)
    }

    /// Copies the bytes from `offset` on into `into`, at most [`BUFFER_COPY`],
    /// and returns how many. 0 at and after the end. `Invalid` before the
    /// buffer is sealed.
    pub fn read(
        &mut self,
        pool: &Pool<'_>,
        id: BufferId,
        offset: usize,
        into: &mut [u8],
    ) -> Result<usize, Error> {
        let buffer = self.held(id)?;
        if !buffer.sealed {
            return Err(Error::Invalid);
        }
        let left = buffer.written.saturating_sub(offset);
        let count = into.len().min(left).min(BUFFER_COPY);
        let into = into.get_mut(..count).ok_or(Error::Invalid)?;
        Ok(pool.read(&buffer.block, offset, into))
    }

    /// Makes a handle for `peer`, which it gives to [`Self::accept`]. It counts
    /// for the caller until then.
    ///
    /// `Invalid` before the buffer is sealed or for a grant to oneself,
    /// `PeerGone` if the peer is not a live process, `Limit` if the caller has
    /// [`BUFFER_HANDLES`].
    pub fn grant(&mut self, id: BufferId, peer: ProcessId) -> Result<[u8; HANDLE], Error> {
        if !self.held(id)?.sealed || peer == id.process {
            return Err(Error::Invalid);
        }
        self.processes.get(peer).map_err(|_| Error::PeerGone)?;
        if self.count(id.process) >= BUFFER_HANDLES {
            return Err(Error::Limit);
        }
        let hold = Hold {
            buffer: self.holds.get_mut(id.key).ok_or(Error::Stale)?.buffer,
            holder: peer,
            from: id.process,
            offered: true,
        };
        let key = self.holds.insert(hold).ok_or(Error::Limit)?;
        Ok(key.to_handle(HANDLE_KIND))
    }

    /// The bytes of a buffer that was granted to the caller, which it has not
    /// accepted yet. `Stale` as [`Self::accept`].
    pub fn offered_length(
        &mut self,
        caller: ProcessId,
        handle: &[u8; HANDLE],
    ) -> Result<usize, Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let hold = *self.holds.get_mut(key).ok_or(Error::Stale)?;
        if !hold.offered || hold.holder != caller {
            return Err(Error::Stale);
        }
        let buffer = self.buffers.get_mut(hold.buffer).ok_or(Error::Stale)?;
        Ok(buffer.written)
    }

    /// Takes the handle that was granted to the caller, once.
    ///
    /// `Stale` for bytes that grant the caller nothing, `Limit` if the caller
    /// has [`BUFFER_HANDLES`], which leaves the grant open.
    pub fn accept(&mut self, caller: ProcessId, handle: &[u8; HANDLE]) -> Result<BufferId, Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let full = self.count(caller) >= BUFFER_HANDLES;
        let hold = self.holds.get_mut(key).ok_or(Error::Stale)?;
        if !hold.offered || hold.holder != caller {
            return Err(Error::Stale);
        }
        if full {
            return Err(Error::Limit);
        }
        hold.offered = false;
        Ok(BufferId {
            process: caller,
            key,
        })
    }

    /// Gives up a grant that was made to the caller and that it cannot take.
    /// `Stale` as [`Self::accept`].
    pub fn refuse(
        &mut self,
        pool: &mut Pool<'_>,
        caller: ProcessId,
        handle: &[u8; HANDLE],
    ) -> Result<(), Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let hold = *self.holds.get_mut(key).ok_or(Error::Stale)?;
        if !hold.offered || hold.holder != caller {
            return Err(Error::Stale);
        }
        self.drop_hold(pool, key, hold.buffer);
        Ok(())
    }

    /// Whether `handle` has the form of a grant, which a stream offer has not.
    pub fn is_grant(handle: &[u8; HANDLE]) -> bool {
        Key::from_handle(HANDLE_KIND, handle).is_some()
    }

    /// How many more handles the process can have.
    pub fn room(&self, process: ProcessId) -> usize {
        BUFFER_HANDLES.saturating_sub(self.count(process))
    }

    /// Gives up a grant of the caller that nobody has accepted. The handle
    /// gives nothing from then on.
    ///
    /// `Busy` if the peer has accepted it and still holds it, which changes
    /// nothing. `Stale` for anything else that is no grant of the caller, so
    /// also once the peer has closed it.
    pub fn withdraw(
        &mut self,
        pool: &mut Pool<'_>,
        caller: ProcessId,
        handle: &[u8; HANDLE],
    ) -> Result<(), Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let hold = *self.holds.get_mut(key).ok_or(Error::Stale)?;
        if hold.from != caller || hold.holder == caller {
            return Err(Error::Stale);
        }
        if !hold.offered {
            return Err(Error::Busy);
        }
        self.drop_hold(pool, key, hold.buffer);
        Ok(())
    }

    /// Gives the handle up. The buffer is freed with its last one.
    pub fn close(&mut self, pool: &mut Pool<'_>, id: BufferId) -> Result<(), Error> {
        self.held(id)?;
        let buffer = self.holds.get_mut(id.key).ok_or(Error::Stale)?.buffer;
        self.drop_hold(pool, id.key, buffer);
        Ok(())
    }

    /// The buffer of an open handle.
    fn held(&mut self, id: BufferId) -> Result<&mut Buffer, Error> {
        self.processes.get(id.process)?;
        let hold = self.holds.get_mut(id.key).ok_or(Error::Stale)?;
        if hold.offered || hold.holder != id.process {
            return Err(Error::Stale);
        }
        self.buffers.get_mut(hold.buffer).ok_or(Error::Stale)
    }

    fn drop_hold(&mut self, pool: &mut Pool<'_>, hold: Key, buffer: Key) {
        self.holds.remove(hold);
        if self.holds.iter().any(|(_, hold)| hold.buffer == buffer) {
            return;
        }
        if let Some(buffer) = self.buffers.remove(buffer) {
            pool.free(buffer.block);
        }
    }

    fn count(&self, process: ProcessId) -> usize {
        self.holds
            .iter()
            .filter(|(_, hold)| hold.counts_for(process))
            .count()
    }
}

impl Default for Buffers {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests;
