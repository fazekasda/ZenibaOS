//! The streams of one process: the ends and offers that it holds, by the
//! numbers of their objects. `DESIGN.md` says who frees each.
//!
//! An object that has been closed or collected is only marked here, as that
//! happens without `Ipc`. [`Pipes::tidy`] gives it up.

use core::num::NonZeroU64;

use zeniba_core::codec::{HANDLE, Item, Reader};
use zeniba_core::{Error, Ipc, ProcessId, STREAM_ENDS, StreamEnd, StreamId, WakeSet};

use crate::peers::Name;

/// End objects at once. `zeniba-core` allows [`STREAM_ENDS`]; those whose
/// stream is over take a place here and none there.
pub(crate) const ENDS: usize = 16;
/// Offers at once, and in one message.
pub(crate) const OFFERS: usize = STREAM_ENDS;

#[derive(Clone, Copy)]
pub(crate) struct End {
    pub number: NonZeroU64,
    /// `None` when the other side had gone before this one was taken.
    pub id: Option<StreamId>,
    /// `None` when that is not known, which it is not for such an end.
    pub writer: Option<bool>,
    closed: bool,
}

#[derive(Clone, Copy)]
pub(crate) struct Offer {
    pub number: NonZeroU64,
    /// The end of the maker.
    pub id: StreamId,
    pub peer: ProcessId,
    pub handle: [u8; HANDLE],
    /// The service that it was made for, `None` for a call.
    pub name: Option<Name>,
    closed: bool,
}

/// The maker's ends of the offers that went with a request or a reply.
pub(crate) type Sent = [Option<StreamId>; OFFERS];
/// The numbers of the offers in a message that is to go.
pub(crate) type Going = [Option<NonZeroU64>; OFFERS];

pub(crate) struct Pipes {
    ends: [Option<End>; ENDS],
    offers: [Option<Offer>; OFFERS],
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
    pub(crate) const fn new() -> Self {
        Self {
            ends: [None; ENDS],
            offers: [None; OFFERS],
        }
    }

    pub(crate) fn reset(&mut self) {
        let Self { ends, offers } = self;
        ends.fill(None);
        offers.fill(None);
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
        if let Some(free) = self.offers.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(Offer {
                number: numbers.1,
                id,
                peer,
                handle,
                name,
                closed: false,
            });
        }
        Ok(())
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
                    *sent = Some(offer.id);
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
    }

    /// Whether [`Self::tidy`] has something to do.
    pub(crate) fn untidy(&self) -> bool {
        self.ends.iter().flatten().any(|end| end.closed)
            || self.offers.iter().flatten().any(|offer| offer.closed)
    }

    /// Gives up what has been closed.
    pub(crate) fn tidy(&mut self, ipc: &mut Ipc<'_>, wake: &mut WakeSet) {
        for entry in &mut self.offers {
            if let Some(offer) = entry.filter(|offer| offer.closed) {
                // The peer cannot have accepted what it was never sent.
                let _ = ipc.streams.withdraw(&mut ipc.pool, offer.id);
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

/// Gives up the streams of offers that went with a message which nobody will
/// take. One that the peer has accepted is the peer's and stays.
pub(crate) fn withdraw(ipc: &mut Ipc<'_>, sent: &Sent) {
    for id in sent.iter().flatten() {
        let _ = ipc.streams.withdraw(&mut ipc.pool, *id);
    }
}
