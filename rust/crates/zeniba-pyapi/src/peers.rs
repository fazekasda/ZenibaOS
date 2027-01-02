//! What one process has with others: its service, its subscriptions and the
//! requests it has taken, as the module `ipc` asks and the runner serves.
//!
//! Every receiving call takes in the second part of its wait. Until the
//! program has the value it stays in [`Peers`], so a wait that ends otherwise
//! leaves it for the next call of the same object.

use core::num::NonZeroU64;

use zeniba_core::codec::HANDLE;
use zeniba_core::{Buffers, Error, Ipc, ProcessId, StreamEnd, Time, TimerId, WakeSet};
use zeniba_core::{MESSAGE, News, RequestId, STREAM_COPY, SubscriptionId, Target, Token};

use crate::pipes::{Going, OFFERS, Pipes, Sent, handles, refuse, withdraw};
use crate::process::{Short, WAITS, cancel, next_object};

/// The longest name of a service or topic.
pub(crate) const NAME_MAX: usize = zeniba_core::NAME_MAX;
/// Subscriptions at once, as `zeniba-core` allows.
const SUBSCRIPTIONS: usize = zeniba_core::SUBSCRIPTIONS;
/// Requests that were taken and not answered, the oldest of which goes.
const CALLS: usize = 8;

pub(crate) type Name = Short<NAME_MAX>;

/// Whom a stream is made for.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) enum To {
    Service(Name),
    Call(NonZeroU64),
}

/// What `ipc` waits for.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) enum Ask {
    Serve {
        number: NonZeroU64,
        name: Name,
    },
    Subscribe {
        number: NonZeroU64,
        name: Name,
    },
    Publish {
        name: Name,
    },
    Unpublish {
        name: Name,
    },
    Request {
        name: Name,
        timeout_ms: u32,
        /// With the offers that went with it.
        sent: Option<(RequestId, Sent)>,
    },
    /// A new stream with the end `writer` for the caller. `numbers` are
    /// those of its end and of the offer.
    Stream {
        to: To,
        writer: bool,
        capacity: u32,
        numbers: (NonZeroU64, NonZeroU64),
    },
    /// Up to `len` bytes of the stream. The outcome is how many, or less than
    /// 0, an `errno`.
    Read {
        stream: NonZeroU64,
        len: usize,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
    /// A new shared buffer for the object `number`.
    Buffer {
        number: NonZeroU64,
        size: u32,
    },
    /// The chunk `slot` into the buffer, with the outcome as for
    /// [`Self::Read`].
    Fill {
        buffer: NonZeroU64,
        slot: usize,
    },
    Seal {
        buffer: NonZeroU64,
    },
    /// An offer of the buffer to `to`, for the object `number`.
    Grant {
        buffer: NonZeroU64,
        to: To,
        number: NonZeroU64,
    },
    /// A piece of the chunk `slot` into the stream, with the outcome as for
    /// [`Self::Read`].
    Write {
        stream: NonZeroU64,
        slot: usize,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
    Reply {
        call: NonZeroU64,
    },
    /// The next request of the service, which gets the number `call`.
    Recv {
        service: NonZeroU64,
        call: NonZeroU64,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
    /// The next value of the subscription.
    News {
        subscription: NonZeroU64,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
}

impl Ask {
    /// Whether it takes something for the program or hands its bytes on, which
    /// only the wait on top may do: a call of a function that runs meanwhile
    /// can close the object. A request is sent at once and its reply taken so.
    fn only_on_top(&self) -> bool {
        matches!(
            self,
            Self::Recv { .. }
                | Self::News { .. }
                | Self::Read { .. }
                | Self::Write { .. }
                | Self::Fill { .. }
                | Self::Request { sent: Some(_), .. }
        )
    }

    /// The object whose close ends the wait.
    pub(crate) fn object(&self) -> Option<NonZeroU64> {
        match *self {
            Self::Recv { service, .. } => Some(service),
            Self::News { subscription, .. } => Some(subscription),
            Self::Read { stream, .. } | Self::Write { stream, .. } => Some(stream),
            Self::Fill { buffer, .. } | Self::Seal { buffer } | Self::Grant { buffer, .. } => {
                Some(buffer)
            }
            _ => None,
        }
    }
}

/// What the runner delivers: 0, an `errno` of `ipc`, or [`BAD_VALUE`].
pub(crate) const OK: i32 = 0;
/// A name or an argument that `zeniba-core` refuses: `ValueError`.
pub(crate) const BAD_VALUE: i32 = -1;
/// An offer that cannot go with the message.
pub(crate) const BAD_OFFER: i32 = -2;
/// A stream from the process to itself.
pub(crate) const BAD_PEER: i32 = -3;
/// `ENOMEM`: the pool has no room for a stream.
const NO_MEMORY: i32 = 12;

pub(crate) fn code(error: Error) -> i32 {
    match error {
        Error::Invalid => BAD_VALUE,
        Error::Missing => 2,
        Error::Busy => 16,
        Error::PeerGone | Error::Stale => 104,
        Error::Timeout => 110,
        _ => 105,
    }
}

#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
struct Open<T> {
    number: NonZeroU64,
    id: T,
    closed: bool,
}

/// What the inbox shows of `zeniba-core` and has not taken from there.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
enum Seen {
    Nothing,
    /// The request for the object `call`, `None` once that is closed.
    Request {
        call: Option<NonZeroU64>,
        id: RequestId,
    },
    News {
        subscription: SubscriptionId,
        sequence: u64,
    },
    /// A reply with ends. `zeniba-core` has given it up already.
    Reply {
        operation: Option<u32>,
    },
}

/// An end that a value offers, and the number of its object.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
struct Coming {
    handle: [u8; HANDLE],
    number: NonZeroU64,
    /// The object has been closed or collected already.
    closed: bool,
    /// Whether it writes, `None` for an end that offers nothing any more.
    writes: Option<bool>,
    /// The bytes of a granted buffer, `None` for a stream and for a grant
    /// that gives nothing any more.
    len: Option<u32>,
}

#[cfg_attr(test, derive(Debug))]
pub(crate) struct Peers {
    service: Option<Open<Token>>,
    subscriptions: [Option<Open<SubscriptionId>>; SUBSCRIPTIONS],
    calls: [Option<(NonZeroU64, RequestId)>; CALLS],
    /// The bytes that the next call sends.
    pub outbox: [u8; MESSAGE],
    pub outbox_len: usize,
    /// The value that is being made, which is in the inbox from the look at
    /// it to the end of the second part of its wait, in one slice.
    inbox: [u8; MESSAGE],
    inbox_len: usize,
    seen: Seen,
    /// The program has the value, so `zeniba-core` may take it.
    made: bool,
    pub pipes: Pipes,
    /// The offers in the outbox.
    pub going: Going,
    /// The ends that the value of the inbox offers, in its order.
    ends: [Option<Coming>; OFFERS],
    /// What each wait of a write has to write, and how much that is.
    pub chunks: [([u8; STREAM_COPY], usize); WAITS],
    /// What a read took, until the program has it, and of which stream.
    piece: [u8; STREAM_COPY],
    piece_len: usize,
    piece_of: Option<NonZeroU64>,
}

impl Peers {
    /// Puts something into every field, for the test of [`Self::reset`].
    #[cfg(test)]
    pub(crate) fn fill_all(&mut self, ids: &crate::testing::Ids) {
        let Self {
            service,
            subscriptions,
            calls,
            outbox,
            outbox_len,
            inbox,
            inbox_len,
            seen,
            made,
            pipes,
            going,
            ends,
            chunks,
            piece,
            piece_len,
            piece_of,
        } = self;
        let number = NonZeroU64::MIN;
        *service = Some(Open {
            number,
            id: ids.token,
            closed: true,
        });
        subscriptions.fill(Some(Open {
            number,
            id: ids.subscription,
            closed: true,
        }));
        calls.fill(Some((number, ids.request)));
        outbox.fill(1);
        *outbox_len = 1;
        inbox.fill(1);
        *inbox_len = 1;
        *seen = Seen::Reply { operation: Some(1) };
        *made = true;
        pipes.fill_all(ids);
        going.fill(Some(number));
        ends.fill(Some(Coming {
            handle: [1; HANDLE],
            number,
            closed: true,
            writes: Some(true),
            len: Some(1),
        }));
        chunks.fill(([1; STREAM_COPY], 1));
        piece.fill(1);
        *piece_len = 1;
        *piece_of = Some(number);
    }

    pub(crate) const fn new() -> Self {
        Self {
            service: None,
            subscriptions: [None; SUBSCRIPTIONS],
            calls: [None; CALLS],
            outbox: [0; MESSAGE],
            outbox_len: 0,
            inbox: [0; MESSAGE],
            inbox_len: 0,
            seen: Seen::Nothing,
            made: false,
            pipes: Pipes::new(),
            going: [None; OFFERS],
            ends: [None; OFFERS],
            chunks: [([0; STREAM_COPY], 0); WAITS],
            piece: [0; STREAM_COPY],
            piece_len: 0,
            piece_of: None,
        }
    }

    /// As [`Self::new`], in place: see [`crate::process::ProcessState::new`].
    pub(crate) fn reset(&mut self) {
        let Self {
            service,
            subscriptions,
            calls,
            outbox,
            outbox_len,
            inbox,
            inbox_len,
            seen,
            made,
            pipes,
            going,
            ends,
            chunks,
            piece,
            piece_len,
            piece_of,
        } = self;
        *service = None;
        subscriptions.fill(None);
        calls.fill(None);
        outbox.fill(0);
        *outbox_len = 0;
        inbox.fill(0);
        *inbox_len = 0;
        *seen = Seen::Nothing;
        *made = false;
        pipes.reset();
        going.fill(None);
        ends.fill(None);
        for (chunk, len) in chunks {
            chunk.fill(0);
            *len = 0;
        }
        piece.fill(0);
        *piece_len = 0;
        *piece_of = None;
    }

    /// The value that came.
    pub(crate) fn inbox(&self) -> &[u8] {
        self.inbox.get(..self.inbox_len).unwrap_or_default()
    }

    /// The program has the value.
    pub(crate) fn taken(&mut self) {
        self.made = true;
    }

    /// Whether [`Self::commit`] has something to do.
    pub(crate) fn made(&self) -> bool {
        self.made
    }

    /// Takes from `zeniba-core` what the program has by now. It comes before
    /// anything else that is done there for the process. A value that could
    /// not be made has stayed where it was.
    pub(crate) fn commit(&mut self, ipc: &mut Ipc<'_>, process: ProcessId, now: Time) {
        if !core::mem::take(&mut self.made) {
            return;
        }
        match core::mem::replace(&mut self.seen, Seen::Nothing) {
            Seen::Nothing => {}
            // One that has ended meanwhile is not to be answered, and what
            // it offered is its sender's to withdraw.
            Seen::Request { call, id } => {
                if ipc.requests.accept(process, id).is_ok() {
                    if let Some(call) = call {
                        self.keep(ipc, process, now, call, id);
                    }
                    self.accept(ipc, process);
                }
            }
            Seen::Reply { .. } => self.accept(ipc, process),
            Seen::News {
                subscription,
                sequence,
            } => {
                let _ = ipc.topics.seen(subscription, sequence);
            }
        }
        self.ends = [None; OFFERS];
    }

    /// Notes what answers the request `id`. A full table drops one that can
    /// no longer be answered, else the oldest.
    fn keep(
        &mut self,
        ipc: &Ipc<'_>,
        process: ProcessId,
        now: Time,
        call: NonZeroU64,
        id: RequestId,
    ) {
        // The numbers grow, so the smallest is the oldest.
        let free = self.calls.iter_mut().min_by_key(|entry| match entry {
            None => (0, 0),
            Some((number, of)) => {
                let open = ipc.requests.open(process, *of, now);
                (1 + u8::from(open), number.get())
            }
        });
        if let Some(free) = free {
            *free = Some((call, id));
        }
    }

    /// The inbox gets a value.
    fn show(&mut self, length: usize, seen: Seen) {
        self.inbox_len = length;
        self.seen = seen;
        self.made = false;
        self.ends = [None; OFFERS];
    }

    /// Gives the ends that the value of the inbox offers the numbers of their
    /// objects. `Limit` when the process has no room for all of them.
    fn number_ends(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        objects: &mut u64,
    ) -> Result<(), Error> {
        let ends = self.pipes.room_for_ends().min(ipc.streams.room(process));
        let buffers = self.pipes.room_for_buffers();
        let buffers = buffers.min(ipc.buffers.room(process));
        let inbox = self.inbox.get(..self.inbox_len).unwrap_or_default();
        let granted = handles(inbox).filter(Buffers::is_grant).count();
        if granted > buffers || handles(inbox).count() - granted > ends {
            return Err(Error::Limit);
        }
        for (end, handle) in self.ends.iter_mut().zip(handles(inbox)) {
            let offered = ipc.streams.offered_end(process, &handle);
            let len = ipc.buffers.offered_length(process, &handle).ok();
            *end = Some(Coming {
                handle,
                number: next_object(objects),
                closed: false,
                writes: offered.map(|end| end == StreamEnd::Writer),
                len: len.map(|len| len as u32),
            });
        }
        Ok(())
    }

    /// Takes the ends of a value that the program has.
    fn accept(&mut self, ipc: &mut Ipc<'_>, process: ProcessId) {
        for end in self.ends.iter().flatten() {
            let take = match Buffers::is_grant(&end.handle) {
                true => Pipes::accept_buffer,
                false => Pipes::accept,
            };
            take(
                &mut self.pipes,
                ipc,
                process,
                &end.handle,
                end.number,
                end.closed,
            );
        }
    }

    /// Refuses what the value of the inbox offers, as nobody will get it. The
    /// makers see their peer as dead.
    fn refuse(&mut self, ipc: &mut Ipc<'_>, process: ProcessId, wake: &mut WakeSet) {
        refuse_all(ipc, process, self.inbox(), wake);
        self.seen = Seen::Nothing;
        self.ends = [None; OFFERS];
    }

    /// Whether the stream of the object `number` is a writing end, `None` if
    /// that is not known. One that has just come is not accepted yet when the
    /// program first asks.
    pub(crate) fn writes(&self, number: NonZeroU64) -> Option<bool> {
        if let Some(end) = self.pipes.end(number) {
            return end.writer;
        }
        let mut all = self.ends.iter().flatten();
        all.find(|end| end.number == number && !end.closed)?.writes
    }

    /// The buffer of the object `number`. One that has just come is not
    /// accepted yet when the program first asks.
    pub(crate) fn buffer(&self, number: NonZeroU64) -> Option<(u32, u32, bool)> {
        if let Some(held) = self.pipes.buffer(number) {
            return held.id.map(|_| (held.len, held.size, held.sealed));
        }
        let mut all = self.ends.iter().flatten();
        let end = all.find(|end| end.number == number && !end.closed)?;
        let len = end.len.filter(|_| self.made)?;
        Some((len, len, true))
    }

    /// The numbers of the ends in the value.
    pub(crate) fn held(&self) -> [Option<NonZeroU64>; OFFERS] {
        self.ends.map(|end| end.map(|end| end.number))
    }

    /// What the last read took.
    pub(crate) fn piece(&self) -> &[u8] {
        self.piece.get(..self.piece_len).unwrap_or_default()
    }

    /// The program has the first `count` of those bytes. The rest is for its
    /// next read.
    pub(crate) fn took_piece(&mut self, count: usize) {
        let count = count.min(self.piece_len);
        self.piece.copy_within(count..self.piece_len, 0);
        self.piece_len -= count;
        if self.piece_len == 0 {
            self.piece_of = None;
        }
    }

    /// The wait `operation` is about to make the value.
    pub(crate) fn deliver(&mut self, operation: u32) {
        if let Seen::Reply { operation: of } = &mut self.seen {
            *of = Some(operation);
        }
    }

    /// The wait that is making a reply with ends, which is gone from
    /// `zeniba-core` already.
    pub(crate) fn replying(&self) -> Option<u32> {
        match self.seen {
            Seen::Reply { operation } if !self.made => operation,
            _ => None,
        }
    }

    /// That wait has gone without the value.
    pub(crate) fn lose(&mut self, ipc: &mut Ipc<'_>, process: ProcessId, wake: &mut WakeSet) {
        self.refuse(ipc, process, wake);
    }

    /// A handle of `ipc` was closed or collected.
    pub(crate) fn close(&mut self, number: NonZeroU64) {
        if let Some(service) = self.service.as_mut().filter(|s| s.number == number) {
            service.closed = true;
        }
        for entry in self.subscriptions.iter_mut().flatten() {
            entry.closed |= entry.number == number;
        }
        for entry in &mut self.calls {
            if entry.is_some_and(|(of, _)| of == number) {
                *entry = None;
            }
        }
        if let Seen::Request { call, .. } = &mut self.seen
            && *call == Some(number)
        {
            *call = None;
        }
        for end in self.ends.iter_mut().flatten() {
            end.closed |= end.number == number;
        }
        self.pipes.close(number);
        if self.piece_of == Some(number) {
            self.piece_of = None;
        }
    }

    /// Whether [`Self::tidy`] has something to do.
    pub(crate) fn untidy(&self) -> bool {
        self.service.is_some_and(|service| service.closed)
            || self
                .subscriptions
                .iter()
                .flatten()
                .any(|entry| entry.closed)
            || self.pipes.untidy()
    }

    /// Gives up what has been closed.
    pub(crate) fn tidy(&mut self, ipc: &mut Ipc<'_>, process: ProcessId) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        if self.service.is_some_and(|service| service.closed) {
            wake = ipc.requests.unregister(process).unwrap_or(WakeSet::EMPTY);
            self.service = None;
        }
        for entry in &mut self.subscriptions {
            if let Some(closed) = entry.filter(|entry| entry.closed) {
                let _ = ipc.topics.unsubscribe(process, closed.id);
                *entry = None;
            }
        }
        self.pipes.tidy(ipc, process, &mut wake);
        wake
    }

    fn subscription(&self, number: NonZeroU64) -> Option<SubscriptionId> {
        let mut all = self.subscriptions.iter().flatten();
        all.find(|entry| entry.number == number && !entry.closed)
            .map(|entry| entry.id)
    }

    fn serves(&self, number: NonZeroU64) -> bool {
        self.service
            .is_some_and(|service| service.number == number && !service.closed)
    }

    /// Whether the watched object has something: `None` when it is over.
    pub(crate) fn ready(
        &self,
        ipc: &Ipc<'_>,
        process: ProcessId,
        now: Time,
        number: NonZeroU64,
    ) -> Option<bool> {
        if let Some(end) = self.pipes.end(number) {
            if self.piece_of == Some(number) {
                return Some(true);
            }
            return ipc.streams.readable(end.id?);
        }
        if self.serves(number) {
            return Some(ipc.requests.waiting(process, now));
        }
        let id = self.subscription(number)?;
        Some(ipc.topics.waiting(id).unwrap_or(false))
    }

    /// Does what `ask` says as far as it can now. `top` says whether the wait
    /// may receive. `Some` is the outcome, which ends the wait.
    #[allow(
        clippy::too_many_arguments,
        reason = "the parts of one step of the runner"
    )]
    pub(crate) fn serve(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        ask: &mut Ask,
        timer: &mut Option<TimerId>,
        top: bool,
        wake: &mut WakeSet,
        objects: &mut u64,
    ) -> Option<Outcome> {
        if ask.only_on_top() && !top {
            return None;
        }
        let done = |result: Result<WakeSet, Error>, wake: &mut WakeSet| match result {
            Ok(woken) => {
                *wake = wake.union(woken);
                OK
            }
            Err(error) => code(error),
        };
        let outcome = match ask {
            Ask::Serve { number, name } => {
                let registered = ipc.requests.register(process, name.as_str());
                let result = registered.map(|token| {
                    self.service = Some(Open {
                        number: *number,
                        id: token,
                        closed: false,
                    });
                    WakeSet::EMPTY
                });
                done(result, wake)
            }
            Ask::Subscribe { number, name } => {
                let free = self.subscriptions.iter_mut().find(|entry| entry.is_none());
                let result = free.ok_or(Error::Limit).and_then(|free| {
                    let id = ipc.topics.subscribe(process, name.as_str())?;
                    *free = Some(Open {
                        number: *number,
                        id,
                        closed: false,
                    });
                    Ok(WakeSet::EMPTY)
                });
                done(result, wake)
            }
            Ask::Publish { name } => {
                let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                done(ipc.topics.publish(process, name.as_str(), bytes), wake)
            }
            Ask::Unpublish { name } => done(ipc.topics.withdraw(process, name.as_str()), wake),
            Ask::Reply { call } => {
                let request = self.request_of(*call);
                if let Some(request) = request
                    && let Err(code) = self.check_offers(request.client(), None)
                {
                    return Some(Outcome::Code(code));
                }
                for entry in &mut self.calls {
                    if entry.is_some_and(|(of, _)| of == *call) {
                        *entry = None;
                    }
                }
                let offers = self.pipes.spend(&self.going);
                let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                let sent = request
                    .and_then(|request| ipc.requests.reply(process, request, now, bytes).ok());
                let replied = sent.is_some();
                match sent {
                    Some(woken) => *wake = wake.union(woken),
                    None => withdraw(ipc, process, &offers),
                }
                return Some(Outcome::Bool(replied));
            }
            Ask::Request {
                name,
                timeout_ms,
                sent: sent @ None,
            } => {
                // Without a server the request says so.
                let server = ipc.requests.lookup(name.as_str()).map(Token::server);
                let checked = match server {
                    Some(server) => self.check_offers(server, Some(name.as_str())),
                    None => Ok(()),
                };
                let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                let target = Target::Name(name.as_str());
                let timeout = u64::from(*timeout_ms);
                match checked.and_then(|()| {
                    let made = ipc.requests.request(process, target, bytes, now, timeout);
                    made.map_err(code)
                }) {
                    Ok((request, woken)) => {
                        *sent = Some((request, self.pipes.spend(&self.going)));
                        *wake = wake.union(woken);
                        return None;
                    }
                    Err(code) => code,
                }
            }
            Ask::Request {
                sent: Some((request, offers)),
                ..
            } => match ipc.requests.take_reply(process, *request, &mut self.inbox) {
                Ok(Some(Ok(length))) => {
                    self.show(length, Seen::Nothing);
                    match self.number_ends(ipc, process, objects) {
                        Ok(()) => {
                            if self.ends.iter().any(Option::is_some) {
                                self.seen = Seen::Reply { operation: None };
                            }
                            OK
                        }
                        Err(error) => {
                            self.refuse(ipc, process, wake);
                            code(error)
                        }
                    }
                }
                Ok(None) => return None,
                Ok(Some(Err(error))) | Err(error) => {
                    withdraw(ipc, process, offers);
                    code(error)
                }
            },
            Ask::Stream {
                to,
                writer,
                capacity,
                numbers,
            } => {
                let made = self.peer_of(ipc, to).and_then(|(peer, name)| {
                    if peer == process {
                        return Err(BAD_PEER);
                    }
                    let capacity = *capacity as usize;
                    let made = self
                        .pipes
                        .create(ipc, process, peer, name, *writer, capacity, *numbers);
                    made.map_err(pool_code)
                });
                made.map_or_else(|code| code, |()| OK)
            }
            Ask::Buffer { number, size } => {
                let made = self.pipes.make_buffer(ipc, process, *size, *number);
                made.map_or_else(pool_code, |()| OK)
            }
            Ask::Fill { buffer, slot } => {
                let (chunk, len) = self.chunks.get(*slot)?;
                let bytes = chunk.get(..*len).unwrap_or_default();
                match self.pipes.fill(ipc, *buffer, bytes) {
                    // At most a chunk.
                    Ok(count) => count as i32,
                    Err(error) => -stream_errno(error),
                }
            }
            Ask::Seal { buffer } => self.pipes.seal(ipc, *buffer).map_or_else(code, |()| OK),
            Ask::Grant { buffer, to, number } => {
                let made = self.peer_of(ipc, to).and_then(|(peer, name)| {
                    if peer == process {
                        return Err(BAD_PEER);
                    }
                    let made = self.pipes.grant(ipc, *buffer, peer, name, *number);
                    made.map_err(code)
                });
                made.map_or_else(|code| code, |()| OK)
            }
            Ask::Read {
                stream,
                len,
                timeout_ms,
                deadline,
            } => match self.read(ipc, *stream, *len, wake) {
                Ok(count) => count,
                Err(Error::Busy) => -wait(ipc, process, now, *timeout_ms, deadline, timer)?,
                Err(error) => -stream_errno(error),
            },
            Ask::Write {
                stream,
                slot,
                timeout_ms,
                deadline,
            } => match self.write(ipc, *stream, *slot, wake) {
                Ok(count) => count,
                Err(Error::Busy) => -wait(ipc, process, now, *timeout_ms, deadline, timer)?,
                Err(error) => -stream_errno(error),
            },
            Ask::Recv {
                call,
                timeout_ms,
                deadline,
                ..
            } => {
                let taken = self.take_request(ipc, process, now, *call, objects, wake);
                match taken {
                    Some(outcome) => outcome,
                    None => wait(ipc, process, now, *timeout_ms, deadline, timer)?,
                }
            }
            Ask::News {
                subscription,
                timeout_ms,
                deadline,
            } => {
                let taken = self.take_news(ipc, *subscription);
                match taken {
                    Some(outcome) => outcome,
                    None => wait(ipc, process, now, *timeout_ms, deadline, timer)?,
                }
            }
        };
        Some(Outcome::Code(outcome))
    }

    fn request_of(&self, call: NonZeroU64) -> Option<RequestId> {
        let mut all = self.calls.iter().flatten();
        all.find(|(number, _)| *number == call).map(|entry| entry.1)
    }

    /// The process that a stream for `to` is made for, and the name of the
    /// service if that is what it names.
    fn peer_of(&self, ipc: &Ipc<'_>, to: &To) -> Result<(ProcessId, Option<Name>), i32> {
        match to {
            To::Service(name) => {
                let token = ipc.requests.lookup(name.as_str());
                let token = token.ok_or_else(|| code(Error::Missing))?;
                Ok((token.server(), Some(*name)))
            }
            To::Call(call) => {
                let request = self.request_of(*call);
                let request = request.ok_or_else(|| code(Error::PeerGone))?;
                Ok((request.client(), None))
            }
        }
    }

    /// Whether every offer of the outbox is there and for `peer`, which the
    /// message goes to, as the service `name` if it is a request.
    fn check_offers(&self, peer: ProcessId, name: Option<&str>) -> Result<(), i32> {
        for number in self.going.iter().flatten() {
            let mut offers = self.pipes.offers();
            let offer = offers.find(|offer| offer.number == *number);
            let offer = offer.ok_or(BAD_OFFER)?;
            if offer.peer != peer {
                let moved = name.is_some() && offer.name.as_ref().map(Name::as_str) == name;
                return Err(if moved {
                    code(Error::PeerGone)
                } else {
                    BAD_OFFER
                });
            }
        }
        Ok(())
    }

    fn read(
        &mut self,
        ipc: &mut Ipc<'_>,
        stream: NonZeroU64,
        len: usize,
        wake: &mut WakeSet,
    ) -> Result<i32, Error> {
        // What an earlier wait left, which may be more than is asked for now.
        if self.piece_of == Some(stream) {
            return i32::try_from(self.piece_len.min(len)).map_err(|_| Error::Invalid);
        }
        let end = self.pipes.end(stream).ok_or(Error::PeerGone)?;
        let id = end.id.ok_or(Error::PeerGone)?;
        let into = self.piece.get_mut(..len.min(STREAM_COPY));
        let into = into.ok_or(Error::Invalid)?;
        if into.is_empty() {
            return Ok(0);
        }
        let (count, woken) = ipc.streams.read(&ipc.pool, id, into)?;
        *wake = wake.union(woken);
        self.piece_len = count;
        self.piece_of = (count > 0).then_some(stream);
        i32::try_from(count).map_err(|_| Error::Invalid)
    }

    fn write(
        &mut self,
        ipc: &mut Ipc<'_>,
        stream: NonZeroU64,
        slot: usize,
        wake: &mut WakeSet,
    ) -> Result<i32, Error> {
        let end = self.pipes.end(stream).ok_or(Error::PeerGone)?;
        let id = end.id.ok_or(Error::PeerGone)?;
        let (chunk, len) = self.chunks.get(slot).ok_or(Error::Invalid)?;
        let bytes = chunk.get(..*len).unwrap_or_default();
        let (count, woken) = ipc.streams.write(&mut ipc.pool, id, bytes)?;
        *wake = wake.union(woken);
        i32::try_from(count).map_err(|_| Error::Invalid)
    }

    /// The outcome of a wait for a request, if one is there.
    #[allow(
        clippy::too_many_arguments,
        reason = "the parts of one step of the runner"
    )]
    fn take_request(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        call: NonZeroU64,
        objects: &mut u64,
        wake: &mut WakeSet,
    ) -> Option<i32> {
        let Ok(Some((id, length))) = ipc.requests.look(process, now, &mut self.inbox) else {
            return None;
        };
        let call = Some(call);
        self.show(length, Seen::Request { call, id });
        if let Err(error) = self.number_ends(ipc, process, objects) {
            // The request cannot be received, so it is not looked at again.
            let _ = ipc.requests.accept(process, id);
            self.refuse(ipc, process, wake);
            return Some(code(error));
        }
        Some(OK)
    }

    /// The outcome of a wait for the subscription, if it has one now.
    fn take_news(&mut self, ipc: &mut Ipc<'_>, number: NonZeroU64) -> Option<i32> {
        let id = self.subscription(number)?;
        match ipc.topics.look_of(id, &mut self.inbox) {
            Ok(Some(News::Value { length, sequence })) => {
                let seen = Seen::News {
                    subscription: id,
                    sequence,
                };
                self.show(length, seen);
                Some(OK)
            }
            // An exception is not made from the value, so it is taken now.
            Ok(Some(News::PeerGone)) => {
                let _ = ipc.topics.take_of(id, &mut self.inbox);
                Some(code(Error::PeerGone))
            }
            Ok(None) => None,
            Err(error) => Some(code(error)),
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Outcome {
    Code(i32),
    Bool(bool),
}

/// As [`code`] for what takes pages of the pool, which may have none left.
fn pool_code(error: Error) -> i32 {
    match error {
        Error::Busy => NO_MEMORY,
        _ => code(error),
    }
}

/// As [`code`] for a read or a write, where every outcome is an `errno`.
fn stream_errno(error: Error) -> i32 {
    match error {
        Error::Invalid => 22,
        _ => code(error),
    }
}

/// Nothing is there: `Timeout` when the time is over, else a timer for it.
fn wait(
    ipc: &mut Ipc<'_>,
    process: ProcessId,
    now: Time,
    timeout_ms: Option<u32>,
    deadline: &mut Option<Time>,
    timer: &mut Option<TimerId>,
) -> Option<i32> {
    let timeout = u64::from(timeout_ms?);
    let end = *deadline.get_or_insert(Time(now.0.saturating_add(timeout)));
    if now >= end {
        return Some(code(Error::Timeout));
    }
    if timer.is_none() {
        *timer = ipc.timers.once(process, now, end.0 - now.0).ok();
    }
    None
}

/// Refuses every offer that the message in `bytes` makes to the process.
fn refuse_all(ipc: &mut Ipc<'_>, process: ProcessId, bytes: &[u8], wake: &mut WakeSet) {
    for handle in handles(bytes) {
        refuse(ipc, process, &handle, wake);
    }
}

/// What an ended wait leaves in `ipc`.
pub(crate) fn abandon(
    ipc: &mut Ipc<'_>,
    process: ProcessId,
    ask: &Ask,
    timer: Option<TimerId>,
    wake: &mut WakeSet,
) {
    cancel(ipc, timer);
    if let Ask::Request {
        sent: Some((request, offers)),
        ..
    } = ask
    {
        // A reply that waits is dropped, and what it offers refused.
        let mut bytes = [0; MESSAGE];
        if let Ok(Some(Ok(length))) = ipc.requests.take_reply(process, *request, &mut bytes) {
            refuse_all(ipc, process, bytes.get(..length).unwrap_or_default(), wake);
        }
        let _ = ipc.requests.cancel(process, *request);
        withdraw(ipc, process, offers);
    }
}

#[cfg(test)]
mod tests;
