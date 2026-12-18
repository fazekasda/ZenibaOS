// SPDX-License-Identifier: Apache-2.0
//! One legacy HTTPS GET from open to its single end, and the pass that drives
//! up to [`MAX_TRANSFERS`] of them. Plan row N40.
//!
//! The contract is `Transfer` and `Service._step`, `_timed_out`, `_read_head`,
//! `_read_body`, `_deliver` and `_finish` in the V1 service,
//! `experiment/network-service/zeniba_net.py`, with the error mapping of
//! `zeniba_net_device.Port.classify`. This module holds the state and decides
//! every step. It calls the network only through [`Net`], reads no clock and
//! posts no event itself.
//!
//! # Phases
//!
//! A transfer goes through V1's phases in order, see [`Phase`]. Each phase
//! owns at most one lookup and one stream. [`Transfer::finish`] is the only way
//! to [`Phase::End`]: it cancels the lookup, closes the stream, clears the
//! ring and records the code once. A second end is ignored.
//!
//! # What the driver does
//!
//! [`poll`] runs one [`Schedule`] pass over the slots:
//!
//! - A closed transfer is ended with [`EndCode::Cancelled`] and its slot is
//!   emptied. No event: the owner caused it.
//! - Each live transfer gets [`Transfer::check`]: the clock at the start, then
//!   the overall and idle deadlines.
//! - Then each live transfer gets one [`Transfer::turn`]: at most one stream
//!   call, plus the holder retry after a `Busy`. Only the turn that carries
//!   the schedule's handshake permission runs a handshake step.
//!
//! After the pass the binding calls [`Transfer::deliver`] for each slot and
//! empties the slots for which it returns [`Delivery::Forget`].
//!
//! # Transport rules (N35, N36)
//!
//! - The certificate is always verified. `check_clock` only decides whether an
//!   unset clock ends the transfer with [`EndCode::Clock`] before anything is
//!   sent. With it off the dates are still checked, so on an unset clock a
//!   valid certificate fails as [`EndCode::CertTime`]. There is no PSK and no
//!   plaintext path: after a failed start or handshake the transfer ends.
//! - No request byte is written before [`Net::handshake`] reported success.
//! - After [`Io::WouldBlock`] the next write passes the same bytes: the same
//!   buffer, from the same offset, with the same length.
//! - [`Io::Busy`] means another operation holds the TLS context. The transfer
//!   calls the holder at once in the same turn, because the readiness it waits
//!   for may already have been consumed. Only its own operations can hold the
//!   context, so the holder is always the operation it called last.
//! - [`Transfer::want`] is the readiness the last call waits for and
//!   [`Transfer::hold_want`] the one the holder waits for.
//! - An end of input is [`Io::Eof`], with [`Eof::Notify`] or
//!   [`Eof::Transport`]. Neither completes a body. Only the framing of the
//!   head does, so a FIN without close_notify cannot shorten a body unseen:
//!   an early end of either kind is [`EndCode::Truncated`]. A complete body
//!   is not read further.
//!
//! # V1 behaviour that looks odd
//!
//! Kept on purpose:
//!
//! - A failure to start the lookup ends with [`EndCode::Io`], and a failure to
//!   start the connect with [`EndCode::Dns`]. V1 raises them before it moves
//!   to the next phase, and `classify` maps by the phase.
//! - A lost link ends the transfer also in [`Phase::Drain`], when every body
//!   byte is already in the ring.
//! - The clock check comes before the deadline check, so a transfer whose
//!   deadline passed before its first check still ends with `Clock` on an
//!   unset clock.
//! - The idle deadline also runs during the handshake. Waiting for the
//!   handshake permission counts as waiting for the network.

use super::http::body::{BodyError, BodyReader, BodyState, Ring};
use super::http::head::{Framing, HeadError, HeadParser, HeadState};
use super::http::legacy::{
    EV_END, EV_READABLE, EndCode, MAX_HOST, MAX_REQUEST, MAX_TRANSFERS, Options, Url, end_arg,
};
use super::schedule::{Deadlines, Ready, Schedule, Work};

pub use super::schedule::READ_STEP;

/// Smallest UTC year that counts as a set clock. V1 `MIN_UTC_YEAR`.
pub const MIN_UTC_YEAR: i32 = 2025;

/// V1 detail of an [`EndCode::Io`] that ran out of memory.
pub const NO_MEMORY_DETAIL: u64 = 0xFFFF;

/// The station link as V1 numbers it. The number is the detail of
/// [`EndCode::Link`].
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Link {
    Off = 0,
    Joining = 1,
    Up = 2,
    Lost = 3,
    Failed = 4,
}

/// V1's transfer phases. The number is the detail of [`EndCode::Timeout`].
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Phase {
    /// Opened. The first check reads the clock.
    New = 0,
    /// Waits for the link to come up.
    WaitLink = 1,
    /// The lookup runs.
    Resolving = 2,
    /// The TCP connect runs.
    Connecting = 3,
    /// TLS handshake, then the request write.
    Handshake = 4,
    /// Reads the response head.
    Head = 5,
    /// Reads the body.
    Body = 6,
    /// The whole body is in the ring and the stream is closed. Waits for the
    /// owner to read it.
    Drain = 7,
    /// Ended. See [`Transfer::result`].
    End = 8,
}

/// The readiness a stream call waits for. N35 `ZN_TLS_BIO_WANT_*`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Want {
    None,
    Read,
    Write,
}

/// A TLS context operation. N35 `ZN_TLS_BIO_OP_*`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Op {
    Handshake,
    Write,
    Read,
    Close,
}

/// What ended the input. N35 `ZN_TLS_BIO_EOF_*`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Eof {
    /// The peer's close_notify.
    Notify,
    /// A FIN without close_notify. May be a truncation.
    Transport,
}

/// Why a network call failed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum FaultKind {
    /// The stream failed: N31 or N32 status, reset, or the identity was
    /// released.
    Transport,
    /// Mbed TLS or lwIP could not allocate.
    NoMemory,
    /// N36 ended the start or the handshake with this code: `Clock`,
    /// `CertChain`, `CertName`, `CertTime` or `Tls`.
    Tls(EndCode),
}

/// A failed network call with the number V1 reports as detail.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Fault {
    pub kind: FaultKind,
    pub detail: u32,
}

/// Result of one TLS stream call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Io {
    /// Progress: the handshake finished (count 0), or this many bytes were
    /// written or read. A read of 0 bytes is never `Done`, it is `Eof`.
    Done(usize),
    /// The input ended.
    Eof(Eof),
    /// No progress now. Wait for this readiness.
    WouldBlock(Want),
    /// Another operation holds the context. Nothing was called.
    Busy { hold: Op, hold_want: Want },
    /// Fatal. The caller closes.
    Failed(Fault),
}

/// Result of polling a lookup or a connect.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Pending<T> {
    Waiting,
    Ready(T),
    /// The V1 detail: the lookup or connect error number.
    Failed(u32),
}

/// What an event post returned.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Post {
    Ok,
    /// The owner's queue is full. Retried at the next delivery.
    Full,
    /// The owner stopped or is stopping.
    Stale,
}

/// What the binding does with the slot after [`Transfer::deliver`].
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Delivery {
    Keep,
    /// Empty the slot. The transfer has ended and no owner will read it.
    Forget,
}

/// The network as the transfer sees it. `slot` names the transfer; the
/// implementation keeps one lookup and one stream per slot.
///
/// The implementation maps these calls to the native files: the lookup to N23
/// (`resolver.c`), the connect to `tcp_connect.c`, the TLS calls to N36
/// (`tls_client.c`) over N35, and `close` to `zn_tls_client_free` followed by
/// the close of the stream in the one N33 close table of the stack.
pub trait Net {
    type Addr: Copy;

    /// The UTC year of the clock now.
    fn utc_year(&mut self) -> i32;

    /// Start the lookup of `host`, which is in lower case.
    fn dns_start(&mut self, slot: usize, host: &[u8]) -> Result<(), u32>;
    fn dns_poll(&mut self, slot: usize) -> Pending<Self::Addr>;
    /// Drop a lookup that has not finished. Called at most once per lookup.
    fn dns_cancel(&mut self, slot: usize);

    fn connect(&mut self, slot: usize, addr: Self::Addr, port: u16) -> Result<(), u32>;
    fn connect_poll(&mut self, slot: usize) -> Pending<()>;

    /// N36 `zn_tls_client_start` with the anchor of the stack. `utc_year` is
    /// read right before the call.
    fn tls_start(
        &mut self,
        slot: usize,
        host: &[u8],
        check_clock: bool,
        utc_year: i32,
    ) -> Result<(), Fault>;
    fn handshake(&mut self, slot: usize) -> Io;
    fn write(&mut self, slot: usize, data: &[u8]) -> Io;
    fn read(&mut self, slot: usize, out: &mut [u8]) -> Io;

    /// Free the TLS client and close the stream. Called at most once per
    /// connect, and only after `connect` returned `Ok`.
    fn close(&mut self, slot: usize);
}

/// One transfer. It holds the 2,208 bytes of [`HeadParser`] and the request,
/// so keep it in fixed storage, not on the core 0 stack. The ring storage
/// comes from the caller.
pub struct Transfer<'a> {
    id: u16,
    system: bool,
    check_clock: bool,
    phase: Phase,
    code: Option<EndCode>,
    detail: u64,
    deadlines: Deadlines,
    host: [u8; MAX_HOST],
    host_len: usize,
    port: u16,
    request: [u8; MAX_REQUEST],
    request_len: usize,
    sent: usize,
    handshaken: bool,
    ring: Ring<'a>,
    head: HeadParser,
    body: BodyReader,
    delivered: u64,
    closed: bool,
    readable_posted: bool,
    end_pending: bool,
    dns: bool,
    stream: bool,
    want: Want,
    hold_want: Want,
    /// The operation that returned `WouldBlock` last and holds the context.
    hold: Option<Op>,
    eof: Option<Eof>,
}

impl<'a> Transfer<'a> {
    /// A transfer in [`Phase::New`], with its deadlines started at `now`.
    ///
    /// `ring` must hold at least `options.buffer` bytes; the rest is unused.
    /// `system` marks a transfer that system code opened for itself: it gets
    /// no events. Returns `None` if the ring is too small.
    pub fn new(
        id: u16,
        url: &Url,
        options: Options,
        check_clock: bool,
        system: bool,
        ring: &'a mut [u8],
        now: u32,
    ) -> Option<Self> {
        let ring = ring.get_mut(..usize::try_from(options.buffer).ok()?)?;
        let deadlines = Deadlines::new(now, options.deadline_ms, options.idle_ms).ok()?;
        let mut host = [0; MAX_HOST];
        let host_len = url.write_host(&mut host);
        let mut request = [0; MAX_REQUEST];
        let request_len = url.write_request(&mut request);
        Some(Self {
            id,
            system,
            check_clock,
            phase: Phase::New,
            code: None,
            detail: 0,
            deadlines,
            host,
            host_len,
            port: url.port(),
            request,
            request_len,
            sent: 0,
            handshaken: false,
            ring: Ring::new(ring),
            head: HeadParser::new(),
            body: BodyReader::new(Framing::Length(0)),
            delivered: 0,
            closed: false,
            readable_posted: false,
            end_pending: false,
            dns: false,
            stream: false,
            want: Want::None,
            hold_want: Want::None,
            hold: None,
            eof: None,
        })
    }

    pub fn id(&self) -> u16 {
        self.id
    }

    pub fn phase(&self) -> Phase {
        self.phase
    }

    pub fn ended(&self) -> bool {
        self.phase == Phase::End
    }

    /// `(code, detail)` once ended. The detail of `Ok` is the body length.
    pub fn result(&self) -> Option<(EndCode, u64)> {
        self.code.map(|code| (code, self.detail))
    }

    /// Body bytes waiting for the owner.
    pub fn available(&self) -> usize {
        self.ring.len()
    }

    /// Body bytes taken from TLS.
    pub fn received(&self) -> u64 {
        self.body.received()
    }

    /// Body bytes the owner has read.
    pub fn delivered(&self) -> u64 {
        self.delivered
    }

    /// The status code once the status line was valid, else 0.
    pub fn status(&self) -> u16 {
        self.head.status()
    }

    /// A header of the complete head; see [`HeadParser::header`].
    pub fn header(&self, name: &[u8]) -> Option<&[u8]> {
        self.head.header(name)
    }

    pub fn closed(&self) -> bool {
        self.closed
    }

    /// The readiness the last stream call waits for.
    pub fn want(&self) -> Want {
        self.want
    }

    /// The readiness the holder of the TLS context waits for, `None` when
    /// nothing holds it.
    pub fn hold_want(&self) -> Want {
        self.hold_want
    }

    /// How the input ended, if it did.
    pub fn eof(&self) -> Option<Eof> {
        self.eof
    }

    /// Whether the next turn wants the handshake permission.
    pub fn wants_handshake(&self) -> bool {
        self.phase == Phase::Handshake && !self.handshaken
    }

    /// The owner reads waiting body bytes. `None` after [`close`](Self::close),
    /// which V1 raises as `NetError("closed")`. After the end nothing waits.
    pub fn read_into(&mut self, out: &mut [u8]) -> Option<usize> {
        if self.closed {
            return None;
        }
        let count = self.ring.read(out);
        self.delivered += count as u64;
        // The owner has looked. The next arrival posts READABLE again.
        self.readable_posted = false;
        Some(count)
    }

    /// The owner closes the transfer. The next [`poll`] ends it with
    /// [`EndCode::Cancelled`], without an event, and empties the slot.
    /// Repeating it changes nothing.
    pub fn close(&mut self) {
        self.closed = true;
    }

    /// End the transfer, if it has not ended. Cancels the lookup, closes the
    /// stream and drops the ring's bytes. An end that is not silent queues
    /// `EV_END` unless the owner closed the transfer.
    pub fn finish(&mut self, net: &mut impl Net, slot: usize, code: EndCode, detail: u64) {
        if self.phase == Phase::End {
            return;
        }
        if self.dns {
            self.dns = false;
            net.dns_cancel(slot);
        }
        self.close_stream(net, slot);
        self.phase = Phase::End;
        self.code = Some(code);
        self.detail = detail;
        self.ring.clear();
        self.end_pending = !code.is_silent() && !self.closed;
    }

    /// The deadline work of a pass. In [`Phase::New`] it first reads the
    /// clock: with `check_clock` a year before [`MIN_UTC_YEAR`] ends the
    /// transfer with [`EndCode::Clock`] and the year as detail, and nothing is
    /// sent. Then the overall deadline, then the idle deadline, which pauses
    /// while the ring is full or the body waits in [`Phase::Drain`]. Returns
    /// whether the transfer has ended.
    pub fn check(&mut self, net: &mut impl Net, slot: usize, now: u32) -> bool {
        if self.phase == Phase::End {
            return true;
        }
        if self.phase == Phase::New {
            if self.check_clock {
                let year = net.utc_year();
                if year < MIN_UTC_YEAR {
                    self.finish(net, slot, EndCode::Clock, year.max(0) as u64);
                    return true;
                }
            }
            self.phase = Phase::WaitLink;
        }
        let consumer = self.ring.is_full() || self.phase == Phase::Drain;
        if self.deadlines.check(now, consumer).is_some() {
            self.finish(net, slot, EndCode::Timeout, self.phase as u64);
            return true;
        }
        false
    }

    /// One bounded action, V1 `_step` after the deadline check. Moves through
    /// as many phases as are ready, but makes at most one handshake, write or
    /// read call, plus the holder retry after `Busy`. `handshake` is the
    /// schedule's permission. Returns whether the transfer has ended.
    pub fn turn<N: Net>(
        &mut self,
        net: &mut N,
        slot: usize,
        link: Link,
        now: u32,
        handshake: bool,
        scratch: &mut [u8; READ_STEP],
    ) -> bool {
        if self.phase == Phase::End {
            return true;
        }
        if self.phase == Phase::New {
            // check() runs first in each pass; a turn without it waits.
            return false;
        }
        if self.phase == Phase::WaitLink {
            match link {
                Link::Up => {
                    // V1 quirk: a start failure is raised in WAIT_LINK, which
                    // classify maps to io.
                    if let Err(detail) = net.dns_start(slot, self.host()) {
                        self.finish(net, slot, EndCode::Io, u64::from(detail));
                        return true;
                    }
                    self.dns = true;
                    self.phase = Phase::Resolving;
                    self.deadlines.progress(now);
                }
                Link::Joining => return false,
                _ => {
                    self.finish(net, slot, EndCode::Link, link as u64);
                    return true;
                }
            }
        }
        // From here on the transfer needs the link.
        if link != Link::Up {
            self.finish(net, slot, EndCode::Link, link as u64);
            return true;
        }
        if self.phase == Phase::Resolving {
            let addr = match net.dns_poll(slot) {
                Pending::Waiting => return false,
                Pending::Failed(detail) => {
                    self.dns = false;
                    self.finish(net, slot, EndCode::Dns, u64::from(detail));
                    return true;
                }
                Pending::Ready(addr) => addr,
            };
            self.dns = false;
            // V1 quirk: connect() raises while the phase is still RESOLVING.
            if let Err(detail) = net.connect(slot, addr, self.port) {
                self.finish(net, slot, EndCode::Dns, u64::from(detail));
                return true;
            }
            self.stream = true;
            self.phase = Phase::Connecting;
            self.deadlines.progress(now);
        }
        if self.phase == Phase::Connecting {
            match net.connect_poll(slot) {
                Pending::Waiting => return false,
                Pending::Failed(detail) => {
                    self.finish(net, slot, EndCode::Connect, u64::from(detail));
                    return true;
                }
                Pending::Ready(()) => {}
            }
            // From here on a failure is a TLS failure, the start included.
            self.phase = Phase::Handshake;
            let year = net.utc_year();
            let host = self.host;
            let host = host.get(..self.host_len).unwrap_or_default();
            if let Err(fault) = net.tls_start(slot, host, self.check_clock, year) {
                return self.fail(net, slot, fault);
            }
            self.deadlines.progress(now);
        }
        match self.phase {
            Phase::Handshake if !self.handshaken => {
                if !handshake {
                    return false;
                }
                self.step(net, slot, Op::Handshake, now, scratch)
            }
            Phase::Handshake => self.step(net, slot, Op::Write, now, scratch),
            // A full ring reads nothing: the bytes stay in TLS and lwIP.
            Phase::Head | Phase::Body if self.read_size() > 0 => {
                self.step(net, slot, Op::Read, now, scratch)
            }
            _ => self.drained(net, slot),
        }
    }

    /// Post at most one `EV_READABLE` and the `EV_END`, V1 `_deliver`. A
    /// closed transfer and one of system code post nothing. A stale owner
    /// ends a live transfer with [`EndCode::Stopped`]; the slot is then
    /// forgotten, as after a stale `EV_END`.
    pub fn deliver(
        &mut self,
        net: &mut impl Net,
        slot: usize,
        post: &mut impl FnMut(u16, u32) -> Post,
    ) -> Delivery {
        if self.closed {
            return Delivery::Keep;
        }
        if self.system {
            self.end_pending = false;
            return Delivery::Keep;
        }
        if self.phase != Phase::End {
            if !self.ring.is_empty() && !self.readable_posted {
                match post(EV_READABLE, u32::from(self.id)) {
                    Post::Ok => self.readable_posted = true,
                    Post::Full => {}
                    Post::Stale => {
                        self.finish(net, slot, EndCode::Stopped, 0);
                        return Delivery::Forget;
                    }
                }
            }
            return Delivery::Keep;
        }
        if self.end_pending {
            let code = self.code.unwrap_or(EndCode::Io);
            match post(EV_END, end_arg(self.id, code)) {
                Post::Ok => self.end_pending = false,
                Post::Full => {}
                Post::Stale => {
                    self.end_pending = false;
                    return Delivery::Forget;
                }
            }
        }
        Delivery::Keep
    }

    fn host(&self) -> &[u8] {
        self.host.get(..self.host_len).unwrap_or_default()
    }

    fn close_stream(&mut self, net: &mut impl Net, slot: usize) {
        if self.stream {
            self.stream = false;
            net.close(slot);
        }
        self.hold = None;
        self.hold_want = Want::None;
    }

    /// One stream call of `op`. After `Busy` the holder runs at once.
    fn step<N: Net>(
        &mut self,
        net: &mut N,
        slot: usize,
        op: Op,
        now: u32,
        scratch: &mut [u8; READ_STEP],
    ) -> bool {
        let (op, io) = match self.call(net, slot, op, scratch) {
            Io::Busy { hold, hold_want } => {
                self.want = hold_want;
                self.hold_want = hold_want;
                // N35: the readiness may already be consumed. Call the holder
                // now; it returns WouldBlock if nothing is ready.
                let io = match hold {
                    Op::Close => Io::Busy { hold, hold_want },
                    _ => self.call(net, slot, hold, scratch),
                };
                (hold, io)
            }
            io => (op, io),
        };
        match io {
            Io::Busy { .. } => {
                // Only this transfer's own operations hold the context, and
                // the holder was just called. A second BUSY breaks the N35
                // contract: fail closed.
                let fault = Fault {
                    kind: FaultKind::Transport,
                    detail: 0,
                };
                self.fail(net, slot, fault)
            }
            Io::WouldBlock(want) => {
                self.want = want;
                // N35: a write holds in either direction, any other operation
                // only while it waits to write.
                if op == Op::Write || want == Want::Write {
                    self.hold = Some(op);
                    self.hold_want = want;
                }
                false
            }
            Io::Failed(fault) => self.fail(net, slot, fault),
            Io::Done(count) => {
                self.want = Want::None;
                if self.hold == Some(op) {
                    self.hold = None;
                    self.hold_want = Want::None;
                }
                self.done(net, slot, op, count, now, scratch)
            }
            Io::Eof(kind) => {
                self.want = Want::None;
                self.hold = None;
                self.hold_want = Want::None;
                self.eof = Some(kind);
                self.ended_input(net, slot, op)
            }
        }
    }

    fn call<N: Net>(&mut self, net: &mut N, slot: usize, op: Op, scratch: &mut [u8]) -> Io {
        match op {
            Op::Handshake => net.handshake(slot),
            // The same bytes after WouldBlock: `sent` moves only on Done.
            Op::Write => net.write(
                slot,
                self.request
                    .get(self.sent..self.request_len)
                    .unwrap_or_default(),
            ),
            Op::Read => {
                let most = self.read_size();
                net.read(slot, scratch.get_mut(..most).unwrap_or_default())
            }
            Op::Close => Io::Busy {
                hold: Op::Close,
                hold_want: self.hold_want,
            },
        }
    }

    /// The most to read now. The head read never takes more than the empty
    /// ring holds, so the bytes behind the head fit, and never more than V1's
    /// head limit plus one.
    fn read_size(&self) -> usize {
        match self.phase {
            Phase::Head => {
                let head_left = super::http::head::MAX_HEAD + 1 - self.head.received();
                READ_STEP.min(self.ring.free()).min(head_left)
            }
            _ => self.body.want(&self.ring),
        }
    }

    fn done<N: Net>(
        &mut self,
        net: &mut N,
        slot: usize,
        op: Op,
        count: usize,
        now: u32,
        scratch: &mut [u8; READ_STEP],
    ) -> bool {
        match op {
            Op::Handshake => {
                self.handshaken = true;
                self.deadlines.progress(now);
                false
            }
            Op::Write => {
                if count > 0 {
                    self.deadlines.progress(now);
                }
                self.sent = (self.sent + count).min(self.request_len);
                if self.sent == self.request_len {
                    self.phase = Phase::Head;
                }
                false
            }
            Op::Read | Op::Close => {
                if count == 0 {
                    // Read of nothing: the ring is full or the body ended.
                    return self.drained(net, slot);
                }
                self.deadlines.progress(now);
                let data = scratch.get(..count).unwrap_or_default();
                self.take(net, slot, data)
            }
        }
    }

    /// Feed received bytes to the head, then to the body.
    fn take(&mut self, net: &mut impl Net, slot: usize, data: &[u8]) -> bool {
        let mut rest = data;
        if self.phase == Phase::Head {
            let (taken, state) = self.head.feed(rest);
            match state {
                HeadState::NeedMore => return false,
                HeadState::Failed(HeadError::Protocol(error)) => {
                    self.finish(net, slot, EndCode::Protocol, error as u64);
                    return true;
                }
                HeadState::Failed(HeadError::Status(status)) => {
                    self.finish(net, slot, EndCode::Http, u64::from(status));
                    return true;
                }
                HeadState::Complete(framing) => {
                    self.body = BodyReader::new(framing);
                    self.phase = Phase::Body;
                    rest = rest.get(taken..).unwrap_or_default();
                }
            }
        }
        // The head read was bounded by the empty ring and body reads by want,
        // so feed takes every byte up to the end of the body.
        let (_, state) = self.body.feed(rest, &mut self.ring);
        match state {
            BodyState::NeedMore => false,
            BodyState::Complete => {
                // V1 closes the socket when the last byte is in the ring.
                self.close_stream(net, slot);
                self.phase = Phase::Drain;
                self.drained(net, slot)
            }
            BodyState::Failed(BodyError::Protocol(error)) => {
                self.finish(net, slot, EndCode::Protocol, error as u64);
                true
            }
            BodyState::Failed(BodyError::Truncated) => {
                let detail = self.body.received();
                self.finish(net, slot, EndCode::Truncated, detail);
                true
            }
        }
    }

    fn ended_input(&mut self, net: &mut impl Net, slot: usize, op: Op) -> bool {
        let detail = match (op, self.phase) {
            (Op::Read, Phase::Head) => self.head.received() as u64,
            (Op::Read, Phase::Body) => {
                if self.body.eof() != BodyState::Failed(BodyError::Truncated) {
                    return self.drained(net, slot);
                }
                self.body.received()
            }
            _ => {
                // EOF while handshaking or writing: N36 reports the peer's end
                // during the handshake as a failure, so this is a transport
                // fault in the TLS phase.
                let fault = Fault {
                    kind: FaultKind::Transport,
                    detail: 0,
                };
                return self.fail(net, slot, fault);
            }
        };
        self.finish(net, slot, EndCode::Truncated, detail);
        true
    }

    /// End with V1's success once the owner has read the whole body.
    fn drained(&mut self, net: &mut impl Net, slot: usize) -> bool {
        if self.phase == Phase::Drain && self.body.is_drained(&self.ring) {
            let detail = self.body.received();
            self.finish(net, slot, EndCode::Ok, detail);
            return true;
        }
        false
    }

    /// V1 `classify` by phase.
    fn fail(&mut self, net: &mut impl Net, slot: usize, fault: Fault) -> bool {
        let detail = u64::from(fault.detail);
        let (code, detail) = match (self.phase, fault.kind) {
            (Phase::Handshake | Phase::Head, FaultKind::Tls(code)) => (code, detail),
            (Phase::Handshake, FaultKind::NoMemory) => (EndCode::Tls, 0),
            (Phase::Handshake, _) => (EndCode::Tls, detail),
            (_, FaultKind::NoMemory) => (EndCode::Io, NO_MEMORY_DETAIL),
            _ => (EndCode::Io, detail),
        };
        self.finish(net, slot, code, detail);
        true
    }
}

/// One pass over the transfer slots, in [`Schedule`] order. `link` is the
/// station link now, `now` the wrapping millisecond clock. Slot `i` is
/// transfer index `i` for both the schedule and [`Net`]. Cancelled transfers
/// are ended without an event and their slots emptied.
pub fn poll<'a, N: Net, const S: usize>(
    schedule: &mut Schedule<S>,
    slots: &mut [Option<Transfer<'a>>; S],
    net: &mut N,
    link: Link,
    now: u32,
    scratch: &mut [u8; READ_STEP],
) {
    let mut ready = Ready::default();
    for (index, slot) in slots.iter().enumerate() {
        let Some(transfer) = slot else { continue };
        let bit = 1u32 << index;
        if transfer.closed {
            ready.cancelled |= bit;
        } else if !transfer.ended() {
            ready.active |= bit;
            if transfer.wants_handshake() || transfer.phase == Phase::Connecting {
                ready.handshake |= bit;
            }
        }
    }
    schedule.begin(ready);
    while let Some(work) = schedule.next() {
        let index = match work {
            Work::Cancel(index) | Work::Deadline(index) | Work::Turn { index, .. } => index,
        };
        let Some(entry) = slots.get_mut(index) else {
            continue;
        };
        let Some(transfer) = entry else { continue };
        let ended = match work {
            Work::Cancel(_) => {
                transfer.finish(net, index, EndCode::Cancelled, 0);
                *entry = None;
                true
            }
            Work::Deadline(_) => transfer.check(net, index, now),
            Work::Turn { handshake, .. } => {
                transfer.turn(net, index, link, now, handshake, scratch)
            }
        };
        if ended {
            schedule.end(index);
        }
    }
}

/// End every transfer of the slots with `code`, which must be silent
/// (`Stopped` or `Shutdown`), and empty them. V1 `instance_stopped` for the
/// transfers of one owner, `shutdown` for all.
pub fn end_all<'a, N: Net, const S: usize>(
    slots: &mut [Option<Transfer<'a>>; S],
    net: &mut N,
    code: EndCode,
    mut which: impl FnMut(&Transfer<'a>) -> bool,
) {
    for (index, entry) in slots.iter_mut().enumerate() {
        if let Some(transfer) = entry {
            if which(transfer) {
                transfer.finish(net, index, code, 0);
                *entry = None;
            }
        }
    }
}

const _: () = assert!(MAX_TRANSFERS <= 32);

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::http::legacy::{DEFAULT_IDLE_MS, end_code, end_id};
    use std::vec::Vec;

    const TICK_MS: u32 = 10;
    const HOST: &[u8] = b"fixture.test";

    /// FNV-1a 64, the digest of a body.
    fn digest(bytes: &[u8]) -> u64 {
        bytes.iter().fold(0xcbf2_9ce4_8422_2325, |h, &b| {
            (h ^ u64::from(b)).wrapping_mul(0x0000_0100_0000_01b3)
        })
    }

    /// Synthetic body: a linear congruential sequence from `seed`.
    fn body(seed: u32, len: usize) -> Vec<u8> {
        let mut x = seed;
        (0..len)
            .map(|_| {
                x = x.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                (x >> 16) as u8
            })
            .collect()
    }

    fn with_length(body: &[u8]) -> Vec<u8> {
        let mut out =
            format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", body.len()).into_bytes();
        out.extend_from_slice(body);
        out
    }

    fn chunked(body: &[u8]) -> Vec<u8> {
        let mut out = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
        let mut size = 1;
        let mut rest = body;
        while !rest.is_empty() {
            let (chunk, tail) = rest.split_at(size.min(rest.len()));
            out.extend_from_slice(format!("{:x}\r\n", chunk.len()).as_bytes());
            out.extend_from_slice(chunk);
            out.extend_from_slice(b"\r\n");
            rest = tail;
            size = size * 3 + 7;
        }
        out.extend_from_slice(b"0\r\nX-Trailer: t\r\n\r\n");
        out
    }

    /// One peer behind one slot. It enforces the N35 and N36 rules the
    /// transfer must follow and panics on any breach.
    #[derive(Default)]
    struct Peer {
        response: Vec<u8>,
        /// Bytes of the response released so far.
        released: usize,
        /// Bytes the transfer has read.
        read: usize,
        /// Bytes released per tick.
        pace: usize,
        /// After the response: this end, or wait forever.
        end: Option<Eof>,
        /// Fail the read after this many response bytes.
        read_fault: Option<(usize, Fault)>,
        dns_wait: u32,
        dns: Option<Pending<[u8; 4]>>,
        connect_error: Option<u32>,
        connect_fail: Option<u32>,
        connect_wait: u32,
        tls_start_fault: Option<Fault>,
        handshake_steps: u32,
        handshake_fault: Option<Fault>,
        /// Most bytes accepted per write call.
        write_max: usize,
        /// Every other write call blocks first.
        write_block: bool,
        write_fault: Option<Fault>,
        /// Return BUSY once on the first read; the holder must run at once.
        busy_once: bool,
        // Observed.
        request: Vec<u8>,
        dns_started: u32,
        dns_cancelled: u32,
        connects: u32,
        closes: u32,
        tls_starts: Vec<(bool, i32)>,
        handshakes: u32,
        verified: bool,
        pending_write: Option<(usize, usize)>,
        write_calls: u32,
        read_calls: u32,
        blocked_writes: u32,
        reads_after_end: u32,
        read_sizes: Vec<usize>,
    }

    impl Peer {
        fn new(response: Vec<u8>, pace: usize) -> Self {
            Self {
                response,
                pace,
                end: Some(Eof::Notify),
                dns: Some(Pending::Ready([192, 0, 2, 1])),
                handshake_steps: 3,
                write_max: 37,
                write_block: true,
                ..Self::default()
            }
        }

        fn complete(&self) -> bool {
            self.read == self.response.len()
        }

        /// The number of GET requests the peer received.
        fn requests(&self) -> usize {
            self.request.windows(4).filter(|w| *w == b"GET ").count()
        }
    }

    struct Fake {
        year: i32,
        peers: Vec<Peer>,
        /// Handshake calls in the current pass, over all slots.
        pass_handshakes: u32,
        max_pass_handshakes: u32,
    }

    impl Fake {
        fn new(peers: Vec<Peer>) -> Self {
            Self {
                year: 2026,
                peers,
                pass_handshakes: 0,
                max_pass_handshakes: 0,
            }
        }

        fn tick(&mut self) {
            for peer in &mut self.peers {
                peer.released = (peer.released + peer.pace).min(peer.response.len());
            }
            self.pass_handshakes = 0;
        }

        fn closed_all(&self) -> bool {
            self.peers
                .iter()
                .all(|p| p.closes == p.connects && p.dns_cancelled <= p.dns_started)
        }
    }

    impl Net for Fake {
        type Addr = [u8; 4];

        fn utc_year(&mut self) -> i32 {
            self.year
        }

        fn dns_start(&mut self, slot: usize, host: &[u8]) -> Result<(), u32> {
            assert_eq!(host, HOST);
            let peer = &mut self.peers[slot];
            assert_eq!(peer.dns_started, 0, "one lookup per transfer");
            peer.dns_started += 1;
            match peer.dns {
                None => Err(5),
                Some(_) => Ok(()),
            }
        }

        fn dns_poll(&mut self, slot: usize) -> Pending<[u8; 4]> {
            let peer = &mut self.peers[slot];
            if peer.dns_wait > 0 {
                peer.dns_wait -= 1;
                return Pending::Waiting;
            }
            peer.dns.unwrap()
        }

        fn dns_cancel(&mut self, slot: usize) {
            self.peers[slot].dns_cancelled += 1;
        }

        fn connect(&mut self, slot: usize, addr: [u8; 4], port: u16) -> Result<(), u32> {
            assert_eq!((addr, port), ([192, 0, 2, 1], 8443));
            let peer = &mut self.peers[slot];
            assert_eq!(peer.connects, 0, "one connect per transfer");
            if let Some(error) = peer.connect_error {
                return Err(error);
            }
            peer.connects += 1;
            Ok(())
        }

        fn connect_poll(&mut self, slot: usize) -> Pending<()> {
            let peer = &mut self.peers[slot];
            if peer.connect_wait > 0 {
                peer.connect_wait -= 1;
                return Pending::Waiting;
            }
            match peer.connect_fail {
                Some(error) => Pending::Failed(error),
                None => Pending::Ready(()),
            }
        }

        fn tls_start(
            &mut self,
            slot: usize,
            host: &[u8],
            check_clock: bool,
            utc_year: i32,
        ) -> Result<(), Fault> {
            assert_eq!(host, HOST);
            let peer = &mut self.peers[slot];
            assert_eq!(peer.connects, 1);
            assert!(peer.tls_starts.is_empty(), "no second start, no fallback");
            peer.tls_starts.push((check_clock, utc_year));
            // N36 repeats the clock check with the transfer's flag.
            if check_clock && utc_year < MIN_UTC_YEAR {
                return Err(Fault {
                    kind: FaultKind::Tls(EndCode::Clock),
                    detail: 0,
                });
            }
            match peer.tls_start_fault {
                Some(fault) => Err(fault),
                None => Ok(()),
            }
        }

        fn handshake(&mut self, slot: usize) -> Io {
            self.pass_handshakes += 1;
            self.max_pass_handshakes = self.max_pass_handshakes.max(self.pass_handshakes);
            let year = self.year;
            let peer = &mut self.peers[slot];
            assert_eq!(peer.tls_starts.len(), 1);
            assert!(!peer.verified);
            peer.handshakes += 1;
            if peer.handshakes <= peer.handshake_steps {
                let want = if peer.handshakes % 2 == 1 {
                    Want::Write
                } else {
                    Want::Read
                };
                return Io::WouldBlock(want);
            }
            if let Some(fault) = peer.handshake_fault {
                return Io::Failed(fault);
            }
            // Dates are always checked: a valid certificate is "future" on
            // an unset clock, whatever check_clock said.
            if year < MIN_UTC_YEAR {
                return Io::Failed(Fault {
                    kind: FaultKind::Tls(EndCode::CertTime),
                    detail: 0,
                });
            }
            peer.verified = true;
            Io::Done(0)
        }

        fn write(&mut self, slot: usize, data: &[u8]) -> Io {
            let peer = &mut self.peers[slot];
            assert!(peer.verified, "no request byte before verification");
            peer.write_calls += 1;
            let key = (data.as_ptr() as usize, data.len());
            if let Some(pending) = peer.pending_write {
                // N35: after WOULD_BLOCK the same buffer and length.
                assert_eq!(pending, key, "write retry with other arguments");
            } else if peer.write_block && peer.write_calls % 2 == 1 {
                peer.pending_write = Some(key);
                peer.blocked_writes += 1;
                return Io::WouldBlock(Want::Write);
            }
            peer.pending_write = None;
            if let Some(fault) = peer.write_fault {
                return Io::Failed(fault);
            }
            let count = data.len().min(peer.write_max);
            peer.request.extend_from_slice(&data[..count]);
            Io::Done(count)
        }

        fn read(&mut self, slot: usize, out: &mut [u8]) -> Io {
            let peer = &mut self.peers[slot];
            assert!(peer.verified, "no read before verification");
            assert!(!out.is_empty(), "a read of zero bytes");
            assert!(out.len() <= READ_STEP);
            assert!(peer.pending_write.is_none(), "read beside a pending write");
            peer.read_calls += 1;
            peer.read_sizes.push(out.len());
            if peer.busy_once {
                peer.busy_once = false;
                return Io::Busy {
                    hold: Op::Read,
                    hold_want: Want::Read,
                };
            }
            if let Some((at, fault)) = peer.read_fault {
                if peer.read >= at {
                    return Io::Failed(fault);
                }
            }
            if peer.complete() {
                peer.reads_after_end += 1;
                return match peer.end {
                    Some(kind) => Io::Eof(kind),
                    None => Io::WouldBlock(Want::Read),
                };
            }
            let ready = peer.released - peer.read;
            if ready == 0 {
                return Io::WouldBlock(Want::Read);
            }
            let count = ready.min(out.len());
            out[..count].copy_from_slice(&peer.response[peer.read..peer.read + count]);
            peer.read += count;
            Io::Done(count)
        }

        fn close(&mut self, slot: usize) {
            let peer = &mut self.peers[slot];
            assert!(peer.closes < peer.connects, "close without a stream");
            peer.closes += 1;
        }
    }

    struct Owner {
        body: Vec<u8>,
        events: Vec<(u16, u32)>,
        /// Bytes read per tick; 0 reads nothing.
        rate: usize,
        post: Post,
    }

    impl Owner {
        fn new(rate: usize) -> Self {
            Self {
                body: Vec::new(),
                events: Vec::new(),
                rate,
                post: Post::Ok,
            }
        }

        fn ends(&self) -> Vec<(u16, u8)> {
            self.events
                .iter()
                .filter(|e| e.0 == EV_END)
                .map(|e| (end_id(e.1), end_code(e.1)))
                .collect()
        }
    }

    fn url(text: &str) -> Url<'_> {
        Url::parse(text).unwrap()
    }

    const URL: &str = "https://Fixture.Test:8443/paced?n=1";

    fn open<'a>(id: u16, ring: &'a mut [u8], deadline: i32, idle: i32, now: u32) -> Transfer<'a> {
        let options = Options::check(ring.len() as i32, deadline, idle).unwrap();
        Transfer::new(id, &url(URL), options, true, false, ring, now).unwrap()
    }

    struct Run<'a, const S: usize> {
        schedule: Schedule<S>,
        slots: [Option<Transfer<'a>>; S],
        fake: Fake,
        owners: Vec<Owner>,
        results: Vec<Option<(EndCode, u64)>>,
        link: Link,
        now: u32,
        scratch: [u8; READ_STEP],
    }

    impl<'a, const S: usize> Run<'a, S> {
        fn new(slots: [Option<Transfer<'a>>; S], peers: Vec<Peer>, owners: Vec<Owner>) -> Self {
            Self {
                schedule: Schedule::new(),
                slots,
                fake: Fake::new(peers),
                owners,
                results: (0..S).map(|_| None).collect(),
                link: Link::Up,
                now: 0,
                scratch: [0; READ_STEP],
            }
        }

        /// One tick: the peers release bytes, one pass, delivery, owners read.
        fn tick(&mut self) {
            self.now = self.now.wrapping_add(TICK_MS);
            self.fake.tick();
            poll(
                &mut self.schedule,
                &mut self.slots,
                &mut self.fake,
                self.link,
                self.now,
                &mut self.scratch,
            );
            for (index, entry) in self.slots.iter_mut().enumerate() {
                let Some(transfer) = entry else { continue };
                let owner = &mut self.owners[index];
                let answer = owner.post;
                let events = &mut owner.events;
                let mut post = |kind, arg| {
                    if answer == Post::Ok {
                        events.push((kind, arg));
                    }
                    answer
                };
                let delivery = transfer.deliver(&mut self.fake, index, &mut post);
                if let Some(result) = transfer.result() {
                    self.results[index] = Some(result);
                }
                if delivery == Delivery::Forget {
                    *entry = None;
                    continue;
                }
                if owner.rate > 0 && !transfer.closed() {
                    let mut buf = vec![0; owner.rate];
                    let count = transfer.read_into(&mut buf).unwrap();
                    owner.body.extend_from_slice(&buf[..count]);
                }
            }
        }

        fn until_ended(&mut self, limit: u32) {
            for _ in 0..limit {
                if self
                    .slots
                    .iter()
                    .all(|s| s.as_ref().is_none_or(|t| t.ended()))
                {
                    return;
                }
                self.tick();
            }
        }
    }

    fn expected_request() -> &'static [u8] {
        b"GET /paced?n=1 HTTP/1.1\r\nHost: fixture.test\r\nUser-Agent: ZenibaOS-P07\r\n\
          Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
    }

    // V1 zeniba_net_cases "good": one paced transfer, exact request, digest.
    #[test]
    fn one_paced_transfer_with_length() {
        let data = body(1, 20_000);
        let mut ring = [0; 1024];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&data), 300)],
            vec![Owner::new(700)],
        );
        run.until_ended(1000);
        assert_eq!(run.results[0], Some((EndCode::Ok, 20_000)));
        let peer = &run.fake.peers[0];
        assert_eq!(peer.requests(), 1);
        assert_eq!(peer.request, expected_request());
        assert!(peer.blocked_writes > 0, "the retry path ran");
        assert_eq!(digest(&run.owners[0].body), digest(&data));
        assert_eq!(
            peer.reads_after_end, 0,
            "a complete body is not read further"
        );
        assert_eq!((peer.connects, peer.closes, peer.dns_cancelled), (1, 1, 0));
        assert_eq!(run.owners[0].ends(), vec![(1, 0)]);
        let readable = run.owners[0]
            .events
            .iter()
            .filter(|e| e.0 == EV_READABLE)
            .count();
        assert!(readable > 1);
        let transfer = run.slots[0].as_ref().unwrap();
        assert_eq!(transfer.delivered(), 20_000);
        assert_eq!(transfer.header(b"content-length"), Some(&b"20000"[..]));
    }

    // V1 zeniba_net_cases "chunked".
    #[test]
    fn one_paced_transfer_chunked() {
        let data = body(2, 9_000);
        let mut ring = [0; 256];
        let slots = [Some(open(3, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(chunked(&data), 97)],
            vec![Owner::new(100)],
        );
        run.until_ended(2000);
        assert_eq!(run.results[0], Some((EndCode::Ok, 9_000)));
        assert_eq!(digest(&run.owners[0].body), digest(&data));
        assert_eq!(run.fake.peers[0].requests(), 1);
        assert_eq!(run.owners[0].ends(), vec![(3, 0)]);
    }

    // Two transfers at once (V1 MAX_TRANSFERS), each its own request and
    // digest; at most one handshake step per pass.
    #[test]
    fn two_paced_transfers() {
        let first = body(3, 12_345);
        let second = body(4, 7_777);
        let mut ring_a = [0; 512];
        let mut ring_b = [0; 2048];
        let slots = [
            Some(open(1, &mut ring_a, 60_000, 15_000, 0)),
            Some(open(2, &mut ring_b, 60_000, 15_000, 0)),
        ];
        let mut b_peer = Peer::new(chunked(&second), 211);
        b_peer.handshake_steps = 5;
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&first), 333), b_peer],
            vec![Owner::new(256), Owner::new(1000)],
        );
        run.until_ended(1000);
        assert_eq!(run.results[0], Some((EndCode::Ok, 12_345)));
        assert_eq!(run.results[1], Some((EndCode::Ok, 7_777)));
        assert_eq!(digest(&run.owners[0].body), digest(&first));
        assert_eq!(digest(&run.owners[1].body), digest(&second));
        for peer in &run.fake.peers {
            assert_eq!(peer.requests(), 1);
            assert_eq!(peer.request, expected_request());
            assert_eq!((peer.connects, peer.closes), (1, 1));
        }
        assert_eq!(run.fake.max_pass_handshakes, 1);
        assert_eq!(run.owners[0].ends(), vec![(1, 0)]);
        assert_eq!(run.owners[1].ends(), vec![(2, 0)]);
    }

    // A full ring pauses the idle deadline, and the peer is not read.
    #[test]
    fn full_ring_pauses_idle_and_reading() {
        let data = body(5, 4000);
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 100, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&data), 4000)],
            vec![Owner::new(0)],
        );
        for _ in 0..200 {
            run.tick();
        }
        let transfer = run.slots[0].as_ref().unwrap();
        assert_eq!(transfer.phase(), Phase::Body);
        assert_eq!(transfer.available(), 256);
        let reads = run.fake.peers[0].read_calls;
        run.tick();
        assert_eq!(run.fake.peers[0].read_calls, reads, "no read while full");
        run.owners[0].rate = 300;
        run.until_ended(1000);
        assert_eq!(run.results[0], Some((EndCode::Ok, 4000)));
        assert_eq!(digest(&run.owners[0].body), digest(&data));
    }

    // The full ring does not pause the overall deadline: V1 timeout with the
    // phase as detail.
    #[test]
    fn full_ring_keeps_overall_deadline() {
        let data = body(6, 4000);
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 1000, 100, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&data), 4000)],
            vec![Owner::new(0)],
        );
        run.until_ended(1000);
        assert_eq!(run.results[0], Some((EndCode::Timeout, Phase::Body as u64)));
        assert_eq!(run.now, 1000);
        assert_eq!(run.owners[0].ends(), vec![(1, EndCode::Timeout as u8)]);
        assert!(run.fake.closed_all());
    }

    // Waiting for the network: the idle deadline ends it.
    #[test]
    fn idle_deadline_while_waiting_for_the_peer() {
        let data = body(7, 1000);
        let mut response = with_length(&data);
        response.truncate(500);
        let mut ring = [0; 1024];
        let slots = [Some(open(1, &mut ring, 60_000, 200, 0))];
        let mut peer = Peer::new(response, 500);
        peer.end = None;
        let mut run = Run::new(slots, vec![peer], vec![Owner::new(1024)]);
        run.until_ended(1000);
        assert_eq!(run.results[0], Some((EndCode::Timeout, Phase::Body as u64)));
        assert!(run.now < 400);
        assert!(run.fake.closed_all());
    }

    // Drain: the stream closes when the last byte is in the ring; success
    // only once the owner read it, and idle stays paused meanwhile.
    #[test]
    fn drain_waits_for_the_owner() {
        let data = body(8, 200);
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 50, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&data), 1000)],
            vec![Owner::new(0)],
        );
        for _ in 0..100 {
            run.tick();
        }
        let transfer = run.slots[0].as_ref().unwrap();
        assert_eq!(transfer.phase(), Phase::Drain);
        assert_eq!(run.fake.peers[0].closes, 1);
        assert_eq!(run.results[0], None);
        run.owners[0].rate = 64;
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Ok, 200)));
        assert_eq!(digest(&run.owners[0].body), digest(&data));
        assert_eq!(run.fake.peers[0].closes, 1);
    }

    // Content-Length 0 completes at the head.
    #[test]
    fn empty_body() {
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[]), 1000)],
            vec![Owner::new(0)],
        );
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Ok, 0)));
        assert_eq!(run.fake.peers[0].reads_after_end, 0);
    }

    fn lose_link_in(phase: Phase, link: Link) -> (Run<'static, 1>, Option<(EndCode, u64)>) {
        let ring = Box::leak(Box::new([0u8; 256]));
        let data = body(9, 3000);
        let slots = [Some(open(1, ring, 60_000, 15_000, 0))];
        let mut peer = Peer::new(with_length(&data), 50);
        peer.dns_wait = 3;
        let rate = if phase == Phase::Drain { 0 } else { 256 };
        let mut run = Run::new(slots, vec![peer], vec![Owner::new(rate)]);
        if phase == Phase::Drain {
            run.fake.peers[0].response = with_length(&body(9, 100));
            run.fake.peers[0].pace = 1000;
        }
        for _ in 0..400 {
            run.tick();
            if run.slots[0].as_ref().unwrap().phase() == phase {
                break;
            }
        }
        assert_eq!(run.slots[0].as_ref().unwrap().phase(), phase);
        run.link = link;
        run.tick();
        let result = run.results[0];
        (run, result)
    }

    // V1: a lost link ends any phase after WAIT_LINK with ERR_LINK and the
    // link state as detail; the end is posted.
    #[test]
    fn link_loss() {
        for phase in [Phase::Resolving, Phase::Handshake, Phase::Head, Phase::Body] {
            let (run, result) = lose_link_in(phase, Link::Lost);
            assert_eq!(result, Some((EndCode::Link, 3)), "{phase:?}");
            assert_eq!(run.owners[0].ends(), vec![(1, EndCode::Link as u8)]);
            assert!(run.fake.closed_all());
            let peer = &run.fake.peers[0];
            if phase == Phase::Resolving {
                assert_eq!(peer.dns_cancelled, 1);
            }
        }
        // V1 quirk: also in drain, with every byte in the ring.
        let (run, result) = lose_link_in(Phase::Drain, Link::Off);
        assert_eq!(result, Some((EndCode::Link, 0)));
        assert_eq!(run.fake.peers[0].closes, 1);
    }

    // WAIT_LINK: joining waits, anything else ends with the link state.
    #[test]
    fn wait_link() {
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[1]), 10)],
            vec![Owner::new(0)],
        );
        run.link = Link::Joining;
        for _ in 0..10 {
            run.tick();
        }
        assert_eq!(run.slots[0].as_ref().unwrap().phase(), Phase::WaitLink);
        assert_eq!(run.fake.peers[0].dns_started, 0);
        run.link = Link::Failed;
        run.tick();
        assert_eq!(run.results[0], Some((EndCode::Link, 4)));
    }

    // Close from the owner: silent, releases once, empties the slot.
    #[test]
    fn silent_cancellation() {
        for phase in [
            Phase::Resolving,
            Phase::Handshake,
            Phase::Body,
            Phase::Drain,
        ] {
            let ring = Box::leak(Box::new([0u8; 256]));
            let size = if phase == Phase::Drain { 100 } else { 3000 };
            let slots = [Some(open(7, ring, 60_000, 15_000, 0))];
            let mut peer = Peer::new(with_length(&body(10, size)), 40);
            peer.dns_wait = 3;
            let mut run = Run::new(slots, vec![peer], vec![Owner::new(0)]);
            for _ in 0..400 {
                run.tick();
                if run.slots[0].as_ref().unwrap().phase() == phase {
                    break;
                }
            }
            assert_eq!(run.slots[0].as_ref().unwrap().phase(), phase);
            let transfer = run.slots[0].as_mut().unwrap();
            transfer.close();
            transfer.close();
            assert_eq!(transfer.read_into(&mut [0; 8]), None);
            run.tick();
            assert!(run.slots[0].is_none(), "{phase:?}");
            assert!(run.owners[0].ends().is_empty());
            let peer = &run.fake.peers[0];
            assert_eq!(peer.closes, peer.connects);
            assert_eq!(peer.dns_cancelled, u32::from(phase == Phase::Resolving));
            for _ in 0..5 {
                run.tick();
            }
            assert_eq!(run.fake.peers[0].closes, run.fake.peers[0].connects);
        }
    }

    // check_clock at transfer start: an unset clock ends before any call.
    #[test]
    fn clock_checked_at_start() {
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[1]), 10)],
            vec![Owner::new(0)],
        );
        run.fake.year = 2021;
        run.tick();
        assert_eq!(run.results[0], Some((EndCode::Clock, 2021)));
        assert_eq!(run.fake.peers[0].dns_started, 0);
        assert_eq!(run.owners[0].ends(), vec![(1, 1)]);
        // 2025 is set.
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[1]), 10)],
            vec![Owner::new(8)],
        );
        run.fake.year = 2025;
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Ok, 1)));
        assert_eq!(run.fake.peers[0].tls_starts, vec![(true, 2025)]);
    }

    // Without check_clock the dates are still verified: cert-time, no
    // fallback, nothing written.
    #[test]
    fn unchecked_clock_still_verifies_dates() {
        let mut ring = [0; 256];
        let options = Options::check(256, 60_000, 15_000).unwrap();
        let transfer = Transfer::new(1, &url(URL), options, false, false, &mut ring, 0).unwrap();
        let mut run = Run::new(
            [Some(transfer)],
            vec![Peer::new(with_length(&[1]), 10)],
            vec![Owner::new(0)],
        );
        run.fake.year = 2021;
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::CertTime, 0)));
        let peer = &run.fake.peers[0];
        assert_eq!(peer.tls_starts, vec![(false, 2021)]);
        assert!(peer.request.is_empty());
        assert_eq!(peer.closes, 1);
    }

    fn fail_with(setup: impl FnOnce(&mut Peer)) -> Option<(EndCode, u64)> {
        let ring = Box::leak(Box::new([0u8; 512]));
        let slots = [Some(open(1, ring, 60_000, 15_000, 0))];
        let mut peer = Peer::new(with_length(&body(11, 2000)), 100);
        setup(&mut peer);
        let mut run = Run::new(slots, vec![peer], vec![Owner::new(512)]);
        run.until_ended(500);
        assert!(run.fake.closed_all());
        let peer = &run.fake.peers[0];
        assert!(peer.requests() <= 1);
        assert!(peer.tls_starts.len() <= 1);
        run.results[0]
    }

    fn fault(kind: FaultKind, detail: u32) -> Fault {
        Fault { kind, detail }
    }

    // V1 classify by phase.
    #[test]
    fn failure_codes() {
        use EndCode::*;
        assert_eq!(fail_with(|p| p.dns = None), Some((Io, 5)), "V1 quirk");
        assert_eq!(
            fail_with(|p| p.dns = Some(Pending::Failed(2))),
            Some((Dns, 2))
        );
        assert_eq!(
            fail_with(|p| p.connect_error = Some(12)),
            Some((Dns, 12)),
            "V1 quirk"
        );
        assert_eq!(
            fail_with(|p| p.connect_fail = Some(113)),
            Some((Connect, 113))
        );
        let tls = |code| fault(FaultKind::Tls(code), 9984);
        for code in [CertChain, CertName, CertTime, Tls] {
            assert_eq!(
                fail_with(|p| p.handshake_fault = Some(tls(code))),
                Some((code, 9984))
            );
        }
        assert_eq!(
            fail_with(|p| p.tls_start_fault = Some(tls(Tls))),
            Some((Tls, 9984))
        );
        let transport = fault(FaultKind::Transport, 104);
        let memory = fault(FaultKind::NoMemory, 1);
        assert_eq!(
            fail_with(|p| p.handshake_fault = Some(transport)),
            Some((Tls, 104))
        );
        assert_eq!(
            fail_with(|p| p.handshake_fault = Some(memory)),
            Some((Tls, 0))
        );
        assert_eq!(
            fail_with(|p| p.write_fault = Some(transport)),
            Some((Tls, 104))
        );
        assert_eq!(
            fail_with(|p| p.read_fault = Some((0, transport))),
            Some((Io, 104))
        );
        assert_eq!(
            fail_with(|p| p.read_fault = Some((100, transport))),
            Some((Io, 104))
        );
        assert_eq!(
            fail_with(|p| p.read_fault = Some((100, memory))),
            Some((Io, NO_MEMORY_DETAIL))
        );
    }

    // EOF of either kind before the framing ends is truncation.
    #[test]
    fn early_end_is_truncation() {
        for end in [Eof::Notify, Eof::Transport] {
            let data = body(12, 3000);
            let mut response = with_length(&data);
            let head = response.len() - data.len();
            response.truncate(head + 1234);
            assert_eq!(
                fail_with(|p| {
                    p.response = response.clone();
                    p.end = Some(end);
                }),
                Some((EndCode::Truncated, 1234))
            );
            let mut response = chunked(&data);
            response.truncate(response.len() - 3);
            let result = fail_with(|p| {
                p.response = response.clone();
                p.end = Some(end);
            });
            assert_eq!(result, Some((EndCode::Truncated, 3000)));
            // In the head: the head bytes as detail.
            assert_eq!(
                fail_with(|p| {
                    p.response = b"HTTP/1.1 200 OK\r\nContent-Le".to_vec();
                    p.end = Some(end);
                }),
                Some((EndCode::Truncated, 27))
            );
        }
    }

    #[test]
    fn head_failures() {
        let response = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n".to_vec();
        assert_eq!(
            fail_with(|p| p.response = response),
            Some((EndCode::Http, 404))
        );
        let response = b"HTTP/1.1 200 OK\r\n\r\n".to_vec();
        assert_eq!(
            fail_with(|p| p.response = response),
            Some((EndCode::Protocol, 8))
        );
        let response = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n".to_vec();
        assert_eq!(
            fail_with(|p| p.response = response),
            Some((EndCode::Protocol, 12))
        );
        let mut response = b"HTTP/1.1 200 OK\r\n".to_vec();
        response.resize(4000, b'a');
        assert_eq!(
            fail_with(|p| p.response = response),
            Some((EndCode::Protocol, 1))
        );
    }

    // V1 reads at most MAX_HEAD + 1 head bytes and never more than the ring.
    #[test]
    fn head_reads_are_bounded() {
        let mut response = b"HTTP/1.1 200 OK\r\nX: ".to_vec();
        response.resize(3000, b'a');
        let ring = Box::leak(Box::new([0u8; 256]));
        let slots = [Some(open(1, ring, 60_000, 15_000, 0))];
        let mut run = Run::new(slots, vec![Peer::new(response, 5000)], vec![Owner::new(0)]);
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Protocol, 1)));
        let peer = &run.fake.peers[0];
        assert_eq!(peer.read, crate::net::http::head::MAX_HEAD + 1);
        assert!(peer.read_sizes.iter().all(|&n| n <= 256));
    }

    // BUSY: the holder runs at once in the same turn.
    #[test]
    fn busy_calls_the_holder_at_once() {
        let data = body(13, 500);
        let mut ring = [0; 512];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut peer = Peer::new(with_length(&data), 1000);
        peer.busy_once = true;
        let mut run = Run::new(slots, vec![peer], vec![Owner::new(512)]);
        let mut turns = 0;
        while run.fake.peers[0].read_calls == 0 {
            run.tick();
            turns += 1;
            assert!(turns < 100);
        }
        assert_eq!(run.fake.peers[0].read_calls, 2, "BUSY then the holder");
        assert!(run.fake.peers[0].read > 0);
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Ok, 500)));
    }

    // Write retry: identical buffer and length after WOULD_BLOCK, also with
    // short writes. The fake asserts it; this checks the path ran.
    #[test]
    fn write_retry_uses_the_same_bytes() {
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut peer = Peer::new(with_length(&[7; 10]), 1000);
        peer.write_max = 1;
        let mut run = Run::new(slots, vec![peer], vec![Owner::new(10)]);
        run.until_ended(1000);
        let peer = &run.fake.peers[0];
        assert_eq!(peer.request, expected_request());
        assert_eq!(peer.blocked_writes as usize, expected_request().len());
        assert_eq!(run.results[0], Some((EndCode::Ok, 10)));
    }

    // A stale owner: READABLE stale stops the transfer, END stale forgets.
    #[test]
    fn stale_owner() {
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[1; 100]), 1000)],
            vec![Owner::new(0)],
        );
        run.owners[0].post = Post::Stale;
        run.until_ended(100);
        assert!(run.slots[0].is_none());
        assert_eq!(run.results[0], Some((EndCode::Stopped, 0)));
        assert!(run.fake.closed_all());
        // A full queue keeps the END for the next delivery.
        let mut ring = [0; 256];
        let slots = [Some(open(1, &mut ring, 60_000, 15_000, 0))];
        let mut run = Run::new(
            slots,
            vec![Peer::new(with_length(&[1; 100]), 1000)],
            vec![Owner::new(0)],
        );
        run.owners[0].post = Post::Full;
        run.fake.year = 2000;
        run.tick();
        run.tick();
        run.owners[0].post = Post::Ok;
        run.tick();
        run.tick();
        assert_eq!(run.owners[0].ends(), vec![(1, 1)]);
    }

    #[test]
    fn stop_and_shutdown_are_silent() {
        let mut ring_a = [0; 256];
        let mut ring_b = [0; 256];
        let slots = [
            Some(open(1, &mut ring_a, 60_000, 15_000, 0)),
            Some(open(2, &mut ring_b, 60_000, 15_000, 0)),
        ];
        let peers = vec![
            Peer::new(with_length(&[1; 3000]), 30),
            Peer::new(with_length(&[1; 3000]), 30),
        ];
        let mut run = Run::new(slots, peers, vec![Owner::new(0), Owner::new(0)]);
        for _ in 0..30 {
            run.tick();
        }
        end_all(&mut run.slots, &mut run.fake, EndCode::Stopped, |t| {
            t.id() == 1
        });
        assert!(run.slots[0].is_none() && run.slots[1].is_some());
        end_all(&mut run.slots, &mut run.fake, EndCode::Shutdown, |_| true);
        assert!(run.slots.iter().all(Option::is_none));
        assert!(run.fake.closed_all());
        for owner in &run.owners {
            assert!(owner.ends().is_empty());
        }
    }

    // A silent end posts no EV_END even if the slot is kept, and a loud end
    // posts exactly one.
    #[test]
    fn silent_ends_post_nothing() {
        for code in EndCode::ALL {
            let mut ring = [0; 256];
            let mut transfer = open(9, &mut ring, 60_000, 15_000, 0);
            let mut fake = Fake::new(vec![Peer::new(Vec::new(), 0)]);
            transfer.finish(&mut fake, 0, code, 0);
            transfer.finish(&mut fake, 0, EndCode::Io, 1);
            assert_eq!(transfer.result(), Some((code, 0)));
            let mut posts = Vec::new();
            for _ in 0..3 {
                transfer.deliver(&mut fake, 0, &mut |kind, arg| {
                    posts.push((kind, arg));
                    Post::Ok
                });
            }
            let expected = if code.is_silent() {
                vec![]
            } else {
                vec![(EV_END, end_arg(9, code))]
            };
            assert_eq!(posts, expected, "{code:?}");
        }
    }

    // System code transfers post nothing.
    #[test]
    fn system_transfer_posts_nothing() {
        let mut ring = [0; 256];
        let options = Options::check(256, 60_000, 15_000).unwrap();
        let transfer = Transfer::new(1, &url(URL), options, true, true, &mut ring, 0).unwrap();
        let mut run = Run::new(
            [Some(transfer)],
            vec![Peer::new(with_length(&[5; 10]), 100)],
            vec![Owner::new(16)],
        );
        run.until_ended(100);
        assert_eq!(run.results[0], Some((EndCode::Ok, 10)));
        assert!(run.owners[0].events.is_empty());
    }

    // Deadlines across the clock wrap, and the clock check before them.
    #[test]
    fn deadline_and_clock_order() {
        let start = u32::MAX - 15;
        let mut ring = [0; 256];
        let mut transfer = open(1, &mut ring, 100, 100, start);
        let mut fake = Fake::new(vec![Peer::new(Vec::new(), 0)]);
        fake.year = 2024;
        // Deadline long passed, unset clock: clock wins.
        assert!(transfer.check(&mut fake, 0, start.wrapping_add(5000)));
        assert_eq!(transfer.result(), Some((EndCode::Clock, 2024)));
        let mut ring = [0; 256];
        let mut transfer = open(1, &mut ring, 100, 100, start);
        fake.year = 2026;
        assert!(!transfer.check(&mut fake, 0, start.wrapping_add(99)));
        assert!(transfer.check(&mut fake, 0, start.wrapping_add(100)));
        assert_eq!(
            transfer.result(),
            Some((EndCode::Timeout, Phase::WaitLink as u64))
        );
    }

    #[test]
    fn options_and_ring_size() {
        let mut small = [0; 255];
        let options = Options::check(256, 1, 1).unwrap();
        assert!(Transfer::new(1, &url(URL), options, true, false, &mut small, 0).is_none());
        let mut ring = [0; 300];
        let transfer = Transfer::new(1, &url(URL), options, true, false, &mut ring, 0).unwrap();
        assert_eq!(transfer.phase(), Phase::New);
        let defaults = Options::check(2048, 60_000, DEFAULT_IDLE_MS as i32).unwrap();
        assert_eq!(defaults.idle_ms, 15_000);
    }
}
