// SPDX-License-Identifier: Apache-2.0
//! Response heads and output accounting for the app HTTP server. Plan row
//! N66.
//!
//! V1 has no HTTP server, so there is no V1 contract. The rules come from
//! "HTTP server" and the HTTP limits in `docs/network-design.md` and from
//! RFC 9110 and RFC 9112. The request side is [`super::server_parse`].
//!
//! [`Reply::write_head`] writes a status line and header section into a
//! caller buffer. [`Output`] then counts what goes on the wire, so the
//! connection never sends more or fewer body bytes than the head declares.
//! The module holds no socket and no body. Caller duties:
//!
//! 1. Send the head. A transmit ring can take less than offered: report
//!    each accepted part with [`Output::head_sent`] and send the rest later,
//!    from offset [`Output::head_offset`].
//! 2. Offer each app write to [`Output::write`] with the free ring space.
//!    Copy [`Written::send`] bytes to the ring and tell the app that
//!    [`Written::taken`] bytes were consumed. A write that would pass the
//!    declared length is refused whole and counts nothing.
//! 3. Call [`Output::finish`] when the app is done. [`End::Close`] means
//!    close the connection after the bytes drain; [`End::KeepAlive`] means
//!    the next request may be parsed. A body shorter than declared gives
//!    [`OutputError::Short`]: the framing is broken and the caller must
//!    abort the connection, never reuse it.
//!
//! Rules:
//!
//! - Status codes 200 to 599 only. 1xx are interim responses and 101 is the
//!   WebSocket upgrade; neither goes through this module.
//! - Content-Length is always generated, from the body. The caller cannot
//!   name Content-Length, Transfer-Encoding, Connection, Keep-Alive,
//!   Proxy-Connection, TE, Trailer, Upgrade or Content-Type; Content-Type
//!   has its own field so it appears at most once. Nothing is chunked.
//! - 204 and 304 carry no body and no Content-Length (RFC 9110 8.6, 15.4.5).
//!   205 carries no body and `Content-Length: 0` (RFC 9110 15.3.6).
//! - A reply to HEAD declares the length a GET would get, but no body byte
//!   goes on the wire (RFC 9110 9.3.2). The app writes no body: for HEAD
//!   [`Output::body_left`] starts at 0, so [`Output::finish`] succeeds right
//!   after the head, a zero-byte write is accepted and any non-empty write is
//!   refused with [`OutputError::TooLong`] and counts nothing. A handler that
//!   shares code with GET must skip its body writes for HEAD.
//! - The connection closes after the reply unless the caller asks for
//!   keep-alive and the request did not ask to close. Closing replies carry
//!   `Connection: close`; kept connections carry no Connection header,
//!   persistence being the HTTP/1.1 default.
//! - Bytes bodies are one-shot replies, at most [`MAX_ONE_SHOT`] bytes.
//!   Larger bodies declare their length and stream through [`Output`].

use super::server_parse::Method;

/// Largest response head in bytes. Callers may pass a smaller buffer.
pub const MAX_HEAD: usize = 1024;
/// Largest body given as bytes in one call.
pub const MAX_ONE_SHOT: usize = 1024;
/// Most caller header lines.
pub const MAX_HEADERS: usize = 16;
/// Longest caller header name in bytes.
pub const MAX_NAME: usize = 64;
/// Longest caller header value or Content-Type in bytes.
pub const MAX_VALUE: usize = 256;

/// Header names the caller may not send, in lower case.
const RESERVED: [&str; 9] = [
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "upgrade",
    "content-type",
];

/// The response body as the head declares it.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Body<'a> {
    /// No body: `Content-Length: 0` where a length is sent.
    None,
    /// The whole body, at most [`MAX_ONE_SHOT`] bytes.
    Bytes(&'a [u8]),
    /// A streamed body of exactly this many bytes, counted by [`Output`].
    Declared(u32),
}

impl Body<'_> {
    fn length(&self) -> u32 {
        match *self {
            Self::None => 0,
            // Checked against MAX_ONE_SHOT first.
            Self::Bytes(bytes) => bytes.len() as u32,
            Self::Declared(length) => length,
        }
    }
}

/// Why a reply was refused. The checks run in field order: status, body,
/// Content-Type, headers, then the size of the head.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ReplyError {
    /// Not 200 to 599.
    Status,
    /// A non-empty body on 204, 205 or 304.
    BodyNotAllowed,
    /// A bytes body longer than [`MAX_ONE_SHOT`].
    BodyTooLarge,
    /// More than [`MAX_HEADERS`] caller headers.
    TooManyHeaders,
    /// A name that is empty, longer than [`MAX_NAME`] or not a token.
    HeaderName,
    /// A name this module generates or refuses, see the module comment.
    ReservedHeader,
    /// A value or Content-Type longer than [`MAX_VALUE`], with CR, LF or
    /// another control character, non-ASCII, or white space at either end.
    HeaderValue,
    /// The head does not fit the buffer or [`MAX_HEAD`].
    TooLong,
}

/// One response to write.
#[derive(Copy, Clone, Debug)]
pub struct Reply<'a> {
    pub status: u16,
    /// Method of the request being answered.
    pub method: Method,
    pub content_type: Option<&'a str>,
    /// Name and value of each caller header, in sending order.
    pub headers: &'a [(&'a str, &'a str)],
    pub body: Body<'a>,
    /// The app asks to keep the connection open.
    pub keep_alive: bool,
    /// The request asked to close (`server_parse` `wants_close`).
    pub request_close: bool,
}

impl<'a> Reply<'a> {
    /// Check every field without writing.
    pub fn check(&self) -> Result<(), ReplyError> {
        if !(200..=599).contains(&self.status) {
            return Err(ReplyError::Status);
        }
        if let Body::Bytes(bytes) = self.body {
            if bytes.len() > MAX_ONE_SHOT {
                return Err(ReplyError::BodyTooLarge);
            }
        }
        if self.bodyless() && self.body.length() != 0 {
            return Err(ReplyError::BodyNotAllowed);
        }
        if let Some(value) = self.content_type {
            check_value(value)?;
        }
        if self.headers.len() > MAX_HEADERS {
            return Err(ReplyError::TooManyHeaders);
        }
        for (name, value) in self.headers {
            check_name(name)?;
            check_value(value)?;
        }
        Ok(())
    }

    /// Check the reply and write its head, blank line included, to the
    /// start of `out`. Returns the head length and the [`Output`] that counts
    /// the rest. On an error `out` may hold part of a head and must not be
    /// sent.
    pub fn write_head(&self, out: &mut [u8]) -> Result<(usize, Output), ReplyError> {
        self.check()?;
        let limit = out.len().min(MAX_HEAD);
        let mut w = Writer {
            out: &mut out[..limit],
            length: 0,
        };
        w.put(b"HTTP/1.1 ")?;
        w.number(u32::from(self.status))?;
        w.put(b" ")?;
        w.put(reason(self.status).as_bytes())?;
        w.put(b"\r\n")?;
        if let Some(value) = self.content_type {
            w.put(b"Content-Type: ")?;
            w.put(value.as_bytes())?;
            w.put(b"\r\n")?;
        }
        for (name, value) in self.headers {
            w.put(name.as_bytes())?;
            w.put(b": ")?;
            w.put(value.as_bytes())?;
            w.put(b"\r\n")?;
        }
        if !matches!(self.status, 204 | 304) {
            w.put(b"Content-Length: ")?;
            w.number(self.body.length())?;
            w.put(b"\r\n")?;
        }
        let close = self.closes();
        if close {
            w.put(b"Connection: close\r\n")?;
        }
        w.put(b"\r\n")?;
        let output = Output {
            head_left: w.length,
            head_length: w.length,
            // HEAD declares the GET length but carries no body bytes.
            body_left: if self.method == Method::Head {
                0
            } else {
                self.body.length()
            },
            close,
        };
        Ok((w.length, output))
    }

    /// The body bytes to send after the head: the bytes body, or nothing for
    /// HEAD, bodyless statuses and streamed bodies.
    pub fn one_shot(&self) -> &'a [u8] {
        match self.body {
            Body::Bytes(bytes) if self.method != Method::Head => bytes,
            _ => &[],
        }
    }

    fn bodyless(&self) -> bool {
        matches!(self.status, 204 | 205 | 304)
    }

    fn closes(&self) -> bool {
        !self.keep_alive || self.request_close
    }
}

/// Reason phrase for a status. RFC 9112 4 allows it to be empty.
fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        201 => "Created",
        202 => "Accepted",
        204 => "No Content",
        205 => "Reset Content",
        206 => "Partial Content",
        301 => "Moved Permanently",
        302 => "Found",
        303 => "See Other",
        304 => "Not Modified",
        307 => "Temporary Redirect",
        308 => "Permanent Redirect",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        409 => "Conflict",
        411 => "Length Required",
        413 => "Content Too Large",
        414 => "URI Too Long",
        415 => "Unsupported Media Type",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        505 => "HTTP Version Not Supported",
        _ => "",
    }
}

/// A token character, RFC 9110 5.6.2.
fn is_tchar(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
}

fn check_name(name: &str) -> Result<(), ReplyError> {
    if name.is_empty() || name.len() > MAX_NAME || !name.bytes().all(is_tchar) {
        return Err(ReplyError::HeaderName);
    }
    if RESERVED.iter().any(|r| name.eq_ignore_ascii_case(r)) {
        return Err(ReplyError::ReservedHeader);
    }
    Ok(())
}

/// Visible ASCII with single spaces or tabs inside. An empty value is allowed.
fn check_value(value: &str) -> Result<(), ReplyError> {
    let bytes = value.as_bytes();
    let inner = |b: &u8| b.is_ascii_graphic() || *b == b' ' || *b == b'\t';
    let blank = |b: Option<&u8>| matches!(b, Some(b' ' | b'\t'));
    if bytes.len() > MAX_VALUE
        || !bytes.iter().all(inner)
        || blank(bytes.first())
        || blank(bytes.last())
    {
        return Err(ReplyError::HeaderValue);
    }
    Ok(())
}

struct Writer<'o> {
    out: &'o mut [u8],
    length: usize,
}

impl Writer<'_> {
    fn put(&mut self, bytes: &[u8]) -> Result<(), ReplyError> {
        let end = self.length + bytes.len();
        let room = self
            .out
            .get_mut(self.length..end)
            .ok_or(ReplyError::TooLong)?;
        room.copy_from_slice(bytes);
        self.length = end;
        Ok(())
    }

    fn number(&mut self, mut value: u32) -> Result<(), ReplyError> {
        let mut digits = [0u8; 10];
        let mut start = digits.len();
        loop {
            start -= 1;
            digits[start] = b'0' + (value % 10) as u8;
            value /= 10;
            if value == 0 {
                break;
            }
        }
        self.put(&digits[start..])
    }
}

/// Why output accounting refused a step. Nothing was counted.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum OutputError {
    /// [`Output::head_sent`] reported more bytes than the head has left.
    HeadOverflow,
    /// A body write before the whole head was sent.
    HeadPending,
    /// A write would pass the declared body length.
    TooLong,
    /// Finished before the head or the declared body was sent. Abort the
    /// connection.
    Short,
    /// A step after [`Output::finish`] succeeded.
    Finished,
}

/// What [`Output::write`] did with one app write.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Written {
    /// Bytes consumed from the app, counted against the declared length.
    pub taken: usize,
    /// Of those, the bytes to copy to the transmit ring. Always `taken`.
    pub send: usize,
}

/// How the connection continues after a finished reply.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum End {
    /// Close after the sent bytes drain.
    Close,
    /// Parse the next request on this connection.
    KeepAlive,
}

/// Counts head and body bytes of one reply.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Output {
    head_length: usize,
    head_left: usize,
    body_left: u32,
    close: bool,
}

impl Output {
    /// Zero bytes, for storage that nobody reads.
    pub(super) const VACANT: Self = Self {
        head_length: 0,
        head_left: 0,
        body_left: 0,
        close: false,
    };

    /// Head bytes still to send.
    pub const fn head_left(&self) -> usize {
        self.head_left
    }

    /// Offset in the head buffer of the next head byte to send.
    pub const fn head_offset(&self) -> usize {
        self.head_length - self.head_left
    }

    /// Body bytes the app must still write. 0 from the start for HEAD.
    pub const fn body_left(&self) -> u32 {
        self.body_left
    }

    /// Record that the transmit ring took `length` head bytes, 0 included.
    pub fn head_sent(&mut self, length: usize) -> Result<(), OutputError> {
        if self.is_finished() {
            return Err(OutputError::Finished);
        }
        if length > self.head_left {
            return Err(OutputError::HeadOverflow);
        }
        self.head_left -= length;
        Ok(())
    }

    /// Count one app write of `offered` bytes when the transmit ring has
    /// `room` bytes free. A write that would pass the declared length is
    /// refused whole. With too little room only part is taken; the app
    /// keeps the rest for the next writable event. A zero-byte write takes
    /// nothing. For HEAD every non-empty write is [`OutputError::TooLong`].
    pub fn write(&mut self, offered: usize, room: usize) -> Result<Written, OutputError> {
        if self.is_finished() {
            return Err(OutputError::Finished);
        }
        if self.head_left != 0 {
            return Err(OutputError::HeadPending);
        }
        if offered > self.body_left as usize {
            return Err(OutputError::TooLong);
        }
        let taken = offered.min(room);
        // taken <= body_left, which is a u32.
        self.body_left -= taken as u32;
        Ok(Written { taken, send: taken })
    }

    /// End the reply. A short head or body gives [`OutputError::Short`] and
    /// the caller must abort the connection. On success later steps give
    /// [`OutputError::Finished`].
    pub fn finish(&mut self) -> Result<End, OutputError> {
        if self.is_finished() {
            return Err(OutputError::Finished);
        }
        if self.head_left != 0 || self.body_left != 0 {
            return Err(OutputError::Short);
        }
        self.head_length = usize::MAX;
        Ok(if self.close {
            End::Close
        } else {
            End::KeepAlive
        })
    }

    fn is_finished(&self) -> bool {
        self.head_length == usize::MAX
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reply(status: u16, body: Body<'static>) -> Reply<'static> {
        Reply {
            status,
            method: Method::Get,
            content_type: None,
            headers: &[],
            body,
            keep_alive: false,
            request_close: false,
        }
    }

    fn head(r: &Reply) -> Result<(Vec<u8>, Output), ReplyError> {
        let mut out = [0u8; MAX_HEAD];
        r.write_head(&mut out).map(|(n, o)| (out[..n].to_vec(), o))
    }

    fn text(r: &Reply) -> String {
        String::from_utf8(head(r).unwrap().0).unwrap()
    }

    #[test]
    fn design_example_reply() {
        let r = Reply {
            content_type: Some("text/plain"),
            ..reply(200, Body::Bytes(b"Hello from Tufty"))
        };
        assert_eq!(
            text(&r),
            "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\
             Content-Length: 16\r\nConnection: close\r\n\r\n"
        );
        assert_eq!(r.one_shot(), b"Hello from Tufty");
        assert_eq!(
            text(&reply(404, Body::Bytes(b"Missing"))),
            "HTTP/1.1 404 Not Found\r\nContent-Length: 7\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn status_bounds() {
        for s in [0, 100, 101, 199, 600, 999, u16::MAX] {
            assert_eq!(reply(s, Body::None).check(), Err(ReplyError::Status), "{s}");
        }
        for s in [200, 299, 418, 599] {
            assert_eq!(reply(s, Body::None).check(), Ok(()), "{s}");
        }
        assert_eq!(
            text(&reply(299, Body::None)),
            "HTTP/1.1 299 \r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }

    #[test]
    fn bodyless_statuses() {
        for s in [204, 205, 304] {
            assert_eq!(
                reply(s, Body::Bytes(b"x")).check(),
                Err(ReplyError::BodyNotAllowed)
            );
            assert_eq!(
                reply(s, Body::Declared(1)).check(),
                Err(ReplyError::BodyNotAllowed)
            );
            assert_eq!(reply(s, Body::Bytes(b"")).check(), Ok(()));
            assert_eq!(reply(s, Body::Declared(0)).check(), Ok(()));
        }
        assert_eq!(
            text(&reply(204, Body::None)),
            "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"
        );
        assert_eq!(
            text(&reply(304, Body::None)),
            "HTTP/1.1 304 Not Modified\r\nConnection: close\r\n\r\n"
        );
        assert_eq!(
            text(&reply(205, Body::None)),
            "HTTP/1.1 205 Reset Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }

    fn head_reply(body: Body<'static>, keep: bool) -> Reply<'static> {
        Reply {
            method: Method::Head,
            keep_alive: keep,
            ..reply(200, body)
        }
    }

    #[test]
    fn head_declares_get_length() {
        for (body, cl) in [
            (Body::Bytes(b"abc"), "Content-Length: 3\r\n"),
            (Body::Declared(10), "Content-Length: 10\r\n"),
            (Body::None, "Content-Length: 0\r\n"),
        ] {
            let (h, o) = head(&head_reply(body, false)).unwrap();
            let get = head(&Reply {
                method: Method::Get,
                ..head_reply(body, false)
            })
            .unwrap()
            .0;
            assert_eq!(h, get);
            assert!(String::from_utf8(h).unwrap().contains(cl));
            assert_eq!(o.body_left(), 0);
            assert_eq!(head_reply(body, false).one_shot(), b"");
        }
    }

    /// Review finding on #128: HEAD with a bytes body used to finish Short.
    #[test]
    fn head_finishes_after_head_only() {
        for body in [Body::Bytes(b"abc"), Body::Declared(10), Body::None] {
            for (keep, end) in [(true, End::KeepAlive), (false, End::Close)] {
                let r = head_reply(body, keep);
                // Direct finish after the head.
                let (n, mut o) = head(&r).map(|(h, o)| (h.len(), o)).unwrap();
                o.head_sent(n).unwrap();
                assert_eq!(o.finish(), Ok(end));
                // The one-shot caller sequence, head in two parts.
                let (n, mut o) = head(&r).map(|(h, o)| (h.len(), o)).unwrap();
                o.head_sent(5).unwrap();
                assert_eq!(o.finish(), Err(OutputError::Short));
                o.head_sent(n - 5).unwrap();
                let shot = r.one_shot().len();
                assert_eq!(o.write(shot, 100), Ok(Written { taken: 0, send: 0 }));
                assert_eq!(o.finish(), Ok(end));
            }
        }
    }

    #[test]
    fn head_refuses_body_writes() {
        for body in [Body::Bytes(b"abc"), Body::Declared(5)] {
            let r = head_reply(body, true);
            let (n, mut o) = head(&r).map(|(h, o)| (h.len(), o)).unwrap();
            o.head_sent(n).unwrap();
            assert_eq!(o.write(1, 100), Err(OutputError::TooLong));
            assert_eq!(o.write(3, 0), Err(OutputError::TooLong));
            assert_eq!(o.write(0, 100), Ok(Written { taken: 0, send: 0 }));
            assert_eq!(o.finish(), Ok(End::KeepAlive));
        }
    }

    #[test]
    fn get_short_unchanged() {
        for body in [Body::Bytes(b"abc"), Body::Declared(3)] {
            let r = Reply {
                keep_alive: true,
                ..reply(200, body)
            };
            let (n, mut o) = head(&r).map(|(h, o)| (h.len(), o)).unwrap();
            o.head_sent(n).unwrap();
            assert_eq!(o.body_left(), 3);
            assert_eq!(o.finish(), Err(OutputError::Short));
            assert_eq!(o.write(2, 100), Ok(Written { taken: 2, send: 2 }));
            assert_eq!(o.finish(), Err(OutputError::Short));
            assert_eq!(o.write(1, 100), Ok(Written { taken: 1, send: 1 }));
            assert_eq!(o.finish(), Ok(End::KeepAlive));
        }
    }

    #[test]
    fn one_shot_bounds() {
        static BIG: [u8; MAX_ONE_SHOT + 1] = [b'a'; MAX_ONE_SHOT + 1];
        assert_eq!(
            reply(200, Body::Bytes(&BIG[..MAX_ONE_SHOT - 1])).check(),
            Ok(())
        );
        let (h, _) = head(&reply(200, Body::Bytes(&BIG[..MAX_ONE_SHOT]))).unwrap();
        assert!(
            String::from_utf8(h)
                .unwrap()
                .contains("Content-Length: 1024\r\n")
        );
        assert_eq!(
            reply(200, Body::Bytes(&BIG)).check(),
            Err(ReplyError::BodyTooLarge)
        );
    }

    #[test]
    fn declared_lengths_to_u32_max() {
        for n in [0u32, 1, 65_536, u32::MAX] {
            let (h, o) = head(&reply(200, Body::Declared(n))).unwrap();
            let want = format!("Content-Length: {n}\r\n");
            assert!(String::from_utf8(h).unwrap().contains(&want));
            assert_eq!(o.body_left(), n);
        }
    }

    #[test]
    fn keep_alive_only_when_both_agree() {
        let cases = [
            (false, false, true),
            (false, true, true),
            (true, true, true),
            (true, false, false),
        ];
        for (keep, req_close, closes) in cases {
            let r = Reply {
                keep_alive: keep,
                request_close: req_close,
                ..reply(200, Body::None)
            };
            let (h, mut o) = head(&r).unwrap();
            let h = String::from_utf8(h).unwrap();
            assert_eq!(h.contains("Connection: close\r\n"), closes);
            assert_eq!(h.matches("Connection").count(), usize::from(closes));
            o.head_sent(h.len()).unwrap();
            let end = if closes { End::Close } else { End::KeepAlive };
            assert_eq!(o.finish(), Ok(end));
        }
    }

    #[test]
    fn content_type_and_headers() {
        let r = Reply {
            content_type: Some("text/html; charset=utf-8"),
            headers: &[("Cache-Control", "no-store"), ("X-A", "")],
            ..reply(200, Body::None)
        };
        assert_eq!(
            text(&r),
            "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\
             Cache-Control: no-store\r\nX-A: \r\nContent-Length: 0\r\n\
             Connection: close\r\n\r\n"
        );
    }

    #[test]
    fn reserved_names_in_any_case() {
        for name in RESERVED {
            for n in [name.to_string(), name.to_ascii_uppercase()] {
                let hs = [(n.as_str(), "1")];
                let r = Reply {
                    headers: &hs,
                    ..reply(200, Body::None)
                };
                assert_eq!(r.check(), Err(ReplyError::ReservedHeader), "{n}");
            }
        }
        // Date, Server, Location are fine.
        let r = Reply {
            headers: &[("Location", "/x"), ("Server", "t")],
            ..reply(302, Body::None)
        };
        assert_eq!(r.check(), Ok(()));
    }

    #[test]
    fn injection_rejected() {
        let values = [
            "a\r\nSet-Cookie: x",
            "a\rb",
            "a\nb",
            "a\0b",
            "a\x7fb",
            " a",
            "a ",
            "\ta",
            "é",
        ];
        for v in values {
            let hs = [("X-A", v)];
            let r = Reply {
                headers: &hs,
                ..reply(200, Body::None)
            };
            assert_eq!(r.check(), Err(ReplyError::HeaderValue), "{v:?}");
            let r = Reply {
                content_type: Some(v),
                ..reply(200, Body::None)
            };
            assert_eq!(r.check(), Err(ReplyError::HeaderValue), "{v:?}");
        }
        for n in ["", "X A", "X:A", "X\r\nA", "X\nA", "é", "(x)"] {
            let hs = [(n, "v")];
            let r = Reply {
                headers: &hs,
                ..reply(200, Body::None)
            };
            assert_eq!(r.check(), Err(ReplyError::HeaderName), "{n:?}");
        }
        let r = Reply {
            headers: &[("X-A", "a\tb c")],
            ..reply(200, Body::None)
        };
        assert_eq!(r.check(), Ok(()));
    }

    #[test]
    fn name_value_count_bounds() {
        let name = "n".repeat(MAX_NAME);
        let long = "n".repeat(MAX_NAME + 1);
        let value = "v".repeat(MAX_VALUE);
        let over = "v".repeat(MAX_VALUE + 1);
        let check = |n: &str, v: &str| {
            let hs = [(n, v)];
            Reply {
                headers: &hs,
                ..reply(200, Body::None)
            }
            .check()
        };
        assert_eq!(check(&name, &value), Ok(()));
        assert_eq!(check(&long, "v"), Err(ReplyError::HeaderName));
        assert_eq!(check("n", &over), Err(ReplyError::HeaderValue));
        let ct = |v: &str| {
            Reply {
                content_type: Some(v),
                ..reply(200, Body::None)
            }
            .check()
        };
        assert_eq!(ct(&value), Ok(()));
        assert_eq!(ct(&over), Err(ReplyError::HeaderValue));
        let hs = [("A", "b"); MAX_HEADERS + 1];
        for (n, want) in [
            (MAX_HEADERS - 1, Ok(())),
            (MAX_HEADERS, Ok(())),
            (MAX_HEADERS + 1, Err(ReplyError::TooManyHeaders)),
        ] {
            let r = Reply {
                headers: &hs[..n],
                ..reply(200, Body::None)
            };
            assert_eq!(r.check(), want, "{n}");
        }
    }

    #[test]
    fn head_size_limit_and_buffer() {
        let r = reply(200, Body::None);
        let full = text(&r).len();
        let mut out = vec![0u8; full];
        assert!(r.write_head(&mut out).is_ok());
        assert_eq!(
            r.write_head(&mut out[..full - 1]).map(|x| x.0),
            Err(ReplyError::TooLong)
        );
        // Find a value that lands the head exactly on MAX_HEAD.
        let v = "v".repeat(MAX_VALUE);
        let hs = [("X-Aaaaa", v.as_str()); 3];
        let base = Reply {
            headers: &hs,
            ..reply(200, Body::None)
        };
        let at = text(&base).len();
        assert!(at < MAX_HEAD);
        let pad = MAX_HEAD - at - "X: \r\n".len();
        let p = "p".repeat(pad);
        let hs5 = [hs[0], hs[1], hs[2], ("X", p.as_str())];
        let mut big = vec![0u8; 4 * MAX_HEAD];
        let exact = Reply {
            headers: &hs5,
            ..base
        };
        assert_eq!(exact.write_head(&mut big).unwrap().0, MAX_HEAD);
        let p1 = "p".repeat(pad + 1);
        let hs6 = [hs[0], hs[1], hs[2], ("X", p1.as_str())];
        let over = Reply {
            headers: &hs6,
            ..base
        };
        assert_eq!(
            over.write_head(&mut big).map(|x| x.0),
            Err(ReplyError::TooLong)
        );
    }

    #[test]
    fn partial_head_writes() {
        let (h, mut o) = head(&reply(200, Body::Declared(4))).unwrap();
        let n = h.len();
        assert_eq!(o.write(0, 10), Err(OutputError::HeadPending));
        o.head_sent(0).unwrap();
        o.head_sent(3).unwrap();
        assert_eq!(o.head_offset(), 3);
        assert_eq!(o.head_sent(n - 2), Err(OutputError::HeadOverflow));
        assert_eq!(o.head_left(), n - 3);
        assert_eq!(o.write(1, 10), Err(OutputError::HeadPending));
        assert_eq!(o.finish(), Err(OutputError::Short));
        o.head_sent(n - 3).unwrap();
        assert_eq!(o.head_offset(), n);
        assert_eq!(o.head_sent(1), Err(OutputError::HeadOverflow));
    }

    #[test]
    fn body_writes_zero_short_over_under() {
        let (h, mut o) = head(&reply(200, Body::Declared(10))).unwrap();
        o.head_sent(h.len()).unwrap();
        assert_eq!(o.write(0, 0), Ok(Written { taken: 0, send: 0 }));
        assert_eq!(o.write(4, 0), Ok(Written { taken: 0, send: 0 }));
        assert_eq!(o.write(4, 3), Ok(Written { taken: 3, send: 3 }));
        assert_eq!(o.body_left(), 7);
        assert_eq!(o.write(8, 100), Err(OutputError::TooLong));
        assert_eq!(o.body_left(), 7);
        assert_eq!(o.finish(), Err(OutputError::Short));
        assert_eq!(o.write(7, 7), Ok(Written { taken: 7, send: 7 }));
        assert_eq!(o.write(1, 1), Err(OutputError::TooLong));
        assert_eq!(o.write(0, 1), Ok(Written { taken: 0, send: 0 }));
        assert_eq!(o.finish(), Ok(End::Close));
        assert_eq!(o.finish(), Err(OutputError::Finished));
        assert_eq!(o.write(0, 1), Err(OutputError::Finished));
        assert_eq!(o.head_sent(0), Err(OutputError::Finished));
    }

    #[test]
    fn max_declared_counts_without_overflow() {
        let (h, mut o) = head(&reply(200, Body::Declared(u32::MAX))).unwrap();
        o.head_sent(h.len()).unwrap();
        let big = u32::MAX as usize;
        assert_eq!(o.write(big, big).unwrap().taken, big);
        assert_eq!(o.body_left(), 0);
        assert_eq!(o.write(usize::MAX, usize::MAX), Err(OutputError::TooLong));
        assert_eq!(o.finish(), Ok(End::Close));
    }

    #[test]
    fn one_shot_accounting() {
        let r = Reply {
            keep_alive: true,
            ..reply(200, Body::Bytes(b"hello"))
        };
        let (h, mut o) = head(&r).unwrap();
        o.head_sent(h.len()).unwrap();
        let body = r.one_shot();
        assert_eq!(o.write(body.len(), 2), Ok(Written { taken: 2, send: 2 }));
        assert_eq!(o.write(3, 3), Ok(Written { taken: 3, send: 3 }));
        assert_eq!(o.finish(), Ok(End::KeepAlive));
        let r = reply(204, Body::None);
        let (h, mut o) = head(&r).unwrap();
        o.head_sent(h.len()).unwrap();
        assert_eq!(o.write(1, 1), Err(OutputError::TooLong));
        assert_eq!(o.finish(), Ok(End::Close));
    }

    /// Every split of the head into two ring writes reaches the same end.
    #[test]
    fn head_split_at_every_position() {
        let (h, o0) = head(&reply(200, Body::Declared(1))).unwrap();
        for i in 0..=h.len() {
            let mut o = o0;
            o.head_sent(i).unwrap();
            assert_eq!(o.head_offset(), i);
            o.head_sent(h.len() - i).unwrap();
            assert_eq!(o.write(1, 1).unwrap().send, 1);
            assert_eq!(o.finish(), Ok(End::Close));
        }
    }

    /// The limits of `Request.reply(headers=...)`: 8 pairs and 512 bytes of
    /// names and values, with the longest reason and Content-Type, fit a head.
    #[test]
    fn largest_app_head_fits() {
        let kind = "k".repeat(MAX_VALUE);
        let value = "v".repeat(63);
        let headers = [("n", value.as_str()); 8];
        assert_eq!(headers.iter().map(|(n, v)| n.len() + v.len()).sum::<usize>(), 512);
        for status in 200..=599 {
            let bodyless = matches!(status, 204 | 205 | 304);
            let r = Reply {
                status,
                method: Method::Get,
                content_type: Some(&kind),
                headers: &headers,
                body: if bodyless {
                    Body::None
                } else {
                    Body::Declared(u32::MAX)
                },
                keep_alive: false,
                request_close: false,
            };
            let n = head(&r).unwrap().0.len();
            assert!(n <= MAX_HEAD, "{status}: {n}");
        }
    }

    #[test]
    fn range_reply_headers() {
        let headers = [("Content-Range", "bytes */3200"), ("ETag", "\"a\"")];
        let r = Reply {
            headers: &headers,
            ..reply(416, Body::None)
        };
        assert_eq!(
            text(&r),
            "HTTP/1.1 416 \r\nContent-Range: bytes */3200\r\nETag: \"a\"\r\n\
             Content-Length: 0\r\nConnection: close\r\n\r\n"
        );
    }
}
