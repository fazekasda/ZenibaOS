//! The streams and shared buffers of one process: the ends, buffers and offers
//! that it holds, by the numbers of their objects. `DESIGN.md` says who frees
//! each.
//!
//! An object that has been closed or collected is only marked here, as that
//! happens without `Ipc`. [`Pipes::tidy`] gives it up.

use core::num::NonZeroU64;

use zeniba_core::codec::{HANDLE, Item, Reader};
use zeniba_core::{BUFFER_HANDLES, BufferId, Buffers};
use zeniba_core::{Error, Ipc, ProcessId, STREAM_ENDS, StreamEnd, StreamId, WakeSet};

use crate::peers::Name;

/// End objects at once. `zeniba-core` allows [`STREAM_ENDS`]; those whose
/// stream is over take a place here and none there.
pub(crate) const ENDS: usize = 16;
/// Offers at once, and in one message.
pub(crate) const OFFERS: usize = STREAM_ENDS;
/// Buffer objects at once, as many as `zeniba-core` allows. Those that are
/// closed take a place until the next look of the runner.
pub(crate) const HELD: usize = BUFFER_HANDLES;

#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) struct End {
    pub number: NonZeroU64,
    /// `None` when the other side had gone before this one was taken.
    pub id: Option<StreamId>,
    /// `None` when that is not known, which it is not for such an end.
    pub writer: Option<bool>,
    closed: bool,
}

#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) struct Held {
    pub number: NonZeroU64,
    /// `None` when the grant gave nothing any more when it was taken.
    pub id: Option<BufferId>,
    /// Bytes written, of the `size` that it takes.
    pub len: u32,
    pub size: u32,
    pub sealed: bool,
    closed: bool,
}

#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) struct Offer {
    pub number: NonZeroU64,
    /// The maker's end of the stream, `None` for a grant of a buffer.
    pub stream: Option<StreamId>,
    pub peer: ProcessId,
    pub handle: [u8; HANDLE],
    /// The service that it was made for, `None` for a call.
    pub name: Option<Name>,
    closed: bool,
}

/// What takes back an offer that has gone.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) enum Offered {
    Stream(StreamId),
    Grant([u8; HANDLE]),
}

/// The offers that went with a request or a reply.
pub(crate) type Sent = [Option<Offered>; OFFERS];
/// The numbers of the offers in a message that is to go.
pub(crate) type Going = [Option<NonZeroU64>; OFFERS];

#[cfg_attr(test, derive(Debug))]
pub(crate) struct Pipes {
    ends: [Option<End>; ENDS],
    offers: [Option<Offer>; OFFERS],
    buffers: [Option<Held>; HELD],
}

/// The handle items of a message.
pub(crate) fn handles(bytes: &[u8]) -> impl Iterator<Item = [u8; HANDLE]> {
    let mut reader = Reader::new(bytes);
    core::iter::from_fn(move || reader.read().ok().flatten()).filter_map(|item| match item {
        Item::Handle(handle) => Some(handle),
        _ => None,
    })
}

impl Pipes {
    /// Puts something into every field, for the test of [`Self::reset`].
    #[cfg(test)]
    pub(crate) fn fill_all(&mut self, ids: &crate::testing::Ids) {
        let Self {
            ends,
            offers,
            buffers,
        } = self;
        let number = NonZeroU64::MIN;
        ends.fill(Some(End {
            number,
            id: Some(ids.stream),
            writer: Some(true),
            closed: true,
        }));
        offers.fill(Some(Offer {
            number,
            stream: Some(ids.stream),
            peer: ids.process,
            handle: [1; HANDLE],
            name: Some(Name::new("name")),
            closed: true,
        }));
        buffers.fill(Some(Held {
            number,
            id: Some(ids.buffer),
            len: 1,
            size: 1,
            sealed: true,
            closed: true,
        }));
    }

    pub(crate) const fn new() -> Self {
        Self {
            ends: [None; ENDS],
            offers: [None; OFFERS],
            buffers: [None; HELD],
        }
    }

    pub(crate) fn reset(&mut self) {
        let Self {
            ends,
            offers,
            buffers,
        } = self;
        ends.fill(None);
        offers.fill(None);
        buffers.fill(None);
    }

    pub(crate) fn end(&self, number: NonZeroU64) -> Option<End> {
        let mut all = self.ends.iter().flatten();
        all.find(|end| end.number == number && !end.closed).copied()
    }

    pub(crate) fn offers(&self) -> impl Iterator<Item = Offer> {
        let all = self.offers.iter().flatten();
        all.filter(|offer| !offer.closed).copied()
    }

    fn room(&self) -> bool {
        self.ends.iter().any(Option::is_none) && self.offers.iter().any(Option::is_none)
    }

    /// Makes a stream with the end `writer` for the caller and an offer of the
    /// other one to `peer`.
    #[allow(clippy::too_many_arguments, reason = "the parts of a new stream")]
    pub(crate) fn create(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        peer: ProcessId,
        name: Option<Name>,
        writer: bool,
        capacity: usize,
        numbers: (NonZeroU64, NonZeroU64),
    ) -> Result<(), Error> {
        if !self.room() {
            return Err(Error::Limit);
        }
        let own = match writer {
            true => StreamEnd::Writer,
            false => StreamEnd::Reader,
        };
        let (id, handle) = ipc
            .streams
            .create(&mut ipc.pool, process, own, capacity, peer)?;
        self.add_end(End {
            number: numbers.0,
            id: Some(id),
            writer: Some(writer),
            closed: false,
        });
        self.add_offer(Offer {
            number: numbers.1,
            stream: Some(id),
            peer,
            handle,
            name,
            closed: false,
        });
        Ok(())
    }

    fn add_offer(&mut self, offer: Offer) {
        if let Some(free) = self.offers.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(offer);
        }
    }

    pub(crate) fn buffer(&self, number: NonZeroU64) -> Option<Held> {
        let mut all = self.buffers.iter().flatten();
        all.find(|held| held.number == number && !held.closed)
            .copied()
    }

    /// How many more buffers there is a place for.
    pub(crate) fn room_for_buffers(&self) -> usize {
        self.buffers.iter().filter(|entry| entry.is_none()).count()
    }

    fn add_buffer(&mut self, held: Held) {
        if let Some(free) = self.buffers.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(held);
        }
    }

    /// Makes an empty buffer of `size` bytes for the object `number`.
    pub(crate) fn make_buffer(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        size: u32,
        number: NonZeroU64,
    ) -> Result<(), Error> {
        if self.room_for_buffers() == 0 {
            return Err(Error::Limit);
        }
        let id = ipc.buffers.create(&mut ipc.pool, process, size as usize)?;
        self.add_buffer(Held {
            number,
            id: Some(id),
            len: 0,
            size,
            sealed: false,
            closed: false,
        });
        Ok(())
    }

    /// Appends to the buffer `number`, and says how much it took.
    pub(crate) fn fill(
        &mut self,
        ipc: &mut Ipc<'_>,
        number: NonZeroU64,
        bytes: &[u8],
    ) -> Result<usize, Error> {
        let held = self.open_buffer(number)?;
        let id = held.id.ok_or(Error::Stale)?;
        let count = ipc.buffers.write(&mut ipc.pool, id, bytes)?;
        held.len = held.len.saturating_add(count as u32);
        Ok(count)
    }

    pub(crate) fn seal(&mut self, ipc: &mut Ipc<'_>, number: NonZeroU64) -> Result<(), Error> {
        let held = self.open_buffer(number)?;
        ipc.buffers.seal(held.id.ok_or(Error::Stale)?)?;
        held.sealed = true;
        Ok(())
    }

    /// Makes an offer of the buffer to `peer` for the object `offer`.
    pub(crate) fn grant(
        &mut self,
        ipc: &mut Ipc<'_>,
        number: NonZeroU64,
        peer: ProcessId,
        name: Option<Name>,
        offer: NonZeroU64,
    ) -> Result<(), Error> {
        if self.offers.iter().all(Option::is_some) {
            return Err(Error::Limit);
        }
        let id = self.open_buffer(number)?.id.ok_or(Error::Stale)?;
        let handle = ipc.buffers.grant(id, peer)?;
        self.add_offer(Offer {
            number: offer,
            stream: None,
            peer,
            handle,
            name,
            closed: false,
        });
        Ok(())
    }

    fn open_buffer(&mut self, number: NonZeroU64) -> Result<&mut Held, Error> {
        let mut all = self.buffers.iter_mut().flatten();
        all.find(|held| held.number == number && !held.closed)
            .ok_or(Error::Stale)
    }

    /// Takes the buffer that `handle` grants, as [`Self::accept`] does an end.
    pub(crate) fn accept_buffer(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        handle: &[u8; HANDLE],
        number: NonZeroU64,
        closed: bool,
    ) {
        let id = ipc.buffers.accept(process, handle).ok();
        let len = id.and_then(|id| ipc.buffers.length(id).ok());
        let len = len.map_or(0, |len| len as u32);
        self.add_buffer(Held {
            number,
            id,
            len,
            size: len,
            sealed: true,
            closed,
        });
    }

    fn add_end(&mut self, end: End) -> bool {
        let free = self.ends.iter_mut().find(|entry| entry.is_none());
        free.map(|free| *free = Some(end)).is_some()
    }

    /// How many more ends there is a place for.
    pub(crate) fn room_for_ends(&self) -> usize {
        self.ends.iter().filter(|entry| entry.is_none()).count()
    }

    /// Takes the end that `handle` offers, for the object `number`, which the
    /// program may have closed already. One that offers nothing any more
    /// gives an end that is over. The caller has seen that there is room.
    pub(crate) fn accept(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        handle: &[u8; HANDLE],
        number: NonZeroU64,
        closed: bool,
    ) {
        let (id, writer) = match ipc.streams.accept(process, handle) {
            Ok((id, end)) => (Some(id), Some(end == StreamEnd::Writer)),
            Err(_) => (None, None),
        };
        self.add_end(End {
            number,
            id,
            writer,
            closed,
        });
    }

    /// The ends of these offers, which are spent now.
    pub(crate) fn spend(&mut self, going: &Going) -> Sent {
        let mut sent = [None; OFFERS];
        for (number, sent) in going.iter().zip(&mut sent) {
            for entry in &mut self.offers {
                if let Some(offer) = entry.filter(|offer| Some(offer.number) == *number) {
                    *sent = Some(match offer.stream {
                        Some(id) => Offered::Stream(id),
                        None => Offered::Grant(offer.handle),
                    });
                    *entry = None;
                }
            }
        }
        sent
    }

    /// An object was closed or collected.
    pub(crate) fn close(&mut self, number: NonZeroU64) {
        for end in self.ends.iter_mut().flatten() {
            end.closed |= end.number == number;
        }
        for offer in self.offers.iter_mut().flatten() {
            offer.closed |= offer.number == number;
        }
        for held in self.buffers.iter_mut().flatten() {
            held.closed |= held.number == number;
        }
    }

    /// Whether [`Self::tidy`] has something to do.
    pub(crate) fn untidy(&self) -> bool {
        self.ends.iter().flatten().any(|end| end.closed)
            || self.offers.iter().flatten().any(|offer| offer.closed)
            || self.buffers.iter().flatten().any(|held| held.closed)
    }

    /// Gives up what has been closed.
    pub(crate) fn tidy(&mut self, ipc: &mut Ipc<'_>, process: ProcessId, wake: &mut WakeSet) {
        for entry in &mut self.offers {
            if let Some(offer) = entry.filter(|offer| offer.closed) {
                // The peer cannot have accepted what it was never sent.
                match offer.stream {
                    Some(id) => withdraw_one(ipc, process, &Offered::Stream(id)),
                    None => withdraw_one(ipc, process, &Offered::Grant(offer.handle)),
                }
                *entry = None;
            }
        }
        for entry in &mut self.buffers {
            if let Some(held) = entry.filter(|held| held.closed) {
                if let Some(id) = held.id {
                    let _ = ipc.buffers.close(&mut ipc.pool, id);
                }
                *entry = None;
            }
        }
        for entry in &mut self.ends {
            if let Some(end) = entry.filter(|end| end.closed) {
                if let Some(id) = end.id
                    && let Ok(woken) = ipc.streams.close(&mut ipc.pool, id)
                {
                    *wake = wake.union(woken);
                }
                *entry = None;
            }
        }
    }
}

/// Gives up the offers that went with a message which nobody will take. What
/// the peer has accepted is the peer's and stays.
pub(crate) fn withdraw(ipc: &mut Ipc<'_>, process: ProcessId, sent: &Sent) {
    for offered in sent.iter().flatten() {
        withdraw_one(ipc, process, offered);
    }
}

fn withdraw_one(ipc: &mut Ipc<'_>, process: ProcessId, offered: &Offered) {
    // Each fails only for what is the peer's by now or is gone.
    let _ = match offered {
        Offered::Stream(id) => ipc.streams.withdraw(&mut ipc.pool, *id),
        Offered::Grant(handle) => ipc.buffers.withdraw(&mut ipc.pool, process, handle),
    };
}

/// Refuses the offer `handle`, of a stream or a buffer, that was made to the
/// process.
pub(crate) fn refuse(
    ipc: &mut Ipc<'_>,
    process: ProcessId,
    handle: &[u8; HANDLE],
    wake: &mut WakeSet,
) {
    if Buffers::is_grant(handle) {
        let _ = ipc.buffers.refuse(&mut ipc.pool, process, handle);
    } else if let Ok(woken) = ipc.streams.refuse(&mut ipc.pool, process, handle) {
        *wake = wake.union(woken);
    }
}
