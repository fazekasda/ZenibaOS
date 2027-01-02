//! Streams: one-way queues of bytes from one process to another, for sensor
//! data, audio and downloads.
//!
//! A process makes a stream, holds one end of it and offers the other to one
//! other process. It gets an opaque handle for the offer, which it sends in a
//! request or a reply. Only the process that the offer names can accept it, so
//! the bytes of the handle need not be secret and made-up bytes give nothing.
//! The other process is known from [`crate::Token::server`] or
//! [`crate::RequestId::client`].
//!
//! [`Streams::write`] and [`Streams::read`] copy at most [`STREAM_COPY`] bytes.
//! They take what there is room for, or give what there is. `Busy` means full
//! or empty, and only after `Busy` does a process wait. The writer is woken by
//! a read from a full stream and by the end of the reader. The reader is woken
//! by a write to an empty stream and by the end of the writer on an empty one.
//! In no other state can a process have got `Busy` and then find that it could
//! go on, so no wake-up is lost.
//!
//! A writer that closes leaves what it wrote, and the reader then gets the end.
//! The reader of a writer that died gets `PeerGone` instead of the end. When
//! the reader closes or dies, the memory is freed at once and the writer gets
//! `PeerGone`. An offer that nobody accepted ends with the process that made it.
//! A sender that could not send the handle, because the request that was to
//! carry it failed, gives the stream up with [`Streams::withdraw`].
//!
//! A writer that writes, closes and exits before the other process has accepted
//! takes its bytes with it, because the offer ends with it. So a sender has to
//! live until the peer has its end.
//!
//! The bytes lie in the [`Pool`]. Every call must be given the same one.

use crate::Error;
use crate::codec::HANDLE;
use crate::id::{PROCESSES, PerProcess, ProcessId, WakeSet};
use crate::pool::{Block, Kind, Pool};
use crate::table::{Key, Table};

/// The smallest capacity of a stream.
pub const STREAM_MIN: usize = 4 * 1024;
/// The largest capacity of a stream.
pub const STREAM_MAX: usize = 64 * 1024;
/// Bytes that one write or read copies at most.
pub const STREAM_COPY: usize = 512;
/// Streams that one process holds an end of, or has an offer out for.
pub const STREAM_ENDS: usize = 8;
/// Every stream counts for at least one live process, so no more can exist.
const STREAMS: usize = PROCESSES * STREAM_ENDS;
/// What marks a handle as that of a stream.
const HANDLE_KIND: u8 = 1;

/// One of the two ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StreamEnd {
    Writer,
    Reader,
}

/// Names one end that one process holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct StreamId {
    process: ProcessId,
    key: Key,
}

impl StreamId {
    pub const fn process(self) -> ProcessId {
        self.process
    }
}

/// Who has one end.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Side {
    /// The process has not accepted it yet.
    Offered(ProcessId),
    Held(ProcessId),
    /// The writer closed it.
    Closed,
    /// Its process died, or the reader closed it.
    Gone,
}

impl Side {
    fn belongs_to(self, process: ProcessId) -> bool {
        self == Self::Held(process) || self == Self::Offered(process)
    }

    fn offered(self) -> bool {
        matches!(self, Self::Offered(_))
    }

    /// Wakes the holder, if there is one.
    fn wake(self, wake: &mut WakeSet) {
        if let Self::Held(process) = self {
            wake.insert(process.slot());
        }
    }
}

struct Stream {
    creator: ProcessId,
    writer: Side,
    reader: Side,
    /// The ring of bytes, until the reader is gone.
    block: Option<Block>,
    /// Where the oldest byte lies.
    start: usize,
    /// Bytes that wait to be read.
    length: usize,
}

impl Stream {
    fn capacity(&self) -> usize {
        self.block.as_ref().map_or(0, Block::size)
    }

    fn counts_for(&self, process: ProcessId) -> bool {
        let offer_out = self.writer.offered() || self.reader.offered();
        self.writer == Side::Held(process)
            || self.reader == Side::Held(process)
            || (self.creator == process && offer_out)
    }

    fn end_writer(&mut self, how: Side, wake: &mut WakeSet) {
        self.writer = how;
        if self.length == 0 {
            self.reader.wake(wake);
        }
    }

    fn end_reader(&mut self, pool: &mut Pool<'_>, wake: &mut WakeSet) {
        if self.length == self.capacity() {
            self.writer.wake(wake);
        }
        self.reader = Side::Gone;
        self.release(pool);
    }

    fn release(&mut self, pool: &mut Pool<'_>) {
        if let Some(block) = self.block.take() {
            pool.free(block);
        }
        self.length = 0;
    }

    /// Nobody can use it any more. Its memory is free then.
    fn finished(&self) -> bool {
        self.reader == Side::Gone && !matches!(self.writer, Side::Held(_))
    }
}

/// The streams of all processes. Every method looks at no more than 32 streams
/// and the pages of one, and copies no more than [`STREAM_COPY`] bytes.
/// `close_all` alone frees up to 32 blocks.
pub struct Streams {
    processes: PerProcess<()>,
    streams: Table<Stream, STREAMS>,
}

impl Streams {
    pub const fn new() -> Self {
        Self {
            processes: PerProcess::new(),
            streams: Table::new(),
        }
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        self.processes.start(process, ())
    }

    /// Ends what the process had of any stream. A stream with an offer of this
    /// process that nobody accepted is freed.
    pub(crate) fn close_all(
        &mut self,
        pool: &mut Pool<'_>,
        process: ProcessId,
    ) -> Result<WakeSet, Error> {
        self.processes.close(process)?;
        let mut wake = WakeSet::EMPTY;
        self.streams.retain(|stream| {
            let offer_out = stream.writer.offered() || stream.reader.offered();
            if stream.creator == process && offer_out {
                stream.release(pool);
                return false;
            }
            if stream.writer.belongs_to(process) {
                stream.end_writer(Side::Gone, &mut wake);
            }
            if stream.reader.belongs_to(process) {
                stream.end_reader(pool, &mut wake);
            }
            !stream.finished()
        });
        Ok(wake)
    }

    /// Makes a stream of at least `capacity` bytes, rounded up to whole pages.
    /// The creator holds the end `own` and offers the other one to `peer`. The
    /// handle is what the peer gives to [`Self::accept`].
    ///
    /// `Invalid` for a capacity outside [`STREAM_MIN`] to [`STREAM_MAX`] or a
    /// peer that is the creator, `PeerGone` if the peer is not a live process,
    /// `Limit` if the creator has [`STREAM_ENDS`], `Busy` if the pool has no
    /// room for another stream of this size.
    pub fn create(
        &mut self,
        pool: &mut Pool<'_>,
        creator: ProcessId,
        own: StreamEnd,
        capacity: usize,
        peer: ProcessId,
    ) -> Result<(StreamId, [u8; HANDLE]), Error> {
        self.processes.get(creator)?;
        if peer == creator || !(STREAM_MIN..=STREAM_MAX).contains(&capacity) {
            return Err(Error::Invalid);
        }
        self.processes.get(peer).map_err(|_| Error::PeerGone)?;
        // The second test cannot fail while the first one holds. It is here
        // because a block without a record would be lost.
        if self.count(creator) >= STREAM_ENDS || self.streams.iter().count() >= STREAMS {
            return Err(Error::Limit);
        }
        let block = pool.allocate(creator, Kind::Stream, capacity)?;
        let (writer, reader) = match own {
            StreamEnd::Writer => (Side::Held(creator), Side::Offered(peer)),
            StreamEnd::Reader => (Side::Offered(peer), Side::Held(creator)),
        };
        let stream = Stream {
            creator,
            writer,
            reader,
            block: Some(block),
            start: 0,
            length: 0,
        };
        let key = self.streams.insert(stream).ok_or(Error::Limit)?;
        let id = StreamId {
            process: creator,
            key,
        };
        Ok((id, key.to_handle(HANDLE_KIND)))
    }

    /// Which end `handle` offers the caller, which has not accepted it yet.
    /// `None` for a handle that offers it nothing.
    pub fn offered_end(&self, caller: ProcessId, handle: &[u8; HANDLE]) -> Option<StreamEnd> {
        self.processes.get(caller).ok()?;
        let key = Key::from_handle(HANDLE_KIND, handle)?;
        let (_, stream) = self.streams.iter().find(|(of, _)| *of == key)?;
        if stream.writer == Side::Offered(caller) {
            Some(StreamEnd::Writer)
        } else {
            (stream.reader == Side::Offered(caller)).then_some(StreamEnd::Reader)
        }
    }

    /// Takes the end that was offered to the caller, once.
    ///
    /// `Stale` for a handle that offers the caller nothing, `Limit` if the
    /// caller has [`STREAM_ENDS`], which leaves the offer open.
    pub fn accept(
        &mut self,
        caller: ProcessId,
        handle: &[u8; HANDLE],
    ) -> Result<(StreamId, StreamEnd), Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let full = self.count(caller) >= STREAM_ENDS;
        let stream = self.streams.get_mut(key).ok_or(Error::Stale)?;
        let (side, end) = if stream.writer == Side::Offered(caller) {
            (&mut stream.writer, StreamEnd::Writer)
        } else if stream.reader == Side::Offered(caller) {
            (&mut stream.reader, StreamEnd::Reader)
        } else {
            return Err(Error::Stale);
        };
        if full {
            return Err(Error::Limit);
        }
        *side = Side::Held(caller);
        let id = StreamId {
            process: caller,
            key,
        };
        Ok((id, end))
    }

    /// Appends as much of `bytes` as fits, at most [`STREAM_COPY`], and returns
    /// how much that was.
    ///
    /// `Busy` when the stream is full, `PeerGone` when the reader is gone,
    /// `Invalid` for the reading end.
    pub fn write(
        &mut self,
        pool: &mut Pool<'_>,
        id: StreamId,
        bytes: &[u8],
    ) -> Result<(usize, WakeSet), Error> {
        let (stream, end) = self.held(id)?;
        if end != StreamEnd::Writer {
            return Err(Error::Invalid);
        }
        let block = stream.block.as_ref().ok_or(Error::PeerGone)?;
        let mut wake = WakeSet::EMPTY;
        if bytes.is_empty() {
            return Ok((0, wake));
        }
        let capacity = block.size();
        let room = capacity.saturating_sub(stream.length);
        let count = bytes.len().min(room).min(STREAM_COPY);
        if count == 0 {
            return Err(Error::Busy);
        }
        // A block is never empty, so there is no division by zero.
        let at = (stream.start + stream.length) % capacity.max(1);
        let (first, second) = bytes
            .get(..count)
            .and_then(|bytes| bytes.split_at_checked(count.min(capacity - at)))
            .ok_or(Error::Invalid)?;
        pool.write(block, at, first);
        pool.write(block, 0, second);
        if stream.length == 0 {
            stream.reader.wake(&mut wake);
        }
        stream.length += count;
        Ok((count, wake))
    }

    /// Moves the oldest bytes into `into`, at most [`STREAM_COPY`], and returns
    /// how many. 0 is the end: the writer closed and everything has been read.
    ///
    /// `Busy` when the stream is empty, `PeerGone` when it is empty and the
    /// writer died, `Invalid` for the writing end or an `into` of no bytes.
    pub fn read(
        &mut self,
        pool: &Pool<'_>,
        id: StreamId,
        into: &mut [u8],
    ) -> Result<(usize, WakeSet), Error> {
        let (stream, end) = self.held(id)?;
        if end != StreamEnd::Reader || into.is_empty() {
            return Err(Error::Invalid);
        }
        let mut wake = WakeSet::EMPTY;
        if stream.length == 0 {
            return match stream.writer {
                Side::Closed => Ok((0, wake)),
                Side::Gone => Err(Error::PeerGone),
                Side::Offered(_) | Side::Held(_) => Err(Error::Busy),
            };
        }
        // There while the reader holds its end.
        let block = stream.block.as_ref().ok_or(Error::Stale)?;
        let capacity = block.size();
        let count = into.len().min(stream.length).min(STREAM_COPY);
        let (first, second) = into
            .get_mut(..count)
            .and_then(|into| into.split_at_mut_checked(count.min(capacity - stream.start)))
            .ok_or(Error::Invalid)?;
        pool.read(block, stream.start, first);
        pool.read(block, 0, second);
        if stream.length == capacity {
            stream.writer.wake(&mut wake);
        }
        stream.start = (stream.start + count) % capacity.max(1);
        stream.length -= count;
        Ok((count, wake))
    }

    /// Closes the end. For the writer the reader still gets what was written and
    /// then the end. For the reader the bytes are thrown away.
    pub fn close(&mut self, pool: &mut Pool<'_>, id: StreamId) -> Result<WakeSet, Error> {
        let (stream, end) = self.held(id)?;
        let mut wake = WakeSet::EMPTY;
        match end {
            StreamEnd::Writer => stream.end_writer(Side::Closed, &mut wake),
            StreamEnd::Reader => stream.end_reader(pool, &mut wake),
        }
        if stream.finished() {
            self.streams.remove(id.key);
        }
        Ok(wake)
    }

    /// The creator ends a stream whose offer nobody has accepted, and frees
    /// everything at once. The handle gives nothing from then on. It also works
    /// after the creator has closed its writing end.
    ///
    /// `Busy` if there is no offer that waits: the peer has accepted, or the
    /// peer died first. Nothing changes then, and the caller closes its end as
    /// usual. `Stale` unless the stream is one that the caller made.
    pub fn withdraw(&mut self, pool: &mut Pool<'_>, id: StreamId) -> Result<(), Error> {
        self.processes.get(id.process)?;
        let stream = self.streams.get_mut(id.key).ok_or(Error::Stale)?;
        if stream.creator != id.process {
            return Err(Error::Stale);
        }
        if !(stream.writer.offered() || stream.reader.offered()) {
            return Err(Error::Busy);
        }
        stream.release(pool);
        self.streams.remove(id.key);
        Ok(())
    }

    /// Gives up an offer that was made to the caller and that it cannot take.
    /// The maker sees its peer as dead. `Stale` as [`Self::accept`].
    pub fn refuse(
        &mut self,
        pool: &mut Pool<'_>,
        caller: ProcessId,
        handle: &[u8; HANDLE],
    ) -> Result<WakeSet, Error> {
        self.processes.get(caller)?;
        let key = Key::from_handle(HANDLE_KIND, handle).ok_or(Error::Stale)?;
        let stream = self.streams.get_mut(key).ok_or(Error::Stale)?;
        let mut wake = WakeSet::EMPTY;
        if stream.writer == Side::Offered(caller) {
            stream.end_writer(Side::Gone, &mut wake);
        } else if stream.reader == Side::Offered(caller) {
            stream.end_reader(pool, &mut wake);
        } else {
            return Err(Error::Stale);
        }
        if stream.finished() {
            self.streams.remove(key);
        }
        Ok(wake)
    }

    /// How many more offers the process can accept.
    pub fn room(&self, process: ProcessId) -> usize {
        STREAM_ENDS.saturating_sub(self.count(process))
    }

    /// For the reading end: `Some(true)` when bytes wait, `Some(false)` when
    /// more may come, `None` when none will.
    pub fn readable(&self, id: StreamId) -> Option<bool> {
        self.processes.get(id.process).ok()?;
        let (_, stream) = self.streams.iter().find(|(key, _)| *key == id.key)?;
        if stream.reader != Side::Held(id.process) {
            return None;
        }
        match (stream.length, stream.writer) {
            (0, Side::Closed | Side::Gone) => None,
            (length, _) => Some(length > 0),
        }
    }

    /// The stream of an end that is open, and which end it is.
    fn held(&mut self, id: StreamId) -> Result<(&mut Stream, StreamEnd), Error> {
        self.processes.get(id.process)?;
        let stream = self.streams.get_mut(id.key).ok_or(Error::Stale)?;
        let end = if stream.writer == Side::Held(id.process) {
            StreamEnd::Writer
        } else if stream.reader == Side::Held(id.process) {
            StreamEnd::Reader
        } else {
            return Err(Error::Stale);
        };
        Ok((stream, end))
    }

    fn count(&self, process: ProcessId) -> usize {
        self.streams
            .iter()
            .filter(|(_, stream)| stream.counts_for(process))
            .count()
    }
}

impl Default for Streams {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests;
