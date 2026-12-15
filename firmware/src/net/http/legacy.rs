// SPDX-License-Identifier: Apache-2.0
//! The V1 HTTP transfer contract: URL grammar, exact GET request, limits, end
//! codes, packed events and transfer ID reuse.
//!
//! `experiment/network-service/zeniba_net.py` defines the contract, as the
//! badge's MicroPython runs it. The module holds no transfer and no buffer.
//! Comments marked "V1 quirk" name behaviour that looks like a mistake but that
//! V1 has, so it must stay.
//!
//! V1's `open()` checks its arguments in this order, and the first failure
//! decides: the owner, [`Url::parse`], [`Options::check`], then [`has_room`].

/// Longest URL in characters.
pub const MAX_URL: usize = 256;
/// Longest host an accepted URL can hold. V1 also limits a host to 253
/// characters, which no URL within `MAX_URL` can reach.
pub const MAX_HOST: usize = MAX_URL - SCHEME.len();

/// Smallest body buffer in bytes.
pub const MIN_BUFFER: u32 = 256;
/// Largest body buffer in bytes.
pub const MAX_BUFFER: u32 = 8192;
/// Buffer when system code names none.
pub const DEFAULT_BUFFER: u32 = 2048;
/// Buffer of every transfer a worker opens. The worker cannot choose another.
pub const WORKER_BUFFER: u32 = 1024;
/// Longest overall deadline.
pub const MAX_DEADLINE_MS: u32 = 600_000;
/// Overall deadline when the caller names none.
pub const DEFAULT_DEADLINE_MS: u32 = 60_000;
/// Idle deadline when the caller names none. It is not lowered to fit a
/// shorter overall deadline.
pub const DEFAULT_IDLE_MS: u32 = 15_000;
/// Transfers across all owners.
pub const MAX_TRANSFERS: usize = 2;
/// Transfers per owner.
pub const MAX_PER_OWNER: usize = 2;

/// Event kind: the worker may use the network. The argument is zero.
pub const EV_NET: u16 = 0x4E10;
/// Event kind: body bytes are waiting. The argument is the transfer ID.
pub const EV_READABLE: u16 = 0x4E01;
/// Event kind: the transfer ended. The argument comes from [`end_arg`].
pub const EV_END: u16 = 0x4E02;

const SCHEME: &str = "https://";

// The request is these three parts with the path and the host between them.
const REQUEST_START: &str = "GET ";
const REQUEST_HOST: &str = " HTTP/1.1\r\nHost: ";
const REQUEST_END: &str = "\r\nUser-Agent: ZenibaOS-P07\r\n\
    Accept-Encoding: identity\r\nConnection: close\r\n\r\n";

/// Largest request in bytes. Host and path together are at most what follows
/// the scheme in the longest URL, plus the "/" that stands for a missing path.
pub const MAX_REQUEST: usize =
    REQUEST_START.len() + REQUEST_HOST.len() + REQUEST_END.len() + MAX_HOST + 1;

/// Why V1's `open()` refuses an argument. V1 raises `ValueError` for each, so a
/// caller can tell them apart only by [`message`](Self::message).
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ArgumentError {
    /// Longer than `MAX_URL` characters. V1 also gives this for an argument
    /// that is not a `str`.
    Url,
    /// Does not start with `https://` in lower case.
    Scheme,
    /// The host starts with `[`.
    Ipv6,
    /// Not a number, or outside 1 to 65535.
    Port,
    /// Empty, or a character other than a letter, digit, dot or hyphen.
    Host,
    /// A space, control or non-ASCII character in the path or query.
    Path,
    /// Buffer size outside `MIN_BUFFER` to `MAX_BUFFER`.
    Buffer,
    /// Overall deadline outside 1 to `MAX_DEADLINE_MS`, or idle deadline
    /// outside 1 to the overall deadline.
    Deadline,
}

impl ArgumentError {
    /// The text of V1's `ValueError`.
    pub const fn message(self) -> &'static str {
        match self {
            Self::Url => "url",
            Self::Scheme => "only https:// URLs",
            Self::Ipv6 => "IPv6 literals are not supported",
            Self::Port => "port",
            Self::Host => "host",
            Self::Path => "path",
            Self::Buffer => "buffer",
            Self::Deadline => "deadline",
        }
    }
}

/// An accepted URL. Only [`parse`](Self::parse) makes one, so its parts always
/// fit `MAX_HOST` and `MAX_REQUEST`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Url<'a> {
    /// As written. V1 uses it in lower case everywhere.
    host: &'a str,
    port: u16,
    path: &'a str,
}

impl<'a> Url<'a> {
    /// Split `https://host[:port][/path]`. The checks run in V1's order, so a
    /// URL with several faults gives the same error as in V1.
    ///
    /// V1 quirks:
    ///
    /// - The host is checked by character only. `..`, `-` and `1.2` pass.
    /// - A query or fragment needs a "/" before it. Otherwise it is part of the
    ///   host or the port, which refuse it.
    /// - A fragment stays in the path and is sent to the server.
    /// - The port is what MicroPython's `int()` accepts, see `parse_port`.
    pub fn parse(url: &'a str) -> Result<Self, ArgumentError> {
        // V1 counts characters. `nth` stops at the limit.
        if url.chars().nth(MAX_URL).is_some() {
            return Err(ArgumentError::Url);
        }
        let rest = url.strip_prefix(SCHEME).ok_or(ArgumentError::Scheme)?;
        let (host_port, path) = match rest.find('/') {
            Some(slash) => rest.split_at(slash),
            None => (rest, "/"),
        };
        if host_port.starts_with('[') {
            return Err(ArgumentError::Ipv6);
        }
        let (host, port) = match host_port.split_once(':') {
            Some((host, port)) => (host, parse_port(port).ok_or(ArgumentError::Port)?),
            None => (host_port, 443),
        };
        let host_byte = |b: u8| b.is_ascii_alphanumeric() || b == b'.' || b == b'-';
        if host.is_empty() || !host.bytes().all(host_byte) {
            return Err(ArgumentError::Host);
        }
        if !path.bytes().all(|b| b.is_ascii_graphic()) {
            return Err(ArgumentError::Path);
        }
        Ok(Self { host, port, path })
    }

    /// Write the host in lower case, which is the name V1 looks up, sends as
    /// SNI and checks the certificate against. Returns its length.
    pub fn write_host(&self, out: &mut [u8; MAX_HOST]) -> usize {
        fill(out, lower(self.host))
    }

    /// The TCP port, 443 if the URL names none.
    pub const fn port(&self) -> u16 {
        self.port
    }

    /// Path and query, "/" if the URL has none.
    pub const fn path(&self) -> &'a str {
        self.path
    }

    /// Write V1's request for this URL and return its length. A writer that
    /// sends short keeps the buffer and continues from its own offset.
    ///
    /// V1 quirk: `Host` never carries the port, also when it is not 443.
    pub fn write_request(&self, out: &mut [u8; MAX_REQUEST]) -> usize {
        let bytes = REQUEST_START
            .bytes()
            .chain(self.path.bytes())
            .chain(REQUEST_HOST.bytes())
            .chain(lower(self.host))
            .chain(REQUEST_END.bytes());
        fill(out, bytes)
    }
}

fn lower(text: &str) -> impl Iterator<Item = u8> {
    text.bytes().map(|b| b.to_ascii_lowercase())
}

/// Copy `bytes` to the start of `out` and return how many there were. Both
/// callers pass at most `out.len()`.
fn fill(out: &mut [u8], bytes: impl Iterator<Item = u8>) -> usize {
    let mut length = 0;
    for (to, from) in out.iter_mut().zip(bytes) {
        *to = from;
        length += 1;
    }
    length
}

/// A port from 1 to 65535 in the text after the colon.
///
/// V1 quirk: the grammar is that of `int()` in MicroPython. It allows ASCII
/// white space around the number, a "+", leading zeros, and "_" anywhere among
/// the digits, also first, last or repeated. CPython, which runs V1's host
/// tests, refuses some of those underscores. It also takes non-ASCII digits and
/// spaces, which the badge and this function refuse.
fn parse_port(text: &str) -> Option<u16> {
    let text = text.trim_matches([' ', '\t', '\n', '\x0B', '\x0C', '\r']);
    // A "-" needs no case of its own: no negative number is a port.
    let digits = text.strip_prefix('+').unwrap_or(text);
    let mut value: u32 = 0;
    for b in digits.bytes() {
        match b {
            b'0'..=b'9' => {
                value = value.saturating_mul(10).saturating_add(u32::from(b - b'0'));
            }
            b'_' => {}
            _ => return None,
        }
    }
    // No digits leave zero, which is refused as well.
    u16::try_from(value).ok().filter(|port| *port != 0)
}

/// The numeric arguments of an accepted `open()`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Options {
    /// Body buffer in bytes.
    pub buffer: u32,
    /// Overall deadline, from `open()` to the end.
    pub deadline_ms: u32,
    /// Longest wait for the network without progress.
    pub idle_ms: u32,
}

impl Options {
    /// Accept or refuse the arguments. Nothing is clamped. The buffer is
    /// checked first.
    ///
    /// A Python integer that does not fit `i32` is out of range here too. The
    /// binding can pass `i32::MAX` or `i32::MIN` in its place.
    pub fn check(buffer: i32, deadline_ms: i32, idle_ms: i32) -> Result<Self, ArgumentError> {
        let buffer = in_range(buffer, MIN_BUFFER, MAX_BUFFER).ok_or(ArgumentError::Buffer)?;
        let deadline_ms =
            in_range(deadline_ms, 1, MAX_DEADLINE_MS).ok_or(ArgumentError::Deadline)?;
        let idle_ms = in_range(idle_ms, 1, deadline_ms).ok_or(ArgumentError::Deadline)?;
        Ok(Self {
            buffer,
            deadline_ms,
            idle_ms,
        })
    }
}

fn in_range(value: i32, min: u32, max: u32) -> Option<u32> {
    u32::try_from(value)
        .ok()
        .filter(|value| (min..=max).contains(value))
}

/// The text of V1's `NetError` when [`has_room`] is false.
pub const NO_ROOM_MESSAGE: &str = "no free transfer handle";

/// Whether `open()` may create another transfer.
///
/// `held` counts every transfer the service still holds, for all owners: an
/// ended one until its owner closes it, and a closed one until the service has
/// released it. `owner_open` counts those of the calling owner that it has not
/// closed.
pub const fn has_room(held: usize, owner_open: usize) -> bool {
    held < MAX_TRANSFERS && owner_open < MAX_PER_OWNER
}

/// How a transfer ended. The numbers are part of the guest contract.
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum EndCode {
    /// The owner has read the whole body. The only success.
    Ok = 0,
    /// The clock is before 2025. Nothing was sent.
    Clock = 1,
    /// No association when needed, or it was lost.
    Link = 2,
    /// The lookup failed.
    Dns = 3,
    /// The TCP connect failed.
    Connect = 4,
    /// The certificate chain does not lead to the trust anchor.
    CertChain = 5,
    /// The certificate does not name the host.
    CertName = 6,
    /// The certificate is not valid at the badge's clock.
    CertTime = 7,
    /// Another handshake or record failure.
    Tls = 8,
    /// The overall or idle deadline passed.
    Timeout = 9,
    /// Malformed, ambiguous or unsupported response.
    Protocol = 10,
    /// A status other than 200.
    Http = 11,
    /// The connection ended early.
    Truncated = 12,
    /// Socket error after the handshake.
    Io = 13,
    /// The owner closed the transfer. Silent.
    Cancelled = 14,
    /// The owner instance stopped. Silent.
    Stopped = 15,
    /// The service shut down. Silent.
    Shutdown = 16,
}

impl EndCode {
    /// Every code, in the order of its number.
    pub const ALL: [Self; 17] = [
        Self::Ok,
        Self::Clock,
        Self::Link,
        Self::Dns,
        Self::Connect,
        Self::CertChain,
        Self::CertName,
        Self::CertTime,
        Self::Tls,
        Self::Timeout,
        Self::Protocol,
        Self::Http,
        Self::Truncated,
        Self::Io,
        Self::Cancelled,
        Self::Stopped,
        Self::Shutdown,
    ];

    /// The code with this number, if there is one.
    pub fn from_number(number: u8) -> Option<Self> {
        Self::ALL.get(usize::from(number)).copied()
    }

    /// The number a guest sees.
    pub const fn number(self) -> u8 {
        self as u8
    }

    /// Whether the end sends no `EV_END`, because the owner caused it or no
    /// longer exists.
    pub const fn is_silent(self) -> bool {
        matches!(self, Self::Cancelled | Self::Stopped | Self::Shutdown)
    }
}

/// The argument of `EV_END`: the transfer ID in bits 15 to 0 and the code in
/// bits 23 to 16. The caller must not post it for a silent code.
pub const fn end_arg(id: u16, code: EndCode) -> u32 {
    id as u32 | (code.number() as u32) << 16
}

/// The transfer ID in an `EV_END` argument. Higher bits are ignored, so this
/// also accepts an `EV_READABLE` argument.
pub const fn end_id(arg: u32) -> u16 {
    arg as u16
}

/// The number of the end code in an `EV_END` argument. Bits 31 to 24 are
/// ignored and a number without a code is returned as it is, as V1's
/// `end_code()` does.
pub const fn end_code(arg: u32) -> u8 {
    (arg >> 16) as u8
}

/// Hands out transfer IDs from 1 to 65535 in order, then from 1 again. Keep one
/// for the life of the service.
pub struct TransferIds {
    /// The next ID to try. Never zero.
    next: u16,
}

impl TransferIds {
    /// Starts at 1.
    pub const fn new() -> Self {
        Self { next: 1 }
    }

    /// Take the next ID for which `in_use` is false. It must be true for the ID
    /// of every transfer the service still holds, ended and closed ones too. An
    /// ID is used up even if creating the transfer then fails.
    ///
    /// Gives `None` if all 65535 IDs are in use. V1 would loop forever there,
    /// but it never holds more than `MAX_TRANSFERS`.
    pub fn allocate(&mut self, in_use: impl Fn(u16) -> bool) -> Option<u16> {
        for _ in 0..u16::MAX {
            let id = self.next;
            self.next = id % u16::MAX + 1;
            if !in_use(id) {
                return Some(id);
            }
        }
        None
    }
}

impl Default for TransferIds {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    //! "V1:" names the case in `experiment/network-service/test/test_service.py`
    //! that a test covers. Tests without it cover rules V1 has no case for.

    use super::*;
    use std::string::String;
    use std::{format, vec::Vec};

    fn host(url: &Url) -> String {
        let mut out = [0; MAX_HOST];
        let length = url.write_host(&mut out);
        String::from_utf8(out[..length].to_vec()).unwrap()
    }

    /// Host, port and path, as V1's `parse_url` returns them.
    fn parts(url: &str) -> Result<(String, u16, String), ArgumentError> {
        Url::parse(url).map(|url| (host(&url), url.port(), url.path().into()))
    }

    fn accepted(host: &str, port: u16, path: &str) -> Result<(String, u16, String), ArgumentError> {
        Ok((host.into(), port, path.into()))
    }

    fn request(url: &str) -> Vec<u8> {
        let mut out = [0; MAX_REQUEST];
        let length = Url::parse(url).unwrap().write_request(&mut out);
        out[..length].to_vec()
    }

    /// V1: `test_limits_and_arguments`, the refused URLs. The `bytes` URL has no
    /// counterpart here: the binding gives `Url` for anything but a `str`.
    #[test]
    fn urls_refused_by_the_v1_case() {
        let long = format!("https://{}", "a".repeat(300));
        for (url, error) in [
            ("http://h/", ArgumentError::Scheme),
            ("https://", ArgumentError::Host),
            ("https://h:0/", ArgumentError::Port),
            ("https://h:x/", ArgumentError::Port),
            ("https://H_t/", ArgumentError::Host),
            ("https://[::1]/", ArgumentError::Ipv6),
            ("https://h/a b", ArgumentError::Path),
            (&long, ArgumentError::Url),
        ] {
            assert_eq!(parts(url), Err(error), "{url}");
        }
    }

    /// V1: `test_limits_and_arguments`, the accepted URL, and the URLs that
    /// `test_good_transfer_ends_once_after_drain` and the replay in
    /// `experiment/netnative/test/legacy` open.
    #[test]
    fn urls_accepted_by_the_v1_cases() {
        assert_eq!(
            parts("https://Zeniba-Fixture.test"),
            accepted("zeniba-fixture.test", 443, "/")
        );
        assert_eq!(
            parts("https://h.test:8443/paced/x"),
            accepted("h.test", 8443, "/paced/x")
        );
        assert_eq!(
            parts("https://zeniba-fixture.test:8443/paced/r1?size=10&rate=5"),
            accepted("zeniba-fixture.test", 8443, "/paced/r1?size=10&rate=5")
        );
    }

    #[test]
    fn scheme_must_match_exactly() {
        for url in [
            "",
            "https:/",
            "https:/h/",
            "HTTPS://h/",
            "Https://h/",
            " https://h/",
            "wss://h/",
            "h",
        ] {
            assert_eq!(parts(url), Err(ArgumentError::Scheme), "{url:?}");
        }
    }

    #[test]
    fn url_length_limit_counts_characters() {
        let url = |length: usize| format!("https://h/{}", "a".repeat(length - 10));
        assert!(parts(&url(255)).is_ok());
        assert!(parts(&url(256)).is_ok());
        assert_eq!(parts(&url(257)), Err(ArgumentError::Url));
        // 256 characters in more bytes pass the length check and fail later.
        let wide = format!("https://h/{}", "\u{e9}".repeat(246));
        assert_eq!(parts(&wide), Err(ArgumentError::Path));
        let wide = format!("https://h/{}", "\u{e9}".repeat(247));
        assert_eq!(parts(&wide), Err(ArgumentError::Url));
        // The length is checked before the scheme.
        assert_eq!(parts(&"a".repeat(256)), Err(ArgumentError::Scheme));
        assert_eq!(parts(&"a".repeat(257)), Err(ArgumentError::Url));
    }

    #[test]
    fn every_ascii_character_in_a_host() {
        for c in (0..=0x7F_u8).map(char::from) {
            // "/" and ":" end the host, "[" is one only at the start.
            if c == '/' || c == ':' {
                continue;
            }
            let expected = if c.is_ascii_alphanumeric() || c == '.' || c == '-' {
                accepted(&format!("a{}", c.to_ascii_lowercase()), 443, "/")
            } else {
                Err(ArgumentError::Host)
            };
            assert_eq!(parts(&format!("https://a{c}/")), expected, "{c:?}");
        }
        // U+212A is the Kelvin sign, which CPython lowers to "k".
        for host in ["\u{e9}", "\u{212a}", "\u{ff41}"] {
            assert_eq!(
                parts(&format!("https://{host}/")),
                Err(ArgumentError::Host),
                "{host}"
            );
        }
    }

    #[test]
    fn odd_hosts_v1_accepts() {
        for host in [".", "..", "-", "a..b", "-a-", "a.", "1.2", "999.1.1.1"] {
            assert_eq!(
                parts(&format!("https://{host}/")),
                accepted(host, 443, "/"),
                "{host}"
            );
        }
    }

    #[test]
    fn longest_host() {
        let host = "A".repeat(MAX_HOST);
        assert_eq!(host.len(), 248);
        assert_eq!(
            parts(&format!("https://{host}")),
            accepted(&"a".repeat(248), 443, "/")
        );
        assert_eq!(parts(&format!("https://{host}a")), Err(ArgumentError::Url));
    }

    #[test]
    fn port_range() {
        for (text, port) in [("1", 1), ("2", 2), ("65534", 65534), ("65535", 65535)] {
            assert_eq!(
                parts(&format!("https://h:{text}/")),
                accepted("h", port, "/"),
                "{text}"
            );
        }
        // The last three are a valid port modulo 2^16, 2^32 and 2^64.
        for text in [
            "0",
            "65536",
            "65537",
            "65979",
            "4294967739",
            "18446744073709552059",
            "-1",
            "-443",
            "-0",
        ] {
            assert_eq!(
                parts(&format!("https://h:{text}/")),
                Err(ArgumentError::Port),
                "{text}"
            );
        }
    }

    #[test]
    fn port_grammar_is_that_of_micropython_int() {
        for text in [
            "443",
            "0443",
            "00000000000000000000000443",
            "+443",
            " 443",
            "443 ",
            " \t\n\x0B\x0C\r+443\r\x0C\x0B\n\t ",
            "4_43",
            "4__43",
            "_443",
            "443_",
            "+_443_ ",
        ] {
            assert_eq!(
                parts(&format!("https://h:{text}/")),
                accepted("h", 443, "/"),
                "{text:?}"
            );
        }
        for text in [
            "",
            " ",
            "+",
            "_",
            "++443",
            "+ 443",
            "-+443",
            "443+",
            "44 3",
            "_ 443",
            "443 _",
            "443:",
            "443:443",
            "0x1bb",
            "0b1",
            "443.0",
            "4e2",
            "443\0",
            "443\x1C",
            "443\x7F",
            "\u{a0}443",
            "\u{664}",
            "443?q",
        ] {
            assert_eq!(
                parts(&format!("https://h:{text}/")),
                Err(ArgumentError::Port),
                "{text:?}"
            );
        }
    }

    #[test]
    fn every_ascii_character_in_a_path() {
        for c in (0..=0x7F_u8).map(char::from) {
            let expected = if ('!'..='~').contains(&c) {
                accepted("h", 443, &format!("/a{c}"))
            } else {
                Err(ArgumentError::Path)
            };
            assert_eq!(parts(&format!("https://h/a{c}")), expected, "{c:?}");
        }
        assert_eq!(parts("https://h/\u{80}"), Err(ArgumentError::Path));
        assert_eq!(parts("https://h/\u{e9}"), Err(ArgumentError::Path));
    }

    #[test]
    fn query_and_fragment_need_a_slash_and_are_kept() {
        assert_eq!(parts("https://h/?a=b#c"), accepted("h", 443, "/?a=b#c"));
        assert_eq!(parts("https://h//x:1"), accepted("h", 443, "//x:1"));
        assert_eq!(parts("https://h?a=b"), Err(ArgumentError::Host));
        assert_eq!(parts("https://h#c"), Err(ArgumentError::Host));
        assert_eq!(parts("https://h?a=/b"), Err(ArgumentError::Host));
        assert_eq!(parts("https://user@h/"), Err(ArgumentError::Host));
        assert_eq!(parts("https://user:pw@h/"), Err(ArgumentError::Port));
    }

    #[test]
    fn first_failing_check_decides() {
        assert_eq!(parts("https://[:x/ "), Err(ArgumentError::Ipv6));
        assert_eq!(parts("https://h_:x/ "), Err(ArgumentError::Port));
        assert_eq!(parts("https://h_/ "), Err(ArgumentError::Host));
        assert_eq!(parts("https://:443/ "), Err(ArgumentError::Host));
        assert_eq!(parts("https://a[/"), Err(ArgumentError::Host));
    }

    #[test]
    fn messages_are_those_of_v1() {
        for (error, message) in [
            (ArgumentError::Url, "url"),
            (ArgumentError::Scheme, "only https:// URLs"),
            (ArgumentError::Ipv6, "IPv6 literals are not supported"),
            (ArgumentError::Port, "port"),
            (ArgumentError::Host, "host"),
            (ArgumentError::Path, "path"),
            (ArgumentError::Buffer, "buffer"),
            (ArgumentError::Deadline, "deadline"),
        ] {
            assert_eq!(error.message(), message);
        }
        assert_eq!(NO_ROOM_MESSAGE, "no free transfer handle");
    }

    /// V1: `test_good_transfer_ends_once_after_drain` checks the first two lines
    /// and `Connection: close`. The port is not in `Host`.
    #[test]
    fn request_bytes() {
        assert_eq!(
            request("https://h.test:8443/paced/x"),
            b"GET /paced/x HTTP/1.1\r\nHost: h.test\r\nUser-Agent: ZenibaOS-P07\r\n\
              Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
        );
        assert_eq!(
            request("https://Zeniba-Fixture.TEST"),
            b"GET / HTTP/1.1\r\nHost: zeniba-fixture.test\r\nUser-Agent: ZenibaOS-P07\r\n\
              Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
        );
        assert_eq!(
            request("https://h/A?b=%20&c=D#e"),
            b"GET /A?b=%20&c=D#e HTTP/1.1\r\nHost: h\r\nUser-Agent: ZenibaOS-P07\r\n\
              Accept-Encoding: identity\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn largest_request_fills_the_buffer() {
        assert_eq!(MAX_REQUEST, 346);
        // Only a URL without a path reaches the maximum.
        let longest = request(&format!("https://{}", "a".repeat(248)));
        assert_eq!(longest.len(), 346);
        assert!(longest.starts_with(b"GET / HTTP/1.1\r\nHost: aaa"));
        assert!(longest.ends_with(b"\r\nConnection: close\r\n\r\n"));
        assert_eq!(
            request(&format!("https://h/{}", "a".repeat(246))).len(),
            345
        );
    }

    /// V1: `test_limits_and_arguments`, the refused keyword arguments.
    #[test]
    fn options_refused_by_the_v1_case() {
        for (buffer, deadline_ms, idle_ms, error) in [
            (10, 60_000, 15_000, ArgumentError::Buffer),
            (100_000, 60_000, 15_000, ArgumentError::Buffer),
            (2048, 0, 15_000, ArgumentError::Deadline),
            (2048, 60_000, 0, ArgumentError::Deadline),
            (2048, 1000, 5000, ArgumentError::Deadline),
            (2048, 1_000_000_000, 15_000, ArgumentError::Deadline),
        ] {
            assert_eq!(Options::check(buffer, deadline_ms, idle_ms), Err(error));
        }
    }

    #[test]
    fn option_limits() {
        let ok = |buffer, deadline_ms, idle_ms| {
            Ok(Options {
                buffer,
                deadline_ms,
                idle_ms,
            })
        };
        let buffer = Err(ArgumentError::Buffer);
        let deadline = Err(ArgumentError::Deadline);
        assert_eq!(Options::check(255, 60_000, 15_000), buffer);
        assert_eq!(Options::check(256, 60_000, 15_000), ok(256, 60_000, 15_000));
        assert_eq!(Options::check(257, 60_000, 15_000), ok(257, 60_000, 15_000));
        assert_eq!(
            Options::check(8191, 60_000, 15_000),
            ok(8191, 60_000, 15_000)
        );
        assert_eq!(
            Options::check(8192, 60_000, 15_000),
            ok(8192, 60_000, 15_000)
        );
        assert_eq!(Options::check(8193, 60_000, 15_000), buffer);
        assert_eq!(Options::check(i32::MIN, 60_000, 15_000), buffer);
        assert_eq!(Options::check(i32::MAX, 60_000, 15_000), buffer);

        assert_eq!(Options::check(1024, -1, 1), deadline);
        assert_eq!(Options::check(1024, 0, 1), deadline);
        assert_eq!(Options::check(1024, 1, 1), ok(1024, 1, 1));
        assert_eq!(Options::check(1024, 599_999, 1), ok(1024, 599_999, 1));
        assert_eq!(Options::check(1024, 600_000, 1), ok(1024, 600_000, 1));
        assert_eq!(Options::check(1024, 600_001, 1), deadline);
        assert_eq!(Options::check(1024, i32::MIN, 1), deadline);
        assert_eq!(Options::check(1024, i32::MAX, 1), deadline);

        assert_eq!(Options::check(1024, 1000, -1), deadline);
        assert_eq!(Options::check(1024, 1000, 0), deadline);
        assert_eq!(Options::check(1024, 1000, 1), ok(1024, 1000, 1));
        assert_eq!(Options::check(1024, 1000, 999), ok(1024, 1000, 999));
        assert_eq!(Options::check(1024, 1000, 1000), ok(1024, 1000, 1000));
        assert_eq!(Options::check(1024, 1000, 1001), deadline);
        assert_eq!(Options::check(1024, 1000, i32::MIN), deadline);

        // Both wrong: the buffer decides.
        assert_eq!(Options::check(0, 0, 0), buffer);
        // The default idle deadline does not shrink with the overall one.
        assert_eq!(Options::check(1024, 14_999, 15_000), deadline);
    }

    #[test]
    fn defaults() {
        assert_eq!(DEFAULT_BUFFER, 2048);
        assert_eq!(WORKER_BUFFER, 1024);
        assert_eq!(DEFAULT_DEADLINE_MS, 60_000);
        assert_eq!(DEFAULT_IDLE_MS, 15_000);
    }

    /// V1: `test_limits_and_arguments`, the third transfer. A closed transfer
    /// still holds its place until the service has released it.
    #[test]
    fn third_transfer_has_no_room() {
        assert_eq!((MAX_TRANSFERS, MAX_PER_OWNER), (2, 2));
        assert!(has_room(0, 0));
        assert!(has_room(1, 0));
        assert!(has_room(1, 1));
        assert!(!has_room(2, 0));
        assert!(!has_room(2, 1));
        assert!(!has_room(2, 2));
        assert!(!has_room(3, 0));
    }

    /// The numbers from the table in `docs/author-guide.md`.
    #[test]
    fn every_code_and_its_packed_event() {
        let table = [
            (EndCode::Ok, 0, 0x0000_1234),
            (EndCode::Clock, 1, 0x0001_1234),
            (EndCode::Link, 2, 0x0002_1234),
            (EndCode::Dns, 3, 0x0003_1234),
            (EndCode::Connect, 4, 0x0004_1234),
            (EndCode::CertChain, 5, 0x0005_1234),
            (EndCode::CertName, 6, 0x0006_1234),
            (EndCode::CertTime, 7, 0x0007_1234),
            (EndCode::Tls, 8, 0x0008_1234),
            (EndCode::Timeout, 9, 0x0009_1234),
            (EndCode::Protocol, 10, 0x000A_1234),
            (EndCode::Http, 11, 0x000B_1234),
            (EndCode::Truncated, 12, 0x000C_1234),
            (EndCode::Io, 13, 0x000D_1234),
            (EndCode::Cancelled, 14, 0x000E_1234),
            (EndCode::Stopped, 15, 0x000F_1234),
            (EndCode::Shutdown, 16, 0x0010_1234),
        ];
        assert_eq!(table.len(), EndCode::ALL.len());
        for (code, number, arg) in table {
            assert_eq!(code.number(), number);
            assert_eq!(EndCode::from_number(number), Some(code));
            assert_eq!(end_arg(0x1234, code), arg);
            assert_eq!(end_id(arg), 0x1234);
            assert_eq!(end_code(arg), number);
        }
        for number in 17..=u8::MAX {
            assert_eq!(EndCode::from_number(number), None);
        }
    }

    /// V1: `test_cancel_is_silent_and_idempotent`,
    /// `test_stopped_owner_silent_and_released` and `test_shutdown`.
    #[test]
    fn codes_14_to_16_are_silent() {
        for code in EndCode::ALL {
            assert_eq!(
                code.is_silent(),
                (14..=16).contains(&code.number()),
                "{code:?}"
            );
        }
    }

    /// V1: `test_end_waits_for_drain_and_survives_full_queue` for the argument of
    /// a successful end, which equals the transfer ID.
    #[test]
    fn event_kinds_and_unpacking() {
        assert_eq!(EV_NET, 0x4E10);
        assert_eq!(EV_READABLE, 0x4E01);
        assert_eq!(EV_END, 0x4E02);
        assert_eq!(end_arg(1, EndCode::Ok), 1);
        assert_eq!(end_arg(0xFFFF, EndCode::Ok), 0xFFFF);
        assert_eq!(end_arg(0xFFFF, EndCode::Shutdown), 0x0010_FFFF);
        assert_eq!(end_id(0xFFFF_FFFF), 0xFFFF);
        assert_eq!(end_code(0xFFFF_FFFF), 255);
        assert_eq!(end_code(0x0100_0000), 0);
        assert_eq!(end_id(0x0001_0000), 0);
    }

    #[test]
    fn ids_start_at_one_and_are_not_reused_before_the_wrap() {
        let mut ids = TransferIds::new();
        for id in 1..=u16::MAX {
            assert_eq!(ids.allocate(|_| false), Some(id));
        }
        assert_eq!(ids.allocate(|_| false), Some(1));
        assert_eq!(ids.allocate(|_| false), Some(2));
    }

    /// V1: `test_ids_unique_while_live`.
    #[test]
    fn ids_unique_while_live() {
        let mut ids = TransferIds { next: 0xFFFF };
        assert_eq!(ids.allocate(|_| false), Some(0xFFFF));
        assert_eq!(ids.allocate(|id| [0xFFFF].contains(&id)), Some(1));
        ids.next = 0xFFFF;
        assert_eq!(ids.allocate(|id| [0xFFFF].contains(&id)), Some(1));
    }

    #[test]
    fn ids_in_use_are_skipped_and_stay_passed() {
        let mut ids = TransferIds { next: 0xFFFE };
        assert_eq!(ids.allocate(|id| [0xFFFF, 0xFFFE].contains(&id)), Some(1));
        let mut ids = TransferIds { next: 0xFFFF };
        assert_eq!(ids.allocate(|id| [1, 0xFFFF].contains(&id)), Some(2));
        let mut ids = TransferIds { next: 5 };
        assert_eq!(ids.allocate(|id| [5, 6].contains(&id)), Some(7));
        // 5 and 6 are free now, but their turn has passed.
        assert_eq!(ids.allocate(|_| false), Some(8));
    }

    #[test]
    fn allocation_ends_when_every_id_is_in_use() {
        let mut ids = TransferIds { next: 100 };
        assert_eq!(ids.allocate(|_| true), None);
        assert_eq!(ids.allocate(|id| id != 99), Some(99));
    }
}
