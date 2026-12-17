// SPDX-License-Identifier: Apache-2.0
//! WebSocket opening handshake on the server side (RFC 6455 section 4.2).
//! Plan row N69.
//!
//! V1 has no WebSocket server, so there is no V1 contract. The rules come
//! from "WebSocket server" in `docs/network-design.md` and RFC 6455. The
//! request head is parsed by the N65 [`RequestParser`]; this module judges a
//! complete head against a [`Policy`] and writes the 101 response.
//!
//! [`check`] refuses:
//! - a head that the parser has not completed, or a request with a body
//!   (Content-Length above 0 or chunked),
//! - any method but GET, and a path other than [`Policy::path`] (the query
//!   is ignored),
//! - an Upgrade field without the `websocket` token, a Connection field
//!   without the `upgrade` token,
//! - a missing, repeated or empty `Sec-WebSocket-Version`, and any version
//!   but `13` ([`UpgradeError::Version`] asks for a 426 with
//!   `Sec-WebSocket-Version: 13`),
//! - a missing or repeated `Sec-WebSocket-Key`, or one that is not 24 base64
//!   characters decoding to 16 bytes with zero padding bits,
//! - a Host not in [`Policy::hosts`], when that list is not empty,
//! - an Origin the [`OriginPolicy`] does not allow,
//! - a `Sec-WebSocket-Protocol` list that is not comma-separated tokens, and,
//!   when [`Policy::protocols`] is not empty, an offer with no protocol in it.
//!
//! It ignores `Sec-WebSocket-Extensions`: no extension is ever selected, so
//! a browser that offers `permessage-deflate` still connects. The 101 response
//! never carries an extensions field.
//!
//! # What the caller does
//!
//! 1. Feed the connection to the parser until [`State::Complete`] or a
//!    failure. The parser stops at the end of the head; with no body that is
//!    `Complete`. Input bytes it did not take are the first WebSocket frame
//!    bytes. Keep them and pass them to the frame reader after the 101.
//! 2. Call [`check`]. On `Ok`, call [`write_accept`] with the returned
//!    [`Accepted`] and send it. The connection is then a WebSocket; never call
//!    `next_request` on it.
//! 3. On `Err`, send [`write_refusal`] and close.

use super::digest::{self, ACCEPT_LEN};
use crate::net::http::server_parse::{Framing, Method, RequestParser, State};

/// Longest protocol name kept for the response.
pub const MAX_PROTOCOL: usize = 64;

/// Which Origin values the server takes.
#[derive(Copy, Clone, Debug)]
pub enum OriginPolicy<'a> {
    /// Any Origin, or none.
    Any,
    /// Only these, compared without regard to ASCII case. A request without
    /// Origin is refused: browsers always send one.
    Listed(&'a [&'a [u8]]),
    /// These, or no Origin field at all (a non-browser client).
    ListedOrAbsent(&'a [&'a [u8]]),
}

/// What the server accepts on one route.
#[derive(Copy, Clone, Debug)]
pub struct Policy<'a> {
    /// The route, compared exactly with the request path.
    pub path: &'a [u8],
    /// Host values taken, compared without regard to ASCII case. Empty means
    /// any Host the parser accepted.
    pub hosts: &'a [&'a [u8]],
    pub origins: OriginPolicy<'a>,
    /// Subprotocols the server speaks, most preferred first. Empty means the
    /// server selects none and ignores the client's offer.
    pub protocols: &'a [&'a [u8]],
}

/// Why the upgrade was refused.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum UpgradeError {
    /// The parser has not completed a valid head without a body.
    NotComplete,
    /// The request has a body.
    Body,
    /// Not GET.
    Method,
    /// The path is not the route.
    Route,
    /// No `websocket` token in Upgrade.
    Upgrade,
    /// No `upgrade` token in Connection.
    Connection,
    /// Version missing, repeated, or not 13.
    Version,
    /// Key missing, repeated or malformed.
    Key,
    /// Host not allowed.
    Host,
    /// Origin missing or not allowed.
    Origin,
    /// Bad protocol list, or no protocol in common.
    Protocol,
}

impl UpgradeError {
    /// The response status to send before closing.
    pub const fn status(self) -> u16 {
        match self {
            Self::Method => 405,
            Self::Route => 404,
            Self::Version => 426,
            Self::Host | Self::Origin => 403,
            _ => 400,
        }
    }
}

/// A valid upgrade: the accept value and the selected protocol.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Accepted<'a> {
    pub accept: [u8; ACCEPT_LEN],
    /// One of [`Policy::protocols`], or `None`.
    pub protocol: Option<&'a [u8]>,
}

/// Judges a complete request head.
pub fn check<'p>(
    parser: &RequestParser,
    policy: &Policy<'p>,
) -> Result<Accepted<'p>, UpgradeError> {
    match parser.state() {
        State::Complete => {}
        State::Body => return Err(UpgradeError::Body),
        _ => return Err(UpgradeError::NotComplete),
    }
    match parser.framing() {
        Some(Framing::Length(0)) => {}
        Some(_) => return Err(UpgradeError::Body),
        None => return Err(UpgradeError::NotComplete),
    }
    if parser.method() != Some(Method::Get) {
        return Err(UpgradeError::Method);
    }
    if parser.path() != Some(policy.path) {
        return Err(UpgradeError::Route);
    }
    if !any_token(parser, b"upgrade", b"websocket") {
        return Err(UpgradeError::Upgrade);
    }
    if !any_token(parser, b"connection", b"upgrade") {
        return Err(UpgradeError::Connection);
    }
    match only(parser, b"sec-websocket-version") {
        Some(b"13") => {}
        _ => return Err(UpgradeError::Version),
    }
    let key = only(parser, b"sec-websocket-key").ok_or(UpgradeError::Key)?;
    if !is_key(key) {
        return Err(UpgradeError::Key);
    }
    let host = parser.host().ok_or(UpgradeError::Host)?;
    if !policy.hosts.is_empty() && !listed(policy.hosts, host) {
        return Err(UpgradeError::Host);
    }
    check_origin(parser, policy.origins)?;
    let protocol = select_protocol(parser, policy.protocols)?;
    Ok(Accepted {
        accept: digest::accept(key),
        protocol,
    })
}

/// Writes the 101 response. Returns its length, or `None` if `out` is too
/// small; then nothing useful is in `out`.
pub fn write_accept(accepted: &Accepted<'_>, out: &mut [u8]) -> Option<usize> {
    let mut w = Writer { out, len: 0 };
    w.put(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ")?;
    w.put(&accepted.accept)?;
    w.put(b"\r\n")?;
    if let Some(protocol) = accepted.protocol {
        w.put(b"Sec-WebSocket-Protocol: ")?;
        w.put(protocol)?;
        w.put(b"\r\n")?;
    }
    w.put(b"\r\n")?;
    Some(w.len)
}

/// Writes a bodyless refusal that closes the connection. A 426 carries
/// `Sec-WebSocket-Version: 13` (RFC 6455 section 4.4). Returns the length,
/// or `None` if `out` is too small.
pub fn write_refusal(error: UpgradeError, out: &mut [u8]) -> Option<usize> {
    let line: &[u8] = match error.status() {
        403 => b"HTTP/1.1 403 Forbidden\r\n",
        404 => b"HTTP/1.1 404 Not Found\r\n",
        405 => b"HTTP/1.1 405 Method Not Allowed\r\nAllow: GET\r\n",
        426 => b"HTTP/1.1 426 Upgrade Required\r\nSec-WebSocket-Version: 13\r\n",
        _ => b"HTTP/1.1 400 Bad Request\r\n",
    };
    let mut w = Writer { out, len: 0 };
    w.put(line)?;
    w.put(b"Content-Length: 0\r\nConnection: close\r\n\r\n")?;
    Some(w.len)
}

struct Writer<'a> {
    out: &'a mut [u8],
    len: usize,
}

impl Writer<'_> {
    fn put(&mut self, bytes: &[u8]) -> Option<()> {
        let end = self.len.checked_add(bytes.len())?;
        self.out.get_mut(self.len..end)?.copy_from_slice(bytes);
        self.len = end;
        Some(())
    }
}

/// The values of every field line called `name`.
fn values<'a>(parser: &'a RequestParser, name: &'a [u8]) -> impl Iterator<Item = &'a [u8]> + 'a {
    (0..parser.field_count()).filter_map(move |i| {
        let (found, value) = parser.field(i)?;
        found.eq_ignore_ascii_case(name).then_some(value)
    })
}

/// The value of the one field line called `name`; `None` if there is none or
/// more than one.
fn only<'a>(parser: &'a RequestParser, name: &'a [u8]) -> Option<&'a [u8]> {
    let mut found = values(parser, name);
    let first = found.next()?;
    found.next().is_none().then_some(first)
}

/// Some field line called `name` lists `token`, ASCII case ignored.
fn any_token(parser: &RequestParser, name: &[u8], token: &[u8]) -> bool {
    values(parser, name).any(|value| {
        value
            .split(|&b| b == b',')
            .any(|item| trim(item).eq_ignore_ascii_case(token))
    })
}

fn listed(list: &[&[u8]], value: &[u8]) -> bool {
    list.iter().any(|item| item.eq_ignore_ascii_case(value))
}

fn check_origin(parser: &RequestParser, policy: OriginPolicy<'_>) -> Result<(), UpgradeError> {
    let (list, absent_ok) = match policy {
        OriginPolicy::Any => return Ok(()),
        OriginPolicy::Listed(list) => (list, false),
        OriginPolicy::ListedOrAbsent(list) => (list, true),
    };
    let mut origins = values(parser, b"origin");
    match (origins.next(), origins.next()) {
        (None, _) if absent_ok => Ok(()),
        (Some(origin), None) if listed(list, origin) => Ok(()),
        _ => Err(UpgradeError::Origin),
    }
}

/// Picks the first server protocol that the client offered. Protocol names
/// are compared exactly (RFC 6455 section 4.1 and 11.5).
fn select_protocol<'p>(
    parser: &RequestParser,
    ours: &[&'p [u8]],
) -> Result<Option<&'p [u8]>, UpgradeError> {
    let mut offered = false;
    for value in values(parser, b"sec-websocket-protocol") {
        for item in value.split(|&b| b == b',') {
            let item = trim(item);
            if item.is_empty() || !item.iter().all(|&b| is_token(b)) {
                return Err(UpgradeError::Protocol);
            }
            offered = true;
        }
    }
    if ours.is_empty() {
        return Ok(None);
    }
    if !offered {
        return Err(UpgradeError::Protocol);
    }
    for &protocol in ours {
        if protocol.len() > MAX_PROTOCOL {
            continue;
        }
        let found = values(parser, b"sec-websocket-protocol").any(|value| {
            value
                .split(|&b| b == b',')
                .any(|item| trim(item) == protocol)
        });
        if found {
            return Ok(Some(protocol));
        }
    }
    Err(UpgradeError::Protocol)
}

/// 24 base64 characters with `==` at the end that decode to 16 bytes, the
/// last character carrying no stray bits (RFC 6455 section 4.2.1 item 5).
fn is_key(key: &[u8]) -> bool {
    let Some((body, pad)) = key.split_at_checked(22) else {
        return false;
    };
    if key.len() != 24 || pad != b"==" {
        return false;
    }
    let values_ok = body.iter().all(|&b| digest::base64_value(b).is_some());
    let last_ok = body
        .last()
        .and_then(|&b| digest::base64_value(b))
        .is_some_and(|v| v & 0x0F == 0);
    values_ok && last_ok
}

fn trim(bytes: &[u8]) -> &[u8] {
    let start = bytes
        .iter()
        .position(|&b| b != b' ' && b != b'\t')
        .unwrap_or(bytes.len());
    let stop = bytes
        .iter()
        .rposition(|&b| b != b' ' && b != b'\t')
        .map_or(start, |i| i + 1);
    bytes.get(start..stop).unwrap_or_default()
}

/// RFC 9110 tchar.
fn is_token(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&byte)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::http::server_parse::Progress;
    use crate::net::ws::frame::{Event, FrameReader};

    const RFC_HEAD: &[u8] = b"GET /chat HTTP/1.1\r\n\
Host: server.example.com\r\n\
Upgrade: websocket\r\n\
Connection: Upgrade\r\n\
Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\
Origin: http://example.com\r\n\
Sec-WebSocket-Protocol: chat, superchat\r\n\
Sec-WebSocket-Version: 13\r\n\r\n";

    const ORIGINS: &[&[u8]] = &[b"http://example.com"];
    const PROTOCOLS: &[&[u8]] = &[b"chat"];

    fn rfc_policy() -> Policy<'static> {
        Policy {
            path: b"/chat",
            hosts: &[b"server.example.com"],
            origins: OriginPolicy::Listed(ORIGINS),
            protocols: PROTOCOLS,
        }
    }

    fn open_policy() -> Policy<'static> {
        Policy {
            path: b"/chat",
            hosts: &[],
            origins: OriginPolicy::Any,
            protocols: &[],
        }
    }

    fn parse(head: &[u8]) -> (alloc_free::Boxed, Progress) {
        let mut parser = alloc_free::Boxed::new();
        let progress = parser.0.feed(head, &mut []);
        (parser, progress)
    }

    /// Keeps the 2 KiB parser off small test thread stacks.
    mod alloc_free {
        use crate::net::http::server_parse::RequestParser;
        pub struct Boxed(pub std::boxed::Box<RequestParser>);
        impl Boxed {
            pub fn new() -> Self {
                Self(std::boxed::Box::new(RequestParser::new()))
            }
        }
    }

    fn run(head: &[u8], policy: &Policy<'static>) -> Result<Accepted<'static>, UpgradeError> {
        let (parser, _) = parse(head);
        check(&parser.0, policy)
    }

    /// Replaces the first field line starting with `name` by `line`, or
    /// drops it when `line` is empty.
    fn with(name: &str, line: &str) -> std::vec::Vec<u8> {
        let text = core::str::from_utf8(RFC_HEAD).unwrap();
        let mut out = std::string::String::new();
        let mut done = false;
        for part in text.split_inclusive("\r\n") {
            if !done
                && part
                    .to_ascii_lowercase()
                    .starts_with(&name.to_ascii_lowercase())
            {
                done = true;
                if !line.is_empty() {
                    out.push_str(line);
                    out.push_str("\r\n");
                }
            } else {
                out.push_str(part);
            }
        }
        assert!(done, "{name}");
        out.into_bytes()
    }

    /// Adds `line` before the final empty line.
    fn plus(head: &[u8], line: &str) -> std::vec::Vec<u8> {
        let mut out = head[..head.len() - 2].to_vec();
        out.extend_from_slice(line.as_bytes());
        out.extend_from_slice(b"\r\n\r\n");
        out
    }

    #[test]
    fn rfc_handshake_vector() {
        let accepted = run(RFC_HEAD, &rfc_policy()).unwrap();
        assert_eq!(&accepted.accept, b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=");
        assert_eq!(accepted.protocol, Some(&b"chat"[..]));
        let mut out = [0u8; 256];
        let len = write_accept(&accepted, &mut out).unwrap();
        assert_eq!(
            &out[..len],
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\
Connection: Upgrade\r\nSec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\
Sec-WebSocket-Protocol: chat\r\n\r\n"
        );
        // Every shorter buffer is refused without a panic.
        for size in 0..len {
            assert_eq!(write_accept(&accepted, &mut out[..size]), None);
        }
    }

    #[test]
    fn response_without_protocol() {
        let accepted = run(RFC_HEAD, &open_policy()).unwrap();
        assert_eq!(accepted.protocol, None);
        let mut out = [0u8; 256];
        let len = write_accept(&accepted, &mut out).unwrap();
        assert!(!out[..len].windows(18).any(|w| w == b"WebSocket-Protocol"));
        assert!(!out[..len].windows(10).any(|w| w == b"Extensions"));
    }

    #[test]
    fn split_at_every_position() {
        for split in 0..=RFC_HEAD.len() {
            let mut parser = alloc_free::Boxed::new();
            let first = parser.0.feed(&RFC_HEAD[..split], &mut []);
            let second = parser.0.feed(&RFC_HEAD[first.consumed..], &mut []);
            assert_eq!(first.consumed + second.consumed, RFC_HEAD.len());
            assert!(check(&parser.0, &rfc_policy()).is_ok(), "split {split}");
        }
    }

    #[test]
    fn method_and_route() {
        let post = [b"POST".as_slice(), &RFC_HEAD[3..]].concat();
        assert_eq!(run(&post, &open_policy()), Err(UpgradeError::Method));
        let head = [b"HEAD".as_slice(), &RFC_HEAD[3..]].concat();
        assert_eq!(run(&head, &open_policy()), Err(UpgradeError::Method));
        let other = [b"GET /chats".as_slice(), &RFC_HEAD[9..]].concat();
        assert_eq!(run(&other, &open_policy()), Err(UpgradeError::Route));
        let prefix = [b"GET /cha".as_slice(), &RFC_HEAD[9..]].concat();
        assert_eq!(run(&prefix, &open_policy()), Err(UpgradeError::Route));
        let upper = [b"GET /Chat".as_slice(), &RFC_HEAD[9..]].concat();
        assert_eq!(run(&upper, &open_policy()), Err(UpgradeError::Route));
        let query = [b"GET /chat?room=1".as_slice(), &RFC_HEAD[9..]].concat();
        assert!(run(&query, &open_policy()).is_ok());
    }

    #[test]
    fn body_or_incomplete() {
        let length = plus(RFC_HEAD, "Content-Length: 1");
        let (parser, progress) = parse(&length);
        assert_eq!(progress.state, State::Body);
        assert_eq!(check(&parser.0, &open_policy()), Err(UpgradeError::Body));
        // A body that has fully arrived is refused too.
        let mut parser = alloc_free::Boxed::new();
        let input = [length.as_slice(), b"x"].concat();
        let head = parser.0.feed(&input, &mut []).consumed;
        let mut out = [0u8; 4];
        let body = parser.0.feed(&input[head..], &mut out);
        assert_eq!(body.state, State::Complete);
        assert_eq!(check(&parser.0, &open_policy()), Err(UpgradeError::Body));
        let chunked = plus(RFC_HEAD, "Transfer-Encoding: chunked");
        assert_eq!(run(&chunked, &open_policy()), Err(UpgradeError::Body));
        // Content-Length: 0 is no body.
        assert!(run(&plus(RFC_HEAD, "Content-Length: 0"), &open_policy()).is_ok());
        for cut in 0..RFC_HEAD.len() {
            assert_eq!(
                run(&RFC_HEAD[..cut], &open_policy()),
                Err(UpgradeError::NotComplete),
                "cut {cut}"
            );
        }
        // A parser failure is NotComplete too.
        assert_eq!(
            run(b"GET /chat HTTP/1.0\r\n\r\n", &open_policy()),
            Err(UpgradeError::NotComplete)
        );
    }

    #[test]
    fn upgrade_and_connection_tokens() {
        let p = open_policy();
        assert_eq!(run(&with("Upgrade:", ""), &p), Err(UpgradeError::Upgrade));
        assert_eq!(
            run(&with("Upgrade:", "Upgrade: h2c"), &p),
            Err(UpgradeError::Upgrade)
        );
        assert_eq!(
            run(&with("Upgrade:", "Upgrade: websockets"), &p),
            Err(UpgradeError::Upgrade)
        );
        assert!(run(&with("Upgrade:", "Upgrade: WebSocket"), &p).is_ok());
        assert!(run(&with("Upgrade:", "Upgrade: h2c, websocket"), &p).is_ok());
        assert_eq!(
            run(&with("Connection:", ""), &p),
            Err(UpgradeError::Connection)
        );
        assert_eq!(
            run(&with("Connection:", "Connection: keep-alive"), &p),
            Err(UpgradeError::Connection)
        );
        assert!(run(&with("Connection:", "Connection: keep-alive, Upgrade"), &p).is_ok());
        assert!(run(&with("Connection:", "Connection: upgrade"), &p).is_ok());
        // Firefox splits it over two lines in some proxies.
        let two = plus(
            &with("Connection:", "Connection: keep-alive"),
            "Connection: Upgrade",
        );
        assert!(run(&two, &p).is_ok());
    }

    #[test]
    fn version() {
        let p = open_policy();
        let v = "Sec-WebSocket-Version:";
        for bad in [
            "",
            "Sec-WebSocket-Version: 8",
            "Sec-WebSocket-Version: 12",
            "Sec-WebSocket-Version: 14",
            "Sec-WebSocket-Version: 13, 8",
            "Sec-WebSocket-Version: 013",
            "Sec-WebSocket-Version:",
        ] {
            assert_eq!(run(&with(v, bad), &p), Err(UpgradeError::Version), "{bad}");
        }
        assert_eq!(
            run(&plus(RFC_HEAD, "Sec-WebSocket-Version: 13"), &p),
            Err(UpgradeError::Version)
        );
        assert!(run(&with(v, "Sec-WebSocket-Version:  13 "), &p).is_ok());
        let mut out = [0u8; 128];
        let len = write_refusal(UpgradeError::Version, &mut out).unwrap();
        assert_eq!(
            &out[..len],
            b"HTTP/1.1 426 Upgrade Required\r\nSec-WebSocket-Version: 13\r\n\
Content-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn key() {
        let p = open_policy();
        let k = "Sec-WebSocket-Key:";
        for bad in [
            "",
            "Sec-WebSocket-Key:",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ=",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ===",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZR==",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZ===",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25j-Q==",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQAA",
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==, dGhlIHNhbXBsZSBub25jZQ==",
        ] {
            assert_eq!(run(&with(k, bad), &p), Err(UpgradeError::Key), "{bad}");
        }
        assert_eq!(
            run(
                &plus(RFC_HEAD, "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ=="),
                &p
            ),
            Err(UpgradeError::Key)
        );
        assert!(run(&with(k, "Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA=="), &p).is_ok());
        assert!(run(&with(k, "Sec-WebSocket-Key: ////////////////////+w=="), &p).is_ok());
    }

    #[test]
    fn host_policy() {
        let mut p = rfc_policy();
        assert!(run(&with("Host:", "Host: SERVER.example.com"), &p).is_ok());
        assert_eq!(
            run(&with("Host:", "Host: evil.example"), &p),
            Err(UpgradeError::Host)
        );
        assert_eq!(
            run(&with("Host:", "Host: server.example.com:80"), &p),
            Err(UpgradeError::Host)
        );
        p.hosts = &[b"192.168.4.1", b"192.168.4.1:8080"];
        assert!(run(&with("Host:", "Host: 192.168.4.1:8080"), &p).is_ok());
        p.hosts = &[];
        assert!(run(&with("Host:", "Host: anything.local"), &p).is_ok());
    }

    #[test]
    fn origin_policy() {
        let mut p = rfc_policy();
        let o = "Origin:";
        assert!(run(&with(o, "Origin: HTTP://EXAMPLE.COM"), &p).is_ok());
        assert_eq!(
            run(&with(o, "Origin: http://evil.com"), &p),
            Err(UpgradeError::Origin)
        );
        assert_eq!(run(&with(o, "Origin: null"), &p), Err(UpgradeError::Origin));
        assert_eq!(run(&with(o, ""), &p), Err(UpgradeError::Origin));
        assert_eq!(
            run(&plus(RFC_HEAD, "Origin: http://example.com"), &p),
            Err(UpgradeError::Origin)
        );
        p.origins = OriginPolicy::ListedOrAbsent(ORIGINS);
        assert!(run(&with(o, ""), &p).is_ok());
        assert_eq!(
            run(&with(o, "Origin: http://evil.com"), &p),
            Err(UpgradeError::Origin)
        );
        p.origins = OriginPolicy::Any;
        assert!(run(&with(o, "Origin: http://evil.com"), &p).is_ok());
        assert!(run(&with(o, ""), &p).is_ok());
    }

    #[test]
    fn protocol_selection() {
        let s = "Sec-WebSocket-Protocol:";
        let mut p = rfc_policy();
        p.protocols = &[b"superchat", b"chat"];
        assert_eq!(run(RFC_HEAD, &p).unwrap().protocol, Some(&b"superchat"[..]));
        p.protocols = &[b"v2", b"chat"];
        assert_eq!(run(RFC_HEAD, &p).unwrap().protocol, Some(&b"chat"[..]));
        // Case matters for protocol names.
        p.protocols = &[b"Chat"];
        assert_eq!(run(RFC_HEAD, &p), Err(UpgradeError::Protocol));
        p.protocols = &[b"chat"];
        assert_eq!(run(&with(s, ""), &p), Err(UpgradeError::Protocol));
        // Two field lines combine.
        let two = plus(
            &with(s, "Sec-WebSocket-Protocol: v1"),
            "Sec-WebSocket-Protocol: chat",
        );
        assert_eq!(run(&two, &p).unwrap().protocol, Some(&b"chat"[..]));
        for bad in [
            "Sec-WebSocket-Protocol: chat,",
            "Sec-WebSocket-Protocol: ,chat",
            "Sec-WebSocket-Protocol: ch at",
            "Sec-WebSocket-Protocol: \"chat\"",
            "Sec-WebSocket-Protocol:",
        ] {
            assert_eq!(run(&with(s, bad), &p), Err(UpgradeError::Protocol), "{bad}");
            assert_eq!(
                run(&with(s, bad), &open_policy()),
                Err(UpgradeError::Protocol),
                "{bad}"
            );
        }
        // Server speaks none: offer ignored, nothing selected.
        assert_eq!(run(RFC_HEAD, &open_policy()).unwrap().protocol, None);
        assert_eq!(run(&with(s, ""), &open_policy()).unwrap().protocol, None);
    }

    #[test]
    fn unsupported_options_are_not_selected() {
        let head = plus(
            RFC_HEAD,
            "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits",
        );
        let accepted = run(&head, &rfc_policy()).unwrap();
        let mut out = [0u8; 256];
        let len = write_accept(&accepted, &mut out).unwrap();
        assert!(!out[..len].windows(10).any(|w| w == b"Extensions"));
        assert!(!out[..len].windows(7).any(|w| w == b"deflate"));
    }

    #[test]
    fn leftover_frame_bytes() {
        // A masked text frame "Hi" right behind the head, in the same read.
        let frame = [0x81, 0x82, 1, 2, 3, 4, b'H' ^ 1, b'i' ^ 2];
        let input = [RFC_HEAD, &frame].concat();
        for split in 0..=input.len() {
            let mut parser = alloc_free::Boxed::new();
            let mut rest = std::vec::Vec::new();
            let first = parser.0.feed(&input[..split], &mut []);
            rest.extend_from_slice(&input[first.consumed..split]);
            let mut left = rest.clone();
            left.extend_from_slice(&input[split..]);
            let second = parser.0.feed(&left, &mut []);
            assert_eq!(
                first.consumed + second.consumed,
                RFC_HEAD.len(),
                "split {split}"
            );
            assert!(check(&parser.0, &rfc_policy()).is_ok());
            let leftover = &left[second.consumed..];
            assert_eq!(leftover, &frame);
            // Never a second request on this connection.
            let mut reader = FrameReader::new();
            let mut message = [0u8; 16];
            let step = reader.read(&mut message, leftover);
            assert_eq!(step.consumed, frame.len());
            assert_eq!(step.result, Ok(Some(Event::Text(b"Hi"))));
        }
    }

    #[test]
    fn refusal_statuses() {
        let mut out = [0u8; 128];
        let cases = [
            (UpgradeError::Route, &b"HTTP/1.1 404 Not Found\r\n"[..]),
            (
                UpgradeError::Method,
                b"HTTP/1.1 405 Method Not Allowed\r\nAllow: GET\r\n",
            ),
            (UpgradeError::Origin, b"HTTP/1.1 403 Forbidden\r\n"),
            (UpgradeError::Host, b"HTTP/1.1 403 Forbidden\r\n"),
            (UpgradeError::Key, b"HTTP/1.1 400 Bad Request\r\n"),
            (UpgradeError::Body, b"HTTP/1.1 400 Bad Request\r\n"),
        ];
        for (error, line) in cases {
            let len = write_refusal(error, &mut out).unwrap();
            assert!(out[..len].starts_with(line), "{error:?}");
            assert!(out[..len].ends_with(b"Content-Length: 0\r\nConnection: close\r\n\r\n"));
            for size in 0..len {
                assert_eq!(write_refusal(error, &mut out[..size]), None);
            }
        }
    }
}
