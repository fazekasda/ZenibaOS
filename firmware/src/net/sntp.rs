// SPDX-License-Identifier: Apache-2.0
//! SNTP exchange rules: the request cookie, and the peer, era, length, kiss,
//! range, freshness and rate checks on replies. Plan row N28.
//!
//! The rules are those of the V1 service in
//! `experiment/network-service/zeniba_net.py` and `docs/network-time.md`. This
//! module only decides. The caller owns the lookup, the socket, the random
//! bytes and the clock, and nothing here sets a clock or starts a query by
//! itself. The answer is not authenticated.
//!
//! Every `now` is wrapping monotonic milliseconds. One step of the caller:
//!
//! 1. Call [`Sntp::poll`] with one reading of the clock. Start a lookup if it
//!    asks for one.
//! 2. Pass on a finished lookup with [`Sntp::resolved`] and send the request it
//!    returns, or report [`Sntp::lookup_failed`].
//! 3. Pass up to [`READS_PER_POLL`] datagrams to [`Sntp::datagram`], until
//!    [`Sntp::running`] is false.
//!
//! Once `running` is false, the caller releases the lookup and the socket. That
//! also holds after [`Sntp::cancel`], [`Sntp::link_ended`] and
//! [`Sntp::shutdown`], which end a query at once.

use core::net::{Ipv4Addr, SocketAddrV4};

/// The port of an NTP server.
pub const NTP_PORT: u16 = 123;
/// An SNTP message without extension fields or a MAC.
pub const MESSAGE_SIZE: usize = 48;
/// Random bytes in a request, which the server copies into its reply.
pub const COOKIE_SIZE: usize = 8;
/// Time from [`Sntp::query`] to the answer, the lookup included.
pub const DEADLINE_MS: u32 = 5_000;
/// Smallest time between two lookups. `docs/network-time.md` has the reasons.
pub const INTERVAL_MS: u32 = 15_000;
/// [`Sntp::utc`] answers for this long after the reply.
pub const MAX_AGE_MS: u32 = 60_000;
/// Datagrams the caller passes on per step, so that a flood cannot hold it.
pub const READS_PER_POLL: usize = 4;
/// 2025-01-01T00:00:00Z, the first accepted second.
pub const MIN_UTC: u32 = 1_735_689_600;
/// 2099-12-31T23:59:59Z, the last accepted second.
pub const MAX_UTC: u32 = 4_102_444_799;

/// Seconds from 1900 to 1970.
const NTP_UNIX: u32 = 2_208_988_800;

/// Why a reply was not used. The values are V1's `TIME_` reasons, which are
/// the detail of its protocol error.
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reject {
    /// Not from the server, not 48 bytes, or without the cookie. Anyone can
    /// send that, so it is ignored. The others end the query.
    Foreign = 1,
    /// Not a server reply.
    Mode = 2,
    /// Not the version of the request.
    Version = 3,
    /// Stratum 0, the kiss of death. The server refuses service.
    Kiss = 4,
    /// The server says its clock is not synchronized.
    Leap = 5,
    /// Stratum above 15.
    Stratum = 6,
    /// No transmit timestamp.
    Zero = 7,
    /// Before [`MIN_UTC`] or after [`MAX_UTC`].
    Range = 8,
}

/// What a running query waits for. The values are V1's phases, which are the
/// detail of its timeout.
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    /// The first [`Sntp::poll`].
    New = 0,
    /// The lookup.
    Resolving = 2,
    /// The reply. V1 calls this phase `HEAD`.
    Waiting = 5,
}

/// How a query ended. `Link`, `Lookup` and `Io` carry the caller's own detail
/// unchanged.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum End {
    /// A valid reply.
    Ok,
    /// The link was not up, or a leave or join ended the query. Holds the link
    /// state.
    Link(u8),
    /// The lookup failed. Holds its positive error number.
    Lookup(u32),
    /// [`DEADLINE_MS`] passed.
    Timeout(Phase),
    /// The server's reply cannot be used. Never holds [`Reject::Foreign`].
    Protocol(Reject),
    /// The random source or the socket failed. Holds the errno, or 0.
    Io(u32),
    /// [`Sntp::cancel`].
    Cancelled,
    /// [`Sntp::shutdown`].
    Shutdown,
}

impl End {
    /// The code and detail of V1's `TimeQuery.result()`.
    pub const fn v1_result(self) -> (u8, u32) {
        match self {
            End::Ok => (0, 0),
            End::Link(state) => (2, state as u32),
            End::Lookup(error) => (3, error),
            End::Timeout(phase) => (9, phase as u32),
            End::Protocol(reason) => (10, reason as u32),
            End::Io(errno) => (13, errno),
            End::Cancelled => (14, 0),
            End::Shutdown => (16, 0),
        }
    }
}

/// Why [`Sntp::query`] did not start.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    /// Port 0.
    Port,
    /// Another query runs.
    Running,
    /// Less than [`INTERVAL_MS`] since the last lookup. Holds the milliseconds
    /// left.
    TooSoon(u32),
}

/// A server's transmit time.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ServerTime {
    /// Unix seconds, from [`MIN_UTC`] to [`MAX_UTC`].
    pub seconds: u32,
    /// 0 to 999, rounded down.
    pub millis: u16,
}

/// Builds the request. The transmit timestamp holds the cookie instead of a
/// time, so the request does not show the badge's clock.
pub fn request(cookie: &[u8; COOKIE_SIZE]) -> [u8; MESSAGE_SIZE] {
    let mut message = [0; MESSAGE_SIZE];
    // Leap 0, version 4, mode 3 (client).
    message[0] = 0x23;
    message[40..48].copy_from_slice(cookie);
    message
}

/// Checks a reply to the request that carried `cookie`. The caller has already
/// compared the sender.
pub fn parse(data: &[u8], cookie: &[u8; COOKIE_SIZE]) -> Result<ServerTime, Reject> {
    let Ok(message) = <&[u8; MESSAGE_SIZE]>::try_from(data) else {
        return Err(Reject::Foreign);
    };
    if message[24..32] != cookie[..] {
        return Err(Reject::Foreign);
    }
    let [flags, stratum, ..] = *message;
    if flags & 7 != 4 {
        return Err(Reject::Mode);
    }
    if (flags >> 3) & 7 != 4 {
        return Err(Reject::Version);
    }
    // Before the leap check: a kiss of death usually carries leap 3 too.
    if stratum == 0 {
        return Err(Reject::Kiss);
    }
    if flags >> 6 == 3 {
        return Err(Reject::Leap);
    }
    if stratum > 15 {
        return Err(Reject::Stratum);
    }
    let [.., s0, s1, s2, s3, f0, f1, f2, f3] = *message;
    let wire = u32::from_be_bytes([s0, s1, s2, s3]);
    let fraction = u32::from_be_bytes([f0, f1, f2, f3]);
    if wire == 0 && fraction == 0 {
        return Err(Reject::Zero);
    }
    // The wire seconds start again at 0 on 2036-02-07. The accepted range is
    // shorter than one era and ends before 2^32 Unix seconds, so the wrapping
    // difference is the only time in it that the wire value can mean.
    let seconds = wire.wrapping_sub(NTP_UNIX);
    if !(MIN_UTC..=MAX_UTC).contains(&seconds) {
        return Err(Reject::Range);
    }
    Ok(ServerTime {
        seconds,
        millis: ((u64::from(fraction) * 1000) >> 32) as u16,
    })
}

/// Names one query, so that a late completion cannot reach the next one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct QueryId(u32);

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    /// No query was started yet.
    Idle,
    Running(Phase),
    Ended(End),
}

/// The last query, running or ended, and the time of the last lookup.
///
/// Calls with the [`QueryId`] of an older query do nothing and return `None` or
/// false. Its result is gone once the next query starts, so the caller reads it
/// before that.
pub struct Sntp {
    id: QueryId,
    state: State,
    created: u32,
    /// The address is unspecified until the lookup ends.
    peer: SocketAddrV4,
    cookie: [u8; COOKIE_SIZE],
    /// When the request was built.
    sent: u32,
    /// When the reply was read.
    read: u32,
    time: ServerTime,
    /// The answer is too old or the service shut down. Stays set, so a clock
    /// that wrapped does not revive the answer.
    expired: bool,
    ignored: u32,
    /// When the last lookup started, until [`INTERVAL_MS`] passed.
    asked: Option<u32>,
}

impl Default for Sntp {
    fn default() -> Self {
        Self::new()
    }
}

impl Sntp {
    pub const fn new() -> Self {
        Self {
            id: QueryId(0),
            state: State::Idle,
            created: 0,
            peer: SocketAddrV4::new(Ipv4Addr::UNSPECIFIED, 0),
            cookie: [0; COOKIE_SIZE],
            sent: 0,
            read: 0,
            time: ServerTime {
                seconds: 0,
                millis: 0,
            },
            expired: false,
            ignored: 0,
            asked: None,
        }
    }

    /// Milliseconds until a query can start, 0 when only a running query can
    /// still refuse it.
    pub fn wait_ms(&self, now: u32) -> u32 {
        let Some(asked) = self.asked else {
            return 0;
        };
        // The result fits: at most 15000 + 2^31.
        let left = i64::from(INTERVAL_MS) - i64::from(since(now, asked));
        left.max(0) as u32
    }

    /// Starts a query for the server's `port`. The caller checks the host name
    /// and keeps it for the lookup.
    pub fn query(&mut self, port: u16, now: u32) -> Result<QueryId, Refused> {
        if port == 0 {
            return Err(Refused::Port);
        }
        if matches!(self.state, State::Running(_)) {
            return Err(Refused::Running);
        }
        let left = self.wait_ms(now);
        if left != 0 {
            return Err(Refused::TooSoon(left));
        }
        *self = Self {
            id: QueryId(self.id.0.wrapping_add(1)),
            state: State::Running(Phase::New),
            created: now,
            peer: SocketAddrV4::new(Ipv4Addr::UNSPECIFIED, port),
            asked: self.asked,
            ..Self::new()
        };
        Ok(self.id)
    }

    /// Applies the link and the deadline. `link_down` is the link state if the
    /// link cannot carry the query, else `None`. Returns the query whose lookup
    /// the caller must start now; the interval counts from here.
    ///
    /// The caller must poll without a query too. `wait_ms` and `utc` compare
    /// wrapping times, and this drops both references long before they wrap.
    pub fn poll(&mut self, now: u32, link_down: Option<u8>) -> Option<QueryId> {
        if self.wait_ms(now) == 0 {
            self.asked = None;
        }
        match self.state {
            State::Idle => return None,
            State::Ended(_) => {
                self.expired |= self.utc(self.id, now).is_none();
                return None;
            }
            State::Running(_) => {}
        }
        if let Some(link) = link_down {
            self.state = State::Ended(End::Link(link));
            return None;
        }
        if self.live_phase(self.id, now) != Some(Phase::New) {
            return None;
        }
        self.state = State::Running(Phase::Resolving);
        self.asked = Some(now);
        Some(self.id)
    }

    /// The lookup that [`Sntp::poll`] asked for did not start. That costs no
    /// interval.
    pub fn lookup_refused(&mut self, id: QueryId, error: u32) {
        if id == self.id && self.state == State::Running(Phase::Resolving) {
            self.asked = None;
            self.state = State::Ended(End::Lookup(error));
        }
    }

    /// The lookup ended without an address.
    pub fn lookup_failed(&mut self, id: QueryId, error: u32, now: u32) {
        if self.live_phase(id, now) == Some(Phase::Resolving) {
            self.state = State::Ended(End::Lookup(error));
        }
    }

    /// The lookup found the server. Returns the request, to be sent once and at
    /// once to [`Sntp::peer`]. `cookie` is 8 new random bytes. If there are
    /// none, the caller reports [`Sntp::io_failed`] instead.
    pub fn resolved(
        &mut self,
        id: QueryId,
        address: Ipv4Addr,
        cookie: [u8; COOKIE_SIZE],
        now: u32,
    ) -> Option<[u8; MESSAGE_SIZE]> {
        if self.live_phase(id, now) != Some(Phase::Resolving) {
            return None;
        }
        self.state = State::Running(Phase::Waiting);
        self.peer.set_ip(address);
        self.cookie = cookie;
        self.sent = now;
        Some(request(&cookie))
    }

    /// The random source or a socket call failed, or the send was short (errno
    /// 0).
    pub fn io_failed(&mut self, id: QueryId, errno: u32, now: u32) {
        if let Some(Phase::Resolving | Phase::Waiting) = self.live_phase(id, now) {
            self.state = State::Ended(End::Io(errno));
        }
    }

    /// Takes a received datagram. One that does not answer the request is
    /// counted and ignored, any other ends the query. If the caller cuts long
    /// datagrams, it must keep at least 49 bytes so that the length still
    /// shows.
    pub fn datagram(&mut self, id: QueryId, source: SocketAddrV4, data: &[u8], now: u32) {
        if self.live_phase(id, now) != Some(Phase::Waiting) {
            return;
        }
        let reply = if source == self.peer {
            parse(data, &self.cookie)
        } else {
            Err(Reject::Foreign)
        };
        match reply {
            Err(Reject::Foreign) => self.ignored = self.ignored.saturating_add(1),
            Err(reason) => self.state = State::Ended(End::Protocol(reason)),
            Ok(time) => {
                self.time = time;
                self.read = now;
                self.state = State::Ended(End::Ok);
            }
        }
    }

    /// Ends the query. Does nothing after its end.
    pub fn cancel(&mut self, id: QueryId) {
        if id == self.id {
            self.end(End::Cancelled);
        }
    }

    /// Ends a running query because of a leave, join or mode switch. It belongs
    /// to the old association. An answer already taken stays valid.
    pub fn link_ended(&mut self, link: u8) {
        self.end(End::Link(link));
    }

    /// Ends a running query and drops an answer already taken.
    pub fn shutdown(&mut self) {
        self.end(End::Shutdown);
        self.expired = true;
    }

    /// Whether the query still needs its lookup or socket.
    pub fn running(&self, id: QueryId) -> bool {
        id == self.id && matches!(self.state, State::Running(_))
    }

    /// How the query ended. `None` while it runs and once another started.
    pub fn result(&self, id: QueryId) -> Option<End> {
        match self.state {
            State::Ended(end) if id == self.id => Some(end),
            _ => None,
        }
    }

    /// The current Unix time in whole seconds: the server's time plus the time
    /// since the reply. `None` unless the query ended with [`End::Ok`], and
    /// again once the answer is older than [`MAX_AGE_MS`], another query
    /// started or the service shut down.
    pub fn utc(&self, id: QueryId, now: u32) -> Option<u32> {
        if self.result(id) != Some(End::Ok) || self.expired {
            return None;
        }
        let age = now.wrapping_sub(self.read);
        if age > MAX_AGE_MS {
            return None;
        }
        // Fits: at most MAX_UTC + 60.
        Some(self.time.seconds + (u32::from(self.time.millis) + age) / 1000)
    }

    /// Milliseconds from the request to the reply of a query that ended with
    /// [`End::Ok`]. This bounds the error of `utc`, apart from the rounding to
    /// a second. Negative only if the caller's clock ran backwards.
    pub fn rtt_ms(&self, id: QueryId) -> Option<i32> {
        (self.result(id) == Some(End::Ok)).then(|| since(self.read, self.sent))
    }

    /// Datagrams that did not answer the query.
    pub fn ignored(&self, id: QueryId) -> Option<u32> {
        (id == self.id && self.state != State::Idle).then_some(self.ignored)
    }

    /// The server's address and port while the query waits for the reply.
    pub fn peer(&self, id: QueryId) -> Option<SocketAddrV4> {
        (id == self.id && self.state == State::Running(Phase::Waiting)).then_some(self.peer)
    }

    /// The phase of a running query, after ending it if its deadline passed.
    fn live_phase(&mut self, id: QueryId, now: u32) -> Option<Phase> {
        let State::Running(phase) = self.state else {
            return None;
        };
        if id != self.id {
            return None;
        }
        if since(now, self.created) >= DEADLINE_MS as i32 {
            self.state = State::Ended(End::Timeout(phase));
            return None;
        }
        Some(phase)
    }

    fn end(&mut self, end: End) {
        if let State::Running(_) = self.state {
            self.state = State::Ended(end);
        }
    }
}

/// Milliseconds from `then` to `now`, negative if `now` is the earlier one.
fn since(now: u32, then: u32) -> i32 {
    now.wrapping_sub(then) as i32
}

#[cfg(test)]
mod tests {
    use super::*;

    const UTC_2026: u32 = 1_797_120_000; // 2026-12-13T00:00:00Z
    const ERA_1: u32 = 2_085_978_496; // 2036-02-07T06:28:16Z, NTP seconds 0 again
    const COOKIE: [u8; 8] = [1, 2, 3, 4, 5, 6, 7, 8];
    const SERVER: Ipv4Addr = Ipv4Addr::new(10, 0, 0, 2);
    const PEER: SocketAddrV4 = SocketAddrV4::new(SERVER, NTP_PORT);
    const LINK_UP: u8 = 2;
    const LINK_LOST: u8 = 3;

    /// The fields of a server message.
    #[derive(Clone, Copy)]
    struct Reply {
        cookie: [u8; 8],
        leap: u8,
        version: u8,
        mode: u8,
        stratum: u8,
        wire: u32,
        fraction: u32,
    }

    const GOOD: Reply = Reply {
        cookie: COOKIE,
        leap: 0,
        version: 4,
        mode: 4,
        stratum: 2,
        wire: UTC_2026.wrapping_add(NTP_UNIX),
        fraction: 0x8000_0000,
    };

    impl Reply {
        fn utc(self, utc: u32) -> Self {
            let wire = utc.wrapping_add(NTP_UNIX);
            Self { wire, ..self }
        }

        fn bytes(self) -> [u8; 48] {
            let mut out = [0; 48];
            out[0] = self.leap << 6 | self.version << 3 | self.mode;
            out[1] = self.stratum;
            out[24..32].copy_from_slice(&self.cookie);
            out[40..44].copy_from_slice(&self.wire.to_be_bytes());
            out[44..48].copy_from_slice(&self.fraction.to_be_bytes());
            out
        }

        fn parse(self) -> Result<ServerTime, Reject> {
            parse(&self.bytes(), &COOKIE)
        }
    }

    fn time(seconds: u32, millis: u16) -> Result<ServerTime, Reject> {
        Ok(ServerTime { seconds, millis })
    }

    /// Starts a query and its lookup.
    fn resolving(sntp: &mut Sntp, now: u32) -> QueryId {
        let id = sntp.query(NTP_PORT, now).unwrap();
        assert_eq!(sntp.poll(now, None), Some(id));
        id
    }

    /// Starts a query and takes it to the point where the request is sent.
    fn waiting(sntp: &mut Sntp, now: u32) -> QueryId {
        let id = resolving(sntp, now);
        let sent = sntp.resolved(id, SERVER, COOKIE, now);
        assert_eq!(sent, Some(request(&COOKIE)));
        id
    }

    /// A query that ended with `GOOD` at `now`.
    fn answered(sntp: &mut Sntp, now: u32) -> QueryId {
        let id = waiting(sntp, now);
        sntp.datagram(id, PEER, &GOOD.bytes(), now);
        assert_eq!(sntp.result(id), Some(End::Ok));
        id
    }

    /// A query in each phase it can be ended in, as V1's `phases()`.
    fn phases() -> [(Sntp, QueryId); 3] {
        [0, 1, 2].map(|phase| {
            let mut sntp = Sntp::new();
            let id = match phase {
                0 => sntp.query(NTP_PORT, 0).unwrap(),
                1 => resolving(&mut sntp, 0),
                _ => waiting(&mut sntp, 0),
            };
            (sntp, id)
        })
    }

    // V1 ParseTests.test_valid.
    #[test]
    fn valid_replies_and_fraction_rounding() {
        assert_eq!(GOOD.parse(), time(UTC_2026, 500));
        // One millisecond is 4294967.296 units: 4294967 still rounds to 0.
        for (fraction, millis) in [
            (0, 0),
            (4_294_967, 0),
            (4_294_968, 1),
            (0x7FFF_FFFF, 499),
            (u32::MAX, 999),
        ] {
            let reply = Reply { fraction, ..GOOD };
            assert_eq!(reply.parse(), time(UTC_2026, millis), "{fraction}");
        }
        for stratum in [1, 15] {
            assert!(Reply { stratum, ..GOOD }.parse().is_ok());
        }
        for leap in [1, 2] {
            assert!(Reply { leap, ..GOOD }.parse().is_ok());
        }
    }

    // V1 ParseTests.test_foreign, and every length around 48.
    #[test]
    fn wrong_lengths_and_cookies_are_foreign() {
        let mut long = [0; 68];
        long[..48].copy_from_slice(&GOOD.bytes());
        for length in 0..=long.len() {
            let want = if length == 48 {
                time(UTC_2026, 500)
            } else {
                Err(Reject::Foreign)
            };
            assert_eq!(parse(&long[..length], &COOKIE), want, "{length}");
        }
        for i in 0..8 {
            let mut wrong = COOKIE;
            wrong[i] ^= 1;
            assert_eq!(parse(&GOOD.bytes(), &wrong), Err(Reject::Foreign));
        }
    }

    // V1 ParseTests.test_refused_fields.
    #[test]
    fn refused_fields() {
        for mode in [0, 1, 2, 3, 5, 6, 7] {
            assert_eq!(Reply { mode, ..GOOD }.parse(), Err(Reject::Mode));
        }
        for version in [0, 1, 2, 3, 5, 6, 7] {
            assert_eq!(Reply { version, ..GOOD }.parse(), Err(Reject::Version));
        }
        for leap in [0, 3] {
            let kiss = Reply {
                stratum: 0,
                leap,
                ..GOOD
            };
            assert_eq!(kiss.parse(), Err(Reject::Kiss));
        }
        assert_eq!(Reply { leap: 3, ..GOOD }.parse(), Err(Reject::Leap));
        for stratum in [16, 17, 255] {
            assert_eq!(Reply { stratum, ..GOOD }.parse(), Err(Reject::Stratum));
        }
        let zero = Reply {
            wire: 0,
            fraction: 0,
            ..GOOD
        };
        assert_eq!(zero.parse(), Err(Reject::Zero));
    }

    // The order of V1's checks, when a reply fails all that are left.
    #[test]
    fn the_first_failed_check_names_the_reason() {
        let mut reply = Reply {
            cookie: [0; 8],
            leap: 3,
            version: 3,
            mode: 3,
            stratum: 16,
            wire: 0,
            fraction: 0,
        };
        assert_eq!(reply.parse(), Err(Reject::Foreign));
        reply.cookie = COOKIE;
        assert_eq!(reply.parse(), Err(Reject::Mode));
        reply.mode = 4;
        assert_eq!(reply.parse(), Err(Reject::Version));
        reply.version = 4;
        assert_eq!(reply.parse(), Err(Reject::Leap));
        reply.leap = 0;
        assert_eq!(reply.parse(), Err(Reject::Stratum));
        reply.stratum = 15;
        assert_eq!(reply.parse(), Err(Reject::Zero));
    }

    // V1 ParseTests.test_range_and_2036.
    #[test]
    fn range_and_2036() {
        for utc in [MIN_UTC, ERA_1 - 1, ERA_1, ERA_1 + 1, MAX_UTC] {
            assert_eq!(GOOD.utc(utc).parse(), time(utc, 500));
        }
        // The first wire second of era 1 is 0, valid with a fraction.
        let first = Reply {
            wire: 0,
            fraction: 1,
            ..GOOD
        };
        assert_eq!(first.parse(), time(ERA_1, 0));
        let last = Reply {
            wire: u32::MAX,
            fraction: u32::MAX,
            ..GOOD
        };
        assert_eq!(last.parse(), time(ERA_1 - 1, 999));
        // Unix 0 is a valid wire value too: 1970, or 2106 in era 1.
        for utc in [MIN_UTC - 1, MAX_UTC + 1, 0, u32::MAX] {
            assert_eq!(GOOD.utc(utc).parse(), Err(Reject::Range), "{utc}");
        }
        let max = Reply {
            fraction: u32::MAX,
            ..GOOD.utc(MAX_UTC)
        };
        assert_eq!(max.parse(), time(MAX_UTC, 999));
    }

    // V1 ParseTests.test_bounds_are_the_documented_dates.
    #[test]
    fn bounds_are_the_documented_dates() {
        let start_of = |year: u32| {
            let leap = |y: &u32| y.is_multiple_of(4) && (!y.is_multiple_of(100) || *y == 2000);
            let leap_days = (1970..year).filter(leap).count() as u64;
            (u64::from(year - 1970) * 365 + leap_days) * 86_400
        };
        assert_eq!(u64::from(MIN_UTC), start_of(2025));
        assert_eq!(u64::from(MAX_UTC), start_of(2100) - 1);
    }

    // V1 QueryTests.test_good_query.
    #[test]
    fn good_query() {
        let mut sntp = Sntp::new();
        let id = sntp.query(NTP_PORT, 1000).unwrap();
        assert!(sntp.running(id));
        assert_eq!(sntp.poll(1000, None), Some(id));
        assert_eq!(sntp.poll(1000, None), None, "one lookup");
        assert_eq!(sntp.peer(id), None);
        let sent = sntp.resolved(id, SERVER, [1; 8], 1000).unwrap();
        assert_eq!(sent[0], 0x23);
        assert_eq!(sent[1..40], [0; 39]);
        assert_eq!(sent[40..], [1; 8]);
        assert_eq!(sntp.peer(id), Some(PEER));
        // A second completion does not send or change the cookie.
        assert_eq!(sntp.resolved(id, SERVER, [2; 8], 1000), None);
        assert_eq!((sntp.result(id), sntp.utc(id, 1000)), (None, None));
        assert_eq!(sntp.rtt_ms(id), None);
        let reply = Reply {
            cookie: [1; 8],
            ..GOOD
        };
        sntp.datagram(id, PEER, &reply.bytes(), 1040);
        assert!(!sntp.running(id));
        assert_eq!(sntp.result(id), Some(End::Ok));
        assert_eq!(sntp.utc(id, 1040), Some(UTC_2026));
        assert_eq!((sntp.rtt_ms(id), sntp.ignored(id)), (Some(40), Some(0)));
    }

    // V1 QueryTests.test_utc_advances_and_expires, also across a clock wrap.
    #[test]
    fn utc_advances_and_expires() {
        for start in [0, u32::MAX, u32::MAX - 30_000] {
            let mut sntp = Sntp::new();
            let id = answered(&mut sntp, start); // .5 s
            let at = |ms: u32| start.wrapping_add(ms);
            assert_eq!(sntp.utc(id, at(499)), Some(UTC_2026));
            assert_eq!(sntp.utc(id, at(500)), Some(UTC_2026 + 1));
            assert_eq!(sntp.utc(id, at(MAX_AGE_MS)), Some(UTC_2026 + 60));
            sntp.poll(at(MAX_AGE_MS), None);
            assert_eq!(sntp.utc(id, at(MAX_AGE_MS)), Some(UTC_2026 + 60));
            assert_eq!(sntp.utc(id, at(MAX_AGE_MS + 1)), None);
            // A time before the reply is not an age.
            assert_eq!(sntp.utc(id, at(u32::MAX)), None);
            sntp.poll(at(MAX_AGE_MS + 1), None);
            // A clock that wrapped back near the reply does not revive it.
            assert_eq!(sntp.utc(id, at(MAX_AGE_MS - 1000)), None);
            assert_eq!(sntp.result(id), Some(End::Ok));
        }
    }

    // The latest accepted reply at its greatest age does not overflow.
    #[test]
    fn utc_after_the_latest_reply() {
        let mut sntp = Sntp::new();
        let id = waiting(&mut sntp, 0);
        let max = Reply {
            fraction: u32::MAX,
            ..GOOD.utc(MAX_UTC)
        };
        sntp.datagram(id, PEER, &max.bytes(), 0);
        assert_eq!(sntp.utc(id, MAX_AGE_MS), Some(MAX_UTC + 60));
    }

    // V1 QueryTests.test_utc_after_new_query_or_shutdown.
    #[test]
    fn a_new_query_or_shutdown_drops_the_answer() {
        let mut sntp = Sntp::new();
        let first = answered(&mut sntp, 0);
        let now = INTERVAL_MS;
        assert_eq!(sntp.utc(first, now), Some(UTC_2026 + 15));
        let second = answered(&mut sntp, now);
        assert_ne!(first, second);
        assert_eq!(sntp.utc(first, now), None);
        assert_eq!(sntp.utc(second, now), Some(UTC_2026));
        sntp.shutdown();
        assert_eq!(sntp.utc(second, now), None);
        assert_eq!(sntp.result(second), Some(End::Ok));
    }

    // V1 QueryTests.test_bad_replies_end_the_query.
    #[test]
    fn bad_replies_end_the_query() {
        let zero = Reply {
            wire: 0,
            fraction: 0,
            ..GOOD
        };
        for (reply, reason) in [
            (Reply { mode: 3, ..GOOD }, Reject::Mode),
            (Reply { version: 3, ..GOOD }, Reject::Version),
            (Reply { stratum: 0, ..GOOD }, Reject::Kiss),
            (Reply { leap: 3, ..GOOD }, Reject::Leap),
            (
                Reply {
                    stratum: 16,
                    ..GOOD
                },
                Reject::Stratum,
            ),
            (zero, Reject::Zero),
            (GOOD.utc(MIN_UTC - 1), Reject::Range),
        ] {
            let mut sntp = Sntp::new();
            let id = waiting(&mut sntp, 0);
            sntp.datagram(id, PEER, &reply.bytes(), 0);
            // A good one behind it changes nothing.
            sntp.datagram(id, PEER, &GOOD.bytes(), 0);
            assert_eq!(sntp.result(id), Some(End::Protocol(reason)));
            assert_eq!((sntp.utc(id, 0), sntp.rtt_ms(id)), (None, None));
        }
    }

    // V1 QueryTests.test_foreign_datagrams_are_ignored.
    #[test]
    fn foreign_datagrams_are_ignored() {
        let mut sntp = Sntp::new();
        let id = resolving(&mut sntp, 0);
        // Nothing can answer before the request.
        sntp.datagram(id, PEER, &GOOD.bytes(), 0);
        assert_eq!(sntp.ignored(id), Some(0));
        sntp.resolved(id, SERVER, COOKIE, 0).unwrap();
        let good = GOOD.bytes();
        let mut long = [0; 49];
        long[..48].copy_from_slice(&good);
        let other = Reply {
            cookie: [2; 8],
            ..GOOD
        };
        sntp.datagram(id, SocketAddrV4::new(SERVER, 124), &good, 0);
        let stranger = SocketAddrV4::new(Ipv4Addr::new(10, 0, 0, 3), NTP_PORT);
        sntp.datagram(id, stranger, &good, 0);
        sntp.datagram(id, PEER, &good[..47], 0);
        sntp.datagram(id, PEER, &long, 0);
        sntp.datagram(id, PEER, &other.bytes(), 0);
        assert_eq!((sntp.result(id), sntp.ignored(id)), (None, Some(5)));
        sntp.datagram(id, PEER, &good, 0);
        assert_eq!(sntp.result(id), Some(End::Ok));
    }

    // V1 QueryTests.test_flood_is_bounded_per_poll_and_by_the_deadline. The
    // caller does the bounding per poll.
    #[test]
    fn a_flood_does_not_move_the_deadline() {
        let mut sntp = Sntp::new();
        let id = waiting(&mut sntp, 0);
        for step in 1..500 {
            sntp.poll(step * 10, None);
            for _ in 0..READS_PER_POLL {
                sntp.datagram(id, PEER, b"junk", step * 10);
            }
            assert!(sntp.running(id));
        }
        assert_eq!(sntp.ignored(id), Some(499 * 4));
        sntp.poll(DEADLINE_MS, None);
        assert_eq!(sntp.result(id), Some(End::Timeout(Phase::Waiting)));
    }

    // V1 QueryTests.test_deadline_covers_the_lookup, also across a clock wrap.
    #[test]
    fn the_deadline_covers_the_lookup() {
        for start in [0, u32::MAX, u32::MAX - DEADLINE_MS + 1, 0x7FFF_FFFF] {
            let last = start.wrapping_add(DEADLINE_MS - 1);
            let late = start.wrapping_add(DEADLINE_MS);

            let mut sntp = Sntp::new();
            let id = sntp.query(NTP_PORT, start).unwrap();
            assert_eq!(sntp.poll(late, None), None);
            assert_eq!(sntp.result(id), Some(End::Timeout(Phase::New)));

            let mut sntp = Sntp::new();
            let id = resolving(&mut sntp, start);
            sntp.poll(last, None);
            assert!(sntp.running(id));
            sntp.poll(late, None);
            assert_eq!(sntp.result(id), Some(End::Timeout(Phase::Resolving)));

            // One deadline for both steps, and no answer is taken after it,
            // with or without a poll before the datagram.
            for (now, want) in [(last, End::Ok), (late, End::Timeout(Phase::Waiting))] {
                let mut sntp = Sntp::new();
                let id = resolving(&mut sntp, start);
                let then = start.wrapping_add(4000);
                assert!(sntp.resolved(id, SERVER, COOKIE, then).is_some());
                sntp.datagram(id, PEER, &GOOD.bytes(), now);
                assert_eq!(sntp.result(id), Some(want));
            }

            // Nothing is sent after it, and a late failure is a timeout.
            let mut sntp = Sntp::new();
            let id = resolving(&mut sntp, start);
            assert_eq!(sntp.resolved(id, SERVER, COOKIE, late), None);
            assert_eq!(sntp.result(id), Some(End::Timeout(Phase::Resolving)));
            let mut sntp = Sntp::new();
            let id = resolving(&mut sntp, start);
            sntp.lookup_failed(id, 1, late);
            assert_eq!(sntp.result(id), Some(End::Timeout(Phase::Resolving)));
        }
    }

    // A clock reading from just before the query, as from an interrupt.
    #[test]
    fn an_earlier_time_is_not_a_timeout() {
        let mut sntp = Sntp::new();
        let id = sntp.query(NTP_PORT, 10).unwrap();
        assert_eq!(sntp.poll(9, None), Some(id));
        assert_eq!(sntp.wait_ms(8), INTERVAL_MS + 1);
    }

    // V1 QueryTests.test_lookup_failure and the cases of
    // test_port_exceptions_release_everything.
    #[test]
    fn lookup_and_socket_failures() {
        let mut sntp = Sntp::new();
        let id = resolving(&mut sntp, 0);
        sntp.lookup_failed(id, 100, 0);
        assert_eq!(sntp.result(id), Some(End::Lookup(100)));
        assert_eq!(sntp.wait_ms(0), INTERVAL_MS);

        // A lookup that did not start costs no interval.
        let mut sntp = Sntp::new();
        let id = resolving(&mut sntp, 0);
        sntp.lookup_refused(id, 16);
        assert_eq!(sntp.result(id), Some(End::Lookup(16)));
        assert_eq!(sntp.wait_ms(0), 0);

        // The random source or the socket, before the request.
        let mut sntp = Sntp::new();
        let id = resolving(&mut sntp, 0);
        sntp.io_failed(id, 12, 0);
        assert_eq!(sntp.result(id), Some(End::Io(12)));

        // The send or a read. Lookup errors no longer apply.
        let mut sntp = Sntp::new();
        let id = waiting(&mut sntp, 0);
        sntp.lookup_failed(id, 1, 0);
        sntp.lookup_refused(id, 1);
        assert!(sntp.running(id));
        sntp.io_failed(id, 104, 0);
        assert_eq!(sntp.result(id), Some(End::Io(104)));
    }

    // V1 QueryTests.test_cancel.
    #[test]
    fn cancel_ends_every_phase() {
        for (mut sntp, id) in phases() {
            sntp.cancel(id);
            assert!(!sntp.running(id));
            // Late completions and a second end change nothing.
            assert_eq!(sntp.poll(0, None), None);
            assert_eq!(sntp.resolved(id, SERVER, COOKIE, 0), None);
            sntp.datagram(id, PEER, &GOOD.bytes(), 0);
            sntp.lookup_failed(id, 1, 0);
            sntp.lookup_refused(id, 1);
            sntp.io_failed(id, 1, 0);
            sntp.link_ended(LINK_LOST);
            sntp.shutdown();
            assert_eq!(sntp.result(id), Some(End::Cancelled));
            assert_eq!(sntp.ignored(id), Some(0));
        }
    }

    // V1 QueryTests.test_cancel_after_the_answer_keeps_it.
    #[test]
    fn cancel_after_the_answer_keeps_it() {
        let mut sntp = Sntp::new();
        let id = answered(&mut sntp, 0);
        sntp.cancel(id);
        sntp.link_ended(LINK_UP);
        assert_eq!(sntp.result(id), Some(End::Ok));
        assert_eq!(sntp.utc(id, 0), Some(UTC_2026));
    }

    // V1 closes the socket of an old query. Here its ID stops matching.
    #[test]
    fn a_superseded_query_is_ignored() {
        let mut sntp = Sntp::new();
        let old = waiting(&mut sntp, 0);
        sntp.cancel(old);
        let now = INTERVAL_MS;
        let new = resolving(&mut sntp, now);
        assert_eq!(sntp.resolved(old, SERVER, COOKIE, now), None);
        sntp.lookup_failed(old, 1, now);
        sntp.lookup_refused(old, 1);
        sntp.io_failed(old, 1, now);
        sntp.cancel(old);
        assert!(sntp.resolved(new, SERVER, [9; 8], now).is_some());
        sntp.datagram(old, PEER, &GOOD.bytes(), now);
        assert!(sntp.running(new) && !sntp.running(old));
        assert_eq!((sntp.ignored(old), sntp.ignored(new)), (None, Some(0)));
        assert_eq!((sntp.result(old), sntp.peer(old)), (None, None));
        // The old reply on the new socket has the wrong cookie.
        sntp.datagram(new, PEER, &GOOD.bytes(), now);
        assert_eq!((sntp.result(new), sntp.ignored(new)), (None, Some(1)));
    }

    // V1 QueryTests.test_link_loss and test_link_not_up_sends_nothing.
    #[test]
    fn a_link_that_is_not_up_ends_the_query() {
        for (mut sntp, id) in phases() {
            assert_eq!(sntp.poll(0, Some(LINK_LOST)), None);
            assert_eq!(sntp.result(id), Some(End::Link(LINK_LOST)));
        }
        let mut sntp = Sntp::new();
        sntp.query(NTP_PORT, 0).unwrap();
        sntp.poll(0, Some(LINK_LOST));
        // It cost no lookup, so the next query need not wait.
        assert_eq!(sntp.wait_ms(0), 0);
        // The link is checked before the deadline.
        let id = sntp.query(NTP_PORT, 0).unwrap();
        sntp.poll(DEADLINE_MS, Some(LINK_LOST));
        assert_eq!(sntp.result(id), Some(End::Link(LINK_LOST)));
    }

    // V1 QueryTests.test_leave_join_and_shutdown_end_it_at_once, and the query
    // part of test_trial_join_around_a_query.
    #[test]
    fn leave_join_and_shutdown_end_it_at_once() {
        for (mut sntp, id) in phases() {
            sntp.link_ended(LINK_UP);
            assert_eq!(sntp.result(id), Some(End::Link(LINK_UP)));
            let now = sntp.wait_ms(0);
            let next = answered(&mut sntp, now);
            assert_eq!(sntp.utc(next, now), Some(UTC_2026));
        }
        for (mut sntp, id) in phases() {
            sntp.shutdown();
            assert_eq!(sntp.result(id), Some(End::Shutdown));
        }
    }

    // V1 QueryTests.test_one_at_a_time_and_interval, also across a clock wrap.
    #[test]
    fn one_at_a_time_and_interval() {
        for start in [0, u32::MAX, u32::MAX - INTERVAL_MS + 1, 0x7FFF_FFFF] {
            let at = |ms: u32| start.wrapping_add(ms);
            let mut sntp = Sntp::new();
            let id = sntp.query(NTP_PORT, start).unwrap();
            assert_eq!(sntp.query(NTP_PORT, start), Err(Refused::Running));
            // The interval counts from the lookup, not from the query.
            assert_eq!(sntp.poll(at(100), None), Some(id));
            assert_eq!(sntp.query(NTP_PORT, at(100)), Err(Refused::Running));
            sntp.cancel(id);
            assert_eq!(sntp.wait_ms(at(100)), INTERVAL_MS);
            let last = at(100 + INTERVAL_MS - 1);
            sntp.poll(last, None);
            assert_eq!(sntp.query(NTP_PORT, last), Err(Refused::TooSoon(1)));
            assert_eq!(sntp.result(id), Some(End::Cancelled));
            let next = sntp.query(NTP_PORT, at(100 + INTERVAL_MS)).unwrap();
            assert_eq!(sntp.poll(at(100 + INTERVAL_MS), None), Some(next));
        }
    }

    // V1 QueryTests.test_interval_survives_tick_wrap.
    #[test]
    fn a_finished_interval_stays_finished() {
        let mut sntp = Sntp::new();
        let id = resolving(&mut sntp, 0);
        sntp.cancel(id);
        sntp.poll(INTERVAL_MS, None);
        assert_eq!(sntp.wait_ms(INTERVAL_MS - 10_000), 0);
    }

    // The port part of V1 QueryTests.test_arguments.
    #[test]
    fn port_zero_is_refused() {
        let mut sntp = Sntp::new();
        assert_eq!(sntp.query(0, 0), Err(Refused::Port));
        let id = sntp.query(u16::MAX, 0).unwrap();
        sntp.poll(0, None);
        sntp.resolved(id, SERVER, COOKIE, 0).unwrap();
        assert_eq!(sntp.peer(id), Some(SocketAddrV4::new(SERVER, u16::MAX)));
        sntp.datagram(id, PEER, &GOOD.bytes(), 0);
        assert_eq!((sntp.result(id), sntp.ignored(id)), (None, Some(1)));
    }

    // V1 QueryTests.test_nothing_starts_by_itself.
    #[test]
    fn nothing_starts_by_itself() {
        let mut sntp = Sntp::default();
        for now in 0..3000 {
            assert_eq!(sntp.poll(now, None), None);
        }
        // Nor does a query repeat.
        let id = answered(&mut sntp, 3000);
        for now in 3000..70_000 {
            assert_eq!(sntp.poll(now, None), None);
        }
        assert_eq!(sntp.result(id), Some(End::Ok));
    }

    // The terminal codes and details in docs/network-time.md.
    #[test]
    fn v1_results() {
        for (end, want) in [
            (End::Ok, (0, 0)),
            (End::Link(LINK_LOST), (2, 3)),
            (End::Lookup(100), (3, 100)),
            (End::Timeout(Phase::New), (9, 0)),
            (End::Timeout(Phase::Resolving), (9, 2)),
            (End::Timeout(Phase::Waiting), (9, 5)),
            (End::Protocol(Reject::Mode), (10, 2)),
            (End::Protocol(Reject::Version), (10, 3)),
            (End::Protocol(Reject::Kiss), (10, 4)),
            (End::Protocol(Reject::Leap), (10, 5)),
            (End::Protocol(Reject::Stratum), (10, 6)),
            (End::Protocol(Reject::Zero), (10, 7)),
            (End::Protocol(Reject::Range), (10, 8)),
            (End::Io(104), (13, 104)),
            (End::Cancelled, (14, 0)),
            (End::Shutdown, (16, 0)),
        ] {
            assert_eq!(end.v1_result(), want);
        }
    }
}
