// SPDX-License-Identifier: Apache-2.0
//! HTTP/1 response parsing for the general HTTP and HTTPS client: any status,
//! interim responses, HEAD and bodyless statuses, Content-Length, chunked and
//! close-delimited bodies, and truncation. Plan row N63.
//!
//! The contract is the HTTP client item in `docs/network-design.md` and RFC
//! 9112 section 6.3. The request side is [`super::request`]. The V1 transfer
//! keeps its own strict path, [`super::head`] and [`super::body`] with status
//! 200 only and no close-delimited body; this module does not change it. It
//! reuses [`BodyReader`] and [`Ring`] for the body, so chunk limits, chunk
//! errors and backpressure are those of V1.
//!
//! # What the caller does
//!
//! 1. Make a [`ResponseParser`] in fixed storage with the request method, and
//!    [`reset`](ResponseParser::reset) it for the next response. It holds the
//!    head, 2,048 bytes.
//! 2. Read at most [`want`](ResponseParser::want) bytes and pass them to
//!    [`feed`](ResponseParser::feed). Bytes behind the head go to the body in
//!    the same call. While the head is incomplete the ring is not used.
//! 3. Once [`status`](ResponseParser::status) is `Some`, the final head is in:
//!    status, [`header`](ResponseParser::header) and
//!    [`framing`](ResponseParser::framing) are readable.
//! 4. When the connection ends, call [`eof`](ResponseParser::eof). Pass
//!    `clean = true` only for an orderly end: a TCP FIN on plain HTTP, a TLS
//!    `close_notify` on HTTPS. A close-delimited body succeeds only then; on
//!    HTTPS a bare TCP close could be an attacker cutting the body short.
//! 5. Success is [`ResponseState::Complete`] and an empty ring, see
//!    [`is_drained`](ResponseParser::is_drained). After a failure clear the
//!    ring, as the V1 transfer does.
//!
//! # Rules
//!
//! - Lines end only at CRLF. A head holds visible ASCII, space, tab and, in
//!   the reason and in field values, bytes 0x80 to 0xFF (RFC 9110 obs-text).
//!   V1 refuses those bytes; this module allows them so that a UTF-8 reason
//!   does not break a response.
//! - The status line is `HTTP/1.0` or `HTTP/1.1`, a space and three digits
//!   from 100 to 599, then a space and any reason, or the end of the line.
//!   The missing space is a V1 leniency kept here.
//! - Status 100 and 102 to 199 are interim: the head is dropped and the next
//!   one is read, at most [`MAX_INTERIM`] times. 101 fails, because the
//!   client never asks for an upgrade.
//! - A response to HEAD, and status 204 and 304, have no body. Their framing
//!   headers are not checked: RFC 9110 lets a server send the length the GET
//!   would have had.
//! - Otherwise Transfer-Encoding must be exactly one `chunked` on HTTP/1.1,
//!   without Content-Length. Other codings are refused, because nothing
//!   decodes them, and a length beside chunked is refused as possible request
//!   smuggling, as in V1, although RFC 9112 lets chunked win.
//! - Content-Length is 1 to 19 digits. Repeated lines must agree. A list such
//!   as `5, 5` is refused.
//! - Without either the body runs to the close of the connection.
//! - Content-Encoding is not checked and nothing is decompressed. The caller
//!   reads the header.
//! - Bytes behind a complete body, or behind a bodyless head, are not taken.
//!   The request sent `Connection: close`, so the caller drops them with the
//!   connection.

use super::body::{BodyError, BodyReader, BodyState, ChunkError, READ_STEP, Ring};
use super::head;
use super::request::Method;

/// Largest head, status line to blank line included.
pub const MAX_HEAD: usize = 2048;
/// Most interim heads before the final one.
pub const MAX_INTERIM: u8 = 8;
/// Longest Content-Length in digits. 19 digits always fit `u64`.
pub const MAX_LENGTH_DIGITS: usize = 19;

const CRLF: &[u8] = b"\r\n";
const HEAD_END: &[u8] = b"\r\n\r\n";

/// How the body of the final response is delimited.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Framing {
    /// No body: a HEAD request, or status 204 or 304.
    None,
    Length(u64),
    Chunked,
    /// Until the peer closes the connection.
    Close,
}

/// Why a response failed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ResponseError {
    /// No end of head within [`MAX_HEAD`].
    HeadTooLong,
    /// A control byte, DEL, or a lone CR or LF, anywhere in the head. Bytes
    /// 0x80 to 0xFF elsewhere than in the reason or a value give the error of
    /// that part.
    ForbiddenByte,
    /// The line does not start with `HTTP/1.0 ` or `HTTP/1.1 `.
    Version,
    /// Not three digits from 100 to 599, followed by a space or the end.
    StatusCode,
    /// A field line without a token name and colon, or a folded line.
    HeaderLine,
    /// Anything but one `chunked` on HTTP/1.1.
    TransferEncoding,
    /// Not 1 to [`MAX_LENGTH_DIGITS`] ASCII digits.
    LengthValue,
    /// Two lengths that differ.
    LengthConflict,
    /// A length together with Transfer-Encoding.
    LengthWithChunked,
    /// Status 101.
    SwitchingProtocols,
    /// More than [`MAX_INTERIM`] interim heads.
    TooManyInterim,
    /// A chunked body broke a rule of [`super::body`].
    Chunk(ChunkError),
    /// The connection ended before the response did, or ended without an
    /// orderly close during a close-delimited body.
    Truncated,
}

/// State after the bytes fed so far.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ResponseState {
    /// The final head or the body is not complete.
    NeedMore,
    /// The final head and the whole body are in. Not yet a success: the
    /// owner still has to drain the ring.
    Complete,
    /// The response was refused. The parser takes no more bytes.
    Failed(ResponseError),
}

/// Parser for one response. Keep it in fixed storage.
pub struct ResponseParser {
    method: Method,
    state: ResponseState,
    /// Bytes of the current head.
    len: usize,
    /// Interim heads dropped so far.
    interim: u8,
    /// Status of the final head, 0 before it.
    status: u16,
    framing: Framing,
    body: BodyReader,
    buf: [u8; MAX_HEAD],
}

impl ResponseParser {
    /// A parser for the response to a request with `method`.
    pub const fn new(method: Method) -> Self {
        Self {
            method,
            state: ResponseState::NeedMore,
            len: 0,
            interim: 0,
            status: 0,
            framing: Framing::None,
            body: BodyReader::new(head::Framing::Length(0)),
            buf: [0; MAX_HEAD],
        }
    }

    /// Starts the response to a new request in place.
    pub fn reset(&mut self, method: Method) {
        self.method = method;
        self.state = ResponseState::NeedMore;
        self.len = 0;
        self.interim = 0;
        self.status = 0;
        self.framing = Framing::None;
        self.body = BodyReader::new(head::Framing::Length(0));
    }

    pub fn state(&self) -> ResponseState {
        self.state
    }

    /// The status of the final head, `None` before it is complete or when it
    /// was refused.
    pub fn status(&self) -> Option<u16> {
        (self.status != 0).then_some(self.status)
    }

    /// The framing of the final head, `None` before it.
    pub fn framing(&self) -> Option<Framing> {
        self.status().map(|_| self.framing)
    }

    /// Interim heads dropped before the final one.
    pub fn interim(&self) -> u8 {
        self.interim
    }

    /// Bytes of the head being read, or of the final head.
    pub fn head_received(&self) -> usize {
        self.len
    }

    /// Body bytes put into the ring, without chunk framing.
    pub fn received(&self) -> u64 {
        self.body.received()
    }

    /// The value of the last field line named `name`, in any case, of the
    /// final head. Spaces and tabs around it are removed.
    pub fn header(&self, name: &[u8]) -> Option<&[u8]> {
        let mut found = None;
        for (field, value) in self.headers() {
            if field.eq_ignore_ascii_case(name) {
                found = Some(value);
            }
        }
        found
    }

    /// Every field line of the final head as name and trimmed value, in the
    /// order received. Empty before the final head.
    pub fn headers(&self) -> impl Iterator<Item = (&[u8], &[u8])> {
        let head = match self.status() {
            Some(_) => self.head(),
            None => &[],
        };
        lines(head).skip(1).filter_map(split_field)
    }

    /// Whether the response succeeded: complete, and the owner read it all.
    pub fn is_drained(&self, ring: &Ring) -> bool {
        self.state == ResponseState::Complete && ring.is_empty()
    }

    /// How many bytes to read next, at most. 0 means do not read: the ring is
    /// full or the response has ended. While the head is incomplete it is
    /// the room left for the head, so a read never passes [`MAX_HEAD`].
    pub fn want(&self, ring: &Ring) -> usize {
        match self.state {
            ResponseState::NeedMore if self.status == 0 => (MAX_HEAD - self.len).min(READ_STEP),
            ResponseState::NeedMore => self.body.want(ring),
            _ => 0,
        }
    }

    /// Takes received bytes and returns how many it took, with the new state.
    /// Body bytes go into `ring`. It stops at a full ring with `NeedMore`;
    /// the caller keeps the rest and feeds it again. With `Complete` the rest
    /// lies behind the response. With `Failed` the count has no meaning.
    pub fn feed(&mut self, input: &[u8], ring: &mut Ring) -> (usize, ResponseState) {
        let mut taken = 0;
        while self.state == ResponseState::NeedMore && self.status == 0 {
            let Some(&byte) = input.get(taken) else {
                return (taken, self.state);
            };
            taken += 1;
            self.head_byte(byte);
        }
        if self.state == ResponseState::NeedMore {
            let (count, state) = self.body.feed(input.get(taken..).unwrap_or_default(), ring);
            taken += count;
            self.state = from_body(state, false);
        }
        (taken, self.state)
    }

    /// The peer ended the connection. `clean` is an orderly end, see the
    /// module comment.
    pub fn eof(&mut self, clean: bool) -> ResponseState {
        if self.state != ResponseState::NeedMore {
            return self.state;
        }
        self.state = if self.status == 0 {
            ResponseState::Failed(ResponseError::Truncated)
        } else {
            from_body(self.body.eof(), clean && self.framing == Framing::Close)
        };
        self.state
    }

    fn head(&self) -> &[u8] {
        self.buf.get(..self.len).unwrap_or_default()
    }

    fn head_byte(&mut self, byte: u8) {
        let Some(slot) = self.buf.get_mut(self.len) else {
            self.fail(ResponseError::HeadTooLong);
            return;
        };
        *slot = byte;
        self.len += 1;
        let Some(head) = self.head().strip_suffix(HEAD_END) else {
            if self.len == MAX_HEAD {
                self.fail(ResponseError::HeadTooLong);
            }
            return;
        };
        match parse(head, self.method) {
            Err(error) => self.fail(error),
            Ok(Parsed::Interim) if self.interim >= MAX_INTERIM => {
                self.fail(ResponseError::TooManyInterim)
            }
            Ok(Parsed::Interim) => {
                self.interim += 1;
                self.len = 0;
            }
            Ok(Parsed::Final(status, framing)) => {
                self.status = status;
                self.framing = framing;
                let body = match framing {
                    Framing::None => head::Framing::Length(0),
                    Framing::Length(length) => head::Framing::Length(length),
                    Framing::Chunked => head::Framing::Chunked,
                    // Never reached by a real body: 2^64 - 1 bytes.
                    Framing::Close => head::Framing::Length(u64::MAX),
                };
                self.body = BodyReader::new(body);
                self.state = from_body(self.body.state(), false);
            }
        }
    }

    fn fail(&mut self, error: ResponseError) {
        self.state = ResponseState::Failed(error);
    }
}

/// Maps a body state. `close_ok` turns the truncation at the end of a
/// close-delimited body into success.
fn from_body(state: BodyState, close_ok: bool) -> ResponseState {
    match state {
        BodyState::NeedMore => ResponseState::NeedMore,
        BodyState::Complete => ResponseState::Complete,
        BodyState::Failed(BodyError::Truncated) if close_ok => ResponseState::Complete,
        BodyState::Failed(BodyError::Truncated) => ResponseState::Failed(ResponseError::Truncated),
        BodyState::Failed(BodyError::Protocol(error)) => {
            ResponseState::Failed(ResponseError::Chunk(error))
        }
    }
}

enum Parsed {
    Interim,
    Final(u16, Framing),
}

/// Judges one head, every byte before the CRLF CRLF.
fn parse(head: &[u8], method: Method) -> Result<Parsed, ResponseError> {
    if !lines(head).all(|line| line.iter().all(|&b| is_text(b))) {
        return Err(ResponseError::ForbiddenByte);
    }
    let mut lines = lines(head);
    let status_line = lines.next().unwrap_or_default();
    let (http_1_1, code) = parse_status_line(status_line)?;
    for line in lines.clone() {
        split_field(line).ok_or(ResponseError::HeaderLine)?;
    }
    match code {
        101 => return Err(ResponseError::SwitchingProtocols),
        100..=199 => return Ok(Parsed::Interim),
        204 | 304 => return Ok(Parsed::Final(code, Framing::None)),
        _ if method == Method::Head => return Ok(Parsed::Final(code, Framing::None)),
        _ => {}
    }
    let mut length = None;
    let mut codings = 0_usize;
    let mut chunked = false;
    for (name, value) in lines.filter_map(split_field) {
        if name.eq_ignore_ascii_case(b"transfer-encoding") {
            codings += 1;
            chunked = value.eq_ignore_ascii_case(b"chunked");
        } else if name.eq_ignore_ascii_case(b"content-length") {
            let number = parse_length(value).ok_or(ResponseError::LengthValue)?;
            if length.is_some_and(|earlier| earlier != number) {
                return Err(ResponseError::LengthConflict);
            }
            length = Some(number);
        }
    }
    let framing = if codings > 0 {
        if codings != 1 || !chunked || !http_1_1 {
            return Err(ResponseError::TransferEncoding);
        }
        if length.is_some() {
            return Err(ResponseError::LengthWithChunked);
        }
        Framing::Chunked
    } else {
        length.map_or(Framing::Close, Framing::Length)
    };
    Ok(Parsed::Final(code, framing))
}

/// Returns whether it is HTTP/1.1, and the code.
fn parse_status_line(line: &[u8]) -> Result<(bool, u16), ResponseError> {
    let (http_1_1, rest) = if let Some(rest) = line.strip_prefix(b"HTTP/1.1 ") {
        (true, rest)
    } else if let Some(rest) = line.strip_prefix(b"HTTP/1.0 ") {
        (false, rest)
    } else {
        return Err(ResponseError::Version);
    };
    let (digits, reason) = rest.split_at_checked(3).ok_or(ResponseError::StatusCode)?;
    if !matches!(reason.first(), None | Some(b' ')) || !digits.iter().all(u8::is_ascii_digit) {
        return Err(ResponseError::StatusCode);
    }
    let code = digits
        .iter()
        .fold(0_u16, |code, &b| code * 10 + u16::from(b - b'0'));
    if !(100..=599).contains(&code) {
        return Err(ResponseError::StatusCode);
    }
    Ok((http_1_1, code))
}

/// A field line as name and trimmed value. `None` without a token name
/// directly before the colon, which also refuses folded lines.
fn split_field(line: &[u8]) -> Option<(&[u8], &[u8])> {
    let colon = line.iter().position(|&b| b == b':')?;
    let (name, rest) = line.split_at_checked(colon)?;
    if name.is_empty() || !name.iter().all(|&b| is_token(b)) {
        return None;
    }
    Some((name, trim(rest.get(1..).unwrap_or_default())))
}

fn parse_length(value: &[u8]) -> Option<u64> {
    if value.is_empty() || value.len() > MAX_LENGTH_DIGITS {
        return None;
    }
    value.iter().try_fold(0_u64, |number, &b| {
        b.is_ascii_digit()
            .then(|| number * 10 + u64::from(b - b'0'))
    })
}

/// The lines of `head`, split at CRLF only.
fn lines(head: &[u8]) -> impl Iterator<Item = &[u8]> + Clone {
    let mut rest = Some(head);
    core::iter::from_fn(move || {
        let text = rest?;
        match text.windows(CRLF.len()).position(|pair| pair == CRLF) {
            Some(end) => {
                rest = text.get(end + CRLF.len()..);
                text.get(..end)
            }
            None => rest.take(),
        }
    })
}

fn trim(mut value: &[u8]) -> &[u8] {
    while let [b' ' | b'\t', rest @ ..] = value {
        value = rest;
    }
    while let [rest @ .., b' ' | b'\t'] = value {
        value = rest;
    }
    value
}

/// Visible ASCII, space, tab or obs-text.
fn is_text(byte: u8) -> bool {
    matches!(byte, b'\t' | b' '..=b'~' | 0x80..=0xFF)
}

/// A character of an RFC 9110 token.
fn is_token(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&byte)
}

#[cfg(test)]
mod tests {
    use super::ResponseError::*;
    use super::*;
    use crate::net::http::head::{HeadParser, HeadState};

    const MORE: ResponseState = ResponseState::NeedMore;
    const DONE: ResponseState = ResponseState::Complete;

    fn failed(error: ResponseError) -> ResponseState {
        ResponseState::Failed(error)
    }

    #[derive(Debug, Eq, PartialEq)]
    struct Outcome {
        state: ResponseState,
        status: Option<u16>,
        framing: Option<Framing>,
        /// What the owner read.
        body: Vec<u8>,
        /// Input bytes taken before the end, while not failed.
        taken: usize,
    }

    /// Feeds the pieces through a ring of `capacity`, emptied whenever it is
    /// full, then ends the connection if `eof` is set.
    fn run_with(method: Method, capacity: usize, pieces: &[&[u8]], eof: Option<bool>) -> Outcome {
        let mut storage = vec![0; capacity];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(method);
        let mut body = Vec::new();
        let mut taken = 0;
        let mut drain = |ring: &mut Ring| {
            let mut out = [0; 61];
            loop {
                let count = ring.read(&mut out);
                body.extend(&out[..count]);
                if count == 0 {
                    break;
                }
            }
        };
        for &piece in pieces {
            let mut piece = piece;
            while !piece.is_empty() && parser.state() == MORE {
                let want = parser.want(&ring);
                assert!(want > 0);
                let (count, state) = parser.feed(piece, &mut ring);
                assert_eq!(state, parser.state());
                taken += count;
                piece = &piece[count..];
                if ring.is_full() {
                    assert_eq!(parser.want(&ring), 0);
                    drain(&mut ring);
                } else if state == MORE {
                    assert!(piece.is_empty(), "stopped without a full ring");
                }
            }
        }
        if let Some(clean) = eof {
            parser.eof(clean);
        }
        if matches!(parser.state(), ResponseState::Failed(_)) {
            ring.clear();
            taken = 0;
        }
        drain(&mut ring);
        Outcome {
            state: parser.state(),
            status: parser.status(),
            framing: parser.framing(),
            body,
            taken,
        }
    }

    fn run(method: Method, input: &[u8], eof: Option<bool>) -> Outcome {
        run_with(method, 256, &[input], eof)
    }

    fn get(input: &[u8]) -> Outcome {
        run(Method::Get, input, None)
    }

    fn data(count: usize) -> Vec<u8> {
        (0..count).map(|i| (i * 7) as u8).collect()
    }

    fn response(head: &str, body: &[u8]) -> Vec<u8> {
        let mut out = head.as_bytes().to_vec();
        out.extend(body);
        out
    }

    /// Whole, one byte at a time, and split once at every position: the
    /// same outcome each time.
    fn check_splits(method: Method, input: &[u8], eof: Option<bool>) -> Outcome {
        let whole = run(method, input, eof);
        let bytes: Vec<&[u8]> = input.chunks(1).collect();
        assert_eq!(
            run_with(method, 256, &bytes, eof),
            whole,
            "one byte at a time"
        );
        for at in 0..=input.len() {
            let (a, b) = input.split_at(at);
            assert_eq!(run_with(method, 256, &[a, b], eof), whole, "split at {at}");
        }
        whole
    }

    #[test]
    fn non_200_statuses_deliver_their_body() {
        for code in [200, 201, 299, 301, 404, 418, 500, 503, 599] {
            let input = response(
                &format!("HTTP/1.1 {code} Any\r\nContent-Length: 3\r\n\r\n"),
                b"abc",
            );
            let out = get(&input);
            assert_eq!(out.state, DONE, "{code}");
            assert_eq!(out.status, Some(code));
            assert_eq!(out.framing, Some(Framing::Length(3)));
            assert_eq!(out.body, b"abc");
            assert_eq!(out.taken, input.len());
        }
    }

    #[test]
    fn status_line_rules() {
        let ok = |line: &str| get(format!("{line}\r\nContent-Length: 0\r\n\r\n").as_bytes());
        // V1 leniency: no space after the code.
        assert_eq!(ok("HTTP/1.1 200").status, Some(200));
        assert_eq!(ok("HTTP/1.0 404 ").status, Some(404));
        assert_eq!(ok("HTTP/1.1 200 caf\u{e9}").status, Some(200));
        assert_eq!(ok("HTTP/1.1 100").state, MORE, "interim");
        for (line, error) in [
            ("HTTP/1.1 099 Low", StatusCode),
            ("HTTP/1.1 600 High", StatusCode),
            ("HTTP/1.1 2000 Long", StatusCode),
            ("HTTP/1.1 20", StatusCode),
            ("HTTP/1.1 2a0", StatusCode),
            ("HTTP/1.1 +20", StatusCode),
            ("HTTP/1.1 200x", StatusCode),
            ("HTTP/1.1  200", StatusCode),
            ("HTTP/2 200", Version),
            ("HTTP/1.2 200", Version),
            ("http/1.1 200", Version),
            ("HTTP/1.1\t200", Version),
            ("", Version),
            ("HTTP/1.1 200 a\x01b", ForbiddenByte),
            ("HTTP/1.1 200 a\rb", ForbiddenByte),
            ("HTTP/1.1 200 a\nb", ForbiddenByte),
            ("HTTP/1.1 200 \x7f", ForbiddenByte),
            ("\u{e9}HTTP/1.1 200", Version),
        ] {
            let out = ok(line);
            assert_eq!(out.state, failed(error), "{line:?}");
            assert_eq!(out.status, None);
        }
    }

    #[test]
    fn field_lines() {
        let head = |fields: &str| {
            get(format!("HTTP/1.1 200 OK\r\n{fields}Content-Length: 0\r\n\r\n").as_bytes()).state
        };
        assert_eq!(head("X-A: caf\u{e9}\r\n"), DONE, "obs-text in a value");
        assert_eq!(head("X-A:\r\n"), DONE, "empty value");
        assert_eq!(head("X-A: a\tb \r\n"), DONE);
        for (fields, error) in [
            ("X-A : b\r\n", HeaderLine),
            (" X-A: b\r\n", HeaderLine),
            ("X-A: b\r\n c\r\n", HeaderLine),
            ("\tc\r\n", HeaderLine),
            (": b\r\n", HeaderLine),
            ("X-A b\r\n", HeaderLine),
            ("X-\u{e9}: b\r\n", HeaderLine),
            ("X-A: b\nX-B: c\r\n", ForbiddenByte),
            ("X-A: b\rc\r\n", ForbiddenByte),
            ("X-A: \x00\r\n", ForbiddenByte),
            ("X-A: \x7f\r\n", ForbiddenByte),
        ] {
            assert_eq!(head(fields), failed(error), "{fields:?}");
        }
    }

    #[test]
    fn forbidden_byte_wins_over_an_earlier_line_error() {
        // As in V1, the bytes are judged before any line.
        let input = b"HTTP/9 200\r\nX-A: \x01\r\n\r\n";
        assert_eq!(get(input).state, failed(ForbiddenByte));
    }

    #[test]
    fn header_lookup() {
        let input = b"HTTP/1.1 404 Not Found\r\nX-Twice: one\r\ncontent-length: 2\r\n\
            Server:  \t zeniba \t\r\nx-twice: two\r\n\r\nhi";
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        assert_eq!(parser.header(b"server"), None);
        assert_eq!(parser.feed(&input[..30], &mut ring), (30, MORE));
        assert_eq!(parser.header(b"x-twice"), None, "head not complete");
        assert_eq!(parser.headers().count(), 0);
        parser.feed(&input[30..], &mut ring);
        assert_eq!(parser.state(), DONE);
        assert_eq!(parser.header(b"X-TWICE"), Some(&b"two"[..]));
        assert_eq!(parser.header(b"Server"), Some(&b"zeniba"[..]));
        assert_eq!(parser.header(b"Content-Length"), Some(&b"2"[..]));
        assert_eq!(parser.header(b"X-Missing"), None);
        let all: Vec<_> = parser.headers().collect();
        assert_eq!(
            all,
            [
                (&b"X-Twice"[..], &b"one"[..]),
                (b"content-length", b"2"),
                (b"Server", b"zeniba"),
                (b"x-twice", b"two"),
            ]
        );
    }

    #[test]
    fn head_has_no_body() {
        for fields in [
            "Content-Length: 100\r\n",
            "Transfer-Encoding: chunked\r\n",
            "Transfer-Encoding: gzip\r\nContent-Length: 1\r\n",
            "Content-Length: 1\r\nContent-Length: 2\r\n",
            "Content-Length: x\r\n",
            "",
        ] {
            for code in [200, 404] {
                let input = format!("HTTP/1.1 {code} OK\r\n{fields}\r\nleftover");
                let out = run(Method::Head, input.as_bytes(), None);
                assert_eq!(out.state, DONE, "{fields:?}");
                assert_eq!(out.framing, Some(Framing::None));
                assert_eq!(out.body, b"");
                assert_eq!(out.taken, input.len() - 8, "leftover not taken");
            }
        }
    }

    #[test]
    fn bodyless_statuses() {
        for code in [204, 304] {
            let input = format!("HTTP/1.1 {code} X\r\nContent-Length: 5\r\n\r\nabcde");
            let out = get(input.as_bytes());
            assert_eq!(out.state, DONE);
            assert_eq!(out.framing, Some(Framing::None));
            assert_eq!(out.body, b"");
            assert_eq!(out.taken, input.len() - 5);
        }
        // 205 is not bodyless by framing: its length still applies.
        let out = get(b"HTTP/1.1 205 X\r\nContent-Length: 0\r\n\r\n");
        assert_eq!(out.framing, Some(Framing::Length(0)));
        // Every method but HEAD keeps the body of other statuses.
        for method in [Method::Post, Method::Put, Method::Patch, Method::Delete] {
            let out = run(
                method,
                b"HTTP/1.1 201 C\r\nContent-Length: 1\r\n\r\nz",
                None,
            );
            assert_eq!(out.body, b"z");
        }
    }

    #[test]
    fn interim_heads_are_dropped() {
        let input = b"HTTP/1.1 100 Continue\r\n\r\n\
            HTTP/1.1 103 Early Hints\r\nLink: </a>\r\nContent-Length: 9\r\n\r\n\
            HTTP/1.1 102 Processing\r\n\r\n\
            HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok";
        let out = check_splits(Method::Get, input, None);
        assert_eq!(out.state, DONE);
        assert_eq!(out.status, Some(200));
        assert_eq!(out.body, b"ok");
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Head);
        parser.feed(input, &mut ring);
        assert_eq!(parser.interim(), 3);
        assert_eq!(parser.header(b"link"), None, "interim fields are gone");
        assert_eq!(parser.head_received(), 38);
    }

    #[test]
    fn interim_limit() {
        let many = |count: usize| {
            let mut input = b"HTTP/1.1 100 Continue\r\n\r\n".repeat(count);
            input.extend(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n");
            get(&input).state
        };
        assert_eq!(many(usize::from(MAX_INTERIM) - 1), DONE);
        assert_eq!(many(usize::from(MAX_INTERIM)), DONE);
        assert_eq!(many(usize::from(MAX_INTERIM) + 1), failed(TooManyInterim));
    }

    #[test]
    fn switching_protocols_fails() {
        let input = b"HTTP/1.1 101 Switching\r\nUpgrade: websocket\r\n\r\n";
        assert_eq!(get(input).state, failed(SwitchingProtocols));
        assert_eq!(
            run(Method::Head, input, None).state,
            failed(SwitchingProtocols)
        );
    }

    #[test]
    fn interim_head_must_be_valid() {
        let input = b"HTTP/1.1 100 Continue\r\nX: \x01\r\n\r\nHTTP/1.1 200 OK\r\n\r\n";
        assert_eq!(get(input).state, failed(ForbiddenByte));
    }

    #[test]
    fn chunked_body() {
        let input = b"HTTP/1.1 500 Oops\r\nTransfer-Encoding: Chunked\r\n\r\n\
            3;x=y\r\nabc\r\n10\r\n0123456789abcdef\r\n0\r\nTrailer: t\r\n\r\nafter";
        let out = check_splits(Method::Get, input, None);
        assert_eq!(out.state, DONE);
        assert_eq!(out.framing, Some(Framing::Chunked));
        assert_eq!(out.body, b"abc0123456789abcdef");
        assert_eq!(out.taken, input.len() - 5);
    }

    #[test]
    fn chunk_errors_pass_through() {
        let start = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n";
        for (chunks, error) in [
            ("x\r\n", ChunkError::SizeLine),
            ("3\r\nabcX", ChunkError::DataEnd),
            ("40000000\r\n", ChunkError::TooLarge),
            ("0\r\nT: \x01\r\n\r\n", ChunkError::Trailer),
        ] {
            let input = format!("{start}{chunks}");
            assert_eq!(
                get(input.as_bytes()).state,
                failed(Chunk(error)),
                "{chunks:?}"
            );
        }
        let long = format!("{start}{}\r\n", "0".repeat(70));
        assert_eq!(
            get(long.as_bytes()).state,
            failed(Chunk(ChunkError::SizeTooLong))
        );
    }

    #[test]
    fn transfer_encoding_rules() {
        for (version, fields, expected) in [
            (
                "1.1",
                "Transfer-Encoding: chunked\r\n",
                Ok(Framing::Chunked),
            ),
            (
                "1.0",
                "Transfer-Encoding: chunked\r\n",
                Err(TransferEncoding),
            ),
            ("1.1", "Transfer-Encoding: gzip\r\n", Err(TransferEncoding)),
            (
                "1.1",
                "Transfer-Encoding: gzip, chunked\r\n",
                Err(TransferEncoding),
            ),
            (
                "1.1",
                "Transfer-Encoding: identity\r\n",
                Err(TransferEncoding),
            ),
            ("1.1", "Transfer-Encoding:\r\n", Err(TransferEncoding)),
            (
                "1.1",
                "Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n",
                Err(TransferEncoding),
            ),
            (
                "1.1",
                "Transfer-Encoding: chunked\r\nContent-Length: 3\r\n",
                Err(LengthWithChunked),
            ),
            (
                "1.1",
                "Content-Length: 3\r\nTransfer-Encoding: chunked\r\n",
                Err(LengthWithChunked),
            ),
            (
                "1.1",
                "Content-Encoding: gzip\r\nContent-Length: 0\r\n",
                Ok(Framing::Length(0)),
            ),
        ] {
            let input = format!("HTTP/{version} 200 OK\r\n{fields}\r\n");
            let out = get(input.as_bytes());
            match expected {
                Ok(framing) => assert_eq!(out.framing, Some(framing), "{fields:?}"),
                Err(error) => assert_eq!(out.state, failed(error), "{version} {fields:?}"),
            }
        }
    }

    #[test]
    fn content_length_rules() {
        let length = |value: &str| {
            let input = format!("HTTP/1.1 200 OK\r\nContent-Length:{value}\r\n\r\n");
            let out = get(input.as_bytes());
            match out.state {
                ResponseState::Failed(error) => Err(error),
                _ => Ok(out.framing),
            }
        };
        assert_eq!(length(" 0"), Ok(Some(Framing::Length(0))));
        assert_eq!(length(" 007 "), Ok(Some(Framing::Length(7))));
        let max = "9".repeat(MAX_LENGTH_DIGITS);
        assert_eq!(
            length(&max),
            Ok(Some(Framing::Length(9_999_999_999_999_999_999)))
        );
        for bad in ["", " ", "+5", "-5", "5 5", "5, 5", "0x10", "1.0", "\u{b9}"] {
            assert_eq!(length(bad), Err(LengthValue), "{bad:?}");
        }
        assert_eq!(length(&"1".repeat(MAX_LENGTH_DIGITS + 1)), Err(LengthValue));
        let twice = |a: &str, b: &str| {
            let input =
                format!("HTTP/1.1 200 OK\r\nContent-Length: {a}\r\nContent-length: {b}\r\n\r\n");
            get(input.as_bytes()).state
        };
        assert_eq!(twice("2", "02"), MORE, "the same number");
        assert_eq!(twice("2", "3"), failed(LengthConflict));
        assert_eq!(twice("2", "x"), failed(LengthValue));
    }

    #[test]
    fn close_delimited_body() {
        for version in ["1.0", "1.1"] {
            let mut input = format!("HTTP/{version} 200 OK\r\nX: y\r\n\r\n").into_bytes();
            let body = data(700);
            input.extend(&body);
            let out = check_splits(Method::Get, &input, Some(true));
            assert_eq!(out.state, DONE);
            assert_eq!(out.framing, Some(Framing::Close));
            assert_eq!(out.body, body);
            assert_eq!(out.taken, input.len());
            assert_eq!(run(Method::Get, &input, None).state, MORE);
            assert_eq!(
                run(Method::Get, &input, Some(false)).state,
                failed(Truncated)
            );
        }
        let empty = run(Method::Get, b"HTTP/1.1 404 X\r\n\r\n", Some(true));
        assert_eq!((empty.state, empty.body.len()), (DONE, 0));
    }

    #[test]
    fn truncated_responses() {
        let cases: [(&[u8], ResponseState); 6] = [
            (b"", failed(Truncated)),
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r",
                failed(Truncated),
            ),
            (b"HTTP/1.1 100 Continue\r\n\r\n", failed(Truncated)),
            (
                b"HTTP/1.1 404 X\r\nContent-Length: 3\r\n\r\nab",
                failed(Truncated),
            ),
            (
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n",
                failed(Truncated),
            ),
            (b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nab", DONE),
        ];
        for (input, state) in cases {
            for clean in [true, false] {
                assert_eq!(
                    run(Method::Get, input, Some(clean)).state,
                    state,
                    "{input:?}"
                );
            }
        }
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        parser.feed(
            b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nabcd",
            &mut ring,
        );
        assert_eq!(parser.eof(true), failed(Truncated));
        assert_eq!(parser.received(), 4);
        assert_eq!(parser.eof(true), failed(Truncated), "repeats");
        assert_eq!(parser.feed(b"efghi", &mut ring), (0, failed(Truncated)));
    }

    #[test]
    fn head_size_limit() {
        // A head of exactly MAX_HEAD bytes, blank line included.
        let with_size = |size: usize| {
            let start = "HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX: ";
            let pad = size - start.len() - 4;
            let mut input = format!("{start}{}\r\n\r\n", "a".repeat(pad)).into_bytes();
            assert_eq!(input.len(), size);
            input.push(b'z');
            input
        };
        let out = get(&with_size(MAX_HEAD));
        assert_eq!(out.state, DONE);
        assert_eq!(out.taken, MAX_HEAD);
        assert_eq!(get(&with_size(MAX_HEAD - 1)).state, DONE);
        assert_eq!(get(&with_size(MAX_HEAD + 1)).state, failed(HeadTooLong));
        // A head that never ends fails at the limit, not later.
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        let endless = [b'a'; MAX_HEAD + 10];
        assert_eq!(
            parser.feed(&endless, &mut ring),
            (MAX_HEAD, failed(HeadTooLong))
        );
        // Each interim head has the whole limit.
        let mut input = with_size(MAX_HEAD);
        input.pop();
        let first = b"HTTP/1.1 100 C\r\n\r\n";
        let mut both = first.to_vec();
        both.extend(&input);
        assert_eq!(get(&both).state, DONE);
    }

    #[test]
    fn want_bounds_reads() {
        let mut storage = [0; 300];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        assert_eq!(parser.want(&ring), READ_STEP);
        let mut filler = vec![b'a'; MAX_HEAD - 120];
        filler.splice(0..0, b"HTTP/1.1 200 OK\r\nX: ".iter().copied());
        parser.feed(&filler, &mut ring);
        assert_eq!(parser.want(&ring), 100);
        parser.reset(Method::Get);
        parser.feed(
            b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n",
            &mut ring,
        );
        assert_eq!(parser.want(&ring), 300);
        let (taken, state) = parser.feed(&[1; 400], &mut ring);
        assert_eq!((taken, state), (300, MORE));
        assert_eq!(parser.want(&ring), 0);
        assert_eq!(parser.feed(&[1; 10], &mut ring), (0, MORE), "full ring");
        let mut out = [0; 300];
        ring.read(&mut out);
        parser.feed(&[1; 700], &mut ring);
        assert_eq!(parser.want(&ring), 0);
        assert_eq!(parser.state(), MORE);
    }

    #[test]
    fn small_ring_backpressure() {
        let body = data(2000);
        let mut length = b"HTTP/1.1 200 OK\r\nContent-Length: 2000\r\n\r\n".to_vec();
        length.extend(&body);
        let mut chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
        for piece in body.chunks(333) {
            chunked.extend(format!("{:x}\r\n", piece.len()).bytes());
            chunked.extend(piece);
            chunked.extend(b"\r\n");
        }
        chunked.extend(b"0\r\n\r\n");
        let mut close = b"HTTP/1.1 200 OK\r\n\r\n".to_vec();
        close.extend(&body);
        for (input, eof) in [(length, None), (chunked, None), (close, Some(true))] {
            for capacity in [1, 7, 256, 4096] {
                let out = run_with(Method::Get, capacity, &[&input], eof);
                assert_eq!((out.state, out.body.len()), (DONE, 2000), "{capacity}");
                assert_eq!(out.body, body);
            }
        }
    }

    #[test]
    fn reset_reuses_the_parser() {
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        parser.feed(
            b"HTTP/1.1 100 C\r\n\r\nHTTP/1.1 418 T\r\nA: b\r\n\r\nxyz",
            &mut ring,
        );
        assert_eq!(parser.eof(false), failed(Truncated));
        ring.clear();
        parser.reset(Method::Head);
        assert_eq!(
            (
                parser.state(),
                parser.status(),
                parser.framing(),
                parser.interim()
            ),
            (MORE, None, None, 0)
        );
        assert_eq!((parser.head_received(), parser.received()), (0, 0));
        assert_eq!(parser.header(b"a"), None);
        parser.feed(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n", &mut ring);
        assert_eq!(
            (parser.state(), parser.framing()),
            (DONE, Some(Framing::None))
        );
        assert!(parser.is_drained(&ring));
    }

    #[test]
    fn drained_only_after_the_owner_read() {
        let mut storage = [0; 64];
        let mut ring = Ring::new(&mut storage);
        let mut parser = ResponseParser::new(Method::Get);
        parser.feed(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nab", &mut ring);
        assert_eq!(parser.state(), DONE);
        assert!(!parser.is_drained(&ring));
        ring.read(&mut [0; 2]);
        assert!(parser.is_drained(&ring));
    }

    /// The V1 strict path is untouched: on a status-200 response with a
    /// length or chunked body, both paths agree on framing and body, and V1
    /// still refuses what this module accepts.
    #[test]
    fn v1_strict_path_unchanged() {
        let accepted: [&[u8]; 3] = [
            b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nabc",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nab\r\n0\r\n\r\n",
            b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n",
        ];
        for input in accepted {
            let mut v1 = HeadParser::new();
            let (_, state) = v1.feed(input);
            let HeadState::Complete(framing) = state else {
                panic!("V1 refused {input:?}");
            };
            let ours = get(input);
            let expected = match framing {
                head::Framing::Length(length) => Framing::Length(length),
                head::Framing::Chunked => Framing::Chunked,
            };
            assert_eq!(ours.framing, Some(expected));
            assert_eq!(ours.state, DONE);
        }
        let v1_refuses: [&[u8]; 4] = [
            b"HTTP/1.1 404 X\r\nContent-Length: 0\r\n\r\n",
            b"HTTP/1.1 200 OK\r\n\r\n",
            b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 0\r\n\r\n",
            b"HTTP/1.1 100 C\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n",
        ];
        for input in v1_refuses {
            let mut v1 = HeadParser::new();
            assert!(
                matches!(v1.feed(input).1, HeadState::Failed(_)),
                "{input:?}"
            );
            assert_ne!(get(input).status, None, "{input:?}");
        }
    }

    #[test]
    fn splits_of_mixed_responses() {
        let cases: [(&[u8], Method, Option<bool>); 5] = [
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello",
                Method::Get,
                None,
            ),
            (
                b"HTTP/1.1 404 N\r\nContent-Length: 5\r\n\r\nhello",
                Method::Head,
                None,
            ),
            (b"HTTP/1.1 304 N\r\n\r\n", Method::Get, None),
            (
                b"HTTP/1.1 100 C\r\n\r\nHTTP/1.1 400 B\r\nX: \x01\r\n\r\n",
                Method::Get,
                None,
            ),
            (
                b"HTTP/1.0 302 F\r\nLocation: /x\r\n\r\nmoved",
                Method::Get,
                Some(true),
            ),
        ];
        for (input, method, eof) in cases {
            check_splits(method, input, eof);
        }
    }
}
