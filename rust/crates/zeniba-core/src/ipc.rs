//! Everything that processes use to talk and to wait, as one structure.
//!
//! The board puts one [`Ipc`] behind one lock. The calls of the parts are
//! reached through its fields. Only [`Ipc::start`] and [`Ipc::close_all`] can
//! begin and end a process, so no part is ever left behind. The calls of
//! streams and buffers take [`Ipc::pool`].

use crate::buffers::Buffers;
use crate::events::Events;
use crate::id::{ProcessId, WakeSet};
use crate::ops::{Completion, OPERATIONS, Operations};
use crate::pool::Pool;
use crate::requests::{RequestValues, Requests};
use crate::streams::Streams;
use crate::timers::Timers;
use crate::topics::{TopicValues, Topics};
use crate::{Error, Time};

/// What the end of a process leaves for the caller to do.
#[must_use = "wake the processes and release what the results refer to"]
#[derive(Debug, PartialEq, Eq)]
pub struct Closed {
    /// The processes that may go on.
    pub wake: WakeSet,
    /// The results of its operations that nobody took.
    pub results: [Option<Completion>; OPERATIONS],
}

/// Never replace a part, as with `mem::take`: the new one does not know the live
/// processes, and `close_all` would stop half way.
pub struct Ipc<'m> {
    pub requests: Requests<'m>,
    pub topics: Topics<'m>,
    pub streams: Streams,
    pub buffers: Buffers,
    pub operations: Operations,
    pub timers: Timers,
    pub events: Events,
    /// The memory of streams and buffers.
    pub pool: Pool<'m>,
    /// The memory has been given. No process starts without it.
    lent: bool,
}

impl<'m> Ipc<'m> {
    /// The lent memory may hold anything and may be PSRAM. The pool takes what
    /// it can of `pool`, up to [`crate::POOL`] bytes.
    pub const fn new(
        requests: &'m mut RequestValues,
        topics: &'m mut TopicValues,
        pool: &'m mut [u8],
    ) -> Self {
        Self {
            requests: Requests::new(requests),
            topics: Topics::new(topics),
            pool: Pool::new(pool),
            lent: true,
            ..Self::empty()
        }
    }

    /// Without the lent memory, which [`Self::lend`] gives it. It is a
    /// constant, so that the image links it into its place: it is larger than
    /// half of a stack.
    pub const fn empty() -> Self {
        Self {
            requests: Requests::empty(),
            topics: Topics::empty(),
            streams: Streams::new(),
            buffers: Buffers::new(),
            operations: Operations::new(),
            timers: Timers::new(),
            events: Events::new(),
            pool: Pool::empty(),
            lent: false,
        }
    }

    /// Gives an [`Self::empty`] one its memory, as for [`Self::new`]. Until
    /// then [`Self::start`] refuses, so nothing is sent that has no place.
    /// `Busy` if it has its memory: that may be in use.
    pub fn lend(
        &mut self,
        requests: &'m mut RequestValues,
        topics: &'m mut TopicValues,
        pool: &'m mut [u8],
    ) -> Result<(), Error> {
        if self.lent {
            return Err(Error::Busy);
        }
        self.lent = true;
        self.requests.lend(requests);
        self.topics.lend(topics);
        self.pool.lend(pool);
        Ok(())
    }

    /// The earliest time at which [`Self::expire`] has something to do.
    pub fn next_deadline(&self) -> Option<Time> {
        let requests = self.requests.next_deadline();
        requests
            .into_iter()
            .chain(self.timers.next_deadline())
            .min()
    }

    /// Ends the requests whose time is over and marks the due timers.
    pub fn expire(&mut self, now: Time) -> WakeSet {
        self.requests.expire(now).union(self.timers.expire(now))
    }

    /// `Busy` while the slot still holds a process that was not closed,
    /// `Invalid` before the memory is lent.
    pub fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        if !self.lent {
            return Err(Error::Invalid);
        }
        // The parts begin and end together, so only the first can refuse.
        self.requests.start(process)?;
        self.topics.start(process)?;
        self.streams.start(process)?;
        self.buffers.start(process)?;
        self.operations.start(process)?;
        self.timers.start(process)?;
        self.events.start(process)
    }

    /// Ends everything of the process: its requests and name, its topics and
    /// subscriptions, its ends of streams, its buffer handles and grants, its
    /// operations, timers and events. `Stale` changes nothing.
    ///
    /// The ways to other processes go first, then what is its own. The caller
    /// holds the lock throughout, so nobody sees a half closed process.
    pub fn close_all(&mut self, process: ProcessId) -> Result<Closed, Error> {
        // Only the first can refuse, as in `start`.
        let mut wake = self.requests.close_all(process)?;
        wake = wake.union(self.topics.close_all(process)?);
        wake = wake.union(self.streams.close_all(&mut self.pool, process)?);
        self.buffers.close_all(&mut self.pool, process)?;
        let results = self.operations.close_all(process)?;
        self.timers.close_all(process)?;
        self.events.close_all(process)?;
        Ok(Closed { wake, results })
    }
}

#[cfg(test)]
mod tests;
