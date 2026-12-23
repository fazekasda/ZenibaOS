// SPDX-License-Identifier: Apache-2.0
//! The app HTTP server session scheduler: bounded request parsing, reply
//! output, deadlines, keep-alive and the fixed peer slots. Plan row N67.
//!
//! V1 has no HTTP server, so there is no V1 contract. The rules come from
//! "HTTP server" and the HTTP limits in `docs/network-design.md`, from
//! [`super::server_parse`] for input and from [`super::reply`] for output.
//! The module is a pure state machine: it has no lwIP, no sockets, no I/O and
//! no allocator. The caller owns the clock and the bytes.
//!
//! # Slots
//!
//! There are [`PERSISTENT`] durable slots and [`TRANSIENT`] short-lived
//! transient slot, matching [`crate::net::admission::Config::TARGET`]. The
//! classes do not borrow each other's slots:
//!
//! - At most four [`Class::Durable`] peers are open at once; a fifth gets
//!   [`Error::Full`].
//! - At most one [`Class::Transient`] peer is open at once, even with all
//!   four durable slots in use or none of them. A second gets
//!   [`Error::Full`].
//! - A slot stays counted in [`State::Closing`] until the binding calls
//!   [`Sessions::closed`] after the PCB is gone, so closing capacity is not
//!   reused early.
//!
//! A peer token is its slot and generation, and a request token adds the
//! connection's request sequence. A token from before a close or from an
//! older request on the same connection is stale and changes nothing.
//!
//! # One request at a time
//!
//! A connection parses one request, waits for its reply to finish and only
//! then parses the next request. While the state is [`State::AwaitingReply`]
//! or [`State::WritingReply`], [`Sessions::receive`] takes no input and
//! returns `consumed == 0`; the caller keeps the bytes (pipelined requests
//! and their bodies) until the reply finishes with [`End::KeepAlive`]. The
//! second request is never parsed before the first reply completes.
//!
//! A malformed request queues one short error reply (status from
//! [`RequestError::status`]) with `Connection: close`, emits
//! [`Event::Rejected`] and moves to [`State::WritingReply`]. It never emits
//! [`Event::Request`], and once the error reply is drained the peer closes;
//! a malformed parser never starts a second request.
//!
//! # Deadlines and keep-alive
//!
//! Every `now` is wrapping monotonic milliseconds, tested across the wrap
//! like [`crate::net::schedule`]:
//!
//! - A request head must finish within [`HEAD_DEADLINE_MS`] of the request's
//!   first byte (or of [`Sessions::open`]). Trickling head bytes does not
//!   extend it.
//! - A request body gets [`BODY_IDLE_MS`] without progress and
//!   [`REQUEST_DEADLINE_MS`] from the request's start, whichever comes first.
//!   A full output buffer is treated like a waiting consumer: it does not
//!   charge the idle deadline.
//! - A kept-alive connection gets [`KEEP_ALIVE_IDLE_MS`] between requests and
//!   at most [`MAX_REQUESTS`] sequential requests. The eighth reply is forced
//!   to close, even if the app and request both allow keep-alive.
//! - A timeout closes only that peer: it emits [`Event::Close`] and moves the
//!   slot to [`State::Closing`]. Other peers are untouched.
//!
//! Keep-alive follows [`super::reply`]: the connection stays open only when
//! the request did not ask to close and the app reply sets `keep_alive`, and
//! the request count is below the limit. Otherwise the reply carries
//! `Connection: close` and the peer closes after its bytes are sent.
//!
//! # Caller duties
//!
//! - Call [`Sessions::open`] for an accepted durable or transient PCB and
//!   [`Sessions::closed`] after that PCB is gone. On [`Event::Close`], close
//!   the PCB, then call [`Sessions::closed`].
//! - Feed received bytes with [`Sessions::receive`], at most [`READ_STEP`]
//!   bytes per turn. Keep the unconsumed tail for the next call. Decoded
//!   body bytes go to `body_out`; pass them to the app or discard them.
//! - When the peer reports end of input, call [`Sessions::eof`]. A partial
//!   head or body queues a 400 error reply and emits [`Event::Rejected`];
//!   EOF with no request bytes or between requests emits [`Event::Close`]
//!   with [`CloseReason::PeerClosed`]. EOF while a reply is awaited or
//!   written changes nothing: finish the reply or let the socket write
//!   fail.
//! - Give each peer a fair turn with [`Sessions::next_turn`], which rotates
//!   through all occupied peers, one turn each. [`Sessions::receive`] and
//!   [`Sessions::send`] also bound one call to [`READ_STEP`] bytes so a
//!   bursting or pipelining peer cannot hold the worker.
//! - Check all peers with [`Sessions::expire`] on every pass. [`Sessions::receive`]
//!   also checks the peer it touches.
//! - Answer an [`Event::Request`] with [`Sessions::reply`] using its request
//!   token, then drain with [`Sessions::send`]. A streamed `Body::Declared`
//!   reply is written with [`Sessions::write_body`].
//! - Request metadata is read with [`Sessions::parser`] while the request
//!   token is current. The parser's stored head stays valid through
//!   [`State::WritingReply`] and until the next request starts.

use super::reply::{self, Body, End, Output, OutputError, Reply, ReplyError};
use super::server_parse::{Method, RequestParser, State as ParseState};
use crate::net::admission::Class;
use crate::net::schedule::READ_STEP;

/// Durable peer slots. Matches `admission::Config::TARGET.durable_max`.
pub const PERSISTENT: usize = 4;
/// Transient HTTP/probe slots beyond the durable ones. Matches
/// `admission::Config::TARGET.transient_max`.
pub const TRANSIENT: usize = 1;
/// All peer slots.
pub const MAX_PEERS: usize = PERSISTENT + TRANSIENT;

const _: () = assert!(PERSISTENT == crate::net::admission::Config::TARGET.durable_max as usize);
const _: () = assert!(TRANSIENT == crate::net::admission::Config::TARGET.transient_max as usize);

/// Head deadline from the start of a request, milliseconds.
pub const HEAD_DEADLINE_MS: u32 = 5_000;
/// Body idle deadline between progress, milliseconds.
pub const BODY_IDLE_MS: u32 = 15_000;
/// Absolute request deadline from its first byte, milliseconds.
pub const REQUEST_DEADLINE_MS: u32 = 60_000;
/// Idle deadline between requests on a kept-alive connection, milliseconds.
pub const KEEP_ALIVE_IDLE_MS: u32 = 15_000;
/// Sequential requests allowed on one kept-alive connection.
pub const MAX_REQUESTS: u32 = 8;

/// Opaque peer token: slot and generation. Stale after the slot is reused.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct PeerId {
    slot: u8,
    generation: u32,
}

impl PeerId {
    /// Rebuild a token from its wire fields, for a C binding that stores it.
    pub const fn new(slot: u8, generation: u32) -> Self {
        Self { slot, generation }
    }

    /// Slot index of the peer.
    pub const fn slot(self) -> u8 {
        self.slot
    }

    /// Generation that tells a reused slot apart.
    pub const fn generation(self) -> u32 {
        self.generation
    }
}

/// Opaque request token: peer token and request sequence. Stale after the
/// request finishes or the peer closes.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct RequestId {
    peer: PeerId,
    sequence: u32,
}

impl RequestId {
    /// Rebuild a request token from its wire fields.
    pub const fn new(peer: PeerId, sequence: u32) -> Self {
        Self { peer, sequence }
    }

    /// The peer token this request belongs to.
    pub const fn peer(self) -> PeerId {
        self.peer
    }

    /// Sequence of the request on its connection, starting at 1.
    pub const fn sequence(self) -> u32 {
        self.sequence
    }
}

/// Per-peer session state.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum State {
    /// Receiving the request head, bounded by the head deadline.
    ReadingHead,
    /// Head valid; receiving the body, bounded by body idle and absolute
    /// request deadlines.
    ReadingBody,
    /// Request complete; waiting for the app reply.
    AwaitingReply,
    /// Sending the reply head and body.
    WritingReply,
    /// Reply finished with `End::KeepAlive`; waiting for the next request.
    KeepAliveIdle,
    /// No more bytes will be processed; waiting for the binding to close the
    /// PCB and call [`Sessions::closed`].
    Closing,
}

/// Why the peer is closing.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum CloseReason {
    /// The request head did not finish within [`HEAD_DEADLINE_MS`].
    HeadTimeout,
    /// The request body had no progress within [`BODY_IDLE_MS`].
    BodyIdle,
    /// The request did not finish within [`REQUEST_DEADLINE_MS`].
    RequestTimeout,
    /// A kept-alive connection had no next request within
    /// [`KEEP_ALIVE_IDLE_MS`].
    KeepAliveIdle,
    /// The request was malformed; an error reply with this status was sent.
    Rejected(u16),
    /// A normal reply ended with `End::Close`.
    ReplyClose,
    /// The peer closed its side cleanly between requests.
    PeerClosed,
}

/// What the binding acts on.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Event {
    /// The head is valid and a body follows. Do not reply yet.
    Head(RequestId),
    /// The complete request waits for a reply.
    Request(RequestId),
    /// The request was malformed. An error reply is queued in the peer's
    /// [`State::WritingReply`]; drain it with [`Sessions::send`] and close.
    Rejected { request: RequestId, status: u16 },
    /// The peer must be closed by the binding. The slot remains in
    /// [`State::Closing`] until [`Sessions::closed`].
    Close { peer: PeerId, reason: CloseReason },
}

/// Why a call was refused. Nothing changed on an error.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Error {
    /// Only [`Class::Durable`] and [`Class::Transient`] can be opened.
    InvalidClass,
    /// Every slot of this class is taken.
    Full(Class),
    /// The peer token names no live peer.
    StalePeer,
    /// The request token does not name the current request.
    StaleRequest,
    /// The peer or request is not in the state the call needs.
    State,
    /// The reply head was refused by [`super::reply`].
    Reply(ReplyError),
    /// The reply body write was refused by [`super::reply`].
    Output(OutputError),
}

/// What [`Sessions::receive`] did.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Received {
    /// Input bytes taken; the caller keeps the rest.
    pub consumed: usize,
    /// Decoded body bytes written to the start of `body_out`.
    pub body_written: usize,
    /// One state transition, if any.
    pub event: Option<Event>,
}

/// What [`Sessions::send`] did.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Sent {
    /// Bytes copied to the start of `out`.
    pub sent: usize,
    /// Set when the reply finished in this call.
    pub end: Option<End>,
    /// Set when the peer entered [`State::Closing`] in this call.
    pub event: Option<Event>,
}

/// What [`Sessions::write_body`] did.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct BodyWritten {
    /// Bytes of `data` consumed and copied to `out`.
    pub taken: usize,
    /// Set when the reply finished in this call.
    pub end: Option<End>,
    /// Set when the peer entered [`State::Closing`] in this call.
    pub event: Option<Event>,
}

/// Close events from [`Sessions::expire`], at most one per slot.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Events {
    items: [Option<Event>; MAX_PEERS],
    len: usize,
}

impl Events {
    const fn new() -> Self {
        Self {
            items: [None; MAX_PEERS],
            len: 0,
        }
    }

    /// Number of events.
    pub const fn len(&self) -> usize {
        self.len
    }

    /// Whether there are no events.
    pub const fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// Event at `index`.
    pub fn get(&self, index: usize) -> Option<Event> {
        if index >= self.len {
            return None;
        }
        self.items.get(index).copied().flatten()
    }

    /// Iterate the events in slot order.
    pub fn iter(&self) -> impl Iterator<Item = Event> + '_ {
        self.items.iter().take(self.len).filter_map(|event| *event)
    }

    fn push(&mut self, event: Event) {
        if let Some(slot) = self.items.get_mut(self.len) {
            *slot = Some(event);
            self.len += 1;
        }
    }
}

impl Default for Events {
    fn default() -> Self {
        Self::new()
    }
}

struct Peer {
    class: Class,
    state: State,
    parser: RequestParser,
    request_seq: u32,
    request_started: u32,
    body_progress: u32,
    keepalive_since: u32,
    head: [u8; reply::MAX_HEAD],
    body: [u8; reply::MAX_ONE_SHOT],
    body_len: usize,
    body_off: usize,
    output: Option<Output>,
    reply_was_valid: bool,
    reply_streamed: bool,
    waiting_for_consumer: bool,
    pending_close_reason: Option<CloseReason>,
}

impl Peer {
    /// What a free slot holds. Nothing reads it before `renew`, so each field
    /// takes the value whose bytes are zero: that keeps the table, 22 KiB, in
    /// .bss and out of flash.
    const VACANT: Self = Self {
        class: Class::Legacy,
        state: State::ReadingHead,
        parser: RequestParser::VACANT,
        request_seq: 0,
        request_started: 0,
        body_progress: 0,
        keepalive_since: 0,
        head: [0; reply::MAX_HEAD],
        body: [0; reply::MAX_ONE_SHOT],
        body_len: 0,
        body_off: 0,
        output: Some(Output::VACANT),
        reply_was_valid: false,
        reply_streamed: false,
        waiting_for_consumer: false,
        pending_close_reason: Some(CloseReason::HeadTimeout),
    };

    /// A new peer in place of an old one, field by field. A whole peer is
    /// 4.4 KB, too much for a frame on core 0's stack.
    fn renew(&mut self, class: Class, now: u32) {
        let Self {
            class: own_class,
            state,
            parser,
            request_seq,
            request_started,
            body_progress,
            keepalive_since,
            head,
            body,
            body_len,
            body_off,
            output,
            reply_was_valid,
            reply_streamed,
            waiting_for_consumer,
            pending_close_reason,
        } = self;
        *own_class = class;
        *state = State::ReadingHead;
        parser.renew();
        *request_seq = 1;
        *request_started = now;
        *body_progress = now;
        *keepalive_since = now;
        head.fill(0);
        body.fill(0);
        *body_len = 0;
        *body_off = 0;
        *output = None;
        *reply_was_valid = false;
        *reply_streamed = false;
        *waiting_for_consumer = false;
        *pending_close_reason = None;
    }
}

/// The peer of a slot, in place also while the slot is free.
struct Place {
    taken: bool,
    peer: Peer,
}

impl Place {
    const FREE: Self = Self {
        taken: false,
        peer: Peer::VACANT,
    };

    fn take(&mut self, class: Class, now: u32) {
        self.peer.renew(class, now);
        self.taken = true;
    }

    fn free(&mut self) {
        self.taken = false;
    }

    const fn as_ref(&self) -> Option<&Peer> {
        if self.taken { Some(&self.peer) } else { None }
    }

    const fn as_mut(&mut self) -> Option<&mut Peer> {
        if self.taken {
            Some(&mut self.peer)
        } else {
            None
        }
    }

    const fn is_none(&self) -> bool {
        !self.taken
    }
}

struct Slot {
    generation: u32,
    peer: Place,
}

impl Slot {
    const fn new() -> Self {
        Self {
            generation: 0,
            peer: Place::FREE,
        }
    }
}

/// Fixed peer table and fair round-robin cursor. See the module comment.
pub struct Sessions {
    slots: [Slot; MAX_PEERS],
    /// The slot at which the next turn starts looking.
    turn_cursor: usize,
}

impl Sessions {
    /// Empty table. The first turn starts at slot 0.
    pub const fn new() -> Self {
        Self {
            slots: [const { Slot::new() }; MAX_PEERS],
            turn_cursor: 0,
        }
    }

    /// Back to `new()`, one slot at a time. Core 0 has 12 KiB of stack and the
    /// table is 22 KiB, so a new table must never be built there first.
    pub fn reset(&mut self) {
        for slot in &mut self.slots {
            slot.generation = 0;
            slot.peer.free();
        }
        self.turn_cursor = 0;
    }

    fn index(&self, peer: PeerId) -> Option<usize> {
        let index = usize::from(peer.slot);
        let slot = self.slots.get(index)?;
        if slot.generation != peer.generation || slot.peer.is_none() {
            return None;
        }
        Some(index)
    }

    fn peer(&self, peer: PeerId) -> Option<&Peer> {
        let index = self.index(peer)?;
        self.slots[index].peer.as_ref()
    }

    fn peer_mut(&mut self, peer: PeerId) -> Option<(usize, &mut Peer)> {
        let index = self.index(peer)?;
        let peer = self.slots[index].peer.as_mut()?;
        Some((index, peer))
    }

    /// Open a peer in a durable or transient slot and start its first head
    /// deadline at `now`.
    pub fn open(&mut self, class: Class, now: u32) -> Result<PeerId, Error> {
        let range = match class {
            Class::Durable => 0..PERSISTENT,
            Class::Transient => PERSISTENT..MAX_PEERS,
            _ => return Err(Error::InvalidClass),
        };
        let index = range
            .clone()
            .find(|&index| self.slots[index].peer.is_none())
            .ok_or(Error::Full(class))?;
        let slot = &mut self.slots[index];
        slot.generation = slot.generation.wrapping_add(1);
        slot.peer.take(class, now);
        Ok(PeerId {
            slot: index as u8,
            generation: slot.generation,
        })
    }

    /// Free a slot after its PCB is gone. A repeated call is stale.
    pub fn closed(&mut self, peer: PeerId) -> Result<(), Error> {
        let index = self.index(peer).ok_or(Error::StalePeer)?;
        self.slots[index].peer.free();
        Ok(())
    }

    /// Occupied slots of a class, including slots still in
    /// [`State::Closing`] until [`Sessions::closed`] is called.
    pub fn count_class(&self, class: Class) -> usize {
        self.slots
            .iter()
            .filter(|slot| slot.peer.as_ref().is_some_and(|peer| peer.class == class))
            .count()
    }

    /// The state of a live peer, or `None` for a stale token.
    pub fn state(&self, peer: PeerId) -> Option<State> {
        self.peer(peer).map(|peer| peer.state)
    }

    /// Class a live peer was opened with.
    pub fn class(&self, peer: PeerId) -> Option<Class> {
        self.peer(peer).map(|peer| peer.class)
    }

    /// Current request token of a live peer, if it has started one.
    pub fn current_request(&self, peer: PeerId) -> Option<RequestId> {
        self.peer(peer).map(|found| RequestId {
            peer,
            sequence: found.request_seq,
        })
    }

    /// The request parser while `request` is the peer's current request.
    /// Its head accessors stay valid after the head completes and until the
    /// next request starts.
    pub fn parser(&self, request: RequestId) -> Option<&RequestParser> {
        let peer = self.peer(request.peer)?;
        if peer.request_seq != request.sequence {
            return None;
        }
        Some(&peer.parser)
    }

    /// One fair turn: the next occupied, non-closing slot after the last
    /// one, going around. Every such peer gets one turn in every rotation.
    pub fn next_turn(&mut self) -> Option<PeerId> {
        for step in 0..MAX_PEERS {
            let index = (self.turn_cursor + step) % MAX_PEERS;
            let slot = &self.slots[index];
            if let Some(peer) = slot.peer.as_ref() {
                if peer.state != State::Closing {
                    self.turn_cursor = (index + 1) % MAX_PEERS;
                    return Some(PeerId {
                        slot: index as u8,
                        generation: slot.generation,
                    });
                }
            }
        }
        None
    }

    /// Feed end of input for a live peer. During [`State::ReadingHead`] or
    /// [`State::ReadingBody`], a partial request becomes a 400 error reply
    /// and [`Event::Rejected`]; EOF before any request bytes or in
    /// [`State::KeepAliveIdle`] emits [`Event::Close`] with
    /// [`CloseReason::PeerClosed`]. While a reply is awaited or written, or
    /// the peer is already closing, this changes nothing and returns `None`.
    pub fn eof(&mut self, peer_id: PeerId) -> Result<Option<Event>, Error> {
        let (_, peer) = self.peer_mut(peer_id).ok_or(Error::StalePeer)?;
        let request = RequestId {
            peer: peer_id,
            sequence: peer.request_seq,
        };
        match peer.state {
            State::ReadingHead | State::ReadingBody => match peer.parser.eof() {
                ParseState::Closed => {
                    peer.state = State::Closing;
                    peer.output = None;
                    Ok(Some(Event::Close {
                        peer: peer_id,
                        reason: CloseReason::PeerClosed,
                    }))
                }
                ParseState::Failed(error) => {
                    let status = error.status();
                    queue_error_reply(peer, status);
                    Ok(Some(Event::Rejected { request, status }))
                }
                _ => Ok(None),
            },
            State::KeepAliveIdle => {
                peer.state = State::Closing;
                peer.output = None;
                Ok(Some(Event::Close {
                    peer: peer_id,
                    reason: CloseReason::PeerClosed,
                }))
            }
            State::AwaitingReply | State::WritingReply | State::Closing => Ok(None),
        }
    }

    /// Check every peer's deadlines and collect the peers that must close.
    /// Expired slots move to [`State::Closing`] and stay counted until
    /// [`Sessions::closed`].
    pub fn expire(&mut self, now: u32) -> Events {
        let mut events = Events::new();
        for index in 0..MAX_PEERS {
            let slot = &mut self.slots[index];
            let Some(peer) = slot.peer.as_mut() else {
                continue;
            };
            let id = PeerId {
                slot: index as u8,
                generation: slot.generation,
            };
            if let Some(event) = expire_peer(peer, id, now) {
                events.push(event);
            }
        }
        events
    }

    /// Feed received bytes to a peer. At most [`READ_STEP`] input bytes are
    /// taken; decoded body bytes go to `body_out`. In
    /// [`State::AwaitingReply`], [`State::WritingReply`] and
    /// [`State::Closing`] no input is taken.
    pub fn receive(
        &mut self,
        peer_id: PeerId,
        now: u32,
        input: &[u8],
        body_out: &mut [u8],
    ) -> Result<Received, Error> {
        let (_, peer) = self.peer_mut(peer_id).ok_or(Error::StalePeer)?;
        if let Some(event) = expire_peer(peer, peer_id, now) {
            return Ok(Received {
                consumed: 0,
                body_written: 0,
                event: Some(event),
            });
        }
        match peer.state {
            State::Closing | State::AwaitingReply | State::WritingReply => {
                return Ok(Received::default());
            }
            State::KeepAliveIdle => {
                if input.is_empty() {
                    return Ok(Received::default());
                }
                if !peer.parser.next_request() {
                    return Err(Error::State);
                }
                peer.request_seq = peer.request_seq.wrapping_add(1);
                peer.request_started = now;
                peer.body_progress = now;
                peer.output = None;
                peer.body_len = 0;
                peer.body_off = 0;
                peer.reply_was_valid = false;
                peer.reply_streamed = false;
                peer.waiting_for_consumer = false;
                peer.pending_close_reason = None;
                peer.state = State::ReadingHead;
            }
            State::ReadingHead | State::ReadingBody => {}
        }

        let slice = input.get(..input.len().min(READ_STEP)).unwrap_or(input);
        let request = RequestId {
            peer: peer_id,
            sequence: peer.request_seq,
        };
        match peer.state {
            State::ReadingHead => {
                let mut no_body = [];
                let progress = peer.parser.feed(slice, &mut no_body);
                let event = match progress.state {
                    ParseState::Head => None,
                    ParseState::Body => {
                        peer.state = State::ReadingBody;
                        peer.body_progress = now;
                        Some(Event::Head(request))
                    }
                    ParseState::Complete => {
                        peer.state = State::AwaitingReply;
                        Some(Event::Request(request))
                    }
                    ParseState::Failed(error) => {
                        let status = error.status();
                        queue_error_reply(peer, status);
                        Some(Event::Rejected { request, status })
                    }
                    ParseState::Closed => None,
                };
                Ok(Received {
                    consumed: progress.consumed,
                    body_written: 0,
                    event,
                })
            }
            State::ReadingBody => {
                let progress = peer.parser.feed(slice, body_out);
                // The parser stays in Body when it is waiting for more input
                // or when the consumer buffer is full: either a data byte is
                // still left in the input, or every byte of `body_out` was
                // filled. A full buffer does not charge the body idle
                // deadline, even when the same call made partial progress or
                // only consumed chunk metadata. Passing room with no input
                // clears the wait and starts a fresh idle interval.
                let waiting = progress.state == ParseState::Body
                    && (progress.consumed < slice.len() || progress.written == body_out.len());
                if waiting {
                    peer.waiting_for_consumer = true;
                    peer.body_progress = now;
                } else {
                    if peer.waiting_for_consumer || progress.consumed > 0 || progress.written > 0 {
                        peer.body_progress = now;
                    }
                    peer.waiting_for_consumer = false;
                }
                let event = match progress.state {
                    ParseState::Body => None,
                    ParseState::Complete => {
                        peer.state = State::AwaitingReply;
                        Some(Event::Request(request))
                    }
                    ParseState::Failed(error) => {
                        let status = error.status();
                        queue_error_reply(peer, status);
                        Some(Event::Rejected { request, status })
                    }
                    ParseState::Head | ParseState::Closed => None,
                };
                Ok(Received {
                    consumed: progress.consumed,
                    body_written: progress.written,
                    event,
                })
            }
            _ => Ok(Received::default()),
        }
    }

    /// Queue a reply head and any one-shot body for the current request.
    /// The request's method and `Connection: close` are taken from the
    /// parser, not from the caller, so a stale or mismatched reply cannot
    /// change framing or persistence. The reply is checked by
    /// [`Reply::write_head`]; on an error the peer stays awaiting this
    /// request.
    pub fn reply(&mut self, request: RequestId, reply: &Reply) -> Result<(), Error> {
        let (_, peer) = self.peer_mut(request.peer).ok_or(Error::StalePeer)?;
        if peer.request_seq != request.sequence {
            return Err(Error::StaleRequest);
        }
        if matches!(
            peer.state,
            State::WritingReply | State::KeepAliveIdle | State::Closing
        ) {
            return Err(Error::StaleRequest);
        }
        if peer.state != State::AwaitingReply {
            return Err(Error::State);
        }
        let method = peer.parser.method().ok_or(Error::State)?;
        let request_close = peer.parser.wants_close();
        // The eighth request ends the connection even when both sides would
        // keep it alive.
        let keep_alive = reply.keep_alive && peer.request_seq < MAX_REQUESTS;
        let adjusted = Reply {
            status: reply.status,
            method,
            content_type: reply.content_type,
            headers: reply.headers,
            body: reply.body,
            keep_alive,
            request_close,
        };
        let (_, output) = adjusted
            .write_head(&mut peer.head[..])
            .map_err(Error::Reply)?;
        let shot = adjusted.one_shot();
        peer.body[..shot.len()].copy_from_slice(shot);
        peer.body_len = shot.len();
        peer.body_off = 0;
        peer.output = Some(output);
        peer.reply_was_valid = true;
        peer.reply_streamed = matches!(adjusted.body, Body::Declared(_));
        peer.pending_close_reason = Some(CloseReason::ReplyClose);
        peer.state = State::WritingReply;
        Ok(())
    }

    /// Write one streamed body chunk for the current reply. Only valid for
    /// a `Body::Declared` reply after the head was sent; `Body::None` and
    /// `Body::Bytes` replies return [`Error::State`]. A write past the
    /// declared length is refused whole by [`Output::write`]; the app keeps
    /// any bytes not taken. Finishing the declared length ends the reply.
    pub fn write_body(
        &mut self,
        request: RequestId,
        now: u32,
        data: &[u8],
        out: &mut [u8],
    ) -> Result<BodyWritten, Error> {
        let (_, peer) = self.peer_mut(request.peer).ok_or(Error::StalePeer)?;
        if peer.request_seq != request.sequence {
            return Err(Error::StaleRequest);
        }
        if peer.state != State::WritingReply || !peer.reply_was_valid || !peer.reply_streamed {
            return Err(Error::State);
        }
        let room = out.len().min(READ_STEP);
        let (written, finished) = {
            let output = peer.output.as_mut().ok_or(Error::State)?;
            let written = output.write(data.len(), room).map_err(Error::Output)?;
            let copy = written.send;
            if let (Some(dst), Some(src)) = (out.get_mut(..copy), data.get(..copy)) {
                dst.copy_from_slice(src);
            }
            let finished = if output.head_left() == 0 && output.body_left() == 0 {
                Some(output.finish())
            } else {
                None
            };
            (written, finished)
        };
        let (end, event) = finish_transition(peer, request.peer, now, finished, false);
        Ok(BodyWritten {
            taken: written.taken,
            end,
            event,
        })
    }

    /// Copy reply bytes into `out`, at most [`READ_STEP`] per call. When the
    /// reply completes, `end` reports whether the connection stays alive or
    /// closes, and a close also emits [`Event::Close`].
    pub fn send(&mut self, peer_id: PeerId, now: u32, out: &mut [u8]) -> Result<Sent, Error> {
        let (_, peer) = self.peer_mut(peer_id).ok_or(Error::StalePeer)?;
        if peer.state != State::WritingReply {
            return Ok(Sent::default());
        }
        let room = out.len().min(READ_STEP);
        let mut sent = 0usize;
        let mut failed = false;
        let finished = {
            let output = peer.output.as_mut().ok_or(Error::State)?;
            while sent < room && output.head_left() > 0 {
                let offset = output.head_offset();
                let take = output.head_left().min(room - sent);
                out[sent..sent + take].copy_from_slice(&peer.head[offset..offset + take]);
                if output.head_sent(take).is_err() {
                    failed = true;
                    break;
                }
                sent += take;
            }
            if !failed && sent < room && output.head_left() == 0 && peer.body_off < peer.body_len {
                let available = peer.body_len - peer.body_off;
                let want = available.min(room - sent);
                match output.write(want, want) {
                    Ok(written) => {
                        let take = written.send;
                        out[sent..sent + take]
                            .copy_from_slice(&peer.body[peer.body_off..peer.body_off + take]);
                        peer.body_off += take;
                        sent += take;
                    }
                    Err(_) => failed = true,
                }
            }
            if !failed && output.head_left() == 0 && output.body_left() == 0 {
                Some(output.finish())
            } else {
                None
            }
        };
        let (end, event) = finish_transition(peer, peer_id, now, finished, failed);
        Ok(Sent { sent, end, event })
    }
}

impl Default for Sessions {
    fn default() -> Self {
        Self::new()
    }
}

fn reached(now: u32, start: u32, interval: u32) -> bool {
    now.wrapping_sub(start.wrapping_add(interval)) as i32 >= 0
}

fn expire_peer(peer: &mut Peer, id: PeerId, now: u32) -> Option<Event> {
    let reason = match peer.state {
        State::ReadingHead => {
            if reached(now, peer.request_started, REQUEST_DEADLINE_MS) {
                Some(CloseReason::RequestTimeout)
            } else if reached(now, peer.request_started, HEAD_DEADLINE_MS) {
                Some(CloseReason::HeadTimeout)
            } else {
                None
            }
        }
        State::ReadingBody => {
            if reached(now, peer.request_started, REQUEST_DEADLINE_MS) {
                Some(CloseReason::RequestTimeout)
            } else if peer.waiting_for_consumer {
                peer.body_progress = now;
                None
            } else if reached(now, peer.body_progress, BODY_IDLE_MS) {
                Some(CloseReason::BodyIdle)
            } else {
                None
            }
        }
        State::KeepAliveIdle => {
            if reached(now, peer.keepalive_since, KEEP_ALIVE_IDLE_MS) {
                Some(CloseReason::KeepAliveIdle)
            } else {
                None
            }
        }
        State::AwaitingReply | State::WritingReply | State::Closing => None,
    }?;
    peer.state = State::Closing;
    peer.output = None;
    Some(Event::Close { peer: id, reason })
}

fn queue_error_reply(peer: &mut Peer, status: u16) {
    let method = peer.parser.method().unwrap_or(Method::Get);
    let reply = Reply {
        status,
        method,
        content_type: None,
        headers: &[],
        body: Body::None,
        keep_alive: false,
        request_close: true,
    };
    match reply.write_head(&mut peer.head[..]) {
        Ok((_, output)) => {
            peer.output = Some(output);
            peer.body_len = 0;
            peer.body_off = 0;
            peer.reply_was_valid = false;
            peer.reply_streamed = false;
            peer.pending_close_reason = Some(CloseReason::Rejected(status));
            peer.state = State::WritingReply;
        }
        Err(_) => {
            // Unreachable: the error statuses fit a bodyless reply and the
            // head buffer is reply::MAX_HEAD. Keep the slot safe anyway.
            peer.state = State::Closing;
            peer.output = None;
        }
    }
}

fn finish_transition(
    peer: &mut Peer,
    id: PeerId,
    now: u32,
    finished: Option<Result<End, OutputError>>,
    failed: bool,
) -> (Option<End>, Option<Event>) {
    if failed {
        peer.state = State::Closing;
        peer.output = None;
        let reason = peer
            .pending_close_reason
            .take()
            .unwrap_or(CloseReason::ReplyClose);
        return (Some(End::Close), Some(Event::Close { peer: id, reason }));
    }
    let Some(result) = finished else {
        return (None, None);
    };
    match result {
        Ok(End::KeepAlive) => {
            peer.state = State::KeepAliveIdle;
            peer.keepalive_since = now;
            peer.output = None;
            peer.body_len = 0;
            peer.body_off = 0;
            peer.reply_was_valid = false;
            peer.reply_streamed = false;
            peer.waiting_for_consumer = false;
            peer.pending_close_reason = None;
            (Some(End::KeepAlive), None)
        }
        Ok(End::Close) => {
            peer.state = State::Closing;
            peer.output = None;
            let reason = peer
                .pending_close_reason
                .take()
                .unwrap_or(CloseReason::ReplyClose);
            (Some(End::Close), Some(Event::Close { peer: id, reason }))
        }
        Err(_) => {
            // Output::finish failed after both counts reached zero, which
            // cannot happen; close the peer rather than lie about framing.
            peer.state = State::Closing;
            peer.output = None;
            let reason = peer
                .pending_close_reason
                .take()
                .unwrap_or(CloseReason::ReplyClose);
            (Some(End::Close), Some(Event::Close { peer: id, reason }))
        }
    }
}

#[cfg(test)]
mod tests {
    // Each guard is asserted negatively as a mutation check: ignoring a
    // generation or sequence, parsing while a reply is pending, an off-by-one
    // deadline, sharing a transient slot, or resetting after a malformed
    // request each fails a named case below.
    extern crate std;
    use super::*;
    use std::vec::Vec;

    const START: u32 = 10_000;

    fn reply(keep_alive: bool) -> Reply<'static> {
        Reply {
            status: 200,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body: Body::None,
            keep_alive,
            request_close: false,
        }
    }

    fn request(path: &str, extra: &str, body: &[u8]) -> Vec<u8> {
        let mut out = format!("GET {path} HTTP/1.1\r\nHost: badge\r\n{extra}\r\n").into_bytes();
        out.extend_from_slice(body);
        out
    }

    fn get_request() -> Vec<u8> {
        request("/", "", b"")
    }

    fn feed(sessions: &mut Sessions, peer: PeerId, now: u32, input: &[u8]) -> (Received, Vec<u8>) {
        let mut body = [0u8; 1024];
        let got = sessions.receive(peer, now, input, &mut body).unwrap();
        (got, body[..got.body_written].to_vec())
    }

    fn drain(
        sessions: &mut Sessions,
        peer: PeerId,
        now: u32,
    ) -> (Vec<u8>, Option<End>, Option<Event>) {
        let mut all = Vec::new();
        let mut end = None;
        let mut event = None;
        loop {
            let mut out = [0u8; 1024];
            let done = sessions.send(peer, now, &mut out).unwrap();
            all.extend_from_slice(&out[..done.sent]);
            if done.end.is_some() {
                end = done.end;
                event = done.event;
                break;
            }
            if done.sent == 0 {
                break;
            }
        }
        (all, end, event)
    }

    fn open_request(sessions: &mut Sessions, class: Class, now: u32) -> (PeerId, RequestId) {
        let peer = sessions.open(class, now).unwrap();
        let (got, _) = feed(sessions, peer, now, &get_request());
        let Some(Event::Request(request)) = got.event else {
            panic!("no request event: {got:?}");
        };
        (peer, request)
    }

    #[test]
    fn a_reused_slot_keeps_nothing_of_the_old_peer() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Transient, 5).unwrap();
        let index = usize::from(peer.slot());
        {
            let old = &mut sessions.slots[index].peer.peer;
            old.parser
                .feed(b"GET /secret HTTP/1.1\r\nHost: badge\r\n", &mut []);
            old.head.fill(b'h');
            old.body.fill(b'b');
            old.body_len = 9;
            old.body_off = 3;
            old.request_seq = 7;
            old.reply_was_valid = true;
            old.reply_streamed = true;
            old.waiting_for_consumer = true;
            old.pending_close_reason = Some(CloseReason::ReplyClose);
            old.state = State::Closing;
        }
        sessions.closed(peer).unwrap();
        assert!(sessions.state(peer).is_none());
        let next = sessions.open(Class::Transient, 80).unwrap();
        assert_eq!(usize::from(next.slot()), index);
        assert_eq!(next.generation(), peer.generation() + 1);
        let new = &mut sessions.slots[index].peer.peer;
        assert_eq!(new.state, State::ReadingHead);
        assert_eq!((new.request_seq, new.request_started), (1, 80));
        assert_eq!((new.body_progress, new.keepalive_since), (80, 80));
        assert_eq!((new.body_len, new.body_off), (0, 0));
        assert!(new.head.iter().chain(&new.body).all(|&byte| byte == 0));
        assert!(new.output.is_none() && new.pending_close_reason.is_none());
        assert!(!new.reply_was_valid && !new.reply_streamed && !new.waiting_for_consumer);
        assert!(new.parser.is_like_new());
    }

    #[test]
    fn slot_budgets_match_admission_target() {
        let cfg = crate::net::admission::Config::TARGET;
        assert_eq!(PERSISTENT, usize::from(cfg.durable_max));
        assert_eq!(TRANSIENT, usize::from(cfg.transient_max));
        assert_eq!(MAX_PEERS, 5);
    }

    #[test]
    fn fair_round_robin_serves_four_peers_around_a_burst() {
        let mut sessions = Sessions::new();
        let peers = [
            sessions.open(Class::Durable, START).unwrap(),
            sessions.open(Class::Durable, START).unwrap(),
            sessions.open(Class::Durable, START).unwrap(),
            sessions.open(Class::Durable, START).unwrap(),
        ];
        let burst = vec![b'G'; 1500];
        // Peer 0 has a burst that only fills a bounded read step. The others
        // have one complete request each.
        let (got, _) = feed(&mut sessions, peers[0], START, &burst);
        assert_eq!(got.consumed, READ_STEP);
        assert_eq!(got.event, None);
        for peer in peers.iter().skip(1) {
            let (got, _) = feed(&mut sessions, *peer, START, &get_request());
            assert!(matches!(got.event, Some(Event::Request(_))));
        }
        // One rotation visits every active peer exactly once, in slot order.
        let mut seen = Vec::new();
        for _ in 0..4 {
            seen.push(sessions.next_turn().unwrap());
        }
        assert_eq!(seen, peers);
        // Even with a burst waiting, peer 0 gets only one bounded read step
        // per rotation, and the other peers still get their turns.
        let peer = sessions.next_turn().unwrap();
        assert_eq!(peer, peers[0]);
        let (got, _) = feed(&mut sessions, peer, START, &burst[READ_STEP..]);
        assert_eq!(got.consumed, READ_STEP);
        assert_eq!(got.event, None);
        assert_eq!(sessions.next_turn().unwrap(), peers[1]);
        assert_eq!(sessions.next_turn().unwrap(), peers[2]);
        assert_eq!(sessions.next_turn().unwrap(), peers[3]);
    }

    #[test]
    fn four_peers_get_their_own_replies() {
        let mut sessions = Sessions::new();
        let mut reqs = Vec::new();
        for index in 0..4 {
            let (peer, request) = open_request(&mut sessions, Class::Durable, START);
            reqs.push((peer, request, index));
        }
        for (peer, request, index) in reqs {
            let mut r = reply(false);
            r.status = 200 + index as u16;
            sessions.reply(request, &r).unwrap();
            let (bytes, end, event) = drain(&mut sessions, peer, START + 1);
            assert_eq!(end, Some(End::Close));
            assert_eq!(
                event,
                Some(Event::Close {
                    peer,
                    reason: CloseReason::ReplyClose,
                })
            );
            let text = std::string::String::from_utf8(bytes).unwrap();
            assert!(text.starts_with(&format!("HTTP/1.1 {} ", 200 + index)));
            assert!(text.contains("Connection: close\r\n"));
            sessions.closed(peer).unwrap();
        }
    }

    #[test]
    fn head_deadline_closes_only_the_slow_head() {
        let mut sessions = Sessions::new();
        let slow = sessions.open(Class::Durable, START).unwrap();
        let active = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(&mut sessions, active, START, &get_request());
        assert!(matches!(got.event, Some(Event::Request(_))));

        assert!(sessions.expire(START + HEAD_DEADLINE_MS - 1).is_empty());
        let events = sessions.expire(START + HEAD_DEADLINE_MS);
        assert_eq!(events.len(), 1);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer: slow,
                reason: CloseReason::HeadTimeout,
            })
        );
        assert_eq!(sessions.state(slow), Some(State::Closing));
        assert_eq!(sessions.state(active), Some(State::AwaitingReply));

        // A reader that never stops trickling still hits the head deadline.
        let mut trickle = Sessions::new();
        let peer = trickle.open(Class::Durable, START).unwrap();
        let partial = b"GET / HTTP/1.1\r\nHost: b";
        let (got, _) = feed(&mut trickle, peer, START + 4_000, partial);
        assert_eq!(got.event, None);
        let events = trickle.expire(START + HEAD_DEADLINE_MS);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::HeadTimeout,
            })
        );
        // Once close is reported, repeated checks do not report it again.
        assert!(trickle.expire(START + HEAD_DEADLINE_MS + 100).is_empty());
    }

    #[test]
    fn body_idle_deadline_closes_only_the_stalled_body() {
        let mut sessions = Sessions::new();
        let slow = sessions.open(Class::Durable, START).unwrap();
        let other = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Content-Length: 5\r\n", b"");
        let (got, _) = feed(&mut sessions, slow, START, &head);
        assert_eq!(
            got.event,
            Some(Event::Head(sessions.current_request(slow).unwrap()))
        );
        let (got, body) = feed(&mut sessions, slow, START + 100, b"ab");
        assert_eq!(got.consumed, 2);
        assert_eq!(body, b"ab");
        assert_eq!(got.event, None);
        let (got, _) = feed(&mut sessions, other, START, &get_request());
        assert!(matches!(got.event, Some(Event::Request(_))));

        let idle_deadline = START + 100 + BODY_IDLE_MS;
        assert!(sessions.expire(idle_deadline - 1).is_empty());
        let events = sessions.expire(idle_deadline);
        assert_eq!(events.len(), 1);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer: slow,
                reason: CloseReason::BodyIdle,
            })
        );
        assert_eq!(sessions.state(slow), Some(State::Closing));
        assert_eq!(sessions.state(other), Some(State::AwaitingReply));
    }

    #[test]
    fn a_full_consumer_buffer_does_not_charge_body_idle() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Transient, START).unwrap();
        let head = request("/post", "Content-Length: 4\r\n", b"");
        let (_, _) = feed(&mut sessions, peer, START, &head);
        // Body data is offered, but no room is given to the consumer.
        let mut none = [];
        let got = sessions
            .receive(peer, START + 14_000, b"abcd", &mut none)
            .unwrap();
        assert_eq!(got.consumed, 0);
        assert!(
            sessions
                .expire(START + 14_000 + BODY_IDLE_MS - 1)
                .is_empty()
        );
        let mut room = [0u8; 4];
        let got = sessions
            .receive(peer, START + 14_000 + BODY_IDLE_MS, b"abcd", &mut room)
            .unwrap();
        assert_eq!(got.consumed, 4);
        assert_eq!(got.body_written, 4);
        assert_eq!(&room, b"abcd");
        assert!(matches!(got.event, Some(Event::Request(_))));
    }

    #[test]
    fn partial_body_fill_with_input_left_waits_for_consumer() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Content-Length: 5\r\n", b"");
        let (got, _) = feed(&mut sessions, peer, START, &head);
        assert!(matches!(got.event, Some(Event::Head(_))));

        // One byte fills the consumer, so `b` stays pending in the input.
        let now = START + 1_000;
        let mut one = [0u8; 1];
        let got = sessions.receive(peer, now, b"ab", &mut one).unwrap();
        assert_eq!(got.consumed, 1);
        assert_eq!(got.body_written, 1);
        assert_eq!(one, [b'a']);
        assert_eq!(got.event, None);

        // A full consumer buffer is not a stalled peer.
        assert!(sessions.expire(now + BODY_IDLE_MS).is_empty());
        assert_eq!(sessions.state(peer), Some(State::ReadingBody));
    }

    #[test]
    fn consumer_room_with_empty_input_starts_body_idle() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Content-Length: 5\r\n", b"");
        let (got, _) = feed(&mut sessions, peer, START, &head);
        assert!(matches!(got.event, Some(Event::Head(_))));

        let full = START + 14_000;
        let mut none = [];
        let got = sessions.receive(peer, full, b"a", &mut none).unwrap();
        assert_eq!(got.consumed, 0);
        assert_eq!(got.body_written, 0);

        // Empty input with output room clears the consumer wait; the peer
        // is stalled from this call onward, not from before it.
        let room_at = START + 29_000;
        let mut room = [0u8; 4];
        let got = sessions.receive(peer, room_at, b"", &mut room).unwrap();
        assert_eq!(got.consumed, 0);
        assert_eq!(got.body_written, 0);
        assert!(sessions.expire(room_at + BODY_IDLE_MS - 1).is_empty());
        let events = sessions.expire(room_at + BODY_IDLE_MS);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::BodyIdle,
            })
        );
        assert_eq!(sessions.state(peer), Some(State::Closing));
    }

    #[test]
    fn chunk_metadata_with_full_consumer_does_not_charge_body_idle() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Transfer-Encoding: chunked\r\n", b"");
        let (got, _) = feed(&mut sessions, peer, START, &head);
        assert!(matches!(got.event, Some(Event::Head(_))));

        // The two metadata bytes are consumed even with no output room; the
        // parser is then held in Body for the data chunk.
        let metadata_at = START + 1_000;
        let mut none = [];
        let got = sessions
            .receive(peer, metadata_at, b"2\r\n", &mut none)
            .unwrap();
        assert_eq!(got.consumed, 3);
        assert_eq!(got.body_written, 0);
        assert!(sessions.expire(metadata_at + BODY_IDLE_MS).is_empty());

        let room_at = metadata_at + BODY_IDLE_MS;
        let mut room = [0u8; 4];
        let got = sessions.receive(peer, room_at, b"", &mut room).unwrap();
        assert_eq!(got.consumed, 0);
        let events = sessions.expire(room_at + BODY_IDLE_MS);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::BodyIdle,
            })
        );
    }

    #[test]
    fn absolute_request_deadline_bounds_a_trickling_body() {
        let mut sessions = Sessions::new();
        let slow = sessions.open(Class::Durable, START).unwrap();
        let other = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Content-Length: 10\r\n", b"");
        let _ = feed(&mut sessions, slow, START, &head);
        for step in 1..6 {
            let now = START + step * 10_000;
            let (got, _) = feed(&mut sessions, slow, now, b"x");
            assert_eq!(got.body_written, 1);
            assert_eq!(got.event, None);
        }
        let _ = feed(&mut sessions, other, START, &get_request());
        assert!(sessions.expire(START + REQUEST_DEADLINE_MS - 1).is_empty());
        let events = sessions.expire(START + REQUEST_DEADLINE_MS);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer: slow,
                reason: CloseReason::RequestTimeout,
            })
        );
        assert_eq!(sessions.state(other), Some(State::AwaitingReply));
    }

    #[test]
    fn keep_alive_needs_request_and_reply_agreement() {
        // No close request, reply allows keep-alive.
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(&mut sessions, peer, START, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        sessions.reply(req, &reply(true)).unwrap();
        let (bytes, end, event) = drain(&mut sessions, peer, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(!text.contains("Connection: close"));
        assert_eq!(end, Some(End::KeepAlive));
        assert_eq!(event, None);
        assert_eq!(sessions.state(peer), Some(State::KeepAliveIdle));

        // The next request gets a new request token.
        let (got, _) = feed(&mut sessions, peer, START + 2, &get_request());
        let Some(Event::Request(req2)) = got.event else {
            panic!("no second request");
        };
        assert_eq!(req2.sequence(), 2);
        assert_ne!(req, req2);

        // Request asks to close; reply cannot keep it.
        let peer2 = sessions.open(Class::Durable, START).unwrap();
        let close_req = request("/", "Connection: close\r\n", b"");
        let (got, _) = feed(&mut sessions, peer2, START, &close_req);
        let Some(Event::Request(req)) = got.event else {
            panic!("no close request");
        };
        sessions.reply(req, &reply(true)).unwrap();
        let (bytes, end, event) = drain(&mut sessions, peer2, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.contains("Connection: close\r\n"));
        assert_eq!(end, Some(End::Close));
        assert_eq!(
            event,
            Some(Event::Close {
                peer: peer2,
                reason: CloseReason::ReplyClose,
            })
        );

        // Reply refuses keep-alive, even with Connection: keep-alive in the
        // request.
        let peer3 = sessions.open(Class::Durable, START).unwrap();
        let keep_req = request("/", "Connection: keep-alive\r\n", b"");
        let (got, _) = feed(&mut sessions, peer3, START, &keep_req);
        let Some(Event::Request(req)) = got.event else {
            panic!("no keep-alive request");
        };
        sessions.reply(req, &reply(false)).unwrap();
        let (bytes, end, _) = drain(&mut sessions, peer3, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.contains("Connection: close\r\n"));
        assert_eq!(end, Some(End::Close));
    }

    #[test]
    fn eighth_request_is_forced_closed() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        for number in 1..=MAX_REQUESTS {
            let now = START + number * 100;
            let (got, _) = feed(&mut sessions, peer, now, &get_request());
            let Some(Event::Request(req)) = got.event else {
                panic!("no request {number}: {got:?}");
            };
            assert_eq!(req.sequence(), number);
            sessions.reply(req, &reply(true)).unwrap();
            let (bytes, end, event) = drain(&mut sessions, peer, now);
            let text = std::string::String::from_utf8(bytes).unwrap();
            if number < MAX_REQUESTS {
                assert!(!text.contains("Connection: close"), "{number}");
                assert_eq!(end, Some(End::KeepAlive), "{number}");
                assert_eq!(event, None, "{number}");
            } else {
                assert!(text.contains("Connection: close\r\n"), "{number}");
                assert_eq!(end, Some(End::Close), "{number}");
                assert_eq!(
                    event,
                    Some(Event::Close {
                        peer,
                        reason: CloseReason::ReplyClose,
                    })
                );
            }
        }
    }

    #[test]
    fn keep_alive_idle_deadline_closes_only_the_idle_peer() {
        let mut sessions = Sessions::new();
        let idle = sessions.open(Class::Durable, START).unwrap();
        let busy = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(&mut sessions, idle, START, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        sessions.reply(req, &reply(true)).unwrap();
        let (_, end, _) = drain(&mut sessions, idle, START + 10);
        assert_eq!(end, Some(End::KeepAlive));
        let (got, _) = feed(&mut sessions, busy, START, &get_request());
        assert!(matches!(got.event, Some(Event::Request(_))));

        let deadline = START + 10 + KEEP_ALIVE_IDLE_MS;
        assert!(sessions.expire(deadline - 1).is_empty());
        let events = sessions.expire(deadline);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer: idle,
                reason: CloseReason::KeepAliveIdle,
            })
        );
        assert_eq!(sessions.state(busy), Some(State::AwaitingReply));
    }

    #[test]
    fn pipelined_second_request_waits_for_first_reply() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let first = request("/one", "", b"");
        let second = request("/two", "", b"");
        let mut both = first.clone();
        both.extend_from_slice(&second);

        let (got, _) = feed(&mut sessions, peer, START, &both);
        assert_eq!(got.consumed, first.len());
        let Some(Event::Request(req1)) = got.event else {
            panic!("first request not parsed");
        };
        assert_eq!(req1.sequence(), 1);
        assert_eq!(sessions.parser(req1).unwrap().path(), Some(&b"/one"[..]));

        // While awaiting the reply and while writing it, the second request
        // is not parsed or consumed.
        let rest = &both[got.consumed..];
        let (missed, _) = feed(&mut sessions, peer, START + 1, rest);
        assert_eq!(missed.consumed, 0);
        assert_eq!(missed.event, None);

        sessions.reply(req1, &reply(true)).unwrap();
        let mut out = [0u8; 8];
        let partial = sessions.send(peer, START + 2, &mut out).unwrap();
        assert_eq!(partial.sent, 8);
        assert_eq!(partial.end, None);
        let (missed, _) = feed(&mut sessions, peer, START + 3, rest);
        assert_eq!(missed.consumed, 0);
        assert_eq!(missed.event, None);
        // Drain the rest of the first reply.
        let (_, end, _) = drain(&mut sessions, peer, START + 4);
        assert_eq!(end, Some(End::KeepAlive));
        assert_eq!(sessions.state(peer), Some(State::KeepAliveIdle));

        let (got, _) = feed(&mut sessions, peer, START + 5, rest);
        assert_eq!(got.consumed, second.len());
        let Some(Event::Request(req2)) = got.event else {
            panic!("second request not parsed after reply");
        };
        assert_eq!(req2.sequence(), 2);
        assert_eq!(sessions.parser(req2).unwrap().path(), Some(&b"/two"[..]));
    }

    #[test]
    fn stale_tokens_and_mismatched_replies_are_refused() {
        let mut sessions = Sessions::new();
        let (peer_a, req_a) = open_request(&mut sessions, Class::Durable, START);
        let (peer_b, req_b) = open_request(&mut sessions, Class::Durable, START);

        // Replying on the wrong peer token is refused and changes nothing.
        assert_eq!(sessions.reply(req_a, &reply(true)), Ok(()));
        assert_eq!(sessions.reply(req_b, &reply(false)), Ok(()));
        let (_, end_a, _) = drain(&mut sessions, peer_a, START + 1);
        assert_eq!(end_a, Some(End::KeepAlive));
        // A late reply for the finished request is stale.
        assert_eq!(
            sessions.reply(req_a, &reply(true)),
            Err(Error::StaleRequest)
        );
        let (_, end_b, _) = drain(&mut sessions, peer_b, START + 2);
        assert_eq!(end_b, Some(End::Close));

        // Closing and reusing the slot invalidates the old peer and request
        // tokens even though the slot index is the same.
        sessions.closed(peer_b).unwrap();
        let peer_new = sessions.open(Class::Durable, START + 3).unwrap();
        assert_ne!(peer_new, peer_b);
        assert_eq!(sessions.reply(req_b, &reply(true)), Err(Error::StalePeer));
        assert_eq!(
            sessions.receive(peer_b, START + 3, &get_request(), &mut []),
            Err(Error::StalePeer)
        );
        assert_eq!(sessions.closed(peer_b), Err(Error::StalePeer));
        assert!(sessions.parser(req_b).is_none());
        assert_eq!(sessions.state(peer_new), Some(State::ReadingHead));

        // Old request token on the reused peer is still stale.
        let (got, _) = feed(&mut sessions, peer_new, START + 4, &get_request());
        let Some(Event::Request(req_new)) = got.event else {
            panic!("no new request");
        };
        assert_eq!(sessions.reply(req_b, &reply(true)), Err(Error::StalePeer));
        assert_eq!(sessions.reply(req_new, &reply(true)), Ok(()));
        assert_eq!(
            sessions.reply(req_a, &reply(true)),
            Err(Error::StaleRequest)
        );
    }

    #[test]
    fn stale_request_token_on_a_live_keep_alive_peer_is_refused() {
        let mut sessions = Sessions::new();
        let (peer, first) = open_request(&mut sessions, Class::Durable, START);
        sessions.reply(first, &reply(true)).unwrap();
        let (_, end, _) = drain(&mut sessions, peer, START + 1);
        assert_eq!(end, Some(End::KeepAlive));

        let (got, _) = feed(&mut sessions, peer, START + 2, &get_request());
        let Some(Event::Request(second)) = got.event else {
            panic!("no second request");
        };
        assert_eq!(second.sequence(), 2);
        // The peer is live and awaiting the second reply; only the request
        // sequence makes the old token stale.
        assert_eq!(
            sessions.reply(first, &reply(true)),
            Err(Error::StaleRequest)
        );
        assert_eq!(sessions.reply(second, &reply(false)), Ok(()));
    }

    #[test]
    fn peer_eof_rejects_partial_requests_and_closes_idle_peers() {
        let mut sessions = Sessions::new();

        // EOF before any request bytes is a clean close.
        let idle = sessions.open(Class::Durable, START).unwrap();
        assert_eq!(
            sessions.eof(idle),
            Ok(Some(Event::Close {
                peer: idle,
                reason: CloseReason::PeerClosed,
            }))
        );
        assert_eq!(sessions.state(idle), Some(State::Closing));
        assert_eq!(sessions.eof(idle), Ok(None));

        // EOF in a partial head becomes a 400 error reply.
        let partial_head = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(
            &mut sessions,
            partial_head,
            START,
            b"GET / HTTP/1.1\r\nHost: b",
        );
        assert_eq!(got.event, None);
        let Some(Event::Rejected {
            request: rejected,
            status,
        }) = sessions.eof(partial_head).unwrap()
        else {
            panic!("partial head EOF not rejected");
        };
        assert_eq!(status, 400);
        assert_eq!(rejected.sequence(), 1);
        assert_eq!(sessions.state(partial_head), Some(State::WritingReply));
        let (bytes, end, event) = drain(&mut sessions, partial_head, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 400 Bad Request\r\n"));
        assert!(text.contains("Connection: close\r\n"));
        assert_eq!(end, Some(End::Close));
        assert_eq!(
            event,
            Some(Event::Close {
                peer: partial_head,
                reason: CloseReason::Rejected(400),
            })
        );

        // EOF in a partial body also becomes a 400 error reply.
        let partial_body = sessions.open(Class::Durable, START).unwrap();
        let head = request("/post", "Content-Length: 5\r\n", b"");
        let (got, _) = feed(&mut sessions, partial_body, START, &head);
        assert!(matches!(got.event, Some(Event::Head(_))));
        let (got, body) = feed(&mut sessions, partial_body, START + 1, b"ab");
        assert_eq!(got.body_written, 2);
        assert_eq!(body, b"ab");
        let Some(Event::Rejected {
            request: rejected,
            status,
        }) = sessions.eof(partial_body).unwrap()
        else {
            panic!("partial body EOF not rejected");
        };
        assert_eq!(status, 400);
        assert_eq!(rejected.sequence(), 1);
        let (bytes, end, event) = drain(&mut sessions, partial_body, START + 2);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 400 Bad Request\r\n"));
        assert_eq!(end, Some(End::Close));
        assert_eq!(
            event,
            Some(Event::Close {
                peer: partial_body,
                reason: CloseReason::Rejected(400),
            })
        );

        // EOF between keep-alive requests is a clean close, not a rejection.
        let (keep, req) = open_request(&mut sessions, Class::Durable, START);
        sessions.reply(req, &reply(true)).unwrap();
        let (_, end, _) = drain(&mut sessions, keep, START + 3);
        assert_eq!(end, Some(End::KeepAlive));
        assert_eq!(
            sessions.eof(keep),
            Ok(Some(Event::Close {
                peer: keep,
                reason: CloseReason::PeerClosed,
            }))
        );
        assert_eq!(sessions.state(keep), Some(State::Closing));

        // A complete request awaiting its reply is not cancelled by EOF.
        let waiting = sessions.open(Class::Transient, START).unwrap();
        let (got, _) = feed(&mut sessions, waiting, START, &get_request());
        assert!(matches!(got.event, Some(Event::Request(_))));
        assert_eq!(sessions.eof(waiting), Ok(None));
        assert_eq!(sessions.state(waiting), Some(State::AwaitingReply));
    }

    #[test]
    fn malformed_request_queues_error_reply_and_never_starts_another() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let bad = b"GET / HTTP/1.1\r\nHost: badge\r\nBroken field\r\n\r\n";
        let mut input = bad.to_vec();
        input.extend_from_slice(&get_request());
        let (got, _) = feed(&mut sessions, peer, START, &input);
        assert_eq!(got.consumed, bad.len() - 2); // through "Broken field\r\n" failure
        let Some(Event::Rejected {
            request: rejected,
            status,
        }) = got.event
        else {
            panic!("malformed request not rejected: {got:?}");
        };
        assert_eq!(status, 400);
        assert_eq!(rejected.sequence(), 1);
        assert_eq!(sessions.state(peer), Some(State::WritingReply));

        let (bytes, end, event) = drain(&mut sessions, peer, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 400 Bad Request\r\n"));
        assert!(text.contains("Content-Length: 0\r\n"));
        assert!(text.contains("Connection: close\r\n"));
        assert_eq!(end, Some(End::Close));
        assert_eq!(
            event,
            Some(Event::Close {
                peer,
                reason: CloseReason::Rejected(400),
            })
        );
        assert_eq!(sessions.state(peer), Some(State::Closing));

        // The valid request behind the malformed one is never parsed.
        let (got, _) = feed(&mut sessions, peer, START + 2, &input[got.consumed..]);
        assert_eq!(got.consumed, 0);
        assert_eq!(got.event, None);

        // A malformed body after a valid head is also rejected, not a
        // request and not a second request.
        let peer2 = sessions.open(Class::Durable, START).unwrap();
        let head = request("/upload", "Transfer-Encoding: chunked\r\n", b"");
        let (got, _) = feed(&mut sessions, peer2, START, &head);
        assert!(matches!(got.event, Some(Event::Head(_))));
        let bad_chunk = b"zz\r\n";
        let (got, _) = feed(&mut sessions, peer2, START + 1, bad_chunk);
        assert!(matches!(
            got.event,
            Some(Event::Rejected { status: 400, .. })
        ));
        let (bytes, end, _) = drain(&mut sessions, peer2, START + 2);
        assert!(
            std::string::String::from_utf8(bytes)
                .unwrap()
                .starts_with("HTTP/1.1 400 Bad Request\r\n")
        );
        assert_eq!(end, Some(End::Close));
    }

    #[test]
    fn transient_slot_is_bounded_beyond_four_persistent_peers() {
        let mut sessions = Sessions::new();
        assert_eq!(
            sessions.open(Class::Legacy, START),
            Err(Error::InvalidClass)
        );
        assert_eq!(
            sessions.open(Class::System, START),
            Err(Error::InvalidClass)
        );
        let mut durable = Vec::new();
        for _ in 0..PERSISTENT {
            durable.push(sessions.open(Class::Durable, START).unwrap());
        }
        assert_eq!(
            sessions.open(Class::Durable, START),
            Err(Error::Full(Class::Durable))
        );
        let transient = sessions.open(Class::Transient, START).unwrap();
        assert_eq!(
            sessions.open(Class::Transient, START),
            Err(Error::Full(Class::Transient))
        );
        assert_eq!(sessions.count_class(Class::Durable), PERSISTENT);
        assert_eq!(sessions.count_class(Class::Transient), 1);

        // Another durable peer is still refused while the transient is open.
        assert_eq!(
            sessions.open(Class::Durable, START),
            Err(Error::Full(Class::Durable))
        );

        // Freeing the transient slot makes it available again.
        sessions.closed(transient).unwrap();
        assert_eq!(sessions.count_class(Class::Transient), 0);
        let reused = sessions.open(Class::Transient, START).unwrap();
        assert_ne!(reused, transient);
        assert_eq!(sessions.count_class(Class::Transient), 1);
        assert_eq!(
            sessions.open(Class::Transient, START),
            Err(Error::Full(Class::Transient))
        );

        // Transient slots never consume durable slots: with no durable peers,
        // a transient can open, then the fourth durable still fits and the
        // fifth is refused.
        let mut other = Sessions::new();
        let transient = other.open(Class::Transient, START).unwrap();
        for _ in 0..PERSISTENT {
            other.open(Class::Durable, START).unwrap();
        }
        assert_eq!(other.count_class(Class::Durable), PERSISTENT);
        assert_eq!(other.count_class(Class::Transient), 1);
        assert_eq!(
            other.open(Class::Transient, START),
            Err(Error::Full(Class::Transient))
        );
        other.closed(transient).unwrap();
        let transient = other.open(Class::Transient, START).unwrap();
        assert_eq!(other.count_class(Class::Transient), 1);

        sessions.closed(durable[0]).unwrap();
        let _ = transient;
        assert_eq!(sessions.count_class(Class::Durable), PERSISTENT - 1);
        sessions.open(Class::Durable, START).unwrap();
    }

    #[test]
    fn closing_slots_stay_counted_until_closed() {
        let mut sessions = Sessions::new();
        let mut durable = Vec::new();
        for _ in 0..PERSISTENT {
            durable.push(sessions.open(Class::Durable, START).unwrap());
        }
        let transient = sessions.open(Class::Transient, START).unwrap();

        let events = sessions.expire(START + HEAD_DEADLINE_MS);
        assert_eq!(events.len(), PERSISTENT + 1);
        for &peer in &durable {
            assert_eq!(sessions.state(peer), Some(State::Closing));
        }
        assert_eq!(sessions.state(transient), Some(State::Closing));
        assert_eq!(sessions.count_class(Class::Durable), PERSISTENT);
        assert_eq!(sessions.count_class(Class::Transient), 1);
        assert_eq!(
            sessions.open(Class::Durable, START),
            Err(Error::Full(Class::Durable))
        );
        assert_eq!(
            sessions.open(Class::Transient, START),
            Err(Error::Full(Class::Transient))
        );

        sessions.closed(durable[0]).unwrap();
        assert_eq!(sessions.count_class(Class::Durable), PERSISTENT - 1);
        let reopened = sessions.open(Class::Durable, START).unwrap();
        assert_ne!(reopened, durable[0]);
        assert_eq!(sessions.count_class(Class::Durable), PERSISTENT);
        assert_eq!(
            sessions.open(Class::Transient, START),
            Err(Error::Full(Class::Transient))
        );
        sessions.closed(transient).unwrap();
        assert_eq!(sessions.count_class(Class::Transient), 0);
        sessions.open(Class::Transient, START).unwrap();
    }

    #[test]
    fn clock_wraps_safely_for_every_deadline() {
        let start = u32::MAX - 2_000;
        // Head deadline crosses the wrap.
        let mut sessions = Sessions::new();
        let slow = sessions.open(Class::Durable, start).unwrap();
        let head_at = start.wrapping_add(HEAD_DEADLINE_MS);
        assert!(sessions.expire(head_at.wrapping_sub(1)).is_empty());
        let events = sessions.expire(head_at);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer: slow,
                reason: CloseReason::HeadTimeout,
            })
        );
        // A time read before the start does not expire anything.
        let fresh = sessions.open(Class::Durable, start).unwrap();
        assert!(sessions.expire(start.wrapping_sub(1)).is_empty());
        assert_eq!(sessions.state(fresh), Some(State::ReadingHead));

        // Body idle crosses the wrap.
        let mut body = Sessions::new();
        let peer = body.open(Class::Durable, start).unwrap();
        let head = request("/post", "Content-Length: 2\r\n", b"");
        let _ = feed(&mut body, peer, start, &head);
        let progress = start.wrapping_add(100);
        let _ = feed(&mut body, peer, progress, b"a");
        let idle_at = progress.wrapping_add(BODY_IDLE_MS);
        assert!(body.expire(idle_at.wrapping_sub(1)).is_empty());
        let events = body.expire(idle_at);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::BodyIdle,
            })
        );

        // Keep-alive idle crosses the wrap.
        let mut keep = Sessions::new();
        let peer = keep.open(Class::Durable, start).unwrap();
        let (got, _) = feed(&mut keep, peer, start, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        keep.reply(req, &reply(true)).unwrap();
        let finished = start.wrapping_add(10);
        let (_, end, _) = drain(&mut keep, peer, finished);
        assert_eq!(end, Some(End::KeepAlive));
        let idle_at = finished.wrapping_add(KEEP_ALIVE_IDLE_MS);
        assert!(keep.expire(idle_at.wrapping_sub(1)).is_empty());
        let events = keep.expire(idle_at);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::KeepAliveIdle,
            })
        );

        // Absolute request deadline crosses the wrap.
        let mut overall = Sessions::new();
        let peer = overall.open(Class::Durable, start).unwrap();
        let head = request("/post", "Content-Length: 20\r\n", b"");
        let _ = feed(&mut overall, peer, start, &head);
        for step in 1..6 {
            let now = start.wrapping_add(step * 10_000);
            let (got, _) = feed(&mut overall, peer, now, b"x");
            assert_eq!(got.body_written, 1);
            assert!(overall.expire(now).is_empty());
        }
        let deadline = start.wrapping_add(REQUEST_DEADLINE_MS);
        assert!(overall.expire(deadline.wrapping_sub(1)).is_empty());
        let events = overall.expire(deadline);
        assert_eq!(
            events.get(0),
            Some(Event::Close {
                peer,
                reason: CloseReason::RequestTimeout,
            })
        );
    }

    #[test]
    fn partial_reply_writes_and_streamed_body_accounting() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(&mut sessions, peer, START, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        let r = Reply {
            status: 200,
            method: Method::Get,
            content_type: Some("text/plain"),
            headers: &[],
            body: Body::Bytes(b"hello"),
            keep_alive: true,
            request_close: false,
        };
        sessions.reply(req, &r).unwrap();
        let mut all = Vec::new();
        let end = loop {
            let mut out = [0u8; 5];
            let done = sessions.send(peer, START + 1, &mut out).unwrap();
            all.extend_from_slice(&out[..done.sent]);
            if done.end.is_some() {
                break done.end;
            }
            assert!(done.sent > 0);
        };
        assert_eq!(end, Some(End::KeepAlive));
        let text = std::string::String::from_utf8(all).unwrap();
        assert!(text.contains("Content-Length: 5\r\n"));
        assert!(text.ends_with("\r\n\r\nhello"));

        // Streamed declared body: refused write past the length counts
        // nothing; writing the exact length finishes the reply.
        let (got, _) = feed(&mut sessions, peer, START + 2, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no second request");
        };
        let streamed = Reply {
            status: 201,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body: Body::Declared(5),
            keep_alive: true,
            request_close: false,
        };
        sessions.reply(req, &streamed).unwrap();
        let mut head = [0u8; 256];
        let done = sessions.send(peer, START + 3, &mut head).unwrap();
        assert_eq!(done.end, None);
        assert!(
            std::string::String::from_utf8(head[..done.sent].to_vec())
                .unwrap()
                .contains("Content-Length: 5\r\n")
        );
        let mut out = [0u8; 16];
        let too_much = sessions
            .write_body(req, START + 4, b"123456", &mut out)
            .unwrap_err();
        assert_eq!(too_much, Error::Output(OutputError::TooLong));
        let part = sessions
            .write_body(req, START + 4, b"123", &mut out)
            .unwrap();
        assert_eq!(part.taken, 3);
        assert_eq!(&out[..3], b"123");
        assert_eq!(part.end, None);
        let rest = sessions
            .write_body(req, START + 5, b"45", &mut out)
            .unwrap();
        assert_eq!(rest.taken, 2);
        assert_eq!(&out[..2], b"45");
        assert_eq!(rest.end, Some(End::KeepAlive));
    }

    #[test]
    fn write_body_is_refused_for_one_shot_and_bodyless_replies() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let (got, _) = feed(&mut sessions, peer, START, &get_request());
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        let bytes = Reply {
            status: 200,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body: Body::Bytes(b"hello"),
            keep_alive: true,
            request_close: false,
        };
        sessions.reply(req, &bytes).unwrap();
        let mut out = [0u8; 8];
        let partial = sessions.send(peer, START + 1, &mut out).unwrap();
        assert_eq!(partial.sent, 8);
        assert_eq!(partial.end, None);
        let mut body_out = [0u8; 8];
        assert_eq!(
            sessions.write_body(req, START + 2, b"hello", &mut body_out),
            Err(Error::State)
        );
        assert_eq!(sessions.state(peer), Some(State::WritingReply));
        let (rest, end, _) = drain(&mut sessions, peer, START + 3);
        assert_eq!(end, Some(End::KeepAlive));
        let mut all = out[..partial.sent].to_vec();
        all.extend_from_slice(&rest);
        let text = std::string::String::from_utf8(all).unwrap();
        assert!(text.contains("Content-Length: 5\r\n"));
        assert!(text.ends_with("\r\n\r\nhello"));

        let (got, _) = feed(&mut sessions, peer, START + 4, &get_request());
        let Some(Event::Request(req2)) = got.event else {
            panic!("no second request");
        };
        let none = Reply {
            status: 204,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body: Body::None,
            keep_alive: true,
            request_close: false,
        };
        sessions.reply(req2, &none).unwrap();
        let mut head = [0u8; 8];
        let partial = sessions.send(peer, START + 5, &mut head).unwrap();
        assert_eq!(partial.sent, 8);
        assert_eq!(
            sessions.write_body(req2, START + 6, b"x", &mut body_out),
            Err(Error::State)
        );
        let (rest, end, _) = drain(&mut sessions, peer, START + 7);
        assert_eq!(end, Some(End::KeepAlive));
        let mut all = head[..partial.sent].to_vec();
        all.extend_from_slice(&rest);
        let text = std::string::String::from_utf8(all).unwrap();
        assert!(text.starts_with("HTTP/1.1 204 No Content\r\n"));
        assert!(!text.contains("Content-Length"));
    }

    #[test]
    fn request_headers_are_readable_and_forced_from_parser() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let input = request("/hello?x=1", "X-Test: yes\r\n", b"");
        let (got, _) = feed(&mut sessions, peer, START, &input);
        let Some(Event::Request(req)) = got.event else {
            panic!("no request");
        };
        let parser = sessions.parser(req).unwrap();
        assert_eq!(parser.method(), Some(Method::Get));
        assert_eq!(parser.path(), Some(&b"/hello"[..]));
        assert_eq!(parser.query(), Some(&b"x=1"[..]));
        assert_eq!(parser.header(b"x-test"), Some(&b"yes"[..]));
        // The app passed the wrong method; the session binds the request's.
        let r = Reply {
            status: 204,
            method: Method::Head,
            content_type: None,
            headers: &[],
            body: Body::None,
            keep_alive: false,
            request_close: false,
        };
        sessions.reply(req, &r).unwrap();
        let (bytes, _, _) = drain(&mut sessions, peer, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 204 No Content\r\n"));
        assert!(!text.contains("Content-Length"));
    }

    #[test]
    fn reply_validation_error_keeps_peer_awaiting() {
        let mut sessions = Sessions::new();
        let (peer, req) = open_request(&mut sessions, Class::Durable, START);
        let bad = Reply {
            status: 99,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body: Body::None,
            keep_alive: false,
            request_close: false,
        };
        assert_eq!(
            sessions.reply(req, &bad),
            Err(Error::Reply(ReplyError::Status))
        );
        assert_eq!(sessions.state(peer), Some(State::AwaitingReply));
        sessions.reply(req, &reply(false)).unwrap();
        let (_, end, _) = drain(&mut sessions, peer, START + 1);
        assert_eq!(end, Some(End::Close));
    }

    #[test]
    fn status_mapping_reaches_error_reply() {
        let mut sessions = Sessions::new();
        let peer = sessions.open(Class::Durable, START).unwrap();
        let input = b"TRACE / HTTP/1.1\r\nHost: badge\r\n\r\n";
        let (got, _) = feed(&mut sessions, peer, START, input);
        assert!(matches!(
            got.event,
            Some(Event::Rejected { status: 501, .. })
        ));
        let (bytes, end, event) = drain(&mut sessions, peer, START + 1);
        let text = std::string::String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 501 Not Implemented\r\n"));
        assert_eq!(end, Some(End::Close));
        assert_eq!(
            event,
            Some(Event::Close {
                peer,
                reason: CloseReason::Rejected(501),
            })
        );
    }
}
